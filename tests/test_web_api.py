"""web API 冒烟测试（Flask test_client，复用 conftest 的 tmp_db）。"""
from __future__ import annotations

import pytest


@pytest.fixture
def client(tmp_db):
    from web.app import create_app

    app = create_app()
    app.config["TESTING"] = True
    return app.test_client()


def _seed_due(n: int, prefix: str = "due") -> None:
    """造 n 个「学过、今天到期」的词，当复习池用。"""
    from datetime import date

    from core.models import Word
    from core.word_repo import create

    today = date.today().isoformat()
    for i in range(n):
        create(
            Word(
                word=f"{prefix}{i:04d}",
                meaning="n. 测试",
                review_count=1,
                repetitions=1,
                interval_days=1,
                last_review=f"{today}T00:00:00",
                next_review=today,
            )
        )


def test_index_renders(client):
    resp = client.get("/")
    assert resp.status_code == 200
    assert "LearnWords" in resp.get_data(as_text=True)


def test_dashboard_ok(client):
    resp = client.get("/api/dashboard")
    assert resp.status_code == 200
    data = resp.get_json()
    assert {"due", "new", "total", "today_done"} <= set(data)
    assert all(isinstance(data[k], int) for k in ("due", "new", "total", "today_done"))


def test_words_ok(client):
    resp = client.get("/api/words")
    assert resp.status_code == 200
    assert isinstance(resp.get_json(), list)


def test_settings_get_defaults(client):
    resp = client.get("/api/settings")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["theme"] == "light"
    assert data["daily_goal_new"] == 20
    assert data["online_enabled"] is True


def test_settings_put_roundtrip(client):
    resp = client.put(
        "/api/settings",
        json={"theme": "dark", "daily_goal_new": 30, "online_enabled": False},
    )
    assert resp.status_code == 200
    updated = resp.get_json()
    assert updated["theme"] == "dark"
    assert updated["daily_goal_new"] == 30
    assert updated["online_enabled"] is False

    # 再次 GET 验证持久化
    resp = client.get("/api/settings")
    assert resp.get_json()["theme"] == "dark"


def test_dashboard_counts_due_and_new(client):
    from core.models import Word
    from core.word_repo import create

    # 两个从没学过的词 → 新词
    create(Word(word="apple", meaning="苹果"))
    create(Word(word="book", meaning="书"))
    # 学过且已到期的词 → 待复习
    create(
        Word(
            word="cat",
            meaning="猫",
            review_count=2,
            next_review="2020-01-01",
        )
    )

    resp = client.get("/api/dashboard")
    data = resp.get_json()
    assert data["total"] == 3
    assert data["new"] == 2  # 只有真正没学过的是新词
    assert data["due"] == 1  # 只有学过且到期的才待复习
    assert data["new"] + data["due"] <= data["total"]


def test_dashboard_new_word_never_counted_as_due(client):
    """新词的 next_review 是空串，不能被当成到期复习。"""
    from core.models import Word
    from core.word_repo import create

    create(Word(word="alpha", meaning="阿尔法"))
    create(Word(word="beta", meaning="贝塔"))

    data = client.get("/api/dashboard").get_json()
    assert data["new"] == 2
    assert data["due"] == 0


def test_semantic_layer_understands_synonyms(client):
    """词林层：字面完全不同、但语义同词群的，判分为通过而不是错。"""
    from core import semantic

    if not semantic.available():
        pytest.skip("词林文件不在，跳过语义层测试")

    assert semantic.similarity("通路", "通道") >= 0.9
    assert semantic.similarity("获得", "取得") >= 0.9
    # 不相关的词必须保持低相似度，不能乱认亲
    assert semantic.similarity("苹果", "交通") < 0.5

    from core.models import Word
    from core.word_repo import create

    wid = create(Word(word="access", meaning="n. 通路；入口"))
    data = client.post("/api/answer", json={"id": wid, "answer": "通道"}).get_json()
    assert data["level"] in ("exact", "synonym")
    assert data["correct"] is True


def test_accept_turns_near_into_correct(client):
    """「这个也算对」：用户自己判定算对，就按近义对记录，不记错。"""
    from core.models import Word
    from core.memory_store import get_word_memory
    from core.word_repo import create, get_by_id

    wid = create(Word(word="address", meaning="vt. 发表(演说或讲话)；对付；写地址"))

    first = client.post("/api/answer", json={"id": wid, "answer": "写地扯"}).get_json()
    assert first["level"] == "near"
    assert first["recorded"] is False

    accepted = client.post(
        "/api/answer", json={"id": wid, "answer": "写地扯", "accept": True}
    ).get_json()
    assert accepted["level"] == "synonym"
    assert accepted["correct"] is True
    assert accepted["recorded"] is True
    w = get_by_id(wid)
    assert w.correct_count == 1
    assert w.wrong_count == 0
    profile = get_word_memory("address")
    assert len(profile["accepted_synonyms"]) == 1
    assert profile["accepted_synonyms"][0]["answer"] == "写地扯"
    assert profile["accepted_synonyms"][0]["sense"] == "写地址"
    listed = client.get("/api/synonyms").get_json()["accepted_synonyms"]
    assert {"word": "address", "answer": "写地扯", "sense": "写地址"} in listed

    repeated = client.post(
        "/api/answer", json={"id": wid, "answer": "写地扯"}
    ).get_json()
    assert repeated["level"] == "synonym"
    assert repeated["correct"] is True
    assert repeated["recorded"] is True

    edited = client.put(
        "/api/synonyms/accepted",
        json={
            "word": "address",
            "answer": "写地扯",
            "sense": "写地址",
            "replacement": "邮寄地址",
        },
    )
    assert edited.status_code == 200
    assert {"word": "address", "answer": "邮寄地址", "sense": "写地址"} in edited.get_json()[
        "accepted_synonyms"
    ]

    deleted = client.delete(
        "/api/synonyms/accepted",
        json={"word": "address", "answer": "邮寄地址", "sense": "写地址"},
    )
    assert deleted.status_code == 200
    assert deleted.get_json()["accepted_synonyms"] == []
    assert get_word_memory("address")["accepted_synonyms"] == []


