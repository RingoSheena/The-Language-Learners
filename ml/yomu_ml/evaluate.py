"""Compares the personalized model with the baselines on held-out learners.

    python -m yomu_ml.evaluate --model runs/model.pt --data synthetic

For each test learner and each checkpoint N (50, 200, 1000 reviews), every
model may learn from the learner's first N reviews and is then scored on
the next WINDOW. Card histories inside the window still count (a card's
earlier reviews are what any scheduler would know), but no model's
settings change during it.

  fsrs-default   -- FSRS-6 with its default parameters, what Yomu does today
  fsrs-refit     -- FSRS-6 refit to the first N reviews, like Anki's optimizer
  population     -- the trained model with no personal settings
  personalized   -- the trained model with settings adapted on the first N

The learners and split are the same as train.py's for the same --data,
--max-users and --seed, so the test learners were never trained on.
"""

import argparse
import json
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

    models -- {label: (trained model, personal prior)}. The main model has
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
        for label, (model, prior) in models.items():
            decay = model.decay.item()
            stream = review_stream(model, cards)
            before = stream['row'] < n
            inside = (stream['row'] >= n) & (stream['row'] < n + window)
            z = personal.setting_inputs(stream['words'], stream['known'])
            belief = personal.adapt(prior, z[before], stream['elapsed'][before],
                                    stream['log_s'][before], decay, stream['recalled'][before])
            suffix = f' ({label})' if label else ''
            # The prior's mean is all zeros: no personal adjustment
            predictions['population' + suffix] = personal.predict(
                personal.prior(), z[inside], stream['elapsed'][inside], stream['log_s'][inside], decay)
            predictions['personalized' + suffix] = personal.predict(
                belief, z[inside], stream['elapsed'][inside], stream['log_s'][inside], decay)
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


def bootstrap_difference(a, b, weights, rng, rounds=2000):
    """95% interval for the review-weighted mean of a - b across learners."""
    a, b, weights = map(np.asarray, (a, b, weights))
    n = len(a)
    picks = rng.integers(0, n, (rounds, n))
    diffs = ((a - b)[picks] * weights[picks]).sum(1) / weights[picks].sum(1)
    return float(np.percentile(diffs, 2.5)), float(np.percentile(diffs, 97.5))


def summarize(per_learner, rng):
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
            if m != 'personalized':
                mine = [s['log_loss'] for s in scores['personalized']]
                theirs = [s['log_loss'] for s in scores[m]]
                table[m]['personalized_minus_this'] = bootstrap_difference(mine, theirs, weights, rng)
                table[m]['personalized_wins'] = float(np.mean(np.array(mine) < np.array(theirs)))
        summary[n] = {'learners': len(rows), 'reviews': int(sum(weights)), 'models': table}
    return summary


def print_summary(summary):
    for n, result in summary.items():
        print(f'\nAfter {n} reviews ({result["learners"]} learners, {result["reviews"]} scored reviews)')
        print(f'  {"model":<30} {"log loss":>9} {"RMSE(bins)":>11} {"AUC":>7}   personalized vs this (log loss, 95% CI)')
        for m, s in result['models'].items():
            versus = ''
            if 'personalized_minus_this' in s:
                low, high = s['personalized_minus_this']
                versus = f'   {low:+.4f} .. {high:+.4f}, better for {s["personalized_wins"]:.0%} of learners'
            print(f'  {m:<30} {s["log_loss"]:>9.4f} {s["rmse_bins"]:>11.4f} {s["auc"]:>7.4f}{versus}')


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--model', default='runs/model.pt')
    parser.add_argument('--data')
    parser.add_argument('--max-users', type=int)
    parser.add_argument('--seed', type=int)
    parser.add_argument('--ablation', action='append', default=[], metavar='LABEL=PATH',
                        help='another trained model to compare, e.g. "no answer time=runs/anki/no-time.pt"')
    parser.add_argument('--out', help='where to save the results as JSON')
    args = parser.parse_args()

    model, saved = load(args.model)
    data = args.data or saved['data']
    max_users = args.max_users if args.max_users is not None else saved.get('max_users')
    seed = args.seed if args.seed is not None else saved.get('seed', 0)
    models = {'': (model, personal.prior(saved['prior_mean'], saved['prior_sd']))}
    for spec in args.ablation:
        label, _, path = spec.partition('=')
        other, other_saved = load(path)
        models[label] = (other, personal.prior(other_saved['prior_mean'], other_saved['prior_sd']))

    ids, load_learner = open_source(data, max_users)
    # Learners from another source than the model's training data (like
    # your own collection) were never trained on, so all of them are test
    # learners.
    if data == saved['data']:
        _, _, test_ids = split_users(ids, seed=seed)
    else:
        test_ids = ids
    start = time.time()
    per_learner = []
    for i, user_id in enumerate(test_ids):
        per_learner.append(evaluate_learner(models, load_learner(user_id)))
        print(f'\r{i + 1}/{len(test_ids)} learners ({time.time() - start:.0f}s)', end='', flush=True)
    print()

    summary = summarize(per_learner, np.random.default_rng(0))
    print_summary(summary)
    out = args.out or os.path.join(os.path.dirname(args.model) or '.', 'evaluation.json')
    with open(out, 'w') as f:
        json.dump({'model': args.model, 'ablations': args.ablation, 'data': data, 'checkpoints': summary}, f, indent=2)
    print(f'\nsaved {out}')


if __name__ == '__main__':
    main()
