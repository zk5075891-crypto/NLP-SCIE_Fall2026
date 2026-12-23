"""记忆更新逻辑：对错统计、权重调整、EMA、有界窗口（规格 7.3）。

只对「首次学习」「复习答对/答错」触发更新；查词/浏览不写记忆。
"""
from __future__ import annotations

from datetime import datetime

from core import memory_store
from core.memory_store import (
    RECENT_MAX,
    WEIGHT_CORRECT,
    WEIGHT_INITIAL,
    WEIGHT_MIN,
    WEIGHT_WRONG,
    mastery_level,
)
from core.grading import normalize


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _apply_result(profile: dict, result: bool, quality: int) -> dict:
    """对档案应用一次对错结果（纯更新，返回新档案）。"""
    profile["correct_count"] = profile.get("correct_count", 0)
    profile["wrong_count"] = profile.get("wrong_count", 0)
    profile["ema_accuracy"] = profile.get("ema_accuracy", 0.0)
    profile["weight"] = profile.get("weight", WEIGHT_INITIAL)
    profile["recent"] = list(profile.get("recent", []))

    if result:
        profile["correct_count"] += 1
        profile["weight"] = max(WEIGHT_MIN, profile["weight"] - WEIGHT_CORRECT)
    else:
        profile["wrong_count"] += 1
        profile["weight"] += WEIGHT_WRONG

    profile["ema_accuracy"] = round(
        0.2 * (1 if result else 0) + 0.8 * profile["ema_accuracy"], 4
    )
    profile["last_quality"] = quality
    profile["recent"].append({"q": quality, "ts": _now()})
    profile["recent"] = profile["recent"][-RECENT_MAX:]
    profile["mastery_level"] = mastery_level(profile)
    return profile


def update_word_memory(word: str, result: bool, quality: int) -> dict:
    """更新单词档案：读取→更新→落库→返回。"""
    profile = memory_store.get_word_memory(word) or memory_store.default_word_profile(
        word
    )
    profile = _apply_result(profile, result, quality)
    memory_store.upsert(memory_store.WORD_SCOPE, word, profile)
    return profile


def remember_accepted_synonyms(word: str, answers: list[str], sense: str) -> dict:
    """保存用户确认可接受的答案，并关联到该单词的标准义项。"""
    profile = memory_store.get_word_memory(word) or memory_store.default_word_profile(
        word
    )
    relations = profile.get("accepted_synonyms")
    if not isinstance(relations, list):
        relations = []

    normalized_sense = normalize(sense)
    if not normalized_sense:
        return profile

    for answer in answers:
        normalized_answer = normalize(answer)
        if not normalized_answer:
            continue
        relation = next(
            (
                item
                for item in relations
                if isinstance(item, dict)
                and item.get("answer") == normalized_answer
                and item.get("sense") == normalized_sense
            ),
            None,
        )
        if relation is None:
            relations.append(
                {
                    "answer": normalized_answer,
                    "sense": normalized_sense,
                    "ts": _now(),
                }
            )
        else:
            relation["ts"] = _now()

    profile["accepted_synonyms"] = relations
    memory_store.upsert(memory_store.WORD_SCOPE, word, profile)
    return profile


def edit_accepted_synonym(
    word: str, answer: str, sense: str, replacement: str
) -> bool:
    """修改某个单词已确认的答案近义词。"""
    profile = memory_store.get_word_memory(word)
    if not profile:
        return False
    relations = profile.get("accepted_synonyms")
    if not isinstance(relations, list):
        return False

    old_answer = normalize(answer)
    normalized_sense = normalize(sense)
    new_answer = normalize(replacement)
    if not old_answer or not normalized_sense or not new_answer:
        return False

    for relation in relations:
        if (
            isinstance(relation, dict)
            and normalize(relation.get("answer")) == old_answer
            and normalize(relation.get("sense")) == normalized_sense
        ):
            relation["answer"] = new_answer
            relation["ts"] = _now()
            memory_store.upsert(memory_store.WORD_SCOPE, word, profile)
            return True
    return False


def delete_accepted_synonym(word: str, answer: str, sense: str) -> bool:
    """删除某个单词已确认的答案近义词。"""
    profile = memory_store.get_word_memory(word)
    if not profile:
        return False
    relations = profile.get("accepted_synonyms")
    if not isinstance(relations, list):
        return False

    normalized_answer = normalize(answer)
    normalized_sense = normalize(sense)
    remaining = [
        relation
        for relation in relations
        if not (
            isinstance(relation, dict)
            and normalize(relation.get("answer")) == normalized_answer
            and normalize(relation.get("sense")) == normalized_sense
        )
    ]
    if len(remaining) == len(relations):
        return False
    profile["accepted_synonyms"] = remaining
    memory_store.upsert(memory_store.WORD_SCOPE, word, profile)
    return True


def update_global_profile(profile: dict, result: bool) -> dict:
    """更新全局档案（纯函数，返回更新后的 dict，由调用方落库）。"""
    updated = dict(profile)
    updated["correct_count"] = updated.get("correct_count", 0)
    updated["wrong_count"] = updated.get("wrong_count", 0)
    updated["total_reviews"] = updated.get("total_reviews", 0)
    updated["ema_accuracy"] = updated.get("ema_accuracy", 0.0)

    if result:
        updated["correct_count"] += 1
    else:
        updated["wrong_count"] += 1
    updated["total_reviews"] += 1
    updated["ema_accuracy"] = round(
        0.2 * (1 if result else 0) + 0.8 * updated["ema_accuracy"], 4
    )
    return updated
