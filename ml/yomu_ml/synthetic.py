"""Simulated learners whose true memory we know, for testing the pipeline.

Each learner reviews Japanese-like words on the app's schedule (default
FSRS-6, 90% target). Whether they remember follows FSRS's curve, but with
their own hidden settings: an overall forgetting rate and how much kanji
hurts them. A personalized model should find those settings, so on these
learners it should beat the population model, and per-learner FSRS should
beat default FSRS. Real data decides the real comparison; this only checks
the machinery can detect a pattern that's there.
"""

import numpy as np
import pandas as pd

from . import fsrs
from .data import Learner, no_words, prepare


def simulate_learner(user_id, rng, days=120, new_per_day=8, word_text=True,
                     forgetting=None, kanji_cost=None):
    """forgetting -- log stability multiplier (positive remembers longer)
    kanji_cost -- log stability lost per kanji in the word
    Both are drawn at random if not given."""
    forgetting = rng.normal(0, 0.5) if forgetting is None else forgetting
    kanji_cost = rng.normal(0.15, 0.15) if kanji_cost is None else kanji_cost
    n_cards = days * new_per_day
    kanji = rng.integers(0, 4, n_cards)
    length = kanji + rng.integers(1, 3, n_cards)
    freq_rank = np.exp(rng.uniform(np.log(100), np.log(60_000), n_cards)).round()

    stability = [None] * n_cards
    difficulty = [None] * n_cards
    last = np.full(n_cards, np.nan)
    due = np.full(n_cards, np.inf)
    rows = []
    for day in range(days):
        due[day * new_per_day:(day + 1) * new_per_day] = day
        for card in np.flatnonzero(due <= day):
            elapsed = day - last[card] if stability[card] is not None else 0
            if stability[card] is None:
                rating = int(rng.choice([1, 2, 3, 4], p=[0.3, 0.1, 0.5, 0.1]))
            else:
                true_s = stability[card] * np.exp(forgetting - kanji_cost * kanji[card])
                p = fsrs.recall_probability(elapsed, true_s, fsrs.DEFAULT_W[20])
                if rng.random() < p:
                    rating = 4 if p > 0.97 and rng.random() < 0.3 else 2 if rng.random() < 0.08 else 3
                else:
                    rating = 1
            duration = rng.lognormal(np.log(4000 if rating > 1 else 9000), 0.5)
            rows.append((card, day + rng.uniform(0.3, 0.7), rating, min(duration, 60_000)))
            stability[card], difficulty[card] = fsrs.review_card(
                stability[card], difficulty[card], elapsed, rating)
            last[card] = day
            # The app shows a failed card again later in the session; across
            # days, it's due tomorrow.
            due[card] = day + (1 if rating == 1 else fsrs.interval_days(stability[card]))

    reviews = pd.DataFrame(rows, columns=['card_id', 'day', 'rating', 'duration_ms'])
    words = pd.DataFrame({'freq_rank': freq_rank, 'length': length, 'kanji': kanji},
                         index=pd.Index(np.arange(n_cards), name='card_id'))
    learner = Learner(str(user_id), prepare(reviews), words if word_text else no_words())
    learner.truth = {'forgetting': forgetting, 'kanji_cost': kanji_cost}
    return learner


def simulate(n_learners, seed=0, **kwargs):
    rng = np.random.default_rng(seed)
    return [simulate_learner(i, rng, **kwargs) for i in range(n_learners)]
