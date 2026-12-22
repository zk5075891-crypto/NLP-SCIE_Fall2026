"""core.memory_store 单测：写入/读取/无记录/非法 JSON/重建。"""
from __future__ import annotations

from contextlib import closing

from core.database import get_connection
from core.models import StudyLog, Word
from core.memory_store import (
    get,
    get_global_profile,
    get_word_memory,
    rebuild_from_logs,
    upsert,
)
from core.study_log_repo import create as log_create
from core.word_repo import create as word_create


def test_init_db_creates_memory_state_table(tmp_db):
    with closing(get_connection()) as conn:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='memory_state'"
        ).fetchall()
    assert len(rows) == 1


def test_upsert_and_get_roundtrip(tmp_db):
    payload = {"word": "apple", "correct_count": 3, "recent": [{"q": 4, "ts": "x"}]}
    upsert("word", "apple", payload)
    assert get("word", "apple") == payload


def test_upsert_idempotent_overwrite(tmp_db):
    upsert("word", "apple", {"correct_count": 1})
    upsert("word", "apple", {"correct_count": 2})
    assert get("word", "apple") == {"correct_count": 2}


def test_get_no_record_returns_none(tmp_db):
    assert get("word", "missing") is None
    assert get_global_profile() is None
    assert get_word_memory("missing") is None


def test_get_invalid_json_returns_none(tmp_db):
    with closing(get_connection()) as conn:
        conn.execute(
            "INSERT INTO memory_state (scope, key, payload) "
            "VALUES ('word', 'bad', 'not-json')"
        )
        conn.commit()
    assert get("word", "bad") is None


def test_scope_separation(tmp_db):
    upsert("global", "profile", {"correct_count": 10})
    upsert("word", "apple", {"word": "apple"})
    assert get_global_profile() == {"correct_count": 10}
    assert get_word_memory("apple") == {"word": "apple"}


def test_rebuild_from_logs(tmp_db):
    word_create(
        Word(word="apple", meaning="苹果", correct_count=2, wrong_count=1, mastered=0)
    )
    upsert(
        "word",
        "apple",
        {
            "word": "apple",
            "accepted_synonyms": [
                {"answer": "苹果子", "sense": "苹果", "ts": "2026-01-01T10:00:00"}
            ],
        },
    )
    log_create(StudyLog(word="apple", quality=4, remembered=1, ts="2026-01-01T10:00:00"))
    log_create(StudyLog(word="apple", quality=0, remembered=0, ts="2026-01-02T10:00:00"))

    result = rebuild_from_logs()
    assert result == {"words": 1, "global": True}

    g = get_global_profile()
    assert g is not None
    assert g["correct_count"] == 2
    assert g["wrong_count"] == 1
    assert g["total_reviews"] == 2
    assert g["mastered_words"] == 0

    wm = get_word_memory("apple")
    assert wm is not None
    assert wm["word"] == "apple"
    assert wm["correct_count"] == 2
    assert wm["wrong_count"] == 1
    assert wm["last_quality"] == 0
    assert len(wm["recent"]) == 2
    # weight：初始 1.0，答对 -0.5，答错 +1.0 → 1.5
    assert wm["weight"] == 1.5
    assert wm["accepted_synonyms"] == [
        {"answer": "苹果子", "sense": "苹果", "ts": "2026-01-01T10:00:00"}
    ]
    # ema：0.2*1 + 0.8*0 = 0.2；再 0.2*0 + 0.8*0.2 = 0.16
    assert wm["ema_accuracy"] == 0.16


def test_rebuild_empty(tmp_db):
    result = rebuild_from_logs()
    assert result == {"words": 0, "global": True}
    assert get_global_profile() is not None
    assert get_global_profile()["total_reviews"] == 0
