"""外部记忆存储：SQLite 持久化「检索用精炼档案」，与原始流水 study_logs 分离。

只通过本模块读写 memory_state 表；services/web 层不得直接写 SQL。
"""
from __future__ import annotations

import json
from contextlib import closing
from datetime import datetime

from core.database import get_connection
from core.models import MemoryState

GLOBAL_SCOPE = "global"
GLOBAL_KEY = "profile"
WORD_SCOPE = "word"

WEIGHT_INITIAL = 1.0
WEIGHT_WRONG = 1.0
WEIGHT_CORRECT = 0.5
WEIGHT_MIN = 0.1
RECENT_MAX = 20


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def upsert(scope: str, key: str, payload: dict) -> None:
    """写入 / 更新一条档案（幂等，payload 以 JSON 存取）。"""
    with closing(get_connection()) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO memory_state "
            "(scope, key, payload, updated_at) VALUES (?, ?, ?, ?)",
            (scope, key, json.dumps(payload, ensure_ascii=False), _now()),
        )
        conn.commit()


def get(scope: str, key: str) -> dict | None:
    """读取档案；无记录或 JSON 非法返回 None。"""
    with closing(get_connection()) as conn:
        row = conn.execute(
            "SELECT payload FROM memory_state WHERE scope = ? AND key = ?",
            (scope, key),
        ).fetchone()
    if row is None:
        return None
    try:
        return json.loads(row["payload"])
    except (json.JSONDecodeError, TypeError):
        return None


def get_global_profile() -> dict | None:
    """全局档案（scope='global', key='profile'）。"""
    return get(GLOBAL_SCOPE, GLOBAL_KEY)


def get_word_memory(word: str) -> dict | None:
    """某单词档案（scope='word', key=word）。"""
    return get(WORD_SCOPE, word)


def get_accepted_synonyms() -> list[dict]:
    """列出所有单词档案中的用户确认答案及其对应义项。"""
    with closing(get_connection()) as conn:
        rows = conn.execute(
            "SELECT key, payload FROM memory_state WHERE scope = ? ORDER BY key",
            (WORD_SCOPE,),
        ).fetchall()

    result = []
    for row in rows:
        try:
            profile = json.loads(row["payload"])
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(profile, dict):
            continue
        relations = profile.get("accepted_synonyms")
        if not isinstance(relations, list):
            continue
        for relation in relations:
            if not isinstance(relation, dict):
                continue
            answer = str(relation.get("answer") or "").strip()
            sense = str(relation.get("sense") or "").strip()
            if answer and sense:
                result.append(
                    {"word": row["key"], "answer": answer, "sense": sense}
                )
    return result


# ---------------------------------------------------------------------------
# 默认档案
# ---------------------------------------------------------------------------
def default_word_profile(word: str) -> dict:
    return {
        "word": word,
        "correct_count": 0,
        "wrong_count": 0,
        "ema_accuracy": 0.0,
        "weight": WEIGHT_INITIAL,
        "mastery_level": "new",
        "last_quality": 0,
        "recent": [],
        "accepted_synonyms": [],
    }


def default_global_profile() -> dict:
    return {
        "correct_count": 0,
        "wrong_count": 0,
        "ema_accuracy": 0.0,
        "total_reviews": 0,
        "mastered_words": 0,
    }


# ---------------------------------------------------------------------------
# 重建档案（P8-2 更新逻辑的初始化来源）
# ---------------------------------------------------------------------------
def rebuild_from_logs() -> dict:
    """从 words + study_logs 聚合重建全局/单词档案。"""
    from core import study_log_repo, word_repo

    logs = sorted(study_log_repo.get_all(), key=lambda l: l.ts)
    words = word_repo.get_all()

    # 全局档案
    g = default_global_profile()
    g["correct_count"] = sum(w.correct_count for w in words)
    g["wrong_count"] = sum(w.wrong_count for w in words)
    g["total_reviews"] = len(logs)
    g["mastered_words"] = sum(1 for w in words if w.mastered)

    ema = 0.0
    for log in logs:
        ema = 0.2 * log.remembered + 0.8 * ema
    g["ema_accuracy"] = round(ema, 4)
    upsert(GLOBAL_SCOPE, GLOBAL_KEY, g)

    # 单词档案
    by_word: dict[str, list] = {}
    for log in logs:
        by_word.setdefault(log.word, []).append(log)

    for w in words:
        profile = _build_word_profile(w, by_word.get(w.word, []))
        existing = get_word_memory(w.word)
        if existing and isinstance(existing.get("accepted_synonyms"), list):
            profile["accepted_synonyms"] = existing["accepted_synonyms"]
        upsert(WORD_SCOPE, w.word, profile)

    return {"words": len(words), "global": True}


def _build_word_profile(w, logs: list) -> dict:
    """按 P8-2 规则从单词 + 日志序列重建单词档案。"""
    p = default_word_profile(w.word)
    p["correct_count"] = w.correct_count
    p["wrong_count"] = w.wrong_count

    ema = 0.0
    weight = WEIGHT_INITIAL
    recent: list[dict] = []
    last_quality = 0
    for log in logs:
        ema = 0.2 * log.remembered + 0.8 * ema
        if log.remembered:
            weight = max(WEIGHT_MIN, weight - WEIGHT_CORRECT)
        else:
            weight += WEIGHT_WRONG
        last_quality = log.quality
        recent.append({"q": log.quality, "ts": log.ts})

    p["ema_accuracy"] = round(ema, 4)
    p["weight"] = round(weight, 4)
    p["last_quality"] = last_quality
    p["recent"] = recent[-RECENT_MAX:]
    p["mastery_level"] = mastery_level(p)
    return p


def mastery_level(p: dict) -> str:
    """由 weight / counts 推导 mastery_level：new→learning→weak→mastered。

    阈值映射：
      - 无对错记录 → new
      - weight ≥ 1.5 且 ema < 0.5 → weak
      - weight ≤ 0.5 且 ema ≥ 0.8 → mastered
      - 其余 → learning
    """
    if p["correct_count"] == 0 and p["wrong_count"] == 0:
        return "new"
    if p["weight"] >= 1.5 and p["ema_accuracy"] < 0.5:
        return "weak"
    if p["weight"] <= 0.5 and p["ema_accuracy"] >= 0.8:
        return "mastered"
    return "learning"
