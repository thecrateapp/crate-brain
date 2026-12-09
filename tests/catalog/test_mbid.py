from __future__ import annotations

import sqlite3

import pytest

from src.common.mbid import mbid_key, mbid_text

UUID = "b071f9fa-14b0-4217-8e97-eb41da73f598"


def test_a_uuid_becomes_sixteen_bytes_and_back():
    key = mbid_key(UUID)
    assert isinstance(key, bytes) and len(key) == 16
    assert mbid_text(key) == UUID


def test_the_text_form_is_case_insensitive_on_the_way_in():
    assert mbid_key(UUID.upper()) == mbid_key(UUID)


@pytest.mark.parametrize("value", ["rec1", "", "b071f9fa", "not-a-uuid-at-all-but-36-chars-long!"])
def test_anything_else_stays_text(value):
    assert mbid_key(value) == value
    assert mbid_text(value) == value


def test_none_stays_none():
    assert mbid_key(None) is None
    assert mbid_text(None) is None


def test_sqlite_keeps_a_blob_key_and_a_text_key_apart():
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE t(k BLOB PRIMARY KEY, v INTEGER) WITHOUT ROWID")
    db.executemany("INSERT INTO t VALUES (?, ?)", [(mbid_key(UUID), 1), (mbid_key("rec1"), 2)])
    assert db.execute("SELECT v FROM t WHERE k = ?", [mbid_key(UUID)]).fetchone() == (1,)
    assert db.execute("SELECT v FROM t WHERE k = ?", [mbid_key("rec1")]).fetchone() == (2,)
    assert db.execute("SELECT v FROM t WHERE k = ?", [UUID]).fetchone() is None
