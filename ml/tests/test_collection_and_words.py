import sqlite3

import numpy as np

from yomu_ml.anki_collection import clean_text, load_collection
from yomu_ml.words import split_cards

DAY_MS = 86_400_000
# 2026-01-01 12:00 UTC
NOON = 1_767_268_800_000


def make_collection(path):
    """A tiny collection.anki2: a Japanese note type, an English one."""
    db = sqlite3.connect(path)
    db.executescript('''
        CREATE TABLE fields (ntid INTEGER, ord INTEGER, name TEXT);
        CREATE TABLE notes (id INTEGER, mid INTEGER, flds TEXT);
        CREATE TABLE cards (id INTEGER, nid INTEGER);
        CREATE TABLE revlog (id INTEGER, cid INTEGER, ease INTEGER, time INTEGER, type INTEGER);
        CREATE TABLE config (key TEXT, val BLOB);
        INSERT INTO fields VALUES (1, 0, 'Key'), (1, 1, 'Word'), (2, 0, 'Front'), (2, 1, 'Back');
        INSERT INTO config VALUES ('rollover', '4'), ('localOffset', '0');
    ''')
    db.execute('INSERT INTO notes VALUES (10, 1, ?)', ('key\x1f<b>漢字[かんじ]</b>',))
    db.execute('INSERT INTO notes VALUES (11, 1, ?)', ('key\x1fたべる',))
    db.execute('INSERT INTO notes VALUES (12, 2, ?)', ('What is TCP?\x1fA protocol',))
    db.executemany('INSERT INTO cards VALUES (?, ?)', [(100, 10), (101, 11), (102, 12)])
    db.executemany('INSERT INTO revlog VALUES (?, ?, ?, ?, ?)', [
        (NOON, 100, 3, 4000, 0),
        (NOON + 60_000, 100, 3, 3000, 0),    # same day: dropped
        (NOON + 2 * DAY_MS, 100, 1, 9000, 1),
        (NOON + 2 * DAY_MS + 1, 101, 3, 2000, 0),
        (NOON + 3 * DAY_MS, 101, 0, 0, 4),    # manual reschedule: dropped
        (NOON + 3 * DAY_MS + 1, 102, 3, 2000, 0),  # English card: dropped
    ])
    db.commit()
    db.close()


def test_clean_text_strips_html_and_furigana():
    assert clean_text('<b>漢字[かんじ]</b>&nbsp;') == '漢字'
    assert clean_text('食[た]べ 物[もの]') == '食べ物'


def test_loads_only_japanese_cards_with_their_words(tmp_path):
    path = tmp_path / 'collection.anki2'
    make_collection(path)
    learner = load_collection(path, dictionary=tmp_path / 'missing.db')
    assert learner.words['text'].to_dict() == {100: '漢字', 101: 'たべる'}
    assert learner.words.loc[100, 'kanji'] == 2
    assert learner.reviews['card_id'].tolist() == [100, 100, 101]
    assert learner.reviews['day'].tolist() == [0, 2, 2]
    assert learner.reviews['elapsed'].tolist()[1] == 2


def test_newest_cards_are_the_test_set():
    table = {'card_id': np.array([5, 1, 5, 2, 3, 4, 1, 6, 7, 8, 9, 0]),
             'first_row': np.arange(12)}
    train, val, test = split_cards(table, test_share=0.2, val_share=0.1)
    assert test == {9, 0}
    assert val == {8}
    assert 5 in train and 1 in train


def test_bootstrap_by_card_brackets_a_consistent_improvement():
    from yomu_ml.words import bootstrap_by_card
    rng = np.random.default_rng(0)
    card_index = np.repeat(np.arange(200), 5)
    difference = -0.01 + rng.normal(0, 0.002, len(card_index))
    low, high = bootstrap_by_card(difference, card_index, np.ones(len(card_index), bool))
    assert low < -0.01 < high < 0
