"""Review histories: loading them, cleaning them, and turning them into tensors.

Every source (the Anki dataset, a learner's own Anki collection, the
simulator) is
turned into a Learner: one learner's reviews in the order they happened,
plus what's known about each card's word.

  reviews -- a DataFrame with one row per review:
               card_id, day (days since the learner's first review, may be
               fractional), rating (1 again, 2 hard, 3 good, 4 easy;
               Yomu's fail/hard/medium/easy), duration_ms
  words   -- a DataFrame indexed by card_id with freq_rank (JPDB rank,
             lower is more common), length and kanji (characters). Empty
             when the source has no word text, like the Anki dataset.
"""

import glob
import math
import os
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
import torch

KANJI = r'[㐀-鿿]'

# Rank given to a word the frequency list doesn't have: rare.
UNRANKED = 200_000


def no_words():
    """words for a source with no word text"""
    return pd.DataFrame(columns=['freq_rank', 'length', 'kanji']).rename_axis('card_id')


@dataclass
class Learner:
    user_id: str
    reviews: pd.DataFrame
    words: pd.DataFrame = field(default_factory=no_words)


def prepare(reviews):
    """Cleans one learner's reviews and adds what the models need.

    Drops reviews with no grade, and every review of a card after its first
    on the same day: the models predict recall across days, as the FSRS
    benchmark does without same-day reviews. Adds per review:
      elapsed       -- days since the card's previous review (NaN if first)
      n_before      -- how many times the card was reviewed before
      lapses_before -- how many of those were failed
      recalled      -- whether this review passed
    """
    reviews = reviews[reviews['rating'].between(1, 4)].copy()
    reviews['order'] = np.arange(len(reviews))
    reviews = reviews.sort_values(['day', 'order'], kind='stable')
    reviews['whole_day'] = reviews['day'] // 1
    reviews = reviews[~reviews.duplicated(['card_id', 'whole_day'])].drop(columns='whole_day')

    by_card = reviews.groupby('card_id', sort=False)
    reviews['elapsed'] = reviews['day'] - by_card['day'].shift()
    reviews['n_before'] = by_card.cumcount()
    failed = (reviews['rating'] == 1).astype(int)
    reviews['lapses_before'] = failed.groupby(reviews['card_id']).cumsum() - failed
    reviews['recalled'] = reviews['rating'] > 1
    return reviews.drop(columns='order').reset_index(drop=True)


def word_features(words, card_ids):
    """Each card's word features, centered and scaled to roughly unit size.

    Returns (features [n, 3], known [n]): log frequency rank, length and
    kanji count, and whether they're known (False for Anki cards, whose
    features are then 0).
    """
    found = words.reindex(card_ids)
    known = found['length'].notna().to_numpy()
    rank = found['freq_rank'].fillna(UNRANKED).astype(float).clip(lower=1)
    # Clipped so a whole sentence on a card doesn't count as a 14-character word
    features = np.stack([
        (np.log10(rank) - 4.0) / 1.0,
        (found['length'].astype(float).clip(upper=8) - 2.5) / 1.5,
        (found['kanji'].astype(float).clip(upper=5) - 1.0) / 1.0,
    ], axis=1)
    features[~known] = 0
    return features.astype(np.float32), known


@dataclass
class CardTensors:
    """A learner's reviews grouped by card, padded to [n_cards, length].

    Position j holds a card's (j+1)th review. row maps each position back
    to its row in the prepared reviews (-1 for padding).
    """
    rating: torch.Tensor     # long
    elapsed: torch.Tensor    # days since the previous review, 0 for the first
    duration: torch.Tensor   # seconds, capped at 60
    mask: torch.Tensor       # bool, a real review
    row: torch.Tensor        # long
    recalled: torch.Tensor   # bool
    words: torch.Tensor      # [n_cards, 3]
    words_known: torch.Tensor  # [n_cards] bool

    @property
    def scored(self):
        """Reviews there's a prediction for: all but each card's first."""
        scored = self.mask.clone()
        scored[:, 0] = False
        return scored

    def rows_between(self, start, end):
        """scored, limited to prepared-review rows start..end-1."""
        return self.scored & (self.row >= start) & (self.row < end)

    def chunks(self, size):
        """The cards in groups of at most size, in order."""
        for start in range(0, self.rating.shape[0], size):
            yield CardTensors(**{k: v[start:start + size] for k, v in self.__dict__.items()})

    def to(self, device):
        return CardTensors(**{k: v.to(device) for k, v in self.__dict__.items()})


