"""End to end on a few simulated learners: train briefly, then evaluate."""

import numpy as np
import torch

from yomu_ml import personal, synthetic
from yomu_ml.data import card_tensors, concat_cards
from yomu_ml.evaluate import evaluate_learner, summarize
from yomu_ml.model import RecallModel
from yomu_ml.train import learn_prior, train_population


def test_train_then_evaluate():
    torch.manual_seed(0)
    learners = synthetic.simulate(5, seed=3, days=60)
    cards = concat_cards([card_tensors(l.reviews, l.words, 32) for l in learners[:3]])
    model = RecallModel(8)
    loss = train_population(model, cards, cards, epochs=2, batch_size=256, lr=1e-2, device='cpu')
    assert np.isfinite(loss)

    mean, sd = learn_prior(model, learners[:3])
    assert len(mean) == len(sd) == len(personal.SETTINGS)

    prior = personal.prior(mean, sd)
    results = [evaluate_learner({'': (model, prior, 1e-4)}, l, checkpoints=(50, 200), window=200) for l in learners[3:]]
    summary = summarize(results, np.random.default_rng(0))
    for n in (50, 200):
        for scores in summary[n]['models'].values():
            assert 0 < scores['log_loss'] < 1


def test_ablations_train_and_load(tmp_path):
    from yomu_ml.model import LogisticModel, load, save
    learners = synthetic.simulate(2, seed=4, days=30)
    cards = concat_cards([card_tensors(l.reviews, l.words, 32) for l in learners])
    for model in (LogisticModel(), RecallModel(8, answer_time=False)):
        assert np.isfinite(train_population(model, cards, cards, epochs=1, batch_size=256, lr=1e-2, device='cpu'))
        save(model, tmp_path / 'm.pt', [0] * 4, [1] * 4)
        loaded, _ = load(tmp_path / 'm.pt')
        assert type(loaded) is type(model)
        assert torch.allclose(loaded(cards).nan_to_num(), model(cards).nan_to_num())

    # Without answer times, changing them changes nothing
    no_time = RecallModel(8, answer_time=False)
    faster = card_tensors(learners[0].reviews.assign(duration_ms=500.0), learners[0].words)
    slower = card_tensors(learners[0].reviews.assign(duration_ms=30_000.0), learners[0].words)
    assert torch.equal(no_time.log_stability(faster), no_time.log_stability(slower))


def test_oracle_matches_default_fsrs_for_an_average_learner():
    from yomu_ml.workload import run
    assert run('oracle', 0.0, 0.0, seed=1, days=20) == run('fsrs-default', 0.0, 0.0, seed=1, days=20)
    slow = run('fsrs-live', -1.5, -1.5, seed=1, days=40)
    assert slow['reviews'] > run('fsrs-default', -1.5, -1.5, seed=1, days=40)['reviews']