def test_answer_text_is_logged(client):
    """答过的原文要留在日志里，事后能复盘到底写了什么。"""
    from core.models import Word
    from core.study_log_repo import get_all
    from core.word_repo import create

    wid = create(Word(word="alpha", meaning="n. 阿尔法"))
    client.post("/api/answer", json={"id": wid, "answer": "阿尔法"})

    logs = get_all()
    assert logs and logs[-1].answer_text == "阿尔法"


def test_session_remaining_excludes_current_word(client):
    """「剩 N 个」是后面还剩几个，不能把手里这道也算进去。"""
    from core.models import Word
    from core.word_repo import create

    for w in ("alpha", "beta", "gamma"):
        create(Word(word=w, meaning="n. 测试词"))

    data = client.get("/api/session").get_json()
    assert data["finished"] is False
    assert data["remaining"] == 2


def test_dashboard_restores_today_score(client):
    """刷新页面后，答对/答错要从库里的今日记录恢复，不能从 0 重数。"""
    from core.models import Word
    from core.word_repo import create

    a = create(Word(word="alpha", meaning="n. 阿尔法"))
    b = create(Word(word="beta", meaning="n. 贝塔"))

    client.post("/api/answer", json={"id": a, "answer": "阿尔法"})
    # 判错先不落库，确认（force）之后才记一笔
    assert client.post(
        "/api/answer", json={"id": b, "answer": "键盘"}
    ).get_json()["recorded"] is False
    client.post("/api/answer", json={"id": b, "answer": "键盘", "force": True})

    d = client.get("/api/dashboard").get_json()
    assert d["today_done"] == 2
    assert d["today_right"] == 1
    assert d["today_wrong"] == 1


def test_near_does_not_record(client):
    """差一点：不写库、不判错，让用户重答。"""
    from core.models import Word
    from core.word_repo import create, get_by_id

    wid = create(Word(word="abstract", meaning="adj. 抽象的；深奥的"))
    resp = client.post("/api/answer", json={"id": wid, "answer": "抽像", "force": False})
    data = resp.get_json()
    assert data["level"] == "near"
    assert data["recorded"] is False
    assert get_by_id(wid).review_count == 0


def test_force_on_near_becomes_wrong(client):
    """点「看答案」：同一份答案强制提交，必须变成「还不对」并记一次错。

    旧实现返回的 level 仍是 near，前端于是把「差一点」又渲染一遍，
    用户看到的就是「点了没反应」。
    """
    from core.models import Word
    from core.word_repo import create, get_by_id

    wid = create(Word(word="abstract", meaning="adj. 抽象的；深奥的"))

    first = client.post("/api/answer", json={"id": wid, "answer": "抽像"}).get_json()
    assert first["level"] == "near"
    assert first["recorded"] is False

    forced = client.post(
        "/api/answer", json={"id": wid, "answer": "抽像", "force": True}
    ).get_json()
    assert forced["level"] == "wrong"
    assert forced["revealed"] is True
    assert forced["recorded"] is True
    assert forced["senses"]
    assert get_by_id(wid).review_count == 1


def test_synonym_counts_as_correct(client):
    """近义说法算对，并推进复习。"""
    from core.models import Word
    from core.word_repo import create, get_by_id

    wid = create(Word(word="adequate", meaning="adj. 适当的；足够的"))
    data = client.post("/api/answer", json={"id": wid, "answer": "适合的"}).get_json()
    assert data["level"] == "synonym"
    assert data["correct"] is True
    assert data["recorded"] is True
    assert get_by_id(wid).review_count == 1


def test_skip_shows_answer_without_scoring(client):
    """跳过：返回 skipped 和释义，这一道算走过，但不算错、不动记忆曲线。

    旧实现把空答案当普通提交，判成 wrong 并记一次错，
    用户点了跳过看到的是红色「还不对」。
    """
    from core.models import Word
    from core.word_repo import create, get_by_id

    wid = create(Word(word="agency", meaning="n. 代理机构；代理处"))
    data = client.post("/api/answer", json={"id": wid, "answer": "", "skip": True}).get_json()

    assert data["level"] == "skipped"
    assert data["recorded"] is True, "跳过也要落一条日志，进度条才会走"
    assert data["correct"] is False
    assert data["meaning"] == "n. 代理机构；代理处"
    assert data["senses"]

    # 记忆曲线一动不动：明天照样到期，还得再背
    after = get_by_id(wid)
    assert after.review_count == 0
    assert after.wrong_count == 0
    assert after.interval_days == 0


