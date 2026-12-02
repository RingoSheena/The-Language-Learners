"""How many reviews each scheduler costs, and how much the learner keeps.

Real review logs can't answer that: every Anki learner was only ever
scheduled one way, so we never see what a different schedule would have
cost them. So this simulates learners whose memory we know, and lets each
scheduler run them for the same days:

  fsrs-default  -- FSRS-6's default settings, what Yomu did before adaptive scheduling
  fsrs-refit    -- refit to the learner's reviews every 30 days, like
                   Anki's optimizer
  fsrs-live     -- the default settings plus live personal settings
                   (personal.py), updated after every review
  oracle        -- knows the learner's true forgetting speed: the best any
                   scheduler could do

A learner's memory follows FSRS's curves scaled by a hidden forgetting
setting: true stability = FSRS stability * exp(forgetting). 0 is the
average learner; -1.5 forgets about 4.5 times faster, +1.5 remembers about
4.5 times longer. Real Anki learners spread about that widely (sd 1.7 on
this scale, see train.py). A changing learner switches setting halfway.

Every scheduler aims for 90% recall. Reported per learner and scheduler:
reviews done, how often reviews actually passed, and how many of the
introduced words the learner would recall on the last day.

    python -m yomu_ml.workload --out runs/workload.json
"""

import argparse
import json
import math
import multiprocessing
import os

import numpy as np
import pandas as pd
import torch

from . import fsrs, personal
from .data import card_tensors, prepare

SCHEDULERS = ['fsrs-default', 'fsrs-refit', 'fsrs-live', 'oracle']
LEARNERS = {
    'forgets much faster (-1.5)': (-1.5, -1.5),
    'forgets faster (-0.75)': (-0.75, -0.75),
    'average (0)': (0.0, 0.0),
    'remembers longer (+0.75)': (0.75, 0.75),
    'remembers much longer (+1.5)': (1.5, 1.5),
    'improves halfway (-1 to +0.5)': (-1.0, 0.5),
}
TARGET = 0.9
LIVE_PRIOR_SD = 1.7
LIVE_DRIFT = 0.03  # per day
REFIT_EVERY = 30


def _grade(rng, recalled, p):
    if not recalled:
        return 1
    return 4 if p > 0.97 and rng.random() < 0.3 else 2 if rng.random() < 0.08 else 3


def _states(history, w):
    """FSRS (stability, difficulty) of each card after its history, under w."""
    states = {}
    for card, reviews in history.items():
        s = d = None
        last = None
        for day, rating in reviews:
            s, d = fsrs.review_card(s, d, 0 if last is None else day - last, rating, w)
            last = day
        states[card] = (s, d)
    return states


