"""Prompt 工程：组装 LLM messages（system+user，注入记忆档案）。

占位符缺失时用安全默认值，不因缺字段抛异常。
"""
from __future__ import annotations


def _g(d, key, default=""):
    """安全取值：非 dict / 缺失 / None 一律回退默认值。"""
    if not isinstance(d, dict):
        return default
    v = d.get(key, default)
    return v if v is not None else default


def build_question_prompt(
    word_memory: dict, word_meta: dict, mode: str = "en2zh"
) -> list[dict]:
    """出题 prompt（四选一 + 记忆档案），按 mode 切换题型。"""
    word = _g(word_meta, "word", "该单词")
    meaning = _g(word_meta, "meaning", "")
    mastery = _g(word_memory, "mastery_level", "new")
    weight = _g(word_memory, "weight", 1.0)
    ema = _g(word_memory, "ema_accuracy", 0.0)
    common = f"掌握程度：mastery_level={mastery}，weight={weight}，ema_accuracy={ema}"

    if mode == "zh2en":
        system = (
            "你是外语背单词应用的出题助手。请根据单词的中文释义出一道四选一的中译外选择题"
            "（题干给出中文释义，四个选项为外语单词），并给出正确答案和简短提示。"
            "只输出 JSON，格式："
            '{"question":"题干","options":["选项1","选项2","选项3","选项4"],'
            '"answer":"正确外语单词","hint":"提示"}'
        )
        user = f"单词：{word}\n释义：{meaning}\n{common}"
    elif mode == "cloze":
        system = (
            "你是外语背单词应用的出题助手。请围绕目标单词出一道「段落挖空」题："
            "写一个自然、包含目标单词的外语句子，把目标单词替换成 ____，"
            "给出四个候选单词（目标单词 + 三个干扰词），并给出正确答案和简短提示。"
            "只输出 JSON，格式："
            '{"question":"含____的外语句子","options":["候选1","候选2","候选3","候选4"],'
            '"answer":"正确单词","hint":"提示"}'
        )
        user = f"目标单词：{word}\n释义：{meaning}\n{common}"
    else:
        system = (
            "你是外语背单词应用的出题助手。请围绕目标单词写一个自然、中等长度的外语句子，"
            "并把句子中的目标单词用 [[ ]] 括起来（表示下划线强调）。"
            "然后出一道四选一的外译中选择题（选项为该单词的中文释义 + 三个干扰释义）。"
            "只输出 JSON，格式："
            '{"question":"包含[[目标单词]]的外语句子","options":["中文释义1","中文释义2","中文释义3","中文释义4"],'
            '"answer":"正确中文释义","hint":"提示"}'
        )
        user = f"单词：{word}\n释义：{meaning}\n{common}"

    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]


def build_explain_prompt(word_memory: dict, word_meta: dict) -> list[dict]:
    """单词讲解 prompt。"""
    word = _g(word_meta, "word", "该单词")
    meaning = _g(word_meta, "meaning", "")
    phonetic = _g(word_meta, "phonetic", "")
    mastery = _g(word_memory, "mastery_level", "new")

    system = (
        "你是外语词典助手，请用简洁中文解释该单词："
        "给出词性、中文释义、外语释义和一个例句。"
    )
    user = f"单词：{word}\n音标：{phonetic}\n已知释义：{meaning}\n掌握程度：{mastery}"
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]


def build_expanded_explain_prompt(word_memory: dict, word_meta: dict) -> list[dict]:
    """拓展式讲解 prompt：识别语法难点/难词，不复述词义。"""
    word = _g(word_meta, "word", "该单词")
    meaning = _g(word_meta, "meaning", "")
    phonetic = _g(word_meta, "phonetic", "")
    mastery = _g(word_memory, "mastery_level", "new")

    system = (
        "你是外语背单词应用的拓展讲解助手。不要复述单词的中文释义，"
        "而要针对可能阻碍用户理解的语法难点、易混用法、词根词缀、固定搭配和派生词，"
        "做深入浅出的拓展式讲解。同时从中挑出用户可能不熟悉、值得加入待复习的难词"
        "（外语单词）。只输出 JSON，格式："
        '{"text":"拓展讲解文本","difficult_words":["难词1","难词2"]}'
    )
    user = (
        f"单词：{word}\n音标：{phonetic}\n已知释义：{meaning}（仅作背景，不要复述）\n"
        f"掌握程度：{mastery}"
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]


