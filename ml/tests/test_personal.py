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


def test_drift_is_per_day_not_per_review():
    rng = np.random.default_rng(6)
    z, elapsed, log_s, recalled = simulated_reviews(0.0, 400, rng)
    one_day = personal.adapt(personal.prior(), z, elapsed, log_s, DECAY, recalled, 0.03, np.zeros(400))
    each_its_own_day = personal.adapt(personal.prior(), z, elapsed, log_s, DECAY, recalled, 0.03, np.arange(400))
    # 400 reviews in one session keep the certainty they earned
    assert one_day.sd[0] < each_its_own_day.sd[0] / 2
    # Two sessions a few hours apart add up to about one day's drift
    half_days = personal.adapt(personal.prior(), z, elapsed, log_s, DECAY, recalled, 0.03, np.repeat(np.arange(200) * 0.5, 2))
    whole_days = personal.adapt(personal.prior(), z, elapsed, log_s, DECAY, recalled, 0.03, np.repeat(np.arange(100), 4))
    assert half_days.sd[0] == pytest.approx(whole_days.sd[0], rel=0.05)


def test_settings_without_data_stay_at_the_prior():
    rng = np.random.default_rng(3)
    z, elapsed, log_s, recalled = simulated_reviews(0.5, 300, rng)
    z[:, 1:] = 0  # Anki cards: no word features
    belief = personal.adapt(personal.prior(), z, elapsed, log_s, DECAY, recalled)
    assert belief.mean[1:] == pytest.approx([0, 0, 0])
    assert belief.sd[1:] == pytest.approx(personal.prior().sd[1:])


@pytest.mark.skipif(__import__('shutil').which('node') is None, reason='needs Node.js')
def test_the_apps_update_matches_this_one():
    import json
    import subprocess
    from pathlib import Path

    rng = np.random.default_rng(5)
    n = 200
    z = np.column_stack([np.ones(n), rng.normal(0, 1, (n, 3))])
    stability = np.exp(rng.normal(2, 1, n))
    elapsed = np.maximum(1, stability * np.exp(rng.normal(0, 0.7, n)))
    recalled = rng.random(n) < 0.85
    # Several sessions a day, some days apart
    days = np.cumsum(rng.choice([0, 0, 0, 0.3, 1, 3], n)) + rng.random(n) * 0.01

    belief = personal.prior(np.zeros(4), [1.7, 0.3, 0.3, 0.3])
    belief = personal.adapt(belief, z, elapsed, np.log(stability), DECAY, recalled, 0.03, days)

    module = (Path(__file__).parents[2] / 'shared' / 'personalSchedule.js').as_uri()
    script = f"""
    import {{ defaultMemory, updateMemory }} from '{module}'
    const [z, stability, elapsed, recalled, days] = {json.dumps([z.tolist(), stability.tolist(), elapsed.tolist(), recalled.tolist(), days.tolist()])}
    let memory = defaultMemory()
    for (let i = 0; i < z.length; i++) {{
      memory = updateMemory(memory, z[i], stability[i], elapsed[i], recalled[i], new Date(days[i] * 86400000))
    }}
    console.log(JSON.stringify(memory))
    """
    result = subprocess.run(['node', '--input-type=module', '-e', script], capture_output=True, text=True, check=True)
    memory = json.loads(result.stdout)
    assert memory['mean'] == pytest.approx(belief.mean.tolist(), abs=1e-9)
    assert np.sqrt(np.diag(memory['covariance'])) == pytest.approx(belief.sd, abs=1e-9)
