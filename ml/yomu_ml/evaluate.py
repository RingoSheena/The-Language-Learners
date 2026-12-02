"""Compares the personalized model with the baselines on held-out learners.

    python -m yomu_ml.evaluate --model runs/model.pt --data synthetic

For each test learner and each checkpoint N (50, 200, 1000 reviews), every
model may learn from the learner's first N reviews and is then scored on
the next WINDOW. Card histories inside the window still count (a card's
earlier reviews are what any scheduler would know), but no model's
settings change during it.

  fsrs-default   -- FSRS-6 with its default parameters, what Yomu did before adaptive scheduling
  fsrs-refit     -- FSRS-6 refit to the first N reviews, like Anki's optimizer
  population     -- the trained model with no personal settings
  personalized   -- the trained model with settings adapted on the first N
  personalized (live) -- the same, but still updating after every review
                    in the window, as the app would. Each review is
                    predicted only from earlier days, since an interval is
                    set on one day and used on a later one. The others
                    can't do this, so it's not a like-for-like comparison:
                    it shows what live updating adds on top.
  fsrs-default (live), fsrs-refit (live) -- FSRS with the same live
                    update of an overall forgetting setting, so live
                    updating can be credited separately from the model.

The learners and split are the same as train.py's for the same --data,
--max-users and --seed, so the test learners were never trained on.
"""

import argparse
import json
import multiprocessing
import os
import time

import numpy as np
import torch

from . import fsrs, personal
from .data import card_tensors, open_source, split_users
from .metrics import score
from .model import load, review_stream

CHECKPOINTS = (50, 200, 1000)
WINDOW = 500


def evaluate_learner(models, learner, checkpoints=CHECKPOINTS, window=WINDOW):
    """{checkpoint: {predictions by model name, outcomes, bin features}}.

    models -- {label: (trained model, personal prior, drift)}. The main model has
              label '' and gives 'population' and 'personalized'; others
              (ablations) give 'population (label)' and so on.
    """
    results = {}
    for n in checkpoints:
        reviews = learner.reviews
        if len(reviews) < n + window:
            continue
        reviews = reviews.iloc[:n + window]
        cards = card_tensors(reviews, learner.words)
        target = cards.rows_between(n, n + window)
        if not target.any():
            continue
        rows = cards.row[target].numpy()
        order = np.argsort(rows)
        rows = rows[order]
        at = lambda t: t[target].detach().cpu().numpy()[order]

        history = card_tensors(reviews.iloc[:n], learner.words)
        refit = fsrs.fit_fsrs(history)
        predictions = {
            'fsrs-default': at(fsrs.predict_recall(torch.tensor(fsrs.DEFAULT_W), cards)),
            'fsrs-refit': at(fsrs.predict_recall(torch.tensor(refit), cards)),
        }
        settings = {}
        for label, (model, prior, drift) in models.items():
            decay = model.decay.item()
            stream = review_stream(model, cards)
            before = stream['row'] < n
            inside = (stream['row'] >= n) & (stream['row'] < n + window)
            z = personal.setting_inputs(stream['words'], stream['known'])
            days = reviews['day'].to_numpy()[stream['row']]
            belief = personal.adapt(prior, z[before], stream['elapsed'][before],
                                    stream['log_s'][before], decay, stream['recalled'][before], drift,
                                    days[before])
            suffix = f' ({label})' if label else ''
            # The prior's mean is all zeros: no personal adjustment
            predictions['population' + suffix] = personal.predict(
                personal.prior(), z[inside], stream['elapsed'][inside], stream['log_s'][inside], decay)
            predictions['personalized' + suffix] = personal.predict(
                belief, z[inside], stream['elapsed'][inside], stream['log_s'][inside], decay)
            if not label:
                predictions['personalized (live)'], _ = personal.online_predictions(
                    belief, z[inside], stream['elapsed'][inside], stream['log_s'][inside], decay,
                    stream['recalled'][inside], drift, days[inside], ahead=True)
                for name, w in (('fsrs-default', fsrs.DEFAULT_W), ('fsrs-refit', refit)):
                    predictions[name + ' (live)'] = fsrs_live(w, cards, reviews['day'].to_numpy(), n, window,
                                                              prior, drift)
            settings[label] = belief.mean.tolist()

        chosen = reviews.iloc[rows]
        results[n] = {
            'outcomes': chosen['recalled'].to_numpy(float),
            'bins': (chosen['elapsed'].to_numpy(), chosen['n_before'].to_numpy(),
                     chosen['lapses_before'].to_numpy()),
            'predictions': predictions,
            'settings': settings,
        }
    return results