def build_chat_prompt(message: str, history: list[dict] | None = None) -> list[dict]:
    """学习助教对话 prompt：回答时识别语法难点/难词，输出 JSON。"""
    system = (
        "你是外语学习助教。请用中文回答用户的问题。若回答涉及语法难点或用户可能不认识的生词，"
        "请做拓展式讲解（不要只给一句释义），并从你的回答中挑出值得加入待复习的外语难词。"
        "只输出 JSON，格式："
        '{"text":"回答文本","difficult_words":["难词1","难词2"]}'
    )
    messages = [{"role": "system", "content": system}]
    for m in (history or [])[-6:]:  # 最多带最近 6 条上下文
        role = m.get("role")
        content = m.get("content")
        if role in ("user", "assistant") and content:
            messages.append({"role": role, "content": str(content)})
    messages.append({"role": "user", "content": message})
    return messages


def build_feedback_prompt(session_stats: dict, global_profile: dict) -> list[dict]:
    """会话反馈 prompt。"""
    total = _g(session_stats, "total", 0)
    correct = _g(session_stats, "correct", 0)
    accuracy = _g(session_stats, "accuracy", 0)
    ema = _g(global_profile, "ema_accuracy", 0.0)
    mastered = _g(global_profile, "mastered_words", 0)

    system = "你是外语学习的鼓励教练，请根据学习数据给出简短、积极的中文反馈（一两句话）。"
    user = (
        f"本轮：共 {total} 词，答对 {correct}，正确率 {accuracy}；"
        f"长期正确率 EMA={ema}，已掌握 {mastered} 词。"
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]


# ---------------------------------------------------------------------------
# 记忆讲解 / 造句批改的 prompt：同样收口到本模块，tutor 只做编排。
# ---------------------------------------------------------------------------

def _fmt_day(ts: str | None) -> str:
    if not ts:
        return "还没复习过"
    return str(ts)[:10]


def build_memory_explain_prompt(
    word: str,
    meaning: str,
    senses: list[str],
    stats: dict,
    last_answer: str,
    lookalike: list[str],
    memory: dict | None = None,
) -> str:
    """把记忆压成一段讲解 prompt，并注入外部记忆档案（weight/EMA/掌握程度）。"""
    wrong = int(stats.get("wrong_count") or 0)
    right = int(stats.get("correct_count") or 0)
    interval = int(stats.get("interval_days") or 0)
    next_day = _fmt_day(stats.get("next_review"))
    reps = int(stats.get("repetitions") or 0)

    lines = [
        "你在帮一个人复习外语单词。下面这些事实界面已经显示给他看了，你只用来判断，不要重复。",
        "",
        f"单词：{word}",
        f"释义（不要复述）：{meaning}",
        (
            f"他的记录（不要复述）：答对 {right} 次、答错 {wrong} 次，"
            f"第 {max(1, reps)} 轮，间隔 {interval} 天，下次安排 {next_day}"
            if interval
            else f"他的记录（不要复述）：答对 {right} 次、答错 {wrong} 次，这是第一次见他背"
        ),
    ]
    if memory:
        mastery = _g(memory, "mastery_level", "new")
        weight = _g(memory, "weight", 1.0)
        ema = _g(memory, "ema_accuracy", 0.0)
        lines.append(
            f"他的记忆档案（不要复述）：掌握程度 {mastery}，权重 {weight}，EMA 正确率 {ema}"
        )
    if last_answer:
        lines.append(f"他上一次写的是：「{last_answer}」")
    if wrong >= 1 and len(senses) > 1:
        lines.append("他有答错记录，说明义项没记全，这次要盯住他漏掉的那个。")
    if lookalike:
        lines.append("他容易混的词：" + "、".join(lookalike[:3]))
    lines += [
        "",
        "严格按下面四行输出。每行必须以这四个词开头，原样写，不许改写标签：",
        "容易漏：他最可能漏掉哪个义项，为什么容易漏",
        "例句：一句外语例句，必须用上那个容易漏的义项，后面接中文翻译",
        "词根：能可靠拆开就写成 ad-(向) + equ(相等) + -ate 这样，再说一句怎么记；拆不干净写跳过",
        "辨析：和他容易混的词差在哪；没有易混词写跳过",
        "",
        "不要加粗、不要编号、不要开场白，想好了直接写，不要先分析一遍。",
        "某一行没把握，那一行只写「跳过」，不要编。",
    ]
    return "\n".join(lines)