def run(scheduler, forgetting, later_forgetting, seed, days=180, new_per_day=10):
    """One learner under one scheduler. The same seed gives every scheduler
    the same learner and the same random draws, as far as their schedules
    allow."""
    rng = np.random.default_rng(seed)
    n_cards = days * new_per_day
    w = list(fsrs.DEFAULT_W)
    stability = [None] * n_cards   # the scheduler's FSRS state
    difficulty = [None] * n_cards
    true_s = [None] * n_cards      # FSRS state under default settings, the truth's shape
    true_d = [None] * n_cards
    last = np.full(n_cards, np.nan)
    due = np.full(n_cards, np.inf)
    history = {}
    log = []
    belief = personal.prior(np.zeros(len(personal.SETTINGS)), [LIVE_PRIOR_SD] + [0.3] * 3)
    z = np.array([1.0, 0, 0, 0])
    passed = reviews = 0

    for day in range(days):
        true_offset = forgetting if day < days // 2 else later_forgetting
        if scheduler == 'fsrs-refit' and day > 0 and day % REFIT_EVERY == 0 and log:
            frame = prepare(pd.DataFrame(log, columns=['card_id', 'day', 'rating', 'duration_ms']))
            w = fsrs.fit_fsrs(card_tensors(frame), steps=100)
            for card, (s, d) in _states(history, w).items():
                stability[card], difficulty[card] = s, d
        due[day * new_per_day:(day + 1) * new_per_day] = day
        for card in np.flatnonzero(due <= day):
            elapsed = day - last[card] if true_s[card] is not None else 0
            if true_s[card] is None:
                rating = int(rng.choice([1, 2, 3, 4], p=[0.3, 0.1, 0.5, 0.1]))
                recalled = rating > 1
            else:
                p = fsrs.recall_probability(elapsed, true_s[card] * math.exp(true_offset), fsrs.DEFAULT_W[20])
                recalled = rng.random() < p
                rating = _grade(rng, recalled, p)
                if scheduler == 'fsrs-live':
                    belief = personal.update(belief, z, elapsed, math.log(stability[card]), w[20],
                                             float(recalled), LIVE_DRIFT, day)
                reviews += 1
                passed += recalled
            log.append((card, day + 0.5, rating, 4000.0))
            history.setdefault(card, []).append((day, rating))
            true_s[card], true_d[card] = fsrs.review_card(true_s[card], true_d[card], elapsed, rating)
            stability[card], difficulty[card] = fsrs.review_card(stability[card], difficulty[card], elapsed, rating, w)
            last[card] = day

            # How long the scheduler believes the card will last
            believed = stability[card]
            if scheduler == 'fsrs-live':
                believed *= math.exp(belief.mean[0])
            elif scheduler == 'oracle':
                believed *= math.exp(true_offset)
            due[card] = day + (1 if rating == 1 else fsrs.interval_days(believed, TARGET, w))

    # Words the learner would recall on the last day
    end_offset = later_forgetting
    known = sum(fsrs.recall_probability(days - last[c], true_s[c] * math.exp(end_offset), fsrs.DEFAULT_W[20])
                for c in range(n_cards) if true_s[c] is not None)
    return {'reviews': reviews, 'introduced': n_cards, 'pass_rate': passed / max(reviews, 1),
            'known_at_end': float(known)}


def _job(args):
    torch.set_num_threads(1)
    scheduler, learner, seed = args
    forgetting, later = LEARNERS[learner]
    return scheduler, learner, seed, run(scheduler, forgetting, later, seed)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--seeds', type=int, default=6)
    parser.add_argument('--workers', type=int, default=6)
    parser.add_argument('--out', default='runs/workload.json')
    args = parser.parse_args()

    jobs = [(s, l, seed) for l in LEARNERS for seed in range(args.seeds) for s in SCHEDULERS]
    results = []
    with multiprocessing.Pool(args.workers) as pool:
        for i, result in enumerate(pool.imap_unordered(_job, jobs)):
            results.append(result)
            print(f'\r{i + 1}/{len(jobs)}', end='', flush=True)
    print()

    summary = {}
    for learner in LEARNERS:
        summary[learner] = {}
        for scheduler in SCHEDULERS:
            runs = [r for s, l, _, r in results if s == scheduler and l == learner]
            summary[learner][scheduler] = {k: float(np.mean([r[k] for r in runs])) for k in runs[0]}
            m = summary[learner][scheduler]
            print(f'{learner:<32} {scheduler:<13} reviews {m["reviews"]:7.0f}  pass {m["pass_rate"]:.3f}'
                  f'  known {m["known_at_end"]:6.0f} / {m["introduced"]:.0f}')
    os.makedirs(os.path.dirname(args.out) or '.', exist_ok=True)
    with open(args.out, 'w') as f:
        json.dump({'days': 180, 'new_per_day': 10, 'target': TARGET, 'seeds': args.seeds,
                   'learners': {k: list(v) for k, v in LEARNERS.items()}, 'results': summary}, f, indent=2)
    print(f'saved {args.out}')


if __name__ == '__main__':
    main()