def fsrs_live(w, cards, days, n, window, model_prior, drift):
    """FSRS's predictions for the window, with an overall forgetting setting
    on top that's adapted on the first n reviews and keeps updating, exactly
    as the personalized model's is. It starts centered on FSRS (mean 0)
    with the population model's spread. days: each prepared review's day."""
    log_s = torch.log(fsrs.stability_before(torch.tensor(w, dtype=torch.float64), cards))
    scored = cards.scored
    rows = cards.row[scored].numpy()
    order = np.argsort(rows)
    rows, log_s = rows[order], log_s[scored].numpy()[order]
    elapsed, recalled = cards.elapsed[scored].numpy()[order], cards.recalled[scored].numpy()[order]
    z = personal.setting_inputs(np.zeros((len(rows), 3)), np.zeros(len(rows)))
    days = days[rows]
    prior = personal.prior(np.zeros(len(personal.SETTINGS)), model_prior.sd)
    before, inside = rows < n, (rows >= n) & (rows < n + window)
    belief = personal.adapt(prior, z[before], elapsed[before], log_s[before], w[20], recalled[before], drift,
                            days[before])
    p, _ = personal.online_predictions(belief, z[inside], elapsed[inside], log_s[inside], w[20],
                                       recalled[inside], drift, days[inside], ahead=True)
    return p


# Each worker process loads the models and data source once.
_worker = {}


def _init_worker(model_specs, data, max_users):
    torch.set_num_threads(1)
    _worker['models'] = load_models(model_specs)
    _worker['load'] = open_source(data, max_users)[1]


def _evaluate_user(user_id):
    return evaluate_learner(_worker['models'], _worker['load'](user_id))


def load_models(model_specs):
    """{label: (model, prior, drift)} from {label: checkpoint path}."""
    models = {}
    for label, path in model_specs.items():
        model, saved = load(path)
        prior = personal.prior(saved['prior_mean'], saved['prior_sd'])
        models[label] = (model, prior, saved.get('drift', 0.0))
    return models


def bootstrap_difference(a, b, weights, rng, rounds=2000):
    """95% interval for the review-weighted mean of a - b across learners."""
    a, b, weights = map(np.asarray, (a, b, weights))
    n = len(a)
    picks = rng.integers(0, n, (rounds, n))
    diffs = ((a - b)[picks] * weights[picks]).sum(1) / weights[picks].sum(1)
    return float(np.percentile(diffs, 2.5)), float(np.percentile(diffs, 97.5))


def summarize(per_learner, rng, reference='personalized'):
    """Per checkpoint and model: review-weighted mean log loss and RMSE
    (bins), mean AUC, and how personalized compares with each other model."""
    summary = {}
    for n in CHECKPOINTS:
        rows = [r[n] for r in per_learner if n in r]
        if not rows:
            continue
        weights = [len(r['outcomes']) for r in rows]
        names = list(rows[0]['predictions'])
        scores = {m: [score(r['predictions'][m], r['outcomes'], *r['bins']) for r in rows] for m in names}
        table = {}
        for m in names:
            mean = lambda key: float(np.average([s[key] for s in scores[m]], weights=weights))
            table[m] = {
                'log_loss': mean('log_loss'),
                'rmse_bins': mean('rmse_bins'),
                'auc': float(np.nanmean([s['auc'] for s in scores[m]])),
            }
            if m != reference:
                mine = [s['log_loss'] for s in scores[reference]]
                theirs = [s['log_loss'] for s in scores[m]]
                table[m]['reference_minus_this'] = bootstrap_difference(mine, theirs, weights, rng)
                table[m]['reference_wins'] = float(np.mean(np.array(mine) < np.array(theirs)))
        summary[n] = {'learners': len(rows), 'reviews': int(sum(weights)), 'reference': reference, 'models': table}
    return summary


