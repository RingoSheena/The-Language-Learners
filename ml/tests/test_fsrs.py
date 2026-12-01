import json
import shutil
import subprocess
from pathlib import Path

import pandas as pd
import pytest
import torch

from yomu_ml import fsrs
from yomu_ml.data import card_tensors, prepare

SRS_JS = (Path(__file__).parents[2] / 'shared' / 'srs.js').as_uri()

# (days since the previous review, grade): a card's review history
HISTORY = [(0, 3), (1, 3), (3, 1), (1, 2), (4, 3), (12, 4), (40, 3), (90, 1), (2, 3)]
GRADES = ['fail', 'hard', 'medium', 'easy']


def python_states(history):
    states, stability, difficulty = [], None, None
    for elapsed, rating in history:
        stability, difficulty = fsrs.review_card(stability, difficulty, elapsed, rating)
        states.append((stability, difficulty))
    return states


@pytest.mark.skipif(shutil.which('node') is None, reason='needs Node.js')
def test_review_card_matches_the_app():
    script = f"""
    import {{ reviewCard }} from '{SRS_JS}'
    let card = {{ stability: null, difficulty: null, lapses: 0, intervalDays: 0, lastReviewedAt: null }}
    let now = Date.UTC(2026, 0, 1)
    const out = []
    for (const [elapsed, grade] of {json.dumps([[e, GRADES[r - 1]] for e, r in HISTORY])}) {{
      now += elapsed * 86400000
      card = {{ ...card, ...reviewCard(card, grade, new Date(now)) }}
      out.push([card.stability, card.difficulty])
    }}
    console.log(JSON.stringify(out))
    """
    result = subprocess.run(['node', '--input-type=module', '-e', script],
                            capture_output=True, text=True, check=True)
    expected = json.loads(result.stdout)
    flat = lambda states: [x for state in states for x in state]
    assert flat(python_states(HISTORY)) == pytest.approx(flat(expected), rel=1e-9)


def test_batched_predictions_match_one_card_at_a_time():
    reviews = prepare(pd.DataFrame({
        'card_id': ['a'] * len(HISTORY),
        'day': pd.Series([e for e, _ in HISTORY]).cumsum().astype(float),
        'rating': [r for _, r in HISTORY],
        'duration_ms': 3000.0,
    }))
    cards = card_tensors(reviews)
    batched = fsrs.predict_recall(torch.tensor(fsrs.DEFAULT_W, dtype=torch.float64), cards)[0]

    states = python_states(HISTORY)
    expected = [fsrs.recall_probability(HISTORY[j][0], states[j - 1][0], fsrs.DEFAULT_W[20])
                for j in range(1, len(HISTORY))]
    assert torch.isnan(batched[0])
    assert batched[1:].tolist() == pytest.approx(expected, rel=1e-5)


def test_refitting_moves_toward_a_learner_who_forgets_fast():
    from yomu_ml.synthetic import simulate_learner
    import numpy as np
    learner = simulate_learner(0, np.random.default_rng(1), days=60, forgetting=-1.0, kanji_cost=0)
    cards = card_tensors(learner.reviews)
    labels = cards.recalled[cards.scored].float()

    def loss(w):
        p = fsrs.predict_recall(torch.tensor(w), cards)[cards.scored].clamp(1e-4, 1 - 1e-4)
        return torch.nn.functional.binary_cross_entropy(p, labels).item()

    assert loss(fsrs.fit_fsrs(cards)) < loss(fsrs.DEFAULT_W)