def card_tensors(reviews, words=None, max_len=None):
    """Groups prepared reviews by card. max_len drops reviews past that many
    per card (for training, so one huge card doesn't pad the whole batch)."""
    codes, card_ids = pd.factorize(reviews['card_id'])
    position = reviews.groupby(codes).cumcount().to_numpy()
    keep = position < max_len if max_len else np.ones(len(reviews), bool)
    length = int(position[keep].max()) + 1 if keep.any() else 1
    shape = (len(card_ids), length)

    def grid(values, fill, dtype):
        out = np.full(shape, fill, dtype=dtype)
        out[codes[keep], position[keep]] = np.asarray(values)[keep]
        return torch.from_numpy(out)

    features, known = word_features(words if words is not None else no_words(), card_ids)
    return CardTensors(
        rating=grid(reviews['rating'], 0, np.int64),
        elapsed=grid(reviews['elapsed'].fillna(0), 1.0, np.float32),
        duration=grid(reviews['duration_ms'].fillna(0).clip(0, 60_000) / 1000, 0.0, np.float32),
        mask=grid(np.ones(len(reviews), bool), False, bool),
        row=grid(np.arange(len(reviews)), -1, np.int64),
        recalled=grid(reviews['recalled'], False, bool),
        words=torch.from_numpy(features),
        words_known=torch.from_numpy(known.copy()),
    )


def concat_cards(parts):
    """Stacks several CardTensors (e.g. many learners') into one batch."""
    length = max(p.rating.shape[1] for p in parts)

    # Per-review fields and their padding; words and words_known are per card
    fills = dict(rating=0, elapsed=1.0, duration=0.0, mask=False, row=-1, recalled=False)

    def pad(tensor, name):
        if name not in fills or tensor.shape[1] == length:
            return tensor
        extra = torch.full((tensor.shape[0], length - tensor.shape[1]), fills[name], dtype=tensor.dtype)
        return torch.cat([tensor, extra], dim=1)

    return CardTensors(**{
        name: torch.cat([pad(getattr(p, name), name) for p in parts])
        for name in CardTensors.__dataclass_fields__
    })


# --- Sources -----------------------------------------------------------------

def _anki_file(root, user_id):
    matches = (glob.glob(os.path.join(root, 'revlogs', f'user_id={user_id}', '*.parquet'))
               or glob.glob(os.path.join(root, 'revlogs', f'{user_id}.parquet')))
    return matches


def anki_user_ids(root):
    """User ids present in a local copy of anki-revlogs-10k."""
    ids = set()
    for path in glob.glob(os.path.join(root, 'revlogs', '*')):
        name = os.path.basename(path)
        name = name.removeprefix('user_id=').removesuffix('.parquet')
        if name.isdigit():
            ids.add(int(name))
    return sorted(ids)


def load_anki_user(root, user_id):
    """One learner from anki-revlogs-10k (huggingface.co/datasets/
    open-spaced-repetition/anki-revlogs-10k). Its reviews are in order, and
    days are counted from the learner's first review with Anki's day
    boundary, so day_offset is the day. It has no word text."""
    files = _anki_file(root, user_id)
    if not files:
        raise FileNotFoundError(f'No revlogs for user {user_id} under {root}')
    raw = pd.concat([pd.read_parquet(f, columns=['card_id', 'day_offset', 'rating', 'duration'])
                     for f in files])
    reviews = pd.DataFrame({
        'card_id': raw['card_id'].to_numpy(),
        'day': raw['day_offset'].to_numpy(dtype=float),
        'rating': raw['rating'].to_numpy(dtype=int),
        'duration_ms': raw['duration'].to_numpy(dtype=float),
    })
    return Learner(str(user_id), prepare(reviews))


def open_source(spec, max_users=None):
    """The learners a training or evaluation run reads, as (ids, load):
      synthetic[:N]  -- N simulated learners (default 60), see synthetic.py
      anki:DIR       -- a local copy of anki-revlogs-10k
      collection:FILE -- one learner's own Anki collection (collection.anki2)
    max_users keeps the first that many, so runs on a laptop stay small."""
    if spec.startswith('synthetic'):
        from . import synthetic
        n = int(spec.partition(':')[2] or 60)
        learners = {l.user_id: l for l in synthetic.simulate(n)}
        ids = list(learners)[:max_users]
        return ids, learners.__getitem__
    if spec.startswith('anki:'):
        root = spec.partition(':')[2]
        ids = anki_user_ids(root)[:max_users]
        if not ids:
            raise FileNotFoundError(f'No anki-revlogs-10k users under {root}/revlogs')
        return ids, lambda user_id: load_anki_user(root, user_id)
    if spec.startswith('collection:'):
        from .anki_collection import load_collection
        path = spec.partition(':')[2]
        return ['personal'], lambda user_id: load_collection(path)
    raise ValueError(f'Unknown data source: {spec}')


def split_users(user_ids, test_share=0.2, val_share=0.1, seed=0):
    """Splits learners (not reviews) into train, validation and test sets,
    so the population model never sees a test learner."""
    rng = np.random.default_rng(seed)
    ids = list(user_ids)
    rng.shuffle(ids)
    n_test = math.ceil(len(ids) * test_share)
    n_val = math.ceil(len(ids) * val_share)
    return ids[n_test + n_val:], ids[n_test:n_test + n_val], ids[:n_test]