def print_summary(summary):
    for n, result in summary.items():
        print(f'\nAfter {n} reviews ({result["learners"]} learners, {result["reviews"]} scored reviews)')
        print(f'  {"model":<30} {"log loss":>9} {"RMSE(bins)":>11} {"AUC":>7}   {result["reference"]} minus this (log loss, 95% CI)')
        for m, s in result['models'].items():
            versus = ''
            if 'reference_minus_this' in s:
                low, high = s['reference_minus_this']
                versus = f'   {low:+.4f} .. {high:+.4f}, better for {s["reference_wins"]:.0%} of learners'
            print(f'  {m:<30} {s["log_loss"]:>9.4f} {s["rmse_bins"]:>11.4f} {s["auc"]:>7.4f}{versus}')


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--model', default='runs/model.pt')
    parser.add_argument('--data')
    parser.add_argument('--max-users', type=int)
    parser.add_argument('--seed', type=int)
    parser.add_argument('--ablation', action='append', default=[], metavar='LABEL=PATH',
                        help='another trained model to compare, e.g. "no answer time=runs/anki/no-time.pt"')
    parser.add_argument('--workers', type=int, default=6,
                        help='learners evaluated in parallel')
    parser.add_argument('--unseen', type=int,
                        help='score this many learners after the ones the model was split from, '
                             'none of which it trained or tuned on')
    parser.add_argument('--reference', default='personalized',
                        help='the model every other one is compared with, e.g. "fsrs-default (live)"')
    parser.add_argument('--out', help='where to save the results as JSON')
    args = parser.parse_args()

    saved = torch.load(args.model, map_location='cpu')
    data = args.data or saved['data']
    max_users = args.max_users if args.max_users is not None else saved.get('max_users')
    seed = args.seed if args.seed is not None else saved.get('seed', 0)
    model_specs = {'': args.model}
    for spec in args.ablation:
        label, _, path = spec.partition('=')
        model_specs[label] = path

    ids, _ = open_source(data, max_users)
    # Learners from another source than the model's training data (like
    # your own collection) were never trained on, so all of them are test
    # learners.
    if args.unseen:
        used = len(ids)
        test_ids = open_source(data)[0][used:used + args.unseen]
    elif data == saved['data']:
        _, _, test_ids = split_users(ids, seed=seed)
    else:
        test_ids = ids
    start = time.time()
    per_learner = []
    # Learners are independent, so they're evaluated in parallel processes
    workers = max(1, min(args.workers, len(test_ids)))
    with multiprocessing.Pool(workers, _init_worker, (model_specs, data, max_users)) as pool:
        for result in pool.imap(_evaluate_user, test_ids):
            per_learner.append(result)
            print(f'\r{len(per_learner)}/{len(test_ids)} learners ({time.time() - start:.0f}s)', end='', flush=True)
    print()

    summary = summarize(per_learner, np.random.default_rng(0), args.reference)
    print_summary(summary)
    out = args.out or os.path.join(os.path.dirname(args.model) or '.', 'evaluation.json')
    with open(out, 'w') as f:
        json.dump({'model': args.model, 'ablations': args.ablation, 'data': data, 'checkpoints': summary}, f, indent=2)
    print(f'\nsaved {out}')


if __name__ == '__main__':
    main()
