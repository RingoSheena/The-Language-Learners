"""Gathers the numbers the explainer page (index.html) charts into data.json.

Run from ml/, after train.py, evaluate.py, words.py and workload.py:

    .venv/Scripts/python explainer/export_data.py

Real-data numbers come from the 100 held-out anki-revlogs-10k learners and
the personal Anki collection; review counts come from workload.py's
simulation (real logs can't say what another schedule would have cost).
"""

import json
import multiprocessing
import re
import sys
from pathlib import Path

import numpy as np
import torch

ML = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ML))

from yomu_ml import evaluate, fsrs, personal  # noqa: E402
from yomu_ml.anki_collection import load_collection  # noqa: E402
from yomu_ml.data import card_tensors, open_source, split_users  # noqa: E402
from yomu_ml.metrics import log_loss  # noqa: E402

RUNS = ML / 'runs'
MODEL = RUNS / 'anki' / 'model.pt'
COLLECTION = ML / 'data' / 'anki-personal' / 'collection.anki2'
SHOWN = ['fsrs-default', 'fsrs-refit', 'personalized (live)', 'fsrs-default (live)']
CALIBRATION_BINS = np.linspace(0, 1, 11)
DRIFT = 0.03  # per day, as tuned (runs/anki/drift.log)


def per_learner(user_id):
    torch.set_num_threads(1)
    models = evaluate.load_models({'': str(MODEL)})
    learner = open_source('anki:' + str(ML / 'data'), 500)[1](user_id)
    results = evaluate.evaluate_learner(models, learner, checkpoints=(200, 1000))
    out = {'user': int(user_id), 'checkpoints': {}}
    reviews = learner.reviews
    for n, r in results.items():
        y = r['outcomes']
        history = reviews.iloc[:n]
        out['checkpoints'][n] = {
            'history_pass': float(history['recalled'][history['n_before'] > 0].mean()),
            'window_pass': float(y.mean()),
            'log_loss': {m: log_loss(r['predictions'][m], y) for m in SHOWN},
            'calibration': {m: calibration_counts(r['predictions'][m], y) for m in SHOWN},
            'n': int(len(y)),
        }
    return out


def calibration_counts(p, y):
    """Per predicted-recall bin: [count, predicted sum, passed sum]."""
    bins = np.clip(np.digitize(p, CALIBRATION_BINS) - 1, 0, len(CALIBRATION_BINS) - 2)
    return [[int((bins == b).sum()), float(p[bins == b].sum()), float(y[bins == b].sum())]
            for b in range(len(CALIBRATION_BINS) - 1)]


def changing_learner(user_id=376, n=1500):
    """The learner who passed 36% early and ~80% later: their rolling pass
    rate, and the live setting's estimate with and without drift."""
    learner = open_source('anki:' + str(ML / 'data'), 500)[1](user_id)
    reviews = learner.reviews.iloc[:n]
    cards = card_tensors(reviews)
    stability = fsrs.stability_before(torch.tensor(fsrs.DEFAULT_W, dtype=torch.float64), cards)
    scored = cards.scored
    order = np.argsort(cards.row[scored].numpy())
    log_s = torch.log(stability[scored]).numpy()[order]
    elapsed = cards.elapsed[scored].numpy()[order]
    recalled = cards.recalled[scored].numpy()[order]
    z = np.array([1.0, 0, 0, 0])
    tracks = {}
    days = reviews['day'].to_numpy()[cards.row[scored].numpy()[order]]
    for drift in (0.0, DRIFT):
        belief = personal.prior(np.zeros(4), [1.7, 0.3, 0.3, 0.3])
        means = []
        for i in range(len(recalled)):
            belief = personal.update(belief, z, elapsed[i], log_s[i], fsrs.DEFAULT_W[20], float(recalled[i]), drift,
                                     days[i])
            means.append(float(belief.mean[0]))
        tracks[str(drift)] = means[::10]
    window = 100
    rolling = np.convolve(recalled.astype(float), np.ones(window) / window, mode='valid')
    return {'user': user_id, 'every': 10, 'rolling_window': window,
            'rolling_pass': rolling[::10].round(4).tolist(), 'setting': tracks}


