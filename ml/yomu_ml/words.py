"""Guessing how hard a new word will be from its text.

A brand-new card has no reviews, so the scheduler only knows what every new
card starts with. This model looks at the word itself, its embedding from
the multilingual sentence model Yomu already runs (server/src/
senseEmbeddings.js) plus its JPDB rank, length and kanji count, and
predicts two things:

  recall -- a shift in log stability: how much faster or slower than the
            base model this word will be forgotten
  time   -- how long a passing answer will take (log seconds)

Answer time is the second target because it's a much denser signal of
difficulty than pass/fail: every review has one, while a fail only happens
on a small share of reviews. Training on both lets the shared layers learn
difficulty from answer times too (multi-task learning); --no-time drops it
to test whether that helps.

It's trained on one learner's own Anki collection, split by card: words
first studied earlier train it, and the words studied last (the newest
cards, as a brand-new card would be) test it.

    python -m yomu_ml.words --collection data/anki-personal/collection.anki2
    python -m yomu_ml.words --collection ... --base runs/anki/model.pt

The base model is FSRS-6 with default parameters, or with --base, a
trained population model (model.py).
"""

import argparse
import json
import os
import subprocess
from pathlib import Path

import numpy as np
import torch
from torch import nn

from . import fsrs
from .anki_collection import load_collection
from .data import card_tensors, word_features
from .metrics import score

EMBED_DIM = 384
SERVER = Path(__file__).parents[2] / 'server'


def embeddings_for(texts, cache_dir):
    """{text: vector} from the server's model, computed once per collection
    by server/scripts/embedWords.js and cached next to it."""
    texts = sorted(set(texts))
    words_file = Path(cache_dir) / 'words.txt'
    vectors_file = Path(cache_dir) / 'words.f32'
    cached = words_file.read_text(encoding='utf-8').split('\n')[:-1] if words_file.exists() else None
    if cached != texts or not vectors_file.exists():
        words_file.write_text('\n'.join(texts) + '\n', encoding='utf-8')
        subprocess.run(['node', 'scripts/embedWords.js', str(words_file.resolve()), str(vectors_file.resolve())],
                       cwd=SERVER, check=True)
    vectors = np.fromfile(vectors_file, dtype='<f4').reshape(len(texts), EMBED_DIM)
    return dict(zip(texts, vectors))


class WordDifficulty(nn.Module):
    def __init__(self, input_size, hidden_size=64, dropout=0.2):
        super().__init__()
        self.body = nn.Sequential(
            nn.Linear(input_size, hidden_size), nn.SiLU(), nn.Dropout(dropout),
            nn.Linear(hidden_size, hidden_size), nn.SiLU())
        self.recall = nn.Linear(hidden_size, 1)
        self.time = nn.Linear(hidden_size, 1)

    def forward(self, x):
        h = self.body(x)
        return self.recall(h).squeeze(-1), self.time(h).squeeze(-1)


def review_table(learner, base=None):
    """Every review, as arrays, with the base model's log stability before
    it (NaN at a card's first review) and which card it's of."""
    cards = card_tensors(learner.reviews, learner.words)
    if base is None:
        stability = fsrs.stability_before(torch.tensor(fsrs.DEFAULT_W, dtype=torch.float64), cards)
        log_s, decay = torch.log(stability), fsrs.DEFAULT_W[20]
    else:
        with torch.no_grad():
            log_s, decay = base.log_stability(cards), base.decay.item()
        log_s[:, 0] = float('nan')
    rows = cards.row[cards.mask].numpy()
    reviews = learner.reviews.iloc[rows]
    card_ids = reviews['card_id'].to_numpy()
    return {
        'card_id': card_ids,
        'log_s': log_s[cards.mask].double().numpy(),
        'decay': decay,
        'elapsed': reviews['elapsed'].to_numpy(),
        'recalled': reviews['recalled'].to_numpy(float),
        'n_before': reviews['n_before'].to_numpy(),
        'lapses_before': reviews['lapses_before'].to_numpy(),
        'log_time': np.log(reviews['duration_ms'].clip(500, 60_000).to_numpy() / 1000),
        'first_row': rows,
    }


