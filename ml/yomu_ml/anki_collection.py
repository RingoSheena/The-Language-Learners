"""One learner from their own Anki collection (collection.anki2), with the
word on each card, which the public dataset doesn't have.

Only Japanese cards are kept. A card's word is the first of WORD_FIELDS its
note type has that contains Japanese, cleaned of HTML and furigana
brackets (漢字[かんじ] -> 漢字). Its frequency is its JPDB rank from Yomu's
dictionary (server/dictionary.db), the same rank the app shows, so the
features match what the app will compute.

The collection is opened read-only; copy it out of Anki's folder first
rather than reading the live one.
"""

import re
import sqlite3
from pathlib import Path

import numpy as np
import pandas as pd

from .data import Learner, prepare

WORD_FIELDS = ['Word', 'front', 'Front', 'Key', 'Expression', 'Vocab']
JAPANESE = re.compile(r'[぀-ヿ㐀-鿿]')
KANJI = re.compile(r'[㐀-鿿]')
DEFAULT_DICTIONARY = Path(__file__).parents[2] / 'server' / 'dictionary.db'


def clean_text(field):
    text = re.sub(r'<[^>]*>', '', field)
    text = re.sub(r'\[[^\]]*\]', '', text)
    text = text.replace('&nbsp;', ' ')
    return re.sub(r'\s+', '', text)


def _word_fields(db):
    """{note type id: index of its word field}, for note types that have one."""
    fields = {}
    for ntid, ord_, name in db.execute('SELECT ntid, ord, name FROM fields ORDER BY ntid, ord'):
        fields.setdefault(ntid, {})[name] = ord_
    return {ntid: [names[f] for f in WORD_FIELDS if f in names] for ntid, names in fields.items()}


def card_words(db):
    """{card id: word} for every card with a Japanese word."""
    candidates = _word_fields(db)
    words = {}
    for cid, mid, flds in db.execute('SELECT cards.id, notes.mid, notes.flds FROM cards JOIN notes ON notes.id = cards.nid'):
        values = flds.split('\x1f')
        for index in candidates.get(mid, []):
            text = clean_text(values[index]) if index < len(values) else ''
            if JAPANESE.search(text):
                words[cid] = text
                break
    return words


def frequency_ranks(terms, dictionary=DEFAULT_DICTIONARY):
    """{term: best JPDB rank}; terms the list doesn't have are left out."""
    if not Path(dictionary).exists():
        return {}
    db = sqlite3.connect(f'file:{Path(dictionary).as_posix()}?mode=ro', uri=True)
    ranks = {}
    terms = list(terms)
    for start in range(0, len(terms), 500):
        batch = terms[start:start + 500]
        marks = ','.join('?' * len(batch))
        for term, rank in db.execute(f'SELECT term, MIN(rank) FROM frequencies WHERE term IN ({marks}) GROUP BY term', batch):
            ranks[term] = rank
    return ranks


def _config(db, key, default):
    row = db.execute('SELECT CAST(val AS TEXT) FROM config WHERE key = ?', (key,)).fetchone()
    try:
        return int(row[0]) if row else default
    except ValueError:
        return default


def load_collection(path, dictionary=DEFAULT_DICTIONARY, user_id='personal'):
    db = sqlite3.connect(f'file:{Path(path).as_posix()}?mode=ro', uri=True)
    words = card_words(db)
    # Anki's days start at the rollover hour (default 4am) in local time;
    # localOffset is minutes behind UTC.
    rollover = _config(db, 'rollover', 4)
    local_offset = _config(db, 'localOffset', 0)
    # type 4 is a manual reschedule, not a review
    revlog = pd.read_sql_query(
        'SELECT id, cid, ease, time FROM revlog WHERE type < 4 AND ease BETWEEN 1 AND 4 ORDER BY id', db)
    revlog = revlog[revlog['cid'].isin(words.keys())]

    seconds = revlog['id'] / 1000 - local_offset * 60 - rollover * 3600
    day = np.floor(seconds / 86400)
    reviews = pd.DataFrame({
        'card_id': revlog['cid'].to_numpy(),
        'day': (day - day.min()).to_numpy(),
        'rating': revlog['ease'].to_numpy(),
        'duration_ms': revlog['time'].to_numpy(dtype=float),
    })

    texts = pd.Series(words, name='text').rename_axis('card_id')
    texts = texts[texts.index.isin(reviews['card_id'])]
    ranks = frequency_ranks(set(texts))
    table = pd.DataFrame({
        'text': texts,
        'freq_rank': texts.map(ranks).astype(float),
        'length': texts.str.len(),
        'kanji': texts.map(lambda t: len(KANJI.findall(t))),
    })
    return Learner(user_id, prepare(reviews), table)