def test_skip_counts_as_today_done(client):
    """跳过的题算进「今日已答」，进度条跟着走一格，但不算答错。"""
    from core.models import Word
    from core.word_repo import create

    wid = create(Word(word="agency", meaning="n. 代理机构"))
    before = client.get("/api/dashboard").get_json()
    client.post("/api/answer", json={"id": wid, "answer": "", "skip": True})
    after = client.get("/api/dashboard").get_json()

    assert after["today_done"] == before["today_done"] + 1
    assert after["today_wrong"] == before["today_wrong"], "跳过不算答错"


def test_session_exclude_skips_that_word(client):
    """带上 exclude 后，刚跳过的那道题不会再被抽回来。"""
    from core.models import Word
    from core.word_repo import create

    first_id = create(Word(word="agency", meaning="n. 代理机构"))
    create(Word(word="agenda", meaning="n. 议程"))

    q1 = client.get("/api/session").get_json()
    assert q1["id"] == first_id

    q2 = client.get(f"/api/session?exclude={first_id}").get_json()
    assert q2["id"] != first_id
    assert q2["word"] == "agenda"


def test_reset_clears_progress(client):
    """重置：词条留着，学习状态和日志清空，回到从第一个词开始。"""
    from core.models import Word
    from core.word_repo import create, get_by_id

    wid = create(Word(word="agency", meaning="n. 代理机构", book="B1"))
    client.post("/api/answer", json={"id": wid, "answer": "代理机构"})
    assert get_by_id(wid).review_count == 1
    assert client.get("/api/dashboard?book=B1").get_json()["today_done"] == 1

    data = client.post("/api/reset", json={"book": "B1"}).get_json()
    assert data["reset_words"] == 1
    assert data["cleared_logs"] == 1

    after = get_by_id(wid)
    assert after.word == "agency"
    assert after.meaning == "n. 代理机构"
    assert after.book == "B1"
    assert after.review_count == 0
    assert after.interval_days == 0
    assert after.correct_count == 0

    dash = client.get("/api/dashboard?book=B1").get_json()
    assert dash["today_done"] == 0
    assert dash["new"] == 1
    assert dash["total"] == 1


def test_reset_only_touches_given_book(client):
    """只重置一个词本时，别的词本的进度不能动。"""
    from core.models import Word
    from core.word_repo import create, get_by_id

    a = create(Word(word="agency", meaning="n. 代理机构", book="B1"))
    b = create(Word(word="agency", meaning="n. 代理机构", book="B2"))

    client.post("/api/answer", json={"id": a, "answer": "代理机构"})
    client.post("/api/answer", json={"id": b, "answer": "代理机构"})

    client.post("/api/reset", json={"book": "B1"})

    assert get_by_id(a).review_count == 0
    assert get_by_id(b).review_count == 1


def test_import_keeps_multi_line_pos(client):
    """导入时，同一个词的多行词性必须原样保留。"""
    from core.word_repo import get_all

    csv_text = (
        "word,meaning,example\n"
        'access,"n. 通路；入口；接近\nvt. 访问；存取；接近",Students have access.\n'
        "ability,n. 能力；才干,She has the ability.\n"
        "broken,,空释义会被跳过\n"
    )
    data = client.post(
        "/api/import", json={"csv": csv_text, "book": "T1"}
    ).get_json()

    assert data["parsed"] == 2
    assert data["inserted"] == 2
    assert data["invalid"] == 1
    assert data["total"] == 2

    words = {w.word: w for w in get_all("T1")}
    lines = words["access"].meaning.split("\n")
    assert len(lines) == 2
    assert lines[0].startswith("n.")
    assert lines[1].startswith("vt.")
    assert words["access"].example == "Students have access."


@pytest.fixture
def clean_synonyms(tmp_path, monkeypatch):
    """把自定义近义词表指到临时文件，测完清空并重建索引。"""
    import config
    from core import grading

    path = tmp_path / "synonyms.txt"
    monkeypatch.setattr(config, "SYNONYMS_PATH", path)
    grading.rebuild_index()
    yield path
    path.write_text("", encoding="utf-8")
    grading.rebuild_index()


def test_custom_synonym_group_takes_effect(clean_synonyms):
    """自己在文件里加的组，保存后立刻生效，成语也能连。"""
    from core import grading

    clean_synonyms.write_text(
        "明显的,显而易见,一目了然,昭然若揭\n", encoding="utf-8"
    )
    assert grading.rebuild_index() == 1

    r = grading.compare("一目了然", "adj. 明显的；表面的")
    assert r.level == "synonym"
    assert grading.compare("昭然若揭", "adj. 明显的").level == "synonym"