def split_cards(table, test_share=0.2, val_share=0.1):
    """Cards ordered by when they were first studied: the oldest train, the
    newest test."""
    first = {}
    for card, row in zip(table['card_id'], table['first_row']):
        first.setdefault(card, row)
    order = sorted(first, key=first.get)
    n_test, n_val = int(len(order) * test_share), int(len(order) * val_share)
    return set(order[:-(n_test + n_val)]), set(order[-(n_test + n_val):-n_test]), set(order[-n_test:])


def card_inputs(learner, card_ids, embeddings, features):
    """[n, d] inputs for the cards: 'none' (a constant, so the model can
    only learn one overall shift), 'handcrafted' (rank, length, kanji) or
    'embedding' (those plus the text embedding)."""
    if features == 'none':
        return np.ones((len(card_ids), 1), np.float32)
    handcrafted, _ = word_features(learner.words, card_ids)
    unranked = learner.words.reindex(card_ids)['freq_rank'].isna().to_numpy(np.float32)[:, None]
    parts = [handcrafted.clip(-3, 4), unranked]
    if features == 'embedding':
        texts = learner.words.reindex(card_ids)['text']
        parts.append(np.stack([embeddings[t] for t in texts]))
    return np.concatenate(parts, axis=1).astype(np.float32)


def train_variant(table, inputs, card_index, train, val, time_weight, seed=0, steps=3000, device='cpu'):
    """Fits a WordDifficulty; returns (recall shift, predicted log time)
    for every card."""
    torch.manual_seed(seed)
    x = torch.tensor(inputs, device=device)
    tensor = lambda a, dtype=torch.float32: torch.tensor(a, dtype=dtype, device=device)
    card = tensor(card_index, torch.long)
    scored = ~np.isnan(table['log_s'])
    passed = table['recalled'] > 0
    in_train, in_val = tensor(train[card_index], torch.bool), tensor(val[card_index], torch.bool)
    scored_t, passed_t = tensor(scored, torch.bool), tensor(passed, torch.bool)
    log_s = tensor(np.nan_to_num(table['log_s']))
    elapsed = tensor(np.nan_to_num(table['elapsed']))
    recalled = tensor(table['recalled'])
    log_time = tensor(table['log_time'])
    time_mean = float(log_time[in_train & passed_t].mean())

    model = WordDifficulty(inputs.shape[1]).to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=1e-3, weight_decay=1e-2)
    factor = 0.9 ** (-1 / table['decay']) - 1

    def losses(subset):
        shift, time = model(x)
        p = (1 + factor * elapsed * torch.exp(-(log_s + shift[card]))) ** -table['decay']
        p = p.clamp(1e-4, 1 - 1e-4)
        recall_rows = subset & scored_t
        recall_loss = nn.functional.binary_cross_entropy(p[recall_rows], recalled[recall_rows])
        time_rows = subset & passed_t
        time_loss = ((time[card] + time_mean - log_time)[time_rows] ** 2).mean()
        return recall_loss, time_loss

    best, best_state, since_best = float('inf'), None, 0
    for step in range(steps):
        model.train()
        recall_loss, time_loss = losses(in_train)
        optimizer.zero_grad()
        (recall_loss + time_weight * time_loss).backward()
        optimizer.step()
        if step % 20 == 0:
            model.eval()
            with torch.no_grad():
                val_recall, val_time = losses(in_val)
                val_loss = (val_recall + time_weight * val_time).item()
            if val_loss < best - 1e-5:
                best, best_state, since_best = val_loss, {k: v.clone() for k, v in model.state_dict().items()}, 0
            elif (since_best := since_best + 1) >= 15:
                break
    model.load_state_dict(best_state)
    model.eval()
    with torch.no_grad():
        shift, time = model(x)
    return shift.cpu().double().numpy(), time.cpu().numpy() + time_mean


def bootstrap_by_card(difference, card_index, rows, rounds=2000, seed=0):
    """95% interval for the mean per-review difference in log loss,
    resampling whole test cards (a card's reviews aren't independent)."""
    cards = card_index[rows]
    _, cards = np.unique(cards, return_inverse=True)
    sums = np.bincount(cards, difference[rows])
    counts = np.bincount(cards)
    rng = np.random.default_rng(seed)
    picks = rng.integers(0, len(sums), (rounds, len(sums)))
    means = sums[picks].sum(1) / counts[picks].sum(1)
    return [float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))]