def learner_spread(test_ids, load):
    """Each test learner's pass rate over their first 2,000 reviews."""
    rates = []
    for user_id in test_ids:
        r = load(user_id).reviews.iloc[:2000]
        rates.append(float(r['recalled'][r['n_before'] > 0].mean()))
    return rates


def answer_time_quintiles():
    learner = load_collection(COLLECTION)
    r = learner.reviews.sort_values(['card_id', 'day'])
    next_failed = ~r.groupby('card_id')['recalled'].shift(-1).astype('boolean')
    picked = r[r['recalled'] & r['n_before'].between(1, 6) & next_failed.notna()].copy()
    picked['next_failed'] = next_failed[picked.index].astype(float)
    seconds = picked['duration_ms'].clip(500, 60_000) / 1000
    edges = np.quantile(seconds, [0, 0.2, 0.4, 0.6, 0.8, 1])
    quintile = np.clip(np.searchsorted(edges, seconds, side='right') - 1, 0, 4)
    return [{'from': float(edges[q]), 'to': float(edges[q + 1]),
             'next_fail_rate': float(picked['next_failed'][quintile == q].mean()),
             'n': int((quintile == q).sum())} for q in range(5)]


def drift_curve():
    text = (RUNS / 'anki' / 'drift.log').read_text(encoding='utf-8', errors='replace')
    line = re.search(r'=== model\n.*?\ndrift: ([^\n]*)', text, re.S).group(1)
    return [{'drift': float(d), 'log_loss': float(v)} for d, v in (pair.split() for pair in line.split(', '))]


def validation_losses():
    text = (RUNS / 'anki' / 'train.log').read_text(encoding='utf-8', errors='replace')
    out = {}
    for block in re.split(r'=== ', text)[1:]:
        name = block.split('\n', 1)[0].strip()
        losses = [float(x) for x in re.findall(r'validation log loss ([0-9.]+)', block)]
        out[name] = {'per_epoch': losses, 'best': min(losses)}
    return out


def without_nan(value):
    if isinstance(value, float) and value != value:
        return None
    if isinstance(value, dict):
        return {k: without_nan(v) for k, v in value.items()}
    if isinstance(value, list):
        return [without_nan(v) for v in value]
    return value


def main():
    ids, load = open_source('anki:' + str(ML / 'data'), 500)
    _, _, test_ids = split_users(ids)
    with multiprocessing.Pool(4) as pool:
        learners = []
        for result in pool.imap_unordered(per_learner, test_ids):
            learners.append(result)
            print(f'\r{len(learners)}/{len(test_ids)} learners', end='', flush=True)
    print()

    data = {
        'evaluation': json.loads((RUNS / 'anki' / 'evaluation.json').read_text())['checkpoints'],
        'evaluation_unseen': json.loads((RUNS / 'anki' / 'evaluation-unseen.json').read_text())['checkpoints'],
        'learners': sorted(learners, key=lambda r: r['user']),
        'calibration_bins': CALIBRATION_BINS.tolist(),
        'changing_learner': changing_learner(),
        'pass_rates': learner_spread(test_ids, load),
        'drift': drift_curve(),
        'validation': validation_losses(),
        'workload': json.loads((RUNS / 'workload.json').read_text()),
        'answer_time': answer_time_quintiles(),
        'words': json.loads((RUNS / 'personal' / 'words-gru.json').read_text()),
    }
    out = Path(__file__).parent / 'data.json'
    # Browsers reject NaN in JSON, so missing values are written as null
    out.write_text(json.dumps(without_nan(data), allow_nan=False), encoding='utf-8')
    print(f'saved {out} ({out.stat().st_size // 1024} KB)')


if __name__ == '__main__':
    main()