def test_synonym_api_roundtrip(client, clean_synonyms):
    """通过接口保存近义词表，写盘并立即重建。"""
    from core import grading

    posted = client.post(
        "/api/synonyms",
        json={"text": "减少,降低,缩减\n循序渐进,按部就班\n"},
    ).get_json()
    assert posted["parsed"] == 2
    assert posted["extra_groups"] == 2
    assert "减少" in clean_synonyms.read_text(encoding="utf-8")

    assert grading.compare("缩减", "vt. 减少；降低").level == "synonym"

    got = client.get("/api/synonyms").get_json()
    assert got["extra_groups"] == 2
    assert got["total_groups"] == len(grading.SYNONYM_GROUPS) + 2


def test_daily_ratio_saved(client):
    """复习:新词的比例要能存下来，用来联动两个目标值。"""
    client.put("/api/settings", json={"daily_goal_new": 30, "daily_ratio": 3})
    data = client.get("/api/settings").get_json()
    assert data["daily_ratio"] == 3.0
    assert data["daily_goal_new"] == 30


def test_extra_quota_allows_more_words(client):
    """今日额度用完后「再学一组」，能接着往下练。"""
    from core.models import Word
    from core.word_repo import create

    client.put(
        "/api/settings", json={"daily_goal_new": 1, "daily_goal_review": 0}
    )
    create(Word(word="agency", meaning="n. 代理机构"))
    create(Word(word="agenda", meaning="n. 议程"))

    q = client.get("/api/session").get_json()
    assert q["word"] == "agency"
    client.post("/api/answer", json={"id": q["id"], "answer": "代理机构"})

    done = client.get("/api/session").get_json()
    assert done["finished"] is True
    assert done["reason"] == "quota"
    assert done["quota"] == 1

    extra = client.post("/api/extra", json={"new": 1, "review": 0}).get_json()
    assert extra["added_new"] == 1
    assert extra["goal_new"] == 2
    assert extra["quota"] == 2

    again = client.get("/api/session").get_json()
    assert again["finished"] is False
    # 加了额度之后能继续取题（可能是刚练过的词被回收，也可能是下一个新词）
    assert again["word"] in ("agency", "agenda")

    dash = client.get("/api/dashboard").get_json()
    assert dash["goal_new"] == 2
    assert dash["quota"] == 2


def test_extra_defaults_to_one_group(client):
    """不传参数时，一组的量＝设置里的每日量。"""
    _seed_due(120)
    client.put(
        "/api/settings",
        json={"daily_goal_new": 20, "daily_goal_review": 50, "daily_ratio": 2.5},
    )
    data = client.post("/api/extra", json={}).get_json()
    assert data["added_new"] == 20
    assert data["added_review"] == 50
    assert data["quota"] == 140


def test_extra_always_adds_twenty(client):
    """一组固定 20 个新词，复习按设置里的比例配，跟每天设多少无关。"""
    _seed_due(200)
    client.put(
        "/api/settings",
        json={"daily_goal_new": 100, "daily_goal_review": 50},
    )
    data = client.post("/api/extra", json={}).get_json()
    assert data["added_new"] == 20
    assert data["added_review"] == 10  # 100 : 50 = 2 : 1，20 个新词配 10 个复习
    assert data["goal_new"] == 120
    assert data["goal_review"] == 60

    # 第二组还是 20 / 10
    again = client.post("/api/extra", json={}).get_json()
    assert again["added_new"] == 20
    assert again["goal_new"] == 140
    assert again["goal_review"] == 70

    q = client.get("/api/session").get_json()
    assert q["group_new"] == 20
    assert q["group_review"] == 10


def test_changing_goal_clears_extra(client):
    """把每天的量改小，当天追加的额度立刻作废，按新数字算完成。"""
    _seed_due(120)
    client.put("/api/settings", json={"daily_goal_new": 100, "daily_goal_review": 50})
    client.post("/api/extra", json={})
    assert client.get("/api/dashboard").get_json()["goal_new"] == 120

    client.put("/api/settings", json={"daily_goal_new": 20, "daily_goal_review": 10})
    dash = client.get("/api/dashboard").get_json()
    assert dash["goal_new"] == 20
    assert dash["goal_review"] == 10


def test_first_day_review_denominator_is_zero(client):
    """第一天没背过任何词，复习分母就是 0，不是设置里那个 50。"""
    client.put("/api/settings", json={"daily_goal_new": 5, "daily_goal_review": 50})
    dash = client.get("/api/dashboard").get_json()
    assert dash["goal_review"] == 0
    assert dash["goal_new"] == 5
    assert dash["quota"] == 5


def test_review_denominator_follows_real_pool(client):
    """只有 3 个词到期，复习分母就是 3，不会硬撑到 50。"""
    _seed_due(3)
    client.put("/api/settings", json={"daily_goal_new": 5, "daily_goal_review": 50})
    dash = client.get("/api/dashboard").get_json()
    assert dash["goal_review"] == 3
    assert dash["quota"] == 8