def local_memory_explain(
    word: str,
    senses: list[str],
    stats: dict,
    last_answer: str,
    lookalike: list[str] | None = None,
) -> str:
    """没有 Key 时的兜底讲解：同一个格式，能靠规则说的就说，说不准的就写跳过。"""
    wrong = int(stats.get("wrong_count") or 0)
    right = int(stats.get("correct_count") or 0)

    if len(senses) > 1:
        pin = f"「{senses[-1]}」最容易被前一个义项盖住，答的时候先把它说出来。"
    elif senses:
        pin = f"这个词只有一个核心意思「{senses[0]}」，把词性带上更稳。"
    else:
        pin = "跳过"

    if last_answer:
        quiz = f"上次你写的是「{last_answer}」，这次换个说法把剩下那个义项讲出来。"
    else:
        quiz = "跳过"

    parts = [
        "容易漏：" + pin,
        "例句：跳过",
        "词根：跳过",
        "辨析：" + (f"小心拼写和 {'、'.join(lookalike[:2])} 混" if lookalike else "跳过"),
    ]
    if wrong == 0 and right >= 2:
        parts.append("备注：这个词已经连对 " + str(right) + " 次，别重复看它")
    return "\n".join(parts)


_DRILL_TASK_TEMPLATE = """你在给一个人出外语造句练习，只出一道题。

单词：{word}
释义：{meaning}
他的情况：答对 {right} 次、答错 {wrong} 次，第 {reps} 轮{extra}

按下面两行输出，不要开场白，不要编号：
任务：一句中文，让他翻译成外语。句子要短，必须逼他用上「{focus}」这个义项，中文里不要出现外语单词
提示：一句话点明必须用哪个义项

不要给参考答案，不要给外语。"""


_DRILL_CHECK_TEMPLATE = """他在做外语造句练习，你来批改。

单词：{word}
释义：{meaning}
中文任务：{task}
他写的外语：{sentence}

只输出一个 JSON 对象，不要解释，不要代码块围栏，键名照抄：
{{"sense":"用对了 / 用错了 / 没用到","tense":"...","plural":"...","prep":"...","better":"英文一句，中文一句","encourage":"一句实在的话"}}

tense、plural、prep 三项各扫一遍，每项只谈自己那一项，不许把别的项的问题写进来；没问题就写「没问题」；有问题写成「错在哪，具体原因」。
tense 专管时态与呼应。plural 专管名词单复数、动词单复数、主谓一致。prep 专管介词与固定搭配。"""


def build_drill_task_prompt(
    word: str, meaning: str, right: int, wrong: int, reps: int, extra: str, focus: str
) -> str:
    """出一道中文翻译（造句）题的 prompt。"""
    return _DRILL_TASK_TEMPLATE.format(
        word=word, meaning=meaning, right=right, wrong=wrong, reps=reps,
        extra=extra, focus=focus,
    )


def build_drill_check_prompt(word: str, meaning: str, task: str, sentence: str) -> str:
    """批改造句的 prompt。"""
    return _DRILL_CHECK_TEMPLATE.format(
        word=word, meaning=meaning, task=task, sentence=sentence
    )