VARIANTS = [
    # name, features, time weight
    ('base', None, 0),
    ('base + overall shift', 'none', 0),
    ('handcrafted, no time', 'handcrafted', 0),
    ('handcrafted', 'handcrafted', 1),
    ('embedding, no time', 'embedding', 0),
    ('embedding', 'embedding', 1),
]


def run(learner, embeddings, base=None, device='cpu'):
    table = review_table(learner, base)
    card_ids = learner.words.index.to_numpy()
    position = {c: i for i, c in enumerate(card_ids)}
    card_index = np.array([position[c] for c in table['card_id']])
    train_set, val_set, test_set = split_cards(table)
    is_ = lambda s: np.array([c in s for c in card_ids])
    train, val, test = is_(train_set), is_(val_set), is_(test_set)

    scored = ~np.isnan(table['log_s'])
    on_test = test[card_index] & scored
    early = on_test & (table['n_before'] <= 2)
    passed_test = test[card_index] & (table['recalled'] > 0)
    factor = 0.9 ** (-1 / table['decay']) - 1

    results, losses = {}, {}
    for name, features, time_weight in VARIANTS:
        if features is None:
            shift, time = np.zeros(len(card_ids)), None
        else:
            inputs = card_inputs(learner, card_ids, embeddings, features)
            shift, time = train_variant(table, inputs, card_index, train, val, time_weight, device=device)
        p = (1 + factor * table['elapsed'] * np.exp(-(table['log_s'] + shift[card_index]))) ** -table['decay']
        pick = lambda rows: (p[rows], table['recalled'][rows], table['elapsed'][rows],
                             table['n_before'][rows], table['lapses_before'][rows])
        results[name] = {'all reviews': score(*pick(on_test)), 'first 2 reviews': score(*pick(early))}
        q = np.clip(p, 1e-6, 1 - 1e-6)
        y = table['recalled']
        losses[name] = -(y * np.log(q) + (1 - y) * np.log(1 - q))
        if time is not None and time_weight > 0:
            # Per card: predicted vs average answer time on its passes
            seen = card_index[passed_test]
            counts = np.bincount(seen, minlength=len(card_ids))
            totals = np.bincount(seen, table['log_time'][passed_test], minlength=len(card_ids))
            has = counts > 0
            results[name]['answer time r'] = float(np.corrcoef(time[has], totals[has] / counts[has])[0, 1])
    for name in results:
        if name != 'base':
            results[name]['minus base, 95% CI'] = bootstrap_by_card(
                losses[name] - losses['base'], card_index, on_test)
    return results, {'train cards': int(train.sum()), 'test cards': int(test.sum()),
                     'test reviews': int(on_test.sum()), 'first-2 test reviews': int(early.sum())}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--collection', required=True)
    parser.add_argument('--base', help='a population model from train.py (default: FSRS-6 defaults)')
    parser.add_argument('--out', default='runs/words.json')
    args = parser.parse_args()

    learner = load_collection(args.collection)
    embeddings = embeddings_for(learner.words['text'], Path(args.collection).parent)
    base = None
    if args.base:
        from .model import load
        base, _ = load(args.base)
    device = 'cuda' if torch.cuda.is_available() else 'cpu'
    results, sizes = run(learner, embeddings, base, device)

    print(', '.join(f'{v} {k}' for k, v in sizes.items()))
    print(f'\n  {"model":<24} {"log loss":>9} {"first 2":>9} {"RMSE(bins)":>11} {"AUC":>7} {"time r":>7}'
          '   log loss vs base (95% CI)')
    for name, r in results.items():
        time_r = f'{r["answer time r"]:>7.3f}' if 'answer time r' in r else ' ' * 7
        versus = '   {:+.4f} .. {:+.4f}'.format(*r['minus base, 95% CI']) if 'minus base, 95% CI' in r else ''
        print(f'  {name:<24} {r["all reviews"]["log_loss"]:>9.4f} {r["first 2 reviews"]["log_loss"]:>9.4f}'
              f' {r["all reviews"]["rmse_bins"]:>11.4f} {r["all reviews"]["auc"]:>7.4f} {time_r}{versus}')
    os.makedirs(os.path.dirname(args.out) or '.', exist_ok=True)
    with open(args.out, 'w') as f:
        json.dump({'collection': args.collection, 'base': args.base or 'fsrs-default', **sizes, 'results': results}, f, indent=2)
    print(f'\nsaved {args.out}')


if __name__ == '__main__':
    main()