def test_wrong_answer_is_retried_before_day_ends(client):
    """答错的词不算过：正课走完还要补考，补考不占新词额度。"""
    from core.models import Word
    from core.word_repo import create

    client.put("/api/settings", json={"daily_goal_new": 2, "daily_goal_review": 0})
    create(Word(word="alpha", meaning="n. 甲"))
    create(Word(word="beta", meaning="n. 乙"))

    first = client.get("/api/session").get_json()
    client.post("/api/answer", json={"id": first["id"], "answer": "胡说"})
    client.post("/api/answer", json={"id": first["id"], "answer": "胡说", "force": True})
    second = client.get("/api/session").get_json()
    assert second["word"] != first["word"]  # 不打断正课，错的排到后面
    client.post("/api/answer", json={"id": second["id"], "answer": "胡说"})
    client.post("/api/answer", json={"id": second["id"], "answer": "胡说", "force": True})

    # 两个新词都出过了，但一个都没做对：进度条一格都不该动
    dash = client.get("/api/dashboard").get_json()
    assert dash["served_new"] == 2
    assert dash["done_new"] == 0
    assert dash["retry_left"] == 2
    assert dash["goal_review"] == 0

    q = client.get("/api/session").get_json()
    assert q["finished"] is False
    assert q["retry"] is True
    assert q["word"] in ("alpha", "beta")

    # 补考答对：进度条走一格，但不增加新词额度
    client.post("/api/answer", json={"id": q["id"], "answer": "甲" if q["word"] == "alpha" else "乙"})
    dash = client.get("/api/dashboard").get_json()
    assert dash["done_new"] == 1
    assert dash["done_retry"] == 1
    assert dash["retry_left"] == 1

    last = client.get("/api/session").get_json()
    assert last["retry"] is True
    client.post("/api/answer", json={"id": last["id"], "answer": "甲" if last["word"] == "alpha" else "乙"})

    end = client.get("/api/session").get_json()
    assert end["finished"] is True
    assert end["reason"] == "quota"


def test_study_days_counts_distinct_days(client):
    """学习天数：有记录的不同日期，一天做过一题就算。"""
    answers = _seed(client, [("apple", "n. 苹果")], new_goal=5, review_goal=5)
    assert client.get("/api/dashboard").get_json()["study_days"] == 0

    q = client.get("/api/session").get_json()
    client.post("/api/answer", json={"id": q["id"], "answer": "苹果"})
    assert client.get("/api/dashboard").get_json()["study_days"] == 1

    # 同一天再答一次，天数不涨
    q2 = client.get("/api/session").get_json()
    if not q2["finished"]:
        client.post("/api/answer", json={"id": q2["id"], "answer": "苹果"})
    assert client.get("/api/dashboard").get_json()["study_days"] == 1

    client.post("/api/clock", json={"days": 1})
    q3 = client.get("/api/session").get_json()
    client.post("/api/answer", json={"id": q3["id"], "answer": "苹果"})
    assert client.get("/api/dashboard").get_json()["study_days"] == 2

    client.post("/api/clock", json={"reset": True})


def test_order_mode_new_first(client):
    """切成先新词后复习，到期词就排到新词后面。"""
    answers = _seed(
        client,
        [("apple", "n. 苹果"), ("banana", "n. 香蕉")],
        new_goal=5,
        review_goal=5,
    )

    q = client.get("/api/session").get_json()
    client.post("/api/answer", json={"id": q["id"], "answer": answers[q["word"]]})

    # 跳到明天：apple 到期，banana 还是新词
    client.post("/api/clock", json={"days": 1})

    default = client.get("/api/session").get_json()
    assert default["is_new"] is False

    client.put("/api/settings", json={"order_mode": "new_first"})
    later = client.get("/api/session").get_json()
    assert later["is_new"] is True

    client.post("/api/clock", json={"reset": True})


def test_quote_same_on_same_day(client):
    """每日一句：同一天给同一句，换了天才换。"""
    a = client.get("/api/quote").get_json()
    b = client.get("/api/quote").get_json()
    assert a["text"]
    assert a["text"] == b["text"]
    assert a["total"] >= 1

    client.post("/api/clock", json={"days": 1})
    c = client.get("/api/quote").get_json()
    assert c["text"] != a["text"]
    client.post("/api/clock", json={"reset": True})


def test_team_name_setting(client):
    """侧边栏品牌后面那个小字能改。"""
    data = client.get("/api/settings").get_json()
    assert data["team_name"] == "Group 5"

    client.put("/api/settings", json={"team_name": "Group 7"})
    assert client.get("/api/settings").get_json()["team_name"] == "Group 7"


def test_reset_only_clears_that_book(client):
    """重置一个词本，不能把另一个词本里同名词的记录一起清掉。"""
    from core import study_log_repo
    from core.models import Word
    from core.word_repo import create

    create(Word(word="ability", meaning="n. 能力", book="BOOK-A"))
    create(Word(word="ability", meaning="n. 能力", book="BOOK-B"))

    qa = client.get("/api/session?book=BOOK-A").get_json()
    client.post("/api/answer", json={"id": qa["id"], "answer": "能力"})
    qb = client.get("/api/session?book=BOOK-B").get_json()
    client.post("/api/answer", json={"id": qb["id"], "answer": "能力"})

    assert len(study_log_repo.get_all("BOOK-A")) == 1
    assert len(study_log_repo.get_all("BOOK-B")) == 1

    data = client.post("/api/reset", json={"book": "BOOK-A"}).get_json()
    assert data["cleared_logs"] == 1
    assert len(study_log_repo.get_all("BOOK-A")) == 0
    assert len(study_log_repo.get_all("BOOK-B")) == 1, "别的词本不该被牵连"


