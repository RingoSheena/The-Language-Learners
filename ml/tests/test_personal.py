import numpy as np
import pytest

from yomu_ml import personal

DECAY = 0.1542


def simulated_reviews(true_offset, n, rng, kanji_cost=0.0):
    """Reviews of a learner whose log stability is the population's plus
    true_offset (and minus kanji_cost per unit of the kanji feature)."""
    z = np.zeros((n, 4))
    z[:, 0] = 1
    z[:, 3] = rng.integers(-1, 3, n)
    log_s = rng.normal(2, 1, n)
    elapsed = np.exp(log_s + rng.normal(0, 0.7, n))
    truth = np.array([true_offset, 0, 0, -kanji_cost])
    p = personal.predict(personal.Belief(truth, np.eye(4)), z, elapsed, log_s, DECAY)
    return z, elapsed, log_s, rng.random(n) < p


def test_settings_find_a_learner_who_forgets_fast():
    rng = np.random.default_rng(0)
    z, elapsed, log_s, recalled = simulated_reviews(-0.8, 3000, rng, kanji_cost=0.4)
    belief = personal.adapt(personal.prior(), z, elapsed, log_s, DECAY, recalled)
    assert belief.mean[0] == pytest.approx(-0.8, abs=0.15)
    assert belief.mean[3] == pytest.approx(-0.4, abs=0.15)


def test_a_few_bad_reviews_barely_move_settings_built_on_many():
    rng = np.random.default_rng(1)
    z, elapsed, log_s, recalled = simulated_reviews(0.0, 1000, rng)
    settled = personal.adapt(personal.prior(), z, elapsed, log_s, DECAY, recalled)
    after_bad_day = personal.adapt(settled, z[:5], elapsed[:5], log_s[:5], DECAY, np.zeros(5, bool))
    fresh_bad_day = personal.adapt(personal.prior(), z[:5], elapsed[:5], log_s[:5], DECAY, np.zeros(5, bool))

    moved = settled.mean[0] - after_bad_day.mean[0]
    assert 0 < moved < 0.1
    assert moved < -fresh_bad_day.mean[0] / 3


def test_uncertainty_shrinks_with_reviews():
    rng = np.random.default_rng(2)
    z, elapsed, log_s, recalled = simulated_reviews(0.3, 500, rng)
    belief = personal.prior()
    sds = []
    for n in (50, 200, 500):
        sds.append(personal.adapt(belief, z[:n], elapsed[:n], log_s[:n], DECAY, recalled[:n]).sd[0])
    assert sds[0] > sds[1] > sds[2]
    assert sds[0] < personal.prior().sd[0]


def test_drift_lets_settings_follow_a_learner_who_changes():
    rng = np.random.default_rng(4)
    before = simulated_reviews(-1.0, 1500, rng)
    after = simulated_reviews(0.5, 300, rng)
    z, elapsed, log_s, recalled = (np.concatenate(pair) for pair in zip(before, after))
    fixed = personal.adapt(personal.prior(), z, elapsed, log_s, DECAY, recalled)
    drifting = personal.adapt(personal.prior(), z, elapsed, log_s, DECAY, recalled, drift=1e-3)
    assert abs(drifting.mean[0] - 0.5) < abs(fixed.mean[0] - 0.5)
    assert drifting.sd[0] > fixed.sd[0]


def test_settings_without_data_stay_at_the_prior():
    rng = np.random.default_rng(3)
    z, elapsed, log_s, recalled = simulated_reviews(0.5, 300, rng)
    z[:, 1:] = 0  # Anki cards: no word features
    belief = personal.adapt(personal.prior(), z, elapsed, log_s, DECAY, recalled)
    assert belief.mean[1:] == pytest.approx([0, 0, 0])
    assert belief.sd[1:] == pytest.approx(personal.prior().sd[1:])
