"""JSON API 路由。

硬性约束：本层不写 SQL，数据访问只通过 core/*_repo.py 完成。
"""
from __future__ import annotations

import csv
import difflib
import io
import json
from dataclasses import asdict
from datetime import date, datetime, timedelta

from flask import Blueprint, jsonify, request

import config
from core import (
    grading,
    memory,
    memory_store,
    memory_update,
    quote,
    scheduler,
    semantic,
    settings_repo,
    study_log_repo,
    tutor,
    word_repo,
)
from core.models import Settings, StudyLog

bp = Blueprint("api", __name__, url_prefix="/api")

# 同一个词当天最多补考几遍，超过就先放过，交给明天的记忆曲线
RETRY_MAX_TRIES = 3


def real_today() -> str:
    return datetime.now().date().isoformat()


def _today() -> str:
    """当前这一天。设了模拟日期就用模拟的，用来演示第二天的复习。"""
    try:
        sim = settings_repo.get_all().get("sim_date") or ""
    except Exception:
        sim = ""
    sim = sim.strip()
    if len(sim) == 10 and sim[4] == "-" and sim[7] == "-":
        return sim
    return real_today()


def _to_bool(value: object) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _as_int(value: object, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def extra_today() -> tuple[int, int]:
    """今天「再学一组」追加的额度。跨天自动归零。"""
    kv = settings_repo.get_all()
    if kv.get("extra_date") != _today():
        return 0, 0
    return _as_int(kv.get("extra_new")), _as_int(kv.get("extra_review"))


def extra_groups() -> int:
    """今天点了几个「再学一组」。轮数只认这个，跨天归零。"""
    kv = settings_repo.get_all()
    if kv.get("extra_date") != _today():
        return 0
    return max(0, _as_int(kv.get("extra_groups")))


def _kv_json(key: str, default: object) -> object:
    raw = settings_repo.get_all().get(key) or ""
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return default


def review_pool(book: str | None, today: str) -> int:
    """今天能拿来复习的词有多少个。

    口径是「今天之前学过的词」：
      第一天刚学完 25 个，池子还是 0，复习就是 0 / 0；
      第二天池子 25，第三天池子 50，第四天起才够得着设置里的上限。
    今天新学的词不进池子，否则刚背完就会立刻被抽回来复习。
    """
    logs = study_log_repo.get_all(book)
    fresh_today = {
        log.word for log in logs if log.ts.startswith(today) and (log.mode or "") == "new"
    }
    return sum(
        1
        for w in word_repo.get_all(book)
        if (w.review_count or 0) > 0 and w.word not in fresh_today
    )


def learned_pool(book: str | None) -> int:
    """学过的词有多少个，含今天刚学的。

    「再学一组」的复习从这儿取：「今天之前」的池子第一天永远是 0，
    加一组就加不出复习来，所以加组这一档按学过的全部词算，
    不够就取最大值。
    """
    return sum(1 for w in word_repo.get_all(book) if (w.review_count or 0) > 0)


def goal_review_for(book: str | None, today: str, settings) -> int:
    """今天要复习多少道。

    分母定下来就不再变：基础一档 + 「再学一组」记的那一档。
    加组时已经按当时的池子取过最大值（见 /api/extra），
    这里若再拿「学过的词」动态封顶，那每学一个新词分母就涨一道、
    复习池也多一个词，等于背一个词就欠一道复习，永远追不完。
    """
    base_review = max(0, int(settings.daily_goal_review))
    _extra_new, extra_review = extra_today()
    base = min(base_review, review_pool(book, today))
    return base + extra_review


def retry_ids(today: str) -> list[int]:
    """今天答错、还没重新过一遍的词。"""
    obj = _kv_json("retry", None)
    if not isinstance(obj, dict) or obj.get("date") != today:
        return []
    return [_as_int(x) for x in (obj.get("ids") or []) if _as_int(x) > 0]


def retry_tries(today: str) -> dict:
    """今天每个词已经补考过几遍。"""
    obj = _kv_json("retry", None)
    if not isinstance(obj, dict) or obj.get("date") != today:
        return {}
    raw = obj.get("tries") or {}
    if not isinstance(raw, dict):
        return {}
    out = {}
    for key, value in raw.items():
        wid = _as_int(key)
        n = _as_int(value)
        if wid > 0 and n > 0:
            out[wid] = n
    return out


def save_retry(ids: list[int], today: str, tries: dict | None = None) -> None:
    ids = list(dict.fromkeys(ids))
    payload = {"date": today, "ids": ids}
    if tries:
        payload["tries"] = {str(k): int(v) for k, v in tries.items() if int(v) > 0}
    settings_repo.set("retry", json.dumps(payload))


def pending_review(today_logs: list) -> set[str]:
    """今天复习过但还没答对、也没过满三遍的词。

    额度是按「出过几道」算的，所以复习额度出满了还会剩几个答错的。
    这几个要接着抽回来，不然它们就永远停在错的那一次上。
    """
    last_q: dict[str, int] = {}
    times: dict[str, int] = {}
    for log in today_logs:
        if (log.mode or "") not in ("review", "recycle"):
            continue
        last_q[log.word] = log.quality or 0
        times[log.word] = times.get(log.word, 0) + 1
    return {
        w for w in last_q if last_q[w] < 4 and times.get(w, 0) < RETRY_MAX_TRIES
    }


def _tally(today_logs: list) -> dict:
    """今天的账：出了多少题（served）、真正做对了多少（done）。

    答错不算完成：一个词看它今天最后一条记录对不对。
    错的会排到补考，补考答对才算过；补考还错就明天再来，今天这格不动。

    复习这一栏按「这道题以什么身份出的」数：加了一组之后，
    今天刚学的词会被再抽回来过一遍，那几道算复习，不算第二次新词。
    """
    first: dict[str, str] = {}
    order: list[str] = []
    last_q: dict[str, int] = {}
    for log in today_logs:
        name = log.word
        mode = log.mode or ""
        if name not in first:
            first[name] = mode
            order.append(name)
        last_q[name] = log.quality or 0

    def passed(name: str) -> bool:
        return last_q.get(name, 0) >= 4

    # 复习按「题」算，一道对的一道：同一个词被回锅、被下一轮再抽到，
    # 每做一遍都是一道实打实的题，出过几道就要有几格。
    # 答错的那道不算数，得再做一遍把它补回来（分母不动，served 会往上走）。
    served_review = sum(
        1
        for log in today_logs
        if (log.mode or "") in ("review", "recycle")
    )
    done_review = sum(
        1
        for log in today_logs
        if (log.mode or "") in ("review", "recycle") and (log.quality or 0) >= 4
    )

    return {
        "served_new": sum(1 for log in today_logs if (log.mode or "") == "new"),
        "served_review": served_review,
        "done_new": sum(1 for w in order if first[w] == "new" and passed(w)),
        "done_review": done_review,
        "done_retry": sum(
            1 for log in today_logs if (log.mode or "") == "retry"
        ),
    }


@bp.get("/dashboard")
def dashboard():
    today = _today()
    book = request.args.get("book") or None

    words = word_repo.get_all(book)
    new_count = sum(1 for w in words if (w.review_count or 0) == 0)

    logs = study_log_repo.get_all(book)
    today_logs = [log for log in logs if log.ts.startswith(today)]
    # 出了多少题决定额度用完没有，做对多少才决定进度条走到哪
    tally = _tally(today_logs)
    done_new = tally["done_new"]
    done_review = tally["done_review"]
    done_retry = tally["done_retry"]

    settings = settings_repo.load_settings()
    extra_new, extra_review = extra_today()
    goal_new = max(0, int(settings.daily_goal_new)) + extra_new
    # 基础那一档只认今天之前学过的词；加组那一档才动用今天刚学的
    pool = review_pool(book, today)
    goal_review = goal_review_for(book, today, settings)
    goal_review = max(goal_review, done_review)

    # 今天答对 / 答错的累计数：刷新页面也从这里恢复，不从头数
    today_right = sum(1 for log in today_logs if (log.quality or 0) >= 4)
    today_wrong = len(today_logs) - today_right

    # 学习天数：从第一天到今天跨了几个自然日。只看「有记录的日期数」的话，
    # 切到第二天、今天还没开始答题时，天数会一直停在 1，看着像没生效。
    days = sorted({log.ts[:10] for log in logs if log.ts})
    if days:
        try:
            span = (date.fromisoformat(today) - date.fromisoformat(days[0])).days + 1
        except ValueError:
            span = len(days)
        study_days = max(len(set(days)), span)
    else:
        study_days = 0

    # 第几轮：每天从第 1 轮开始，点一次「再学一组」才进下一轮。
    # 不按做过的题数算，也不跨天累计。
    today_group = 1 + extra_groups()
    group_size = goal_new + goal_review

    return jsonify(
        {
            # 待复习 = 今天还差多少个复习没做。
            # 只数「到期」的话，把到期的都做完就会跳成 0，
            # 可额度没走完、题还在出，看着像数字坏了。
            "due": max(0, goal_review - done_review),
            "new": new_count,
            "total": len(words),
            "today_done": len(today_logs),
            "today_right": today_right,
            "today_wrong": today_wrong,
            "done_new": done_new,
            "done_review": done_review,
            "done_retry": done_retry,
            "served_new": tally["served_new"],
            "served_review": tally["served_review"],
            "retry_left": len(retry_ids(today)),
            "goal_new": goal_new,
            "goal_review": goal_review,
            "quota": goal_new + goal_review,
            "study_days": study_days,
            "group_size": group_size,
            "today_group": today_group,
        }
    )


@bp.get("/books")
def books():
    """词本清单（含词数与进度）。"""
    return jsonify(word_repo.get_books())


@bp.get("/words")
def words():
    book = request.args.get("book") or None
    return jsonify([asdict(w) for w in word_repo.get_all(book)])


@bp.get("/settings")
def get_settings():
    return jsonify(asdict(settings_repo.load_settings()))


@bp.put("/settings")
def put_settings():
    data = request.get_json(silent=True) or {}
    current: Settings = settings_repo.load_settings()

    if "daily_goal_new" in data:
        current.daily_goal_new = int(data["daily_goal_new"])
    if "daily_goal_review" in data:
        current.daily_goal_review = int(data["daily_goal_review"])
    if "daily_ratio" in data:
        try:
            current.daily_ratio = round(float(data["daily_ratio"]), 2)
        except (TypeError, ValueError):
            pass
    if "order_mode" in data:
        mode = str(data["order_mode"]).strip()
        if mode in ("review_first", "new_first", "mixed"):
            current.order_mode = mode
    if "team_name" in data:
        name = str(data["team_name"]).strip()[:24]
        current.team_name = name or "Group 5"
    if "theme" in data:
        current.theme = str(data["theme"])
    if "online_enabled" in data:
        current.online_enabled = _to_bool(data["online_enabled"])
    if "dict_providers" in data:
        current.dict_providers = str(data["dict_providers"])
    if "api_keys" in data:
        current.api_keys = str(data["api_keys"])
    if "llm_base_url" in data:
        current.llm_base_url = str(data["llm_base_url"]).strip()
    if "llm_api_key" in data:
        current.llm_api_key = str(data["llm_api_key"]).strip()
    if "llm_model" in data:
        current.llm_model = str(data["llm_model"]).strip()

    settings_repo.save_settings(current)

    # 改了每日量，当天追加的额度作废：新数字立刻说了算
    if "daily_goal_new" in data or "daily_goal_review" in data:
        for key in ("extra_date", "extra_new", "extra_review"):
            settings_repo.set(key, "")

    return jsonify(asdict(settings_repo.load_settings()))


@bp.post("/reset")
def reset_progress():
    """清空学习记录，从零开始背。

    body 里带 book 只重置这一个词本；不带或传空则重置全部词本。
    词条本身（单词、释义、词本归属）不会删。
    """
    data = request.get_json(silent=True) or {}
    book = str(data.get("book") or "").strip() or None

    reset_words = word_repo.reset_progress(book)
    # 按词本清日志：同名词会在多个词本里出现，按词名删会误伤别的词本
    cleared_logs = study_log_repo.clear(book=book)

    # 追加的额度、待回锅和待补考的队列、当天复习池快照，一起清掉
    for key in (
        "extra_date",
        "extra_new",
        "extra_review",
        "extra_groups",
        "recycle",
        "recycle_date",
        "retry",
        "review_pool",
    ):
        settings_repo.set(key, "")

    return jsonify(
        {
            "book": book,
            "reset_words": reset_words,
            "cleared_logs": cleared_logs,
            "total": word_repo.count(book),
        }
    )


# ---------------- 答题闭环（P2） ----------------


def _elapsed_days(last_review: str) -> int:
    """距上次复习过了几天，用于 study_logs.elapsed_days。"""
    if not last_review:
        return 0
    try:
        prev = datetime.fromisoformat(last_review).date()
        now = date.fromisoformat(_today())
    except ValueError:
        return 0
    return max(0, (now - prev).days)


def _mix_due(words: list, last_q: dict) -> list:
    """排队顺序：上次答对的和答错的交错着来，答对的打头。

    全是一类时顺序不动，避免为了「好看」把到期顺序打乱。
    """
    strong = [w for w in words if last_q.get(w.word, 5) >= 4]
    weak = [w for w in words if last_q.get(w.word, 5) < 4]
    if not strong or not weak:
        return words
    out = []
    i = j = 0
    while i < len(strong) or j < len(weak):
        if i < len(strong):
            out.append(strong[i])
            i += 1
        if j < len(weak):
            out.append(weak[j])
            j += 1
    return out


def _review_order(
    book: str | None,
    fresh_today: set[str],
    seen: dict,
    skip_ids: set[int],
    allow_today: set[str] | None = None,
) -> list:
    """复习排队。没出过的先出，出过的往后排。

    seen 是今天每个词 (出过几遍, 最后一遍对不对)：
    答错还没过满三遍的排在没出过之后、答对过的之前。
    都轮完了也没关系，加出来的复习量可以和前面几轮重合，从头的词再走一遍，
    不然「能复习的词就那么多」，加组的额度永远出不了题。
    """
    allow = allow_today or set()
    words = [
        w
        for w in word_repo.get_all(book)
        if (w.review_count or 0) > 0
        and w.id not in skip_ids
        and (w.word not in fresh_today or w.word in allow)
    ]

    def prio(w) -> tuple:
        times, last_q = seen.get(w.word, (0, 5))
        if times == 0:
            rank = 0
        elif last_q < 4 and times < RETRY_MAX_TRIES:
            rank = 1  # 出过错，先补回来
        else:
            rank = 2  # 已经过了一遍，重合的话排最后
        return (rank, times, w.next_review or "9999-99-99", -(w.wrong_count or 0))

    words.sort(key=prio)
    return words


def _question(word, remaining: int) -> dict:
    """把 Word 转成一道题：不下发 meaning，避免前端直接看到答案。"""
    return {
        "finished": False,
        "remaining": remaining,
        "id": word.id,
        "word": word.word,
        "phonetic": word.phonetic,
        "example": word.example,
        "example_trans": word.example_trans,
        "is_new": (word.review_count or 0) == 0,
        "review_count": word.review_count or 0,
    }


@bp.get("/session")
def session():
    """取下一道题：先出到期复习词，再出新词，两者各自受每日上限约束。"""
    today = _today()
    book = request.args.get("book") or None
    # 本次会话里已经跳过的词，暂时不再抽回来，免得同一个词反复出现
    skip_ids = {
        int(part)
        for part in (request.args.get("exclude") or "").split(",")
        if part.strip().isdigit()
    }

    settings = settings_repo.load_settings()
    extra_new, extra_review = extra_today()
    base_new = max(0, int(settings.daily_goal_new))
    base_review = max(0, int(settings.daily_goal_review))

    logs = study_log_repo.get_all(book)
    today_logs = [log for log in logs if log.ts.startswith(today)]
    # served 管额度（出过几道），done 管进度（答对几道）
    tally = _tally(today_logs)
    served_new = tally["served_new"]
    served_review = tally["served_review"]
    done_new = tally["done_new"]
    done_review = tally["done_review"]
    done_today = len(today_logs)
    retry = retry_ids(today)

    goal_new = base_new + extra_new
    # 基础复习只吃今天之前的词，加组那一档吃学过的全部
    pool = review_pool(book, today)
    learned = learned_pool(book)
    goal_review = goal_review_for(book, today, settings)
    goal_review = max(goal_review, done_review)

    # 一组固定 20 个新词，复习按「复习 : 新词」的实际比例配
    group_new = 20
    if base_new > 0 and base_review > 0:
        group_ratio = base_review / base_new
    else:
        group_ratio = settings.daily_ratio or 2.5
    group_review_size = max(0, min(round(group_new * group_ratio), learned))

    base = {
        "done_today": done_today,
        "done_new": done_new,
        "done_review": done_review,
        "done_retry": done_today - served_new - served_review,
        "served_new": served_new,
        "served_review": served_review,
        "today_right": sum(1 for log in today_logs if (log.quality or 0) >= 4),
        "today_wrong": sum(1 for log in today_logs if (log.quality or 0) < 4),
        "retry_left": len(retry),
        "goal_new": goal_new,
        "goal_review": goal_review,
        "quota": goal_new + goal_review,
        "total": word_repo.count(book),
        # 「再学一组」会加的量：跟着设置走，不随追加次数变
        "group_new": group_new,
        "group_review": group_review_size,
    }

    pick = None
    remaining = 0
    picked_is_new = False
    picked_is_recycle = False
    picked_is_retry = False

    # 今天的正课做够了就停：新词学满了、复习也答对了够数，手上也没有要补考的词。
    # 复习答错的那道不算数，额度没做满就接着出，让它再做一遍补回来。
    need_review = pending_review(today_logs)
    total_goal = goal_new + goal_review
    if (
        served_new >= goal_new
        and done_review >= goal_review
        and not retry
        and not need_review
    ):
        base.update({"finished": True, "reason": "quota", "remaining": 0})
        return jsonify(base)

    # 每组开头的「回锅」：上一组刚练过的词先过一遍（只认今天的）
    kv_now = settings_repo.get_all()
    raw_recycle = kv_now.get("recycle") or ""
    recycle_ids: list[int] = []
    if raw_recycle and kv_now.get("recycle_date") == today:
        try:
            recycle_ids = [int(x) for x in json.loads(raw_recycle)]
        except (ValueError, TypeError):
            recycle_ids = []
    recycle_ids = [i for i in recycle_ids if i not in skip_ids]
    if recycle_ids:
        by_id = {w.id: w for w in word_repo.get_all(book)}
        pick = by_id.get(recycle_ids[0])
        if pick is not None:
            # 减去手里这道，显示的才是「后面还剩几个」
            remaining = max(0, len(recycle_ids) - 1)
            picked_is_recycle = True
            settings_repo.set("recycle", json.dumps(recycle_ids[1:]))

    # 复习优先：到期且没超过「每天复习」上限
    order = settings.order_mode if settings.order_mode in (
        "review_first",
        "new_first",
        "mixed",
    ) else "review_first"

    if order == "new_first":
        slots: tuple[str, ...] = ("new", "review")
    elif order == "mixed":
        # 交替着来：这次复习，下次新词
        slots = ("review", "new") if done_today % 2 == 0 else ("new", "review")
    else:
        slots = ("review", "new")

    for kind in slots:
        if pick is not None:
            break
        # 额度按「答对了几道」算：做满 goal 道就停，答错的那道不算数，
        # 得再做一遍补回来。最多给到额度的两倍，免得一直错、一直出，收不了场。
        if kind == "review" and goal_review > 0 and (
            (done_review < goal_review and served_review < goal_review * 2)
            or need_review
        ):
            fresh_today = {
                log.word for log in today_logs if (log.mode or "") == "new"
            }
            # 每个词今天出过几遍、最后一遍对没对。答错的下次还抽回来，
            # 同一个词最多过三遍，三遍都没记住就先放着，免得一整晚卡在一个词上。
            seen: dict[str, tuple[int, int]] = {}
            for log in today_logs:
                if (log.mode or "") not in ("review", "recycle"):
                    continue
                times, _q = seen.get(log.word, (0, 5))
                seen[log.word] = (times + 1, log.quality or 0)
            # 加过组就把今天刚学的词也放进来，否则第一天的复习额度出不了题
            allow = fresh_today if extra_review > 0 else set()
            queue = _review_order(
                book, fresh_today, seen, skip_ids, allow_today=allow
            )
            if queue:
                pick = queue[0]
                # 「后面还有几个」跟着「还差几道对」走：额度按答对算，
                # 错了就得再补一道，所以这里剩的是 goal 减已经答对的。
                left = max(1, goal_review - done_review)
                remaining = max(0, min(len(queue), left) - 1)
        elif kind == "new" and goal_new > 0 and served_new < goal_new:
            fresh = [w for w in word_repo.get_new(book) if w.id not in skip_ids]
            if fresh:
                pick = fresh[0]
                remaining = max(0, len(fresh) - 1)
                picked_is_new = True

    # 正课走完，把今天答错的那些补考一遍，补考不占额度
    if pick is None and retry:
        by_id = {w.id: w for w in word_repo.get_all(book)}
        left = [i for i in retry if i in by_id]
        if left:
            pick = by_id[left[0]]
            remaining = max(0, len(left) - 1)
            picked_is_retry = True

    if pick is None:
        reason = "no_due"
        if served_new >= goal_new and served_review >= goal_review:
            reason = "quota"
        base.update({"finished": True, "reason": reason, "remaining": 0})
        return jsonify(base)

    # 这道题是谁：新词 / 复习 / 回锅 / 补考。答题时按这个记，不靠猜
    picked_kind = (
        "retry"
        if picked_is_retry
        else "recycle"
        if picked_is_recycle
        else "new"
        if picked_is_new
        else "review"
    )
    settings_repo.set(
        "current_kind",
        json.dumps({"date": today, "id": pick.id, "kind": picked_kind}),
    )

    question = _question(pick, remaining)
    question.update(base)
    question.update(
        {
            "book": pick.book,
            "finished": False,
            "is_new": picked_is_new or (pick.review_count or 0) == 0,
            "recycle": picked_is_recycle,
            "retry": picked_is_retry,
        }
    )
    return jsonify(question)


@bp.post("/answer")
def answer():
    """提交答案：三档判分 → 只有对/错才推进 SM-2 并写日志。

    near（近似但不等）默认不写库、不判错，前端可让用户重答或点"看答案"；
    带 force=true 表示用户选择看答案，按答错记录。
    """
    data = request.get_json(silent=True) or {}
    try:
        word_id = int(data.get("id"))
    except (TypeError, ValueError):
        return jsonify({"error": "缺少参数 id"}), 400

    word = word_repo.get_by_id(word_id)
    if word is None:
        return jsonify({"error": "该单词不存在"}), 404

    text = str(data.get("answer", ""))
    force = _to_bool(data.get("force", False))
    skip = _to_bool(data.get("skip", False))

    # 跳过：直接看答案。不进补考、不动记忆曲线（明天照样到期），
    # 但这一道算走过了：跳过也是把这道题处理掉了，进度条要跟着走一格，
    # 不然点了跳过进度一动不动，看着像卡住。
    if skip:
        today = _today()
        hint = _kv_json("current_kind", None)
        kind = ""
        if (
            isinstance(hint, dict)
            and hint.get("date") == today
            and hint.get("id") == word.id
        ):
            kind = str(hint.get("kind") or "")
        if kind not in ("new", "review", "recycle", "retry"):
            kind = "review" if (word.review_count or 0) > 0 else "new"
        study_log_repo.create(
            StudyLog(
                word=word.word,
                book=word.book or "",
                mode=kind,
                quality=5,
                interval_before=word.interval_days or 0,
                elapsed_days=_elapsed_days(word.last_review),
                remembered=1,
                answer_text="(跳过)",
                ts=f"{today}T{datetime.now().strftime('%H:%M:%S')}",
            )
        )
        return jsonify(
            {
                "level": "skipped",
                "word": word.word,
                "meaning": word.meaning,
                "senses": grading.split_senses(word.meaning),
                "input": "",
                "correct": False,
                "recorded": True,
                "revealed": True,
                "interval_days": word.interval_days or 0,
                "next_review": word.next_review,
            }
        )

    word_memory = memory_store.get_word_memory(word.word) or {}
    result = grading.compare(
        text, word.meaning, word_memory.get("accepted_synonyms")
    )
    accept = _to_bool(data.get("accept", False))

    # 用户自己判定「我这个说法也算对」：不按答错处理，按近义对记录。
    # 词典释义永远补不全同义说法，最后一票交给答题的人。
    level = result.level
    user_accepted = level in ("near", "wrong") and accept
    if user_accepted:
        level = "synonym"

    payload = result.to_dict()
    payload["level"] = level
    payload.update({"word": word.word, "meaning": word.meaning, "input": text})

    if level == "near" and not force:
        payload.update(
            {
                "correct": False,
                "recorded": False,
                "interval_days": word.interval_days or 0,
                "next_review": word.next_review,
                "mastered": bool(word.mastered),
            }
        )
        return jsonify(payload)

    # 用户点了「看答案」：这次没答对，按答错记录，并且明确标成 wrong，
    # 这样前端会真的翻到「还不对 + 正确释义」，而不是再把「差一点」渲染一遍。
    if level == "near" and force:
        payload["level"] = "wrong"
        payload["revealed"] = True
        level = "wrong"

    # 判错也先不落库：词典给的说法可能本来就少，用户至少该有一次改判的机会。
    # 点「下一个」才真的按错记（force=true），点「这个也算对」按对记。
    if level == "wrong" and not force:
        payload.update(
            {
                "correct": False,
                "recorded": False,
                "interval_days": word.interval_days or 0,
                "next_review": word.next_review,
                "mastered": bool(word.mastered),
            }
        )
        return jsonify(payload)

    correct = level in ("exact", "synonym")
    quality = scheduler.QUALITY_CORRECT if correct else scheduler.QUALITY_WRONG

    # 记日志前先判断这是不是第一次练这个词，用来区分「新词」和「复习」
    was_new = (word.review_count or 0) == 0

    # 答错的词今天不算过：排到补考队尾，正课走完后回头再过一遍。
    # 补考还错就重新排回队尾，直到答对才算过；同一个词最多过 RETRY_MAX_TRIES 遍，
    # 超过先放过，交给明天的 SM-2，免得记不住的词卡住整天。
    today = _today()
    queue = retry_ids(today)
    tries = retry_tries(today)
    is_retry = word.id in queue
    gave_up = False
    if is_retry:
        queue = [i for i in queue if i != word.id]
        if not correct:
            tries[word.id] = tries.get(word.id, 1) + 1
            if tries[word.id] < RETRY_MAX_TRIES:
                queue.append(word.id)
            else:
                gave_up = True
    elif not correct and was_new:
        # 新词答错才进补考队列；复习答错的靠复习池自己抽回来，
        # 不然同一个词会在补考和复习两处各排一次。
        queue.append(word.id)
        tries[word.id] = 1
    if correct:
        tries.pop(word.id, None)
    save_retry(queue, today, tries)

    today_date = date.fromisoformat(today)
    ahead = False
    if word.next_review:
        try:
            ahead = date.fromisoformat(str(word.next_review)[:10]) > today_date
        except ValueError:
            ahead = False

    updated = scheduler.review(word, quality, today_date, ahead=ahead)
    word_repo.update(updated)

    # 记忆模型（外部记忆存储 + 更新逻辑）：把这次对错写入记忆档案。
    # 只记对错计数与权重/EMA（有界窗口），不把原文塞进档案 —— 原文留在 study_logs。
    memory_update.update_word_memory(word.word, correct, quality)
    if user_accepted:
        memory_update.remember_accepted_synonyms(
            word.word, grading.split_input(text), result.best_sense
        )
    global_profile = memory_store.get_global_profile() or memory_store.default_global_profile()
    global_profile = memory_update.update_global_profile(global_profile, correct)
    memory_store.upsert(memory_store.GLOBAL_SCOPE, memory_store.GLOBAL_KEY, global_profile)

    # 日志时间跟着「今天」走：模拟日期下也记在模拟的那一天
    log_ts = f"{today}T{datetime.now().strftime('%H:%M:%S')}"

    # 取题时就定好了这是新词、复习、回锅还是补考，按它记账
    hint = _kv_json("current_kind", None)
    kind = ""
    if isinstance(hint, dict) and hint.get("date") == today and hint.get("id") == word.id:
        kind = str(hint.get("kind") or "")
    if kind not in ("new", "review", "recycle", "retry"):
        kind = "retry" if is_retry else ("new" if was_new else "review")

    study_log_repo.create(
        StudyLog(
            word=word.word,
            book=word.book or "",
            mode=kind,
            quality=quality,
            interval_before=word.interval_days or 0,
            elapsed_days=_elapsed_days(word.last_review),
            remembered=1 if correct else 0,
            answer_text=text[:80],
            ts=log_ts,
        )
    )

    payload.update(
        {
            "correct": correct,
            "recorded": True,
            "retry": is_retry,
            "retry_left": len(queue),
            "retry_gave_up": gave_up,
            "interval_days": updated.interval_days,
            "next_review": updated.next_review,
            "mastered": bool(updated.mastered),
        }
    )
    return jsonify(payload)


@bp.get("/stats")
def stats():
    """学习概况：总量、已掌握、今日对错与正确率，外加记忆强度概览。"""
    book = request.args.get("book") or None
    words = word_repo.get_all(book)
    logs = study_log_repo.get_all(book)
    today = _today()
    today_logs = [log for log in logs if log.ts.startswith(today)]
    right = sum(1 for log in today_logs if log.remembered)
    total = len(words)
    learned = sum(1 for w in words if (w.review_count or 0) > 0)

    return jsonify(
        {
            "total": total,
            "learned": learned,
            "untouched": total - learned,
            "mastered": sum(1 for w in words if w.mastered),
            "today_logs": len(today_logs),
            "today_right": right,
            "today_wrong": len(today_logs) - right,
            "accuracy": round(right / len(today_logs) * 100, 1) if today_logs else 0.0,
            "memory": memory.summarize(words),
        }
    )


@bp.get("/memory")
def memory_overview():
    """记忆系统：整体强度概览 + 代表性词的遗忘曲线 + 最弱/最强词榜。"""
    book = request.args.get("book") or None
    words = word_repo.get_all(book)
    today = date.today()

    learned = [w for w in words if w.last_review]
    summary = memory.summarize(words, today)

    sample = max(learned, key=lambda w: w.last_review) if learned else None

    # 曲线视窗跟着复习间隔走：间隔越长，需要看的时间跨度越大
    span = 30
    if sample is not None:
        span = int(max(10, min(60, (sample.interval_days or 1) * 2 + 8)))
    points = [p.to_dict() for p in memory.curve(sample, span, today)] if sample else []

    # 最该复习的排前面：先看到期日，到期日相同再看强度
    ranked = sorted(
        learned,
        key=lambda w: (
            memory.parse_date(w.next_review) or date.min,
            memory.strength(w, today),
        ),
    )

    def brief(w) -> dict:
        return {
            "word": w.word,
            "meaning": w.meaning,
            "strength": memory.strength(w, today),
            "stage": memory.stage_label(w),
            "next_review": w.next_review,
        }

    sample_payload = None
    if sample is not None:
        sample_payload = {
            "word": sample.word,
            "meaning": sample.meaning,
            "strength": memory.strength(sample, today),
            "stage": memory.stage_label(sample),
            "repetitions": sample.repetitions,
            "interval_days": sample.interval_days,
            "ef": round(float(sample.ef or 2.5), 2),
            "last_review": sample.last_review,
            "next_review": sample.next_review,
            "stability": round(memory.stability(sample), 2),
        }

    return jsonify(
        {
            "summary": summary,
            "sample": sample_payload,
            "curve": points,
            "weakest": [brief(w) for w in ranked[:5]],
            "strongest": [brief(w) for w in list(reversed(ranked[-5:]))],
            "ebbinghaus_days": list(memory.EBBINGHAUS_DAYS),
        }
    )


# ---------------- 词本导入（P2.5） ----------------


def _parse_csv(text: str) -> tuple[list[tuple[str, str, str]], int]:
    """解析 CSV 文本，返回 (有效词条, 无效行数)。

    表头必须含 word 和 meaning（大小写不敏感），example 可选。
    兼容 BOM 与多余空格。
    """
    text = (text or "").lstrip("\ufeff")
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        return [], 1

    fields = {(name or "").strip().lower(): name for name in reader.fieldnames}
    if "word" not in fields or "meaning" not in fields:
        return [], 1

    word_key = fields["word"]
    meaning_key = fields["meaning"]
    example_key = fields.get("example")

    entries: list[tuple[str, str, str]] = []
    invalid = 0
    for row in reader:
        word = (row.get(word_key) or "").strip().lower()
        meaning = (row.get(meaning_key) or "").strip()
        example = (row.get(example_key) or "").strip() if example_key else ""
        if not word or not meaning:
            invalid += 1
            continue
        entries.append((word, meaning, example))
    return entries, invalid


@bp.post("/import")
def import_words():
    """把 CSV 文本导入指定词本；已存在的词自动跳过。"""
    data = request.get_json(silent=True) or {}
    text = str(data.get("csv", ""))
    book = str(data.get("book", "")).strip() or word_repo.DEFAULT_BOOK

    if not text.strip():
        return jsonify({"error": "内容为空，请先粘贴 CSV 或选文件"}), 400

    entries, invalid = _parse_csv(text)
    if not entries:
        return (
            jsonify(
                {
                    "error": "没解析到有效词条。第一行必须是表头，且含 word 和 meaning 两列",
                    "invalid": invalid,
                }
            ),
            400,
        )

    inserted, skipped = word_repo.bulk_create(entries, book)
    return jsonify(
        {
            "book": book,
            "parsed": len(entries),
            "inserted": inserted,
            "skipped": skipped,
            "invalid": invalid,
            "total": word_repo.count(book),
        }
    )


@bp.post("/extra")
def add_extra():
    """再学一组：在今天的额度上追加一组，组大小默认 20 个新词。

    复习数按「复习 : 新词」的比例自动配。追加只在今天有效，跨天归零。
    """
    data = request.get_json(silent=True) or {}
    settings = settings_repo.load_settings()

    base_new = max(0, int(settings.daily_goal_new))
    base_review = max(0, int(settings.daily_goal_review))

    # 一组固定 20 个新词，复习按「复习 : 新词」的实际比例配
    if data.get("new") is None:
        group_new = 20
    else:
        group_new = max(0, _as_int(data.get("new"), 0))

    if base_new > 0 and base_review > 0:
        ratio = base_review / base_new
    else:
        ratio = settings.daily_ratio or 2.5

    today = _today()
    book = str(data.get("book") or "").strip() or None
    logs_all = study_log_repo.get_all(book)
    today_logs = [log for log in logs_all if log.ts.startswith(today)]
    cur_new, cur_review = extra_today()
    # 加一组就配一组的复习量，上限是「现在手上有多少词能复习」。
    # 和前面几轮复习过的词重合也算数：一轮就是一轮，
    # 上一轮复习过的词这一轮再抽一遍，照样算这一轮的题。
    if data.get("review") is None:
        want_review = max(0, round(group_new * ratio))
    else:
        want_review = max(0, _as_int(data.get("review"), 0))

    group_review = min(want_review, learned_pool(book))

    # 加之前能复习多少，留着算「这一组实际加了多少复习」
    goal_review_before = goal_review_for(book, today, settings)

    settings_repo.set("extra_date", today)
    settings_repo.set("extra_new", str(cur_new + group_new))
    settings_repo.set("extra_review", str(cur_review + group_review))
    # 轮数只认点了几次，跟加了几个词、做了几道题都无关
    settings_repo.set("extra_groups", str(extra_groups() + 1))

    goal_new = max(0, int(settings.daily_goal_new)) + cur_new + group_new
    goal_review = goal_review_for(book, today, settings)
    goal_review = max(goal_review, _tally(today_logs)["done_review"])
    # 记账归记账，真加了几道复习要看池子封顶之后的分母变化
    added_review = max(0, goal_review - goal_review_before)

    # 这一组刚练过的新词，下一组开头先过一遍。
    # 只取新词：把复习日志也算进来的话，回锅队列会凭空变长，
    # 明明上一组只学了 5 个词，却能堆出十几个要回锅的。
    new_names = [log.word for log in today_logs if (log.mode or "") == "new"]
    tail = new_names[-group_new:] if group_new > 0 else []
    recycled = 0
    if tail:
        seen = set(tail)
        ids = [w.id for w in word_repo.get_all(book) if w.word in seen]
        if ids:
            settings_repo.set("recycle", json.dumps(ids))
            settings_repo.set("recycle_date", today)
            recycled = len(ids)

    return jsonify(
        {
            "added_new": group_new,
            "added_review": added_review,
            "pool": learned_pool(book),
            "goal_new": goal_new,
            "goal_review": goal_review,
            "quota": goal_new + goal_review,
            "recycled": recycled,
        }
    )


# ---------------- 模拟日期（演示第二天复习） ----------------


@bp.get("/quote")
def quote_of_day():
    """每日一句：同一天始终是同一句。"""
    return jsonify(quote.today_quote(_today()))


@bp.get("/clock")
def get_clock():
    today = _today()
    real = real_today()
    return jsonify({"today": today, "real": real, "simulated": today != real})


@bp.post("/clock")
def set_clock():
    data = request.get_json(silent=True) or {}
    raw_sim = data.get("sim_date")
    want_real = data.get("reset") or (
        raw_sim is not None and str(raw_sim).strip().lower() in ("", "real")
    )

    if want_real:
        settings_repo.set("sim_date", "")
        return jsonify({"today": real_today(), "real": real_today(), "simulated": False})

    if raw_sim is not None and str(raw_sim).strip():
        target = str(data["sim_date"]).strip()
        try:
            target = date.fromisoformat(target).isoformat()
        except ValueError:
            return jsonify({"error": "日期格式要写成 2026-12-22"}), 400
    else:
        days = _as_int(data.get("days"), 1)
        days = max(1, min(365, days))
        target = (date.fromisoformat(_today()) + timedelta(days=days)).isoformat()

    settings_repo.set("sim_date", target)
    return jsonify(
        {"today": target, "real": real_today(), "simulated": target != real_today()}
    )


# ---------------- 自定义近义词表 ----------------


@bp.get("/synonyms")
def get_synonyms():
    """读全局近义词表、用户确认的单词级近义词和统计。"""
    text = grading.load_external_text()
    extra = len(grading.parse_group_lines(text))
    info = semantic.stats()
    return jsonify(
        {
            "text": text,
            "extra_groups": extra,
            "builtin_groups": len(grading.SYNONYM_GROUPS),
            "total_groups": len(grading.SYNONYM_GROUPS) + extra,
            "accepted_synonyms": memory_store.get_accepted_synonyms(),
            "cilin": info,
        }
    )


@bp.post("/synonyms")
def save_synonyms():
    """保存自定义近义词表并立即重建索引，不用重启。"""
    data = request.get_json(silent=True) or {}
    text = str(data.get("text", ""))
    groups = grading.parse_group_lines(text)

    path = config.SYNONYMS_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")

    extra = grading.rebuild_index()
    return jsonify(
        {
            "extra_groups": extra,
            "parsed": len(groups),
            "total_groups": len(grading.SYNONYM_GROUPS) + extra,
        }
    )


@bp.put("/synonyms/accepted")
def edit_accepted_synonym():
    data = request.get_json(silent=True) or {}
    word = str(data.get("word") or "").strip()
    answer = str(data.get("answer") or "").strip()
    sense = str(data.get("sense") or "").strip()
    replacement = str(data.get("replacement") or "").strip()
    if not all((word, answer, sense, replacement)):
        return jsonify({"error": "单词、原答案、对应释义和新答案都不能为空"}), 400
    if not memory_update.edit_accepted_synonym(word, answer, sense, replacement):
        return jsonify({"error": "找不到要修改的单词级近义词"}), 404
    return jsonify({"accepted_synonyms": memory_store.get_accepted_synonyms()})


@bp.delete("/synonyms/accepted")
def remove_accepted_synonym():
    data = request.get_json(silent=True) or {}
    word = str(data.get("word") or "").strip()
    answer = str(data.get("answer") or "").strip()
    sense = str(data.get("sense") or "").strip()
    if not all((word, answer, sense)):
        return jsonify({"error": "单词、答案和对应释义不能为空"}), 400
    if not memory_update.delete_accepted_synonym(word, answer, sense):
        return jsonify({"error": "找不到要删除的单词级近义词"}), 404
    return jsonify({"accepted_synonyms": memory_store.get_accepted_synonyms()})


# ---------------- 离线词典查询 ----------------

@bp.post("/drill")
def drill():
    """模型出一个中文翻译题，逼他用上这个义项。"""
    data = request.get_json(silent=True) or {}
    try:
        word_id = int(data.get("id"))
    except (TypeError, ValueError):
        return jsonify({"error": "缺少参数 id"}), 400
    word = word_repo.get_by_id(word_id)
    if word is None:
        return jsonify({"error": "该单词不存在"}), 404
    stats = {
        "correct_count": word.correct_count or 0,
        "wrong_count": word.wrong_count or 0,
        "repetitions": word.repetitions or 0,
    }
    result = tutor.make_drill(word, stats)
    result["word"] = word.word
    return jsonify(result)


@bp.post("/drill/check")
def drill_check():
    """批改他写的英文句子。"""
    data = request.get_json(silent=True) or {}
    try:
        word_id = int(data.get("id"))
    except (TypeError, ValueError):
        return jsonify({"error": "缺少参数 id"}), 400
    sentence = (data.get("sentence") or "").strip()
    if not sentence:
        return jsonify({"error": "先写一句英文再交"}), 400
    word = word_repo.get_by_id(word_id)
    if word is None:
        return jsonify({"error": "该单词不存在"}), 404
    result = tutor.check_drill(word, (data.get("task") or "").strip(), sentence)
    if not result["text"]:
        return jsonify({"error": result["model"]}), 502
    return jsonify(result)


@bp.post("/llm-test")
def llm_test():
    """测一下配的接口通不通，别等到答题时才发现填错。"""
    return jsonify(tutor.ping())


@bp.post("/explain")
def explain_word():
    """按记忆拼一份 prompt，再讲一讲这个词。

    记忆只取这个词相关的几项：对错次数、上次写的什么、最近复习时间、
    容易混的同类词。没配 API key 就用本地模板，prompt 照样返回，
    界面上能直接看到「记忆是怎么注入进去的」。
    """
    data = request.get_json(silent=True) or {}
    try:
        word_id = int(data.get("id"))
    except (TypeError, ValueError):
        return jsonify({"error": "缺少参数 id"}), 400

    word = word_repo.get_by_id(word_id)
    if word is None:
        return jsonify({"error": "该单词不存在"}), 404

    logs = [log for log in study_log_repo.get_all(word.book or None) if log.word == word.word]
    logs.sort(key=lambda log: log.ts or "")
    last_answer = ""
    for log in reversed(logs):
        if (log.answer_text or "").strip() and log.answer_text != "(跳过)":
            last_answer = log.answer_text.strip()
            break

    # 容易混的词：拼写接近的几个，从他的词本里挑
    names = [w.word for w in word_repo.get_all(word.book or None) if w.word != word.word]
    lookalike = difflib.get_close_matches(word.word, names, n=3, cutoff=0.78)

    stats = {
        "correct_count": word.correct_count or 0,
        "wrong_count": word.wrong_count or 0,
        "repetitions": word.repetitions or 0,
        "interval_days": word.interval_days or 0,
        "last_review": word.last_review,
        "next_review": word.next_review,
    }
    result = tutor.explain(word, stats, last_answer, lookalike)
    result["word"] = word.word
    return jsonify(result)


@bp.get("/dict")
def dict_lookup():
    """查离线词典（ECDICT 子集，只读，走统一 Provider）。"""
    from dicts.ecdict_provider import ECDictProvider

    if not config.ECDICT_DB_PATH.exists():
        return jsonify({"error": "离线词典还没准备好：data/ecdict.db 不存在"}), 503

    q = (request.args.get("word") or "").strip()
    if not q:
        return jsonify({"error": "请输入要查的单词"}), 400

    provider = ECDictProvider()
    entry = provider.query(q)
    if entry is None:
        return (
            jsonify({"error": f"没查到「{q}」", "suggest": provider.search(q)}),
            404,
        )
    return jsonify(asdict(entry))


# ---------------- AI 出题 / 助教对话 / 鼓励反馈（记忆模型 · LLM） ----------------


@bp.post("/question")
def ai_question():
    """AI 出四选一复习题（en2zh / zh2en / cloze），走 services.llm_service。"""
    from services.llm_service import LLMService

    data = request.get_json(silent=True) or {}
    word = str(data.get("word") or "").strip()
    mode = str(data.get("mode") or "en2zh").strip()
    if not word:
        return jsonify({"error": "缺少参数 word"}), 400

    result = LLMService().generate_question(word, mode)
    result["word"] = word
    result["mode"] = mode
    return jsonify(result)


@bp.post("/chat")
def ai_chat():
    """AI 助教对话：回答语法/用法问题，并挑出值得复习的难词。"""
    from services.llm_service import LLMService

    data = request.get_json(silent=True) or {}
    message = str(data.get("message") or "").strip()
    history = data.get("history")
    if not isinstance(history, list):
        history = None
    if not message:
        return jsonify({"error": "缺少参数 message"}), 400

    return jsonify(LLMService().chat(message, history))


@bp.post("/feedback")
def ai_feedback():
    """答完一组后的鼓励反馈，走 services.llm_service。"""
    from services.llm_service import LLMService

    data = request.get_json(silent=True) or {}
    session_stats = {
        "total": _as_int(data.get("total")),
        "correct": _as_int(data.get("correct")),
        "accuracy": data.get("accuracy"),
    }
    return jsonify(LLMService().generate_feedback(session_stats))