def test_quota_full_stops_even_with_recycle(client):
    """额度做满就停，回锅队列不能越过这条线继续出题。"""
    answers = _seed(
        client,
        [("alpha", "n. 阿尔法"), ("beta", "n. 贝塔"), ("gamma", "n. 伽马")],
        new_goal=2,
        review_goal=0,
    )
    for _ in range(2):
        q = client.get("/api/session").get_json()
        client.post("/api/answer", json={"id": q["id"], "answer": answers[q["word"]]})

    # 加一组，这时回锅队列里有 alpha / beta
    client.post("/api/extra", json={})

    # 把每天的量改回 2，追加额度作废，但回锅队列还在
    client.put("/api/settings", json={"daily_goal_new": 2, "daily_goal_review": 0})

    done = client.get("/api/session").get_json()
    assert done["finished"] is True
    assert done["reason"] == "quota"


def _seed(client, pairs, new_goal=5, review_goal=5):
    from core.models import Word
    from core.word_repo import create

    client.put(
        "/api/settings",
        json={"daily_goal_new": new_goal, "daily_goal_review": review_goal},
    )
    for w, m in pairs:
        create(Word(word=w, meaning=m))
    return {w: m for w, m in pairs}


def test_clock_travel_makes_words_due(client):
    """跳到明天，今天学会的词就变成待复习。"""
    answers = _seed(client, [("apple", "n. 苹果")], new_goal=5, review_goal=5)

    q = client.get("/api/session").get_json()
    assert q["word"] == "apple"
    client.post("/api/answer", json={"id": q["id"], "answer": answers["apple"]})

    assert client.get("/api/dashboard").get_json()["due"] == 0

    d = client.post("/api/clock", json={"days": 1}).get_json()
    assert d["simulated"] is True
    assert d["today"] > d["real"]

    dash = client.get("/api/dashboard").get_json()
    assert dash["due"] == 1
    assert dash["new"] == 0

    nxt = client.get("/api/session").get_json()
    assert nxt["finished"] is False
    assert nxt["word"] == "apple"
    assert nxt["is_new"] is False

    back = client.post("/api/clock", json={"reset": True}).get_json()
    assert back["simulated"] is False
    assert back["today"] == back["real"]


def test_extra_recycles_last_group(client):
    """再学一组时，先把上一组刚练过的词过一遍，而不是直接跳新词。"""
    answers = _seed(
        client,
        [("alpha", "n. 阿尔法"), ("beta", "n. 贝塔"), ("gamma", "n. 伽马")],
        new_goal=2,
        review_goal=0,
    )

    seen = []
    for _ in range(2):
        q = client.get("/api/session").get_json()
        seen.append(q["word"])
        client.post("/api/answer", json={"id": q["id"], "answer": answers[q["word"]]})
    assert sorted(seen) == ["alpha", "beta"]

    done = client.get("/api/session").get_json()
    assert done["finished"] is True

    extra = client.post("/api/extra", json={}).get_json()
    assert extra["recycled"] == 2

    nxt = client.get("/api/session").get_json()
    assert nxt["word"] in ("alpha", "beta")

    # 回收的两个过完之后才轮到 gamma
    client.post(
        "/api/answer", json={"id": nxt["id"], "answer": answers[nxt["word"]]}
    )
    second = client.get("/api/session").get_json()
    assert second["word"] in ("alpha", "beta")
    client.post(
        "/api/answer", json={"id": second["id"], "answer": answers[second["word"]]}
    )
    third = client.get("/api/session").get_json()
    assert third["word"] == "gamma"


def test_mix_due_known_first():
    """排队时上次学会的打头，和没学会的交错出现。"""

    class _W:
        def __init__(self, name):
            self.word = name

    words = [_W(x) for x in ("w1", "w2", "s1", "w3", "s2")]
    last_q = {"w1": 2, "w2": 2, "s1": 5, "w3": 2, "s2": 5}

    from web.routes.api import _mix_due

    out = [w.word for w in _mix_due(words, last_q)]
    assert out[0] == "s1", "学会的要排在第一个"
    assert set(out) == {"w1", "w2", "s1", "w3", "s2"}
    # 交错：前两个一个学会一个没学会
    assert {out[0], out[1]} == {"s1"} | {"w1"}, "开头要混着来"
    # 全都答对时顺序保持不变
    same = [w.word for w in _mix_due(words, {x: 5 for x in ("w1", "w2", "s1", "w3", "s2")})]
    assert same == ["w1", "w2", "s1", "w3", "s2"]


