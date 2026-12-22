"""中文释义判分（多义项 + 近似容错 + 差异定位）。

三档结果：
  exact —— 命中至少一个义项，判对
  near  —— 没命中，但和某个义项相似到阈值以上，前端可给"再试一次"，
           由用户决定是重答还是看答案（不直接判错）
  wrong —— 完全不沾边

用户输入支持一次写多个义项（用 ；;，,、/ 空格 分隔），
写对了其中任何一个即算对，写全了还会告诉用户"答出了几个义项"。

归一化：全角转半角、去词性前缀（v. / adj. /（名））、去空白、去尾部"的/地/得"，
避免"的"这类虚词造成假相似。
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path

import config as _config
from core import semantic

# 近似判定的门槛：低于这个值就认为是完全不会
NEAR_THRESHOLD = 0.5

# 词林语义相似度到这一档，直接按"意思对了"通过
# 0.72 = 落在词林的同一个词群里（比同义词宽，比同小类严）
SEMANTIC_ACCEPT = 0.72

# 中文同义词组：同一组内的词视为"意思相同"，判为 synonym 档（算过，但提示标准说法）。
# 这是本项目的语义归一化词典，课设里可直接作为 NLP 模块的语义知识源引用。
SYNONYM_GROUPS: tuple[tuple[str, ...], ...] = (
    ("能力", "才能", "本领", "能耐", "本事"),
    ("充足", "充分", "足够", "充裕", "够用"),
    ("适当", "合适", "适合", "适宜", "恰当", "得体", "妥帖", "适度"),
    ("放弃", "舍弃", "抛弃", "丢下"),
    ("帮助", "协助", "帮忙", "援助"),
    ("主要的", "首要的", "基本的", "核心的"),
    ("重要的", "关键的", "要紧的", "重大的"),
    ("困难的", "艰难的", "费力的"),
    ("快速的", "迅速的", "飞快的"),
    ("安静的", "寂静的", "宁静的", "平静的"),
    ("危险的", "险恶的", "危机的"),
    ("明显的", "显著的", "显眼的"),
    ("大约", "大概", "约莫", "左右"),
    ("立即", "马上", "立刻", "即刻"),
    ("最后", "最终", "终于"),
    ("起初", "最初", "开始的时候"),
    ("总是", "一直", "始终"),
    ("经常", "常常", "时常", "往往"),
    ("全部的", "整个的", "所有的", "完整的"),
    ("部分的", "局部的"),
    ("常见的", "普遍的", "通常的"),
    ("特殊的", "特别的", "独特的"),
    ("必然的", "一定的", "必定"),
    ("允许", "准许", "许可", "同意做"),
    ("禁止", "不准", "不许", "严禁"),
    ("拒绝", "回绝", "谢绝"),
    ("接受", "接纳", "接收"),
    ("建议", "提议", "建言"),
    ("讨论", "商量", "商议"),
    ("同意", "赞成", "赞同"),
    ("赞美", "称赞", "钦佩", "敬佩", "赞赏", "赞扬", "颂扬", "爱慕", "崇拜", "仰慕",
     "崇敬", "佩服", "赏识", "欣赏", "观赏"),
    ("意识到的", "知道的", "察觉到的", "察觉到", "知晓的", "意识", "知觉"),
    ("惊奇", "惊讶", "诧异", "吃惊", "惊叹", "惊异"),
    ("吸收", "汲取", "吸取", "吸纳", "摄取"),
    ("依赖", "依靠", "依附", "倚靠", "仰赖"),
    ("假定", "假设", "设想", "推测", "假设是"),
    ("承担", "担负", "承受", "担当", "承当"),
    ("尝试", "试图", "企图", "力图", "试着"),
    ("吸引", "招引", "引诱", "招徕"),
    ("态度", "看法", "观点", "立场", "见解"),
    ("权威", "当局", "权力", "权限", "职权"),
    ("可用的", "可获得的", "可取得的", "有空的", "可利用的"),
    ("平衡", "均衡", "抵消", "相抵"),
    ("表现", "举止", "行为", "举动", "言行"),
    ("争论", "争吵", "争辩", "辩论", "争执", "辩驳"),
    ("申请", "请求", "申领", "提出申请"),
    ("应用", "运用", "使用", "施用", "把用于"),
    ("批准", "核准", "许可", "通过", "获准"),
    ("方法", "办法", "途径", "方式", "手段", "路子"),
    ("影响", "作用", "感化", "打动"),
    ("假装", "装作", "佯装", "装出"),
    ("机构", "机关", "代理处", "代理机构", "办事处"),
    ("每年的", "年度的", "一年一度的"),
    ("余额", "结余", "差额", "余款"),
    ("年刊", "年鉴", "年报"),
    ("表面", "外表", "外观", "表层"),
    ("贴", "粘贴", "附上", "附加", "附着"),
    ("引起", "招致", "引发", "招惹"),
    ("反对", "不赞成", "抵制"),
    ("增加", "增长", "增多"),
    ("减少", "降低", "减小", "削减"),
    ("保持", "维持", "持续保持"),
    ("改变", "变化", "改动", "变更"),
    ("继续", "持续", "接着"),
    ("停止", "停下", "终止", "中断"),
    ("完成", "结束", "做完", "完结"),
    ("获得", "得到", "取得", "获取"),
    ("失去", "丧失", "丢掉"),
    ("提供", "供给", "给予"),
    ("需要", "需求", "须要"),
    ("期望", "希望", "盼望", "期盼"),
    ("担心", "担忧", "忧虑"),
    ("害怕", "恐惧", "惧怕"),
    ("高兴", "快乐", "愉快", "开心"),
    ("悲伤", "难过", "伤心", "悲痛"),
    ("生气", "愤怒", "发怒"),
    ("惊讶", "吃惊", "惊奇"),
    ("骄傲", "自豪", "自傲"),
    ("羞愧", "惭愧", "内疚"),
    ("疲劳", "疲惫", "累", "疲倦"),
    ("疾病", "病", "病症"),
    ("治疗", "医治", "治病"),
    ("伤害", "损害", "损伤"),
    ("保护", "保卫", "护卫"),
    ("攻击", "进攻", "袭击"),
    ("力量", "力气", "实力"),
    ("速度", "速率", "快慢"),
    ("方法", "办法", "方式", "手段"),
    ("原因", "缘故", "起因"),
    ("目的", "目标", "意图"),
    ("计划", "打算", "规划"),
    ("责任", "职责", "义务"),
    ("机会", "时机", "机遇"),
    ("知识", "学问", "学识"),
    ("技术", "技能", "技艺"),
    ("价格", "价钱", "售价"),
    ("质量", "品质", "质地"),
    ("数量", "数目", "总量"),
    ("相似", "相像", "类似"),
    ("相同", "一样", "一致"),
    ("正确", "对的", "无误"),
    ("错误", "错的", "差错"),
    ("清楚", "明白", "清晰"),
    ("简单", "简易", "容易"),
    ("富裕", "富有", "富足"),
    ("贫穷", "贫困", "穷困"),
    ("干净", "清洁", "洁净"),
    ("肮脏", "脏", "污秽"),
    ("寒冷", "冷", "严寒"),
    ("炎热", "热", "酷热"),
    ("潮湿", "湿", "湿润"),
    ("干燥", "干", "干旱"),
    ("明亮", "亮", "光亮"),
    ("黑暗", "暗", "昏暗"),
    ("强壮", "健壮", "强健"),
    ("虚弱", "衰弱", "体弱"),
    ("勇敢", "大胆", "英勇"),
    ("胆小", "怯懦", "胆怯"),
    ("诚实", "老实", "真诚"),
    ("严格", "严厉", "严苛"),
    ("慷慨", "大方", "豪爽"),
    ("吝啬", "小气", "抠门"),
    ("耐心", "耐性", "耐心等待"),
    ("聪明", "机灵", "聪慧"),
    ("愚蠢", "笨", "愚笨"),
    ("美丽", "漂亮", "好看"),
    ("丑陋", "难看", "丑"),
    ("巨大", "庞大", "宏大"),
    ("微小", "细小", "渺小"),
    ("宽阔", "宽广", "开阔"),
    ("狭窄", "窄", "狭小"),
    ("深远", "深刻", "深邃"),
    ("节约", "节省", "省下"),
    ("浪费", "挥霍", "糟蹋"),
    ("提高", "提升", "抬高"),
    ("支持", "拥护", "支撑"),
    ("怀疑", "猜疑", "置疑"),
    ("相信", "信任", "确信"),
    ("解释", "说明", "阐释"),
    ("描述", "描绘", "描写"),
    ("观察", "查看", "察看"),
    ("发现", "发觉", "察觉"),
    ("发明", "创造", "创制"),
    ("准备", "预备", "筹备"),
    ("参加", "参与", "加入"),
    ("离开", "离去", "走开"),
    ("到达", "抵达", "来到"),
    ("返回", "回来", "归返"),
    ("通道", "通路", "入口", "途径", "出入口", "通道口"),
    ("访问", "存取", "查阅", "读取"),
    ("接近", "靠近", "临近", "逼近"),
    ("使用权", "使用权限"),
    ("发作", "突发", "爆发"),
    ("摘要", "概要", "梗概", "总结"),
    ("提炼", "提取", "萃取"),
    ("陪伴", "伴随", "陪同"),
    ("伴奏", "伴唱"),
    ("采用", "采纳", "选用"),
    ("收养", "领养"),
    ("通过", "经过", "经由"),
    ("修理", "维修", "修复"),
    ("调整", "调节"),
    ("消耗", "耗费", "耗损"),
    ("适应", "顺应", "适合"),
    ("获得", "获取", "取得", "得到"),
    ("避免", "规避", "防止"),
    ("强调", "着重", "突出"),
    ("分配", "分派", "配给"),
    ("承担", "担负", "承受"),
    ("完成", "达成", "实现"),
)

# 词 → 组号，便于 O(1) 判断两个词是否同组
# 词 → 所属组号集合。一个词可能同时属于多个近义组
# （例如「适合」既在「适当」组，也在「适应」组），只存一个组号会互相覆盖。
# 索引建在 normalize 之后（见下方），键统一是归一化形式。
_SYNONYM_INDEX: dict[str, set[int]] = {}

_SENSE_SPLIT = re.compile(r"[；;，,、/|\n]+")
_INPUT_SPLIT = re.compile(r"[；;，,、/|\s\u3000]+")
_POS_PREFIX = re.compile(r"^(?:[a-zA-Z]{1,6}\s*\.|[(（][^)）]{0,8}[)）])\s*")
_EDGE = " \t\r\n\u3000。.，,；;：:、/|（）()【】[]“”\"'"
_TAIL_PARTICLE = "的地"

# 常见异体写法：同一个词不同的人会写成不同字，先并成一种再比
_VARIANT = str.maketrans({"帐": "账"})


@dataclass
class GradeResult:
    """一次判分的完整结果，供接口层直接序列化。"""

    level: str = "wrong"          # exact / synonym / near / wrong
    hit: list[str] = field(default_factory=list)     # 命中的义项
    missed: list[str] = field(default_factory=list)  # 没答出来的义项
    senses: list[str] = field(default_factory=list)  # 标准答案的全部义项
    closeness: float = 0.0        # 最接近的相似度 0~1
    your_tokens: list[str] = field(default_factory=list)  # 用户实际写的义项
    best_input: str = ""          # 最接近的那个用户输入
    best_sense: str = ""          # 最接近的那个义项
    common_chars: list[str] = field(default_factory=list)  # 两者共有的字
    missing_chars: list[str] = field(default_factory=list)  # 答案里有、你没写的字
    extra_chars: list[str] = field(default_factory=list)   # 你写了、答案里没有的字
    notes: list[str] = field(default_factory=list)         # 词性/用法提示
    as_dict: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "level": self.level,
            "hit": self.hit,
            "missed": self.missed,
            "senses": self.senses,
            "closeness": self.closeness,
            "your_tokens": self.your_tokens,
            "best_input": self.best_input,
            "best_sense": self.best_sense,
            "common_chars": self.common_chars,
            "missing_chars": self.missing_chars,
            "extra_chars": self.extra_chars,
            "notes": self.notes,
        }


def normalize(text: str | None) -> str:
    """把一条释义/答案归一化成可比较的形式。"""
    if not text:
        return ""
    s = unicodedata.normalize("NFKC", str(text)).strip().lower()
    s = s.translate(_VARIANT)  # 帐/账 这类异体字先并掉
    s = _POS_PREFIX.sub("", s)
    s = re.sub(r"\s+", "", s)
    s = s.strip(_EDGE)
    return s.rstrip(_TAIL_PARTICLE) or s


# ---------------------------------------------------------------------------
# 近义词表：内置一组基线，另外可以从 data/synonyms.txt 里加载自己的
# ---------------------------------------------------------------------------

_EXTRA_GROUPS: list[tuple[str, ...]] = []
_extra_mtime: float = -1.0


def parse_group_lines(text: str | None) -> list[tuple[str, ...]]:
    """把「一行一组、词之间用逗号或竖线分隔」的文本解析成词组。

    空行和以 # 开头的行会被忽略；少于两个词的行不算一组。
    """
    groups: list[tuple[str, ...]] = []
    for line in (text or "").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        parts = [p.strip() for p in re.split(r"[,，|｜、\t]+", s) if p.strip()]
        if len(parts) >= 2:
            groups.append(tuple(parts))
    return groups


def load_external_text() -> str:
    """读 data/synonyms.txt 的原文，没有文件时返回空串。"""
    try:
        return Path(_config.SYNONYMS_PATH).read_text(encoding="utf-8-sig")
    except OSError:
        return ""


def rebuild_index() -> int:
    """把内置词组和自定义词组一起重建进索引，返回自定义组数。"""
    global _EXTRA_GROUPS, _extra_mtime
    _EXTRA_GROUPS = parse_group_lines(load_external_text())

    idx: dict[str, set[int]] = {}
    for gi, group in enumerate(tuple(SYNONYM_GROUPS) + tuple(_EXTRA_GROUPS)):
        for w in group:
            key = normalize(w)
            if key:
                idx.setdefault(key, set()).add(gi)

    _SYNONYM_INDEX.clear()
    _SYNONYM_INDEX.update(idx)

    try:
        _extra_mtime = Path(_config.SYNONYMS_PATH).stat().st_mtime
    except OSError:
        _extra_mtime = -1.0
    return len(_EXTRA_GROUPS)


def _ensure_fresh() -> None:
    """文件被外部改过就自动重建，不用重启服务。"""
    try:
        mtime = Path(_config.SYNONYMS_PATH).stat().st_mtime
    except OSError:
        mtime = -1.0
    if mtime != _extra_mtime:
        rebuild_index()


rebuild_index()


def split_senses(meaning: str | None) -> list[str]:
    """把标准释义拆成多个义项。"""
    senses: list[str] = []
    for part in _SENSE_SPLIT.split(meaning or ""):
        n = normalize(part)
        if n:
            senses.append(n)
    return senses


def split_input(text: str | None) -> list[str]:
    """把用户输入拆成多个候选义项（支持一次写多个意思）。"""
    tokens: list[str] = []
    for part in _INPUT_SPLIT.split(text or ""):
        n = normalize(part)
        if n:
            tokens.append(n)
    return tokens


def _is_hit(token: str, sense: str) -> bool:
    """完全相等，或双方都 >= 2 字时互相包含，视为命中。"""
    if token == sense:
        return True
    if len(token) >= 2 and len(sense) >= 2 and (token in sense or sense in token):
        return True
    return False


def _score(a: str, b: str) -> float:
    """相似度：包含关系保底 0.85，其余走字符序列匹配。"""
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if len(a) >= 2 and len(b) >= 2 and (a in b or b in a):
        return 0.85
    return SequenceMatcher(None, a, b).ratio()


def _diff_chars(yours: str, sense: str) -> tuple[list[str], list[str], list[str]]:
    """算共有字、答案有而你没写的字、你写了而答案没有的字。"""
    common = [ch for ch in dict.fromkeys(sense) if ch in yours]
    missing = [ch for ch in dict.fromkeys(sense) if ch not in yours]
    extra = [ch for ch in dict.fromkeys(yours) if ch not in sense]
    return common, missing, extra


def compare(
    answer: str | None,
    meaning: str | None,
    accepted_synonyms: list[dict] | None = None,
) -> GradeResult:
    """核心判分：返回三档结果 + 差异明细。"""
    _ensure_fresh()

    tokens = split_input(answer)
    senses = split_senses(meaning)

    if not tokens or not senses:
        return GradeResult(
            level="wrong",
            senses=senses,
            your_tokens=tokens,
            missed=list(senses),
        )

    hit = [s for s in senses if any(_is_hit(t, s) for t in tokens)]
    missed = [s for s in senses if s not in hit]

    if hit:
        notes: list[str] = []
        raw = (answer or "").strip()
        meaning_text = meaning or ""
        # 只有释义本身不带「的」时，才提醒用户多写了语气词。
        # 形容词的释义本来就是「抽象的」「充足的」，加「的」完全正确，不能提示。
        if raw and raw[-1] in _TAIL_PARTICLE and "的" not in meaning_text:
            notes.append(
                f"「{raw}」末尾多了个「{raw[-1]}」，"
                f"这个词的释义本身不带「的」，记「{hit[0]}」就够"
            )
        return GradeResult(
            level="exact",
            hit=hit,
            missed=missed,
            senses=senses,
            closeness=1.0,
            your_tokens=tokens,
            best_sense=hit[0],
            notes=notes,
        )

    for token in tokens:
        for relation in accepted_synonyms or []:
            if not isinstance(relation, dict):
                continue
            accepted_answer = normalize(relation.get("answer"))
            accepted_sense = normalize(relation.get("sense"))
            if token == accepted_answer and accepted_sense in senses:
                return GradeResult(
                    level="synonym",
                    hit=[accepted_sense],
                    missed=[s for s in senses if s != accepted_sense],
                    senses=senses,
                    closeness=0.95,
                    your_tokens=tokens,
                    best_input=token,
                    best_sense=accepted_sense,
                    notes=[
                        f"你之前确认过「{token}」对应「{accepted_sense}」，算通过"
                    ],
                )

    # 词义对、只是说法不同：命中同义词组，算通过但提示标准释义
    syn_pairs: list[tuple[str, str]] = []
    for t in tokens:
        for s in senses:
            gt = _SYNONYM_INDEX.get(t)
            gs = _SYNONYM_INDEX.get(s)
            if gt and gs and (gt & gs):
                syn_pairs.append((t, s))
    if syn_pairs:
        t0, s0 = syn_pairs[0]
        syn_senses = [s for _, s in syn_pairs]
        return GradeResult(
            level="synonym",
            hit=syn_senses,
            missed=[s for s in senses if s not in syn_senses],
            senses=senses,
            closeness=0.95,
            your_tokens=tokens,
            best_input=t0,
            best_sense=s0,
            notes=[f"你写的是近义说法「{t0}」，标准释义是「{s0}」，意思对，算通过"],
        )

    # 同义词组没收录的，交给词林按语义树算一次：
    # 「对付」和「解决」字面不重合，但在词林里属于同一词群。
    sem_best, sem_t, sem_s = 0.0, tokens[0], senses[0]
    for t in tokens:
        for s in senses:
            v = semantic.similarity(t, s)
            if v > sem_best:
                sem_best, sem_t, sem_s = v, t, s
    if sem_best >= SEMANTIC_ACCEPT:
        return GradeResult(
            level="synonym",
            hit=[sem_s],
            missed=[s for s in senses if s != sem_s],
            senses=senses,
            closeness=round(sem_best, 2),
            your_tokens=tokens,
            best_input=sem_t,
            best_sense=sem_s,
            notes=[f"「{sem_t}」和「{sem_s}」在词林里同义，算通过"],
        )

    # 没命中：找最接近的一组，用来给"接近了"的提示
    # 先拿第一组做兜底，保证即使完全没有共同字也有「你写 X / 答案 Y」可对比
    best_t, best_s = tokens[0], senses[0]
    best = _score(best_t, best_s)
    for t in tokens:
        for s in senses:
            sc = _score(t, s)
            if sc > best:
                best, best_t, best_s = sc, t, s

    # 字面差得远，但语义树上靠得住，也算接近（给「这个也算对」留个入口）
    if sem_best > best:
        best, best_t, best_s = sem_best, sem_t, sem_s

    common, missing, extra = _diff_chars(best_t, best_s)
    return GradeResult(
        level="near" if best >= NEAR_THRESHOLD else "wrong",
        missed=list(senses),
        senses=senses,
        closeness=round(best, 2),
        your_tokens=tokens,
        best_input=best_t,
        best_sense=best_s,
        common_chars=common,
        missing_chars=missing,
        extra_chars=extra,
    )


def judge(answer: str | None, meaning: str | None) -> bool:
    """兼容旧调用方：只要判对与否（同义说法也算对）。"""
    return compare(answer, meaning).level in ("exact", "synonym")
