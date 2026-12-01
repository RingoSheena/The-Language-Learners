"""Trains the population recall model, then learns the personal-settings
prior from how much learners differ.

    python -m yomu_ml.train --data synthetic --out runs/model.pt
    python -m yomu_ml.train --data anki:data/anki-revlogs-10k --max-users 500

Ablations, to compare with evaluate.py --ablation:
    --arch logistic     a weighted sum of review counts instead of the GRU
    --no-answer-time    the GRU without answer times

Learners are split into train / validation / test (data.split_users, same
seed as evaluate.py), so test learners are never trained on.
"""

import argparse
import os
import time

import numpy as np
import torch

from . import personal
from .data import card_tensors, concat_cards, open_source, split_users
from .model import ARCHITECTURES, review_stream, save

MAX_LEN = 64
PER_CARD = {'words', 'words_known'}


def batches(cards, batch_size, rng):
    """Cards bucketed by length, so short cards aren't padded to the
    longest, in random order."""
    lengths = cards.mask.sum(1).numpy()
    order = np.argsort(lengths + rng.random(len(lengths)), kind='stable')
    chunks = [order[i:i + batch_size] for i in range(0, len(order), batch_size)]
    rng.shuffle(chunks)
    for chunk in chunks:
        index = torch.from_numpy(chunk)
        width = int(lengths[chunk].max())
        yield type(cards)(**{
            name: (t[index] if name in PER_CARD else t[index, :width])
            for name, t in cards.__dict__.items()
        })


def mean_loss(model, cards, batch_size, device, rng):
    total, count = 0.0, 0
    with torch.no_grad():
        for batch in batches(cards, batch_size, rng):
            batch = batch.to(device)
            scored = batch.scored
            p = model(batch)[scored].clamp(1e-4, 1 - 1e-4)
            total += torch.nn.functional.binary_cross_entropy(
                p, batch.recalled[scored].float(), reduction='sum').item()
            count += int(scored.sum())
    return total / max(count, 1)


def train_population(model, train_cards, val_cards, epochs, batch_size, lr, device, seed=0):
    rng = np.random.default_rng(seed)
    optimizer = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=1e-4)
    best, best_state = float('inf'), None
    for epoch in range(epochs):
        model.train()
        start = time.time()
        for batch in batches(train_cards, batch_size, rng):
            batch = batch.to(device)
            scored = batch.scored
            if not scored.any():
                continue
            p = model(batch)[scored].clamp(1e-4, 1 - 1e-4)
            loss = torch.nn.functional.binary_cross_entropy(p, batch.recalled[scored].float())
            optimizer.zero_grad()
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            optimizer.step()
        model.eval()
        val = mean_loss(model, val_cards, batch_size, device, rng)
        print(f'epoch {epoch + 1}: validation log loss {val:.4f} ({time.time() - start:.0f}s)')
        if val < best:
            best, best_state = val, {k: v.clone() for k, v in model.state_dict().items()}
    model.load_state_dict(best_state)
    return best


def learn_prior(model, learners, min_sd=0.05):
    """How much learners' settings really vary, by empirical Bayes: run each
    training learner's reviews through the update from a wide prior, then
    take the spread of where they end up, minus the part that's just each
    estimate's own uncertainty. Settings no learner has data for (word
    features, on Anki) keep the default spread."""
    decay = model.decay.item()
    wide = personal.prior(sd=[2.0] * len(personal.SETTINGS))
    means, variances, informed = [], [], np.zeros(len(personal.SETTINGS), bool)
    for learner in learners:
        stream = review_stream(model, card_tensors(learner.reviews, learner.words))
        if len(stream['row']) < 50:
            continue
        z = personal.setting_inputs(stream['words'], stream['known'])
        informed |= np.abs(z).sum(0) > 0
        belief = personal.adapt(wide, z, stream['elapsed'], stream['log_s'], decay, stream['recalled'])
        means.append(belief.mean)
        variances.append(belief.sd ** 2)
    if not means:
        return personal.prior().mean, personal.prior().sd
    means, variances = np.array(means), np.array(variances)
    spread = np.sqrt(np.maximum(means.var(0) - variances.mean(0), min_sd ** 2))
    default = personal.prior()
    mean = np.where(informed, means.mean(0), default.mean)
    sd = np.where(informed, spread, default.sd)
    return mean, sd


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--data', default='synthetic')
    parser.add_argument('--max-users', type=int)
    parser.add_argument('--out', default='runs/model.pt')
    parser.add_argument('--epochs', type=int, default=8)
    parser.add_argument('--batch-size', type=int, default=512)
    parser.add_argument('--lr', type=float, default=3e-3)
    parser.add_argument('--hidden', type=int, default=32)
    parser.add_argument('--arch', choices=list(ARCHITECTURES), default='gru',
                        help='logistic: the no-neural-network ablation')
    parser.add_argument('--no-answer-time', action='store_true', help='ablation: ignore answer times')
    parser.add_argument('--seed', type=int, default=0)
    args = parser.parse_args()

    torch.manual_seed(args.seed)
    device = 'cuda' if torch.cuda.is_available() else 'cpu'
    ids, load = open_source(args.data, args.max_users)
    train_ids, val_ids, test_ids = split_users(ids, seed=args.seed)
    print(f'{len(train_ids)} training, {len(val_ids)} validation, {len(test_ids)} test learners; {device}')

    train_learners = [load(i) for i in train_ids]
    to_cards = lambda learners: concat_cards([card_tensors(l.reviews, l.words, MAX_LEN) for l in learners])
    train_cards = to_cards(train_learners)
    val_cards = to_cards([load(i) for i in val_ids])
    print(f'{int(train_cards.scored.sum())} training reviews')

    model = ARCHITECTURES[args.arch](hidden_size=args.hidden, answer_time=not args.no_answer_time).to(device)
    best = train_population(model, train_cards, val_cards, args.epochs, args.batch_size, args.lr, device, args.seed)
    prior_mean, prior_sd = learn_prior(model, train_learners)
    print('personal prior:', ', '.join(f'{n} {m:+.2f} sd {s:.2f}'
                                       for n, m, s in zip(personal.SETTINGS, prior_mean, prior_sd)))

    os.makedirs(os.path.dirname(args.out) or '.', exist_ok=True)
    save(model, args.out, prior_mean, prior_sd, {
        'data': args.data, 'max_users': args.max_users, 'seed': args.seed, 'validation_log_loss': best})
    print(f'saved {args.out}')


if __name__ == '__main__':
    main()
