import numpy as np
import pandas as pd
import pytest

from yomu_ml import metrics
from yomu_ml.data import card_tensors, concat_cards, prepare


def test_auc_counts_ties_as_half():
    assert metrics.auc([0.1, 0.4, 0.35, 0.8], [0, 0, 1, 1]) == 0.75
    assert metrics.auc([0.5, 0.5], [0, 1]) == 0.5
    assert np.isnan(metrics.auc([0.5, 0.6], [1, 1]))


def test_perfectly_calibrated_bins_score_zero():
    p = np.array([0.8] * 5 + [0.5] * 2)
    y = np.array([1, 1, 1, 1, 0, 1, 0])
    elapsed = np.array([3] * 5 + [30] * 2)
    assert metrics.rmse_bins(p, y, elapsed, np.ones(7), np.zeros(7)) == pytest.approx(0)


def test_prepare_drops_same_day_repeats_and_counts_history():
    reviews = prepare(pd.DataFrame({
        'card_id': ['a', 'a', 'b', 'a', 'a'],
        'day': [0.2, 0.6, 1.1, 3.4, 4.0],
        'rating': [1, 3, 3, 1, 3],
        'duration_ms': 2000.0,
    }))
    a = reviews[reviews['card_id'] == 'a']
    assert a['day'].tolist() == [0.2, 3.4, 4.0]
    assert a['elapsed'].tolist()[1:] == pytest.approx([3.2, 0.6])
    assert a['n_before'].tolist() == [0, 1, 2]
    assert a['lapses_before'].tolist() == [0, 1, 2]


def test_card_tensors_keep_per_card_word_features_through_concat():
    reviews = prepare(pd.DataFrame({
        'card_id': [1, 1, 2], 'day': [0, 2, 0], 'rating': [3, 3, 1], 'duration_ms': 1000.0,
    }))
    words = pd.DataFrame({'freq_rank': [100], 'length': [2], 'kanji': [2]},
                         index=pd.Index([1], name='card_id'))
    one = card_tensors(reviews, words)
    both = concat_cards([one, card_tensors(reviews.iloc[:1])])
    assert both.rating.shape == (3, 2)
    assert both.words.shape == (3, 3)
    assert both.words_known.tolist() == [True, False, False]
    assert both.scored.sum() == 1