def test_failed_retry_queues_again_until_pass(client):
    """补考还错要重新排回队尾，直到答对才算过；过满三遍先放过。"""
    from core.models import Word
    from core.word_repo import create

    client.put("/api/settings", json={"daily_goal_new": 1, "daily_goal_review": 0})
    create(Word(word="gamma", meaning="n. 丙"))

    q = client.get("/api/session").get_json()
    client.post("/api/answer", json={"id": q["id"], "answer": "瞎写"})
    first = client.post(
        "/api/answer", json={"id": q["id"], "answer": "瞎写", "force": True}
    ).get_json()
    assert first["retry_left"] == 1

    # 补考第一遍又错：不算过，重新排队
    q2 = client.get("/api/session").get_json()
    assert q2["retry"] is True
    assert q2["finished"] is False
    second = client.post(
        "/api/answer", json={"id": q2["id"], "answer": "瞎写", "force": True}
    ).get_json()
    assert second["retry_gave_up"] is False
    assert second["retry_left"] == 1

    # 补考第二遍还错：已经三遍，先放过，留给明天
    q3 = client.get("/api/session").get_json()
    assert q3["retry"] is True
    third = client.post(
        "/api/answer", json={"id": q3["id"], "answer": "瞎写", "force": True}
    ).get_json()
    assert third["retry_gave_up"] is True
    assert third["retry_left"] == 0

    dash = client.get("/api/dashboard").get_json()
    assert dash["served_new"] == 1
    assert dash["done_new"] == 0
    assert dash["retry_left"] == 0


def test_wrong_review_comes_back_until_right(client):
    """复习答错不算过：下次还抽它，答对才走。"""
    _seed_due(1)
    client.put("/api/settings", json={"daily_goal_new": 0, "daily_goal_review": 1})

    first = client.get("/api/session").get_json()
    assert first["finished"] is False
    client.post("/api/answer", json={"id": first["id"], "answer": "胡说"})
    client.post("/api/answer", json={"id": first["id"], "answer": "胡说", "force": True})

    again = client.get("/api/session").get_json()
    assert again["finished"] is False, "复习答错要抽回来重做"
    assert again["id"] == first["id"]

    ok = client.post("/api/answer", json={"id": again["id"], "answer": "测试"}).get_json()
    assert ok["correct"] is True
    assert client.get("/api/session").get_json()["finished"] is True


def test_day_count_and_group_follow_the_calendar(client):
    """轮数每天重置，点一次「再学一组」才进下一轮；天数跟着日历走。"""
    from core.models import Word
    from core.word_repo import create

    client.put("/api/settings", json={"daily_goal_new": 2, "daily_goal_review": 0})
    means = {"one": "一", "two": "二", "three": "三"}
    for name, mean in means.items():
        create(Word(word=name, meaning=f"n. {mean}"))

    d = client.get("/api/dashboard").get_json()
    assert d["today_group"] == 1

    # 学完整整一组，轮数不动：轮数认的是按钮，不是做了多少题
    for _ in range(2):
        q = client.get("/api/session").get_json()
        client.post("/api/answer", json={"id": q["id"], "answer": means[q["word"]]})
    d = client.get("/api/dashboard").get_json()
    assert d["today_group"] == 1

    # 点一次「再学一组」才进第 2 轮
    client.post("/api/extra", json={"new": 1})
    d = client.get("/api/dashboard").get_json()
    assert d["today_group"] == 2

    # 再点一次就第 3 轮
    client.post("/api/extra", json={"new": 1})
    d = client.get("/api/dashboard").get_json()
    assert d["today_group"] == 3

    # 切到第二天：天数是 2，轮数回到第 1 轮
    client.post("/api/clock", json={"days": 1})
    d = client.get("/api/dashboard").get_json()
    assert d["study_days"] >= 2
    assert d["today_group"] == 1


def test_extra_group_brings_review_even_on_day_one(client):
    """第一天加一组，复习量要跟着涨，而且真能出题。"""
    from core.models import Word
    from core.word_repo import create

    client.put("/api/settings", json={"daily_goal_new": 3, "daily_goal_review": 63})
    meanings = {
        "alpha": "甲",
        "bravo": "乙",
        "charlie": "丙",
        "delta": "丁",
        "echo": "戊",
    }
    for name, mean in meanings.items():
        create(Word(word=name, meaning=f"n. {mean}"))

    # 先把今天的 3 个新词学完
    for _ in range(3):
        q = client.get("/api/session").get_json()
        client.post("/api/answer", json={"id": q["id"], "answer": meanings[q["word"]]})

    dash = client.get("/api/dashboard").get_json()
    assert dash["goal_review"] == 0, "第一天没有旧词，复习就是 0 / 0"

    # 加一组：3 个新词，复习按比例配，池子只有今天学的 3 个，取最大值
    r = client.post("/api/extra", json={"new": 3}).get_json()
    assert r["added_review"] == 3
    assert r["goal_review"] == 3
    assert r["goal_new"] == 6

    # 加出来的复习要真的能出题，不能只是个数字
    q = client.get("/api/session").get_json()
    assert q["finished"] is False
    assert q["is_new"] is False, "复习应该抽今天刚学的词，不是再学新词"


def test_extra_group_follows_ratio_setting(client):
    """加一组配的复习量跟着设置里的比例走：1:1 就是 20 道，2.5:1 就是 50 道。"""
    from core.models import Word
    from core.word_repo import create

    for name, mean in {"alpha": "甲", "bravo": "乙"}.items():
        create(Word(word=name, meaning=f"n. {mean}"))
    _seed_due(60)

    # 1 : 1 —— 20 个新词配 20 道复习
    client.put(
        "/api/settings",
        json={"daily_goal_new": 5, "daily_goal_review": 5, "daily_ratio": 1},
    )
    r = client.post("/api/extra", json={"new": 20}).get_json()
    assert r["added_new"] == 20
    assert r["added_review"] == 20, "1:1 就该是 20 道复习"

    # 换成 2.5 : 1 —— 20 个新词配 50 道
    client.put(
        "/api/settings",
        json={"daily_goal_new": 5, "daily_goal_review": 13, "daily_ratio": 2.5},
    )
    r = client.post("/api/extra", json={"new": 20}).get_json()
    assert r["added_review"] == 52, "5 配 13 折成 2.6 : 1，20 个新词就是 52 道"


def test_extra_group_counts_repeats_as_new_quota(client):
    """加一组的复习量按比例配，能复习的词不够就取最大；

    和上一轮复习过的词重合，也照样算这一轮的额度，不能因为「这词刚复习过」就少配。
    """
    from core.models import Word
    from core.word_repo import create

    client.put("/api/settings", json={"daily_goal_new": 3, "daily_goal_review": 9})
    meanings = {"whisky": "威", "xray": "艾克斯", "yankee": "歪", "zulu": "贼"}
    for name, mean in meanings.items():
        create(Word(word=name, meaning=f"n. {mean}"))

    # 第一轮：学 3 个新词，加一组，复习池只有这 3 个
    for _ in range(3):
        q = client.get("/api/session").get_json()
        client.post("/api/answer", json={"id": q["id"], "answer": meanings[q["word"]]})

    r1 = client.post("/api/extra", json={"new": 3}).get_json()
    assert r1["added_review"] == 3, "池子只有 3 个词，加组复习就是 3 道"
    assert r1["goal_review"] == 3

    # 第二轮：先把加出来的复习走完，再学 1 个新词，池子变 4 个
    for _ in range(12):
        q = client.get("/api/session").get_json()
        if q.get("finished"):
            break
        client.post("/api/answer", json={"id": q["id"], "answer": meanings[q["word"]]})
        if client.get("/api/dashboard").get_json()["done_new"] >= 4:
            break

    r2 = client.post("/api/extra", json={"new": 3}).get_json()
    assert r2["added_review"] == 4, "4 个词就是 4 道，和上一轮那 3 道重合也算"
    assert r2["goal_review"] == 7

    # 加出来的复习得真能出题，不能因为词都复习过了就抽空
    assert client.get("/api/session").get_json()["finished"] is False


def test_learning_new_word_does_not_inflate_review_goal(client):
    """复习做完了，学一个新词不该又欠一道复习。

    分母在加组那一刻就定死了；学新词只是把词加进池子，
    不能顺手把当天要复习的道数也往上抬一格。
    """
    from core.models import Word
    from core.word_repo import create

    client.put("/api/settings", json={"daily_goal_new": 2, "daily_goal_review": 4})
    meanings = {
        "alpha": "甲",
        "bravo": "乙",
        "charlie": "丙",
        "delta": "丁",
        "echo": "戊",
        "foxtrot": "己",
        "golf": "庚",
    }
    for name, mean in meanings.items():
        create(Word(word=name, meaning=f"n. {mean}"))

    # 学 2 个新词，加一组（复习量按当时的池子取最大值）
    for _ in range(2):
        q = client.get("/api/session").get_json()
        client.post("/api/answer", json={"id": q["id"], "answer": meanings[q["word"]]})
    client.post("/api/extra", json={"new": 2})

    goal_before = client.get("/api/dashboard").get_json()["goal_review"]

    # 再学一个新词
    q = client.get("/api/session").get_json()
    client.post("/api/answer", json={"id": q["id"], "answer": meanings[q["word"]]})

    dash = client.get("/api/dashboard").get_json()
    assert dash["goal_review"] == goal_before, "学一个新词不该让复习分母涨一道"


def test_passing_retry_settles_the_word(client):
    """补考答对就真的算过，进度条走一格，今天结束。"""
    from core.models import Word
    from core.word_repo import create

    client.put("/api/settings", json={"daily_goal_new": 1, "daily_goal_review": 0})
    create(Word(word="delta", meaning="n. 丁"))

    q = client.get("/api/session").get_json()
    client.post("/api/answer", json={"id": q["id"], "answer": "瞎写"})
    client.post("/api/answer", json={"id": q["id"], "answer": "瞎写", "force": True})

    q2 = client.get("/api/session").get_json()
    assert q2["retry"] is True
    ok = client.post("/api/answer", json={"id": q2["id"], "answer": "丁"}).get_json()
    assert ok["correct"] is True
    assert ok["retry_left"] == 0

    dash = client.get("/api/dashboard").get_json()
    assert dash["done_new"] == 1
    assert client.get("/api/session").get_json()["finished"] is True
