"""生图模型路由：强项能力表决定用哪一档，手动选择优先（issue #88 / 父 spec #84 D8；#377）。

一张资产图用哪个生图模型，由三档优先级决定（高到低）：

1. **手动选择**——素材循环里人给这张改过模型（``source=manual``）；
2. **自动路由**——按**强项能力表**（``CAPABILITY_TABLE``，本模块唯一真源）判定：命中哪一个
   图类维度、就用该维度标出的最强档（D8 的外部调研 ＋ #374 四档补证）；
3. **配置默认**——都没有就按 ``config/image.yaml`` 里那一档的模型（``source=config``）。

**判定顺序（#377 B）**：人物豁免 > 文字 > 风格 > 配置默认。人物板（``AUTO_ROUTING_EXEMPT_KINDS``）
只参与人物强项（参考图／转身板／多视图 → Qwen），文字与风格规则一概不碰它——身份板上的
校名、臂章文字过去会把整张板切到 MOSS（L6-12 的现场）。其余维度按「功能性 > 审美性」排：
文字画错就废，风格偏了还能用，所以同一句里两者都命中时文字赢。

**能力表四行**：文字／排版 → ``moss``；人物身份／多参考图 → ``qwen``；审美风格／胶片颗粒／
风格板 → ``krea2``；普通场景／道具 → **不填最强档**，直接回落配置默认（补证文档确认四档在
本机 turbo 组合下没有场景强弱的可比数据）。每行都带官方依据字段，档位列出的模型必须有
对应纪律文件（``prompts/image_prompt_disciplines/<模型>.md``）——路由过去却写不出合格词，
等于把资产交给一个没有写词口径的档。

**判定结果跟着条目走**（``entry["image_model"]``），不另建一张「语义名 → 模型」的表。
理由是并行：三个资产图节点在同一个组合节点里并发跑，它们各自只返回自己那一类的产物键；
再合写一张共享的表时，``make_parallel`` 的 ``merged.update`` 会让最后返回的那一类覆盖掉
前两类的记录（静默丢一半，无任何报错）。判定是**这一条资产**的属性，放在这一条上就不会
有第二个写者。

**为什么要把判定记下来、而不是每次现算**：现算的输入里包含提示词正文，而正文会被改写
（改写提示词、AI 改词）。改写后关键词可能不再出现，现算就会把一张本来由 MOSS 写的词
认成默认档——接着 AI 改词会按别家的纪律改它（各档的写法相反），产物照样生成、不报错。
记下来的那一份是「这条词当年是按哪一档的纪律写的」，与正文后来改成什么样无关。

**双语词表是硬要求**：设计正文是中文、而提示词是英文（MOSS/Qwen 档），只写中文针在
英文提示词上恒不命中，等于这条路由对「已经被切过去的那一类资产」结构性失效；只写英文针
则中文正文里的「包装」永远看不见。英文针按**整词**匹配（``design`` 里有 ``sign``、
``texture`` 里有 ``text``），子串匹配会让每一张都误切到 MOSS，而误切不报错。风格与人物
两行沿用同一套双语的边界规则（``style`` 不该咬住 ``stylish`` 之外的半个词）。

**否定句不切档**（issue #167 / 父 spec #169 C；粒度由 #177 定为「句」）：2026-11-04 的
r2v 实跑里，设计正文一句「不出现现代塑料包装」把 12 条道具全部切到 MOSS——而那句话是
**禁令**，恰恰说明这一类不需要文字能力。判定的粒度是**命中词所在的句**，不是整段：句里
出现否定词就跳过这一处、继续找下一处肯定命中（同段里「不得塑料包装。瓶身贴一张手写标签」
只认后半句）。风格与人物两行共用同一份否定判定——「不要胶片颗粒」「不需要多视图」同样
不是诉求。

**为什么是「句」而不是「分句」**（issue #177）：真实设计正文里的禁令多是顿号枚举——
「不出现与回忆有关的标签、照片或信物」「不得出现中文文字、中文车牌或中国城市设施」。
按逗号/顿号/分号切分句时，枚举里第二项起的命中词自成一段、段内看不到否定词，于是整类
资产又被切到 MOSS（主树 15 个会话状态里「否定词后 40 字内出现顿号」共 689 处，是主流
形态而非边角）。现在整句含否定词即整句跳过，代价是同句里的「不要 X，但要 Y」会一起
漏切——沿用 #172 的取舍：**宁可漏切、不整类误切**（漏切还能在素材循环里手动改档，
而整类误切不报错，产出的每一条词都按另一套纪律写）。

**「无X」另算一条窄规则**（#177 补充裁定，2026-11-05）：句首为「无」之外，命中词**紧邻
前一个字**是「无」也算否定（``无文字``／``无包装``／``无logo``／``无招牌``）。真实正文
写成 ``**行动事实**：无对白、无字幕`` 时整句既没有否定词表里的词、也不以「无」开头
（冒号已不再是句边界），缺这条会整类误切。**只认紧邻**——``无数标签`` 是肯定，
``无任何标签`` 也不在规则里；放宽成「句里有『无』」会把肯定诉求一起吞掉。

命中记录连同来源句一起存进条目（``evidence``），终端因此能回答「凭什么切的这一档」。
"""
from __future__ import annotations

import re
from typing import Any, Mapping, NamedTuple, Sequence

from .image_config import IMAGE_MODEL_KEYS, image_model_for, image_model_label

# 判定来源（写进条目，决定节点重跑时谁覆盖谁）。
SOURCE_CONFIG = "config"
SOURCE_AUTO = "auto"
SOURCE_MANUAL = "manual"
SOURCES = (SOURCE_CONFIG, SOURCE_AUTO, SOURCE_MANUAL)

# 条目里承载判定的字段名。**只有这一处定义**：节点写、素材循环读、AI 改词取模型。
ENTRY_KEY = "image_model"

# 展示词 → (中文针, 英文针)。中文针按子串匹配（中文不需词边界），英文针在下面补上
# 「前后不是字母数字下划线」的边界——``\b`` 在这里不够用：``sign`` 与 ``signage`` 的首尾
# 都要能被同一个正则分开处理。
_TEXT_KEYWORD_PATTERNS: tuple[tuple[str, str, str], ...] = (
    ("标签", "标签", r"labels?"),
    ("招牌", "招牌", r"signboards?|signages?|signs?"),
    ("包装", "包装", r"packag(?:es?|ing)"),
    ("logo", "logo", r"logos?|logotypes?"),
    ("文字", "文字", r"texts?|lettering"),
    ("海报", "海报", r"posters?"),
)

# 票面（issue #88）点名的六类文字能力关键词，**从上面那张针表派生**：终端念的词、测试
# 断言的词表、英文针的归类必须同源——另写一份字面清单，加一类词时就会只改到一边
# （要么永远不命中、要么念出一个没有针的词），而这不会报错。
TEXT_CAPABILITY_KEYWORDS = tuple(word for word, _zh, _latin in _TEXT_KEYWORD_PATTERNS)

# 命中后切到哪一个模型。是**规则的结果**而不是「默认档」：默认档住在 image_config。
TEXT_CAPABILITY_MODEL = "moss"

# 风格维度（#377）：审美风格 / 胶片颗粒 / 风格板。词表取票面那一列，英文针按官方 API
# 文档的原话（style references / moodboards / aesthetic diversity）。只认**具体**的
# 风格诉求，不认泛词：``style`` 单用会咬住 ``art style`` 之外的每一句构图描述，而误切
# 到 Krea 2 不报错（它出的词依然是能用的，只是按另一套纪律写）。
# ``胶片`` 的英文针带上 film stock / 35mm film：官方把摄影胶片感记在 Turbo 的适用场景里，
# 只写 ``film`` 会咬住「short film」这类剧情描述。
# **``颗粒`` 必须带语境**（协调方实测裁定，2026-12-01）：真实设计正文里 13 处「表面有
# 细微颗粒质感」「哑光细颗粒表面」「风化颗粒与细砂」「无颗粒数字质感」说的是**物体材质
# 或否定画面噪点**，不是风格诉求；裸 ``颗粒`` / ``grain`` 会把这些整类切到 Krea 2（本仓
# 「宁可漏切、不整类误切」#172）。审美语境「胶片颗粒」已由上一行的 ``胶片``（英文
# ``film grain``）兜住，这里只留**成像观感**的「颗粒感」与英文 ``graininess``。
#
# **「颗粒感」仍偏宽，再加同句成像语境门**（2026-12-01 第二轮实测）：光是收窄成
# 「颗粒感」还不够——真实 11 处「颗粒感」里仍有 4 处是材质（「表面有风化颗粒感」「花岗岩…
# 颗粒感与裂纹」「石材…水痕与颗粒感保留」）、3 处是空气（「盐雾和轻微颗粒感」「轻微水汽、
# 颗粒感」「空气颗粒感」），主体是物体/空气而不是画面观感，切到 Krea 2 仍是误切。故粒子
# 维度命中后还要看**同一句里有没有成像语境词**（``_IMAGING_CONTEXT``）；只有「有颗粒感的
# 脏底（写实拍摄质感，不是干净渲染）」这类句才是真风格诉求。刻意**不收**「高光/对比/质感」
# ——它们在材质句里同样出现（「无油亮高光」「低对比」「崭新道具感」），放松就等于没收窄。
_STYLE_KEYWORD_PATTERNS: tuple[tuple[str, str, str], ...] = (
    ("风格参考", "风格参考", r"style\s+references?"),
    ("moodboard", "moodboard", r"moodboards?"),
    ("胶片", "胶片", r"film\s+(?:stock|grain)|35mm\s+film|analog\s+film"),
    ("颗粒", "颗粒感", r"graininess"),
    ("插画风格", "插画风格", r"illustration\s+styles?"),
    ("审美", "审美", r"aesthetics?"),
)

# 需要**同句成像语境**才认的风格针（目前只有「颗粒」这一维）：它的命中词在材质/空气句里
# 也出现，单靠词本身分不出来。判据落在「这一句是不是在讲画面观感」，不是词表——
# 「风化颗粒感」讲石头、「空气颗粒感」讲空气，二者句内都没有成像语境词。
# 英文侧同理：``graininess`` 单用可能形容砂纸，配上 ``photograph``/``render`` 才是画面。
_IMAGING_CONTEXT_WORDS: tuple[str, ...] = (
    "画面", "影像", "成像", "镜头", "摄影", "拍摄", "渲染", "画质", "噪点",
    "胶片", "底片", "相纸",
)
_IMAGING_CONTEXT_LATIN = re.compile(
    r"(?<![0-9A-Za-z_])(?:photo|photograph\w*|cinemat\w*|render\w*|shot|camera|"
    r"image|visual|footage)(?![0-9A-Za-z_])", re.IGNORECASE)


def _has_imaging_context(sentence: str) -> bool:
    """这一句是不是在讲**画面观感**（成像语境词），而不是物体材质或空气。

    给「颗粒」这类泛词针当同句门：命中词附近没有成像语境就跳过这一处命中，继续找下一句。
    两种语境词都要认（中文正文＋英文提示词），与词表同构的「宁可漏切」取舍（#172）。
    """
    if any(word in sentence for word in _IMAGING_CONTEXT_WORDS):
        return True
    return _IMAGING_CONTEXT_LATIN.search(sentence) is not None


# 需要成像语境门的风格针（白名单，从词表派生而非另抄一份）：只有这些词的命中要看同句
# 成像语境，其余（胶片／风格参考等）本身就是明确的风格诉求，不必再筛。
_IMAGING_CONTEXT_GATED_KEYWORDS = frozenset({"颗粒"})
STYLE_CAPABILITY_KEYWORDS = tuple(word for word, _zh, _latin in _STYLE_KEYWORD_PATTERNS)

# 人物维度（#377）：人物参考图 / 多视图 → Qwen（官方 10 张参考图与身份保持）。
# 票面的词列还列了「人物 / 角色」，本实现**不收**它们：资产设计正文的模板句就是
# 「人物设计：…」，把这两个词当针等于每一张身份板都命中，source 永远记成 auto、
# 终端每次都打一行「命中『人物』」——那条提示淹没真判断，配置默认档也再也用不上。
# 真正的诉求信号是「要不要参考图／多视图」，这正是票面 user story 2 的原话。
# 这一维**只对人物类生效**（``assignment`` 里按 kind 分派）：场景设计里提到「人物」
# 不是身份板诉求。
_CHARACTER_KEYWORD_PATTERNS: tuple[tuple[str, str, str], ...] = (
    ("参考图", "参考图", r"reference\s+(?:images?|sheets?)"),
    ("转身板", "转身板", r"turnarounds?"),
    ("多视图", "多视图", r"multi-?views?"),
)
CHARACTER_CAPABILITY_KEYWORDS = tuple(
    word for word, _zh, _latin in _CHARACTER_KEYWORD_PATTERNS)

# 不参与「按文字类关键词自动切档」的资产类别（L6-12 / 2026-11-01 裁定；#377 起扩展为
# 「只认人物强项」）：人物身份板上的校名、臂章上的字会把整张板切到 MOSS，而
# ``prompts/image_prompt_disciplines/moss.md`` 的「人物身份板不是本档强项」一条明写
# 四格身份板不是本档强项（指针不带行号：本仓行号会漂）。文字与风格规则一概不碰它，
# 只有人物强项（参考图／转身板／多视图）命中时才切到 Qwen。
# 只管自动规则——手动指定仍可给人物选 MOSS（人看图选档是人的判断）。
AUTO_ROUTING_EXEMPT_KINDS = frozenset({"character"})


class CapabilityDimension(NamedTuple):
    """能力表的一行：维度 → 最强档 → 关键词 → 官方依据（#377 A，唯一真源）。

    ``model`` 为 ``None`` 是「普通场景/道具」那一行：没有同条件对照数据，不填最强档，
    直接回落配置默认。``evidence`` **每行都必须有**：空字段分不清「没查到」与「忘了写」。

    形状做成数据而不是散落的 if：守卫要遍历它（每行有依据、档位有纪律文件）。
    不加展示名一类的字段——没有人读的字段让人以为呈现改了（#374 复审删过 ``label``）。
    """

    key: str
    model: str | None
    keywords: tuple[str, ...]
    evidence: str


# 能力表（#377 / 父 spec #374 A）。**判定顺序就是这张表的顺序**：文字 > 人物 > 风格 >
# 普通场景/道具（兜底）。人物那一行虽然排第二，但人物类豁免优先于这张表（见
# ``assignment``）：人物板永远不被文字与风格规则抢走。
CAPABILITY_TABLE: tuple[CapabilityDimension, ...] = (
    CapabilityDimension(
        "text", TEXT_CAPABILITY_MODEL, TEXT_CAPABILITY_KEYWORDS,
        "官方：MOSS 技术报告 LLTB 96.3、布局 mIoU 0.88 / AUC 0.70",
    ),
    CapabilityDimension(
        "character", "qwen", CHARACTER_CAPABILITY_KEYWORDS,
        "官方：Qwen-Image 2.1 最多 10 张参考图 + 身份保持（README / 官方博客）",
    ),
    CapabilityDimension(
        "style", "krea2", STYLE_CAPABILITY_KEYWORDS,
        "官方：Krea 2 开发者文档 aesthetic diversity / style transfer / moodboards",
    ),
    CapabilityDimension(
        "ordinary", None, (),
        "无同条件对照数据：2026-11-30 补证确认四档在本机 turbo 组合下没有场景强弱的"
        "可比数据，回落配置默认",
    ),
)


def _dimension_model(key: str) -> str:
    """能力表里某一维度的最强档键；``ordinary`` 没有最强档，调用方不该取它。"""
    model = next(row.model for row in CAPABILITY_TABLE if row.key == key)
    assert model is not None, f"能力表维度 {key!r} 没有最强档（不该走自动路由）"
    return model


# 每个维度的 (中文针表, 英文正则表)。文字用既有那一份；风格与人物走同一套边界规则。
_DIMENSION_NEEDLES: dict[str, tuple[dict[str, str], dict[str, re.Pattern[str]]]] = {}
for _dimension_key, _patterns in (
        ("text", _TEXT_KEYWORD_PATTERNS),
        ("style", _STYLE_KEYWORD_PATTERNS),
        ("character", _CHARACTER_KEYWORD_PATTERNS)):
    _DIMENSION_NEEDLES[_dimension_key] = (
        {word: zh for word, zh, _latin in _patterns},
        # 边界用「前后不是字母数字下划线」而不是 ``\b``：``sign`` 与 ``signage`` 这类长短词
        # 要在同一个正则里分开处理，``\b`` 只认「词与非词之间」，管不住「sign 是 signage 的
        # 前缀」这一层。
        {word: re.compile(rf"(?<![0-9A-Za-z_])(?:{latin})(?![0-9A-Za-z_])", re.IGNORECASE)
         for word, _zh, latin in _patterns},
    )


class TextCapabilityHit(NamedTuple):
    """一次关键词命中：命中的词 ＋ 它所在的句。

    句是**判定**的粒度（否定只管自己那一句，但顿号/逗号并列项不另起一句），也是终端
    要念出来的证据。
    """

    word: str
    sentence: str


# 句边界：**只认句末标点与换行**（#177）。逗号、顿号、分号**不算边界**——中文设计正文
# 的禁令多是顿号枚举（「不出现…标签、照片或信物」），把它们当边界会让枚举里第二项起的
# 命中词脱离否定词所在的那一段，于是整类误切到 MOSS（#172 的残差）。英文同理：
# ``without labels, text, or logos`` 也是整句受否定，两套规则不必分叉。
_SENTENCE_BREAKS = re.compile(r"[。！？.!?\n\r]+")

# 否定词（票面点名的清单）。中文按子串判：中文没有词边界，也不像英文那样有
# 大小写与复数形态。英文按**整词**判，理由同上面英文针——``anodized`` 里有 ``no``，
# 子串匹配会让每一张金属质感的道具都被当成禁令而漏切。
_NEGATION_ZH: tuple[str, ...] = (
    "不得", "不出现", "不需要", "不要", "不使用", "不能", "禁止", "避免", "没有",
)
_NEGATION_LATIN = re.compile(
    r"(?<![0-9A-Za-z_])(?:no|without|avoid|never|not)(?![0-9A-Za-z_])", re.IGNORECASE)


def _first_position(text: str, word: str, needles: dict[str, str],
                    latin: dict[str, re.Pattern[str]]) -> int | None:
    """该词在文本里第一次出现的位置；没有 → None。"""
    positions: list[int] = []
    zh_index = text.find(needles[word])
    if zh_index >= 0:
        positions.append(zh_index)
    match = latin[word].search(text)
    if match is not None:
        positions.append(match.start())
    return min(positions) if positions else None


def _sentence_hit(sentence: str, dimension: CapabilityDimension) -> tuple[str, int] | None:
    """这一句里最先出现的那个命中词与它的**起始位置**；没有 → None。

    取最靠前的那一处而不是词表顺序：用户看到的是「让系统做决定的那个地方」，
    念一处已经过去的位置会让他对不上正文。位置要一并回给否定判定——「无X」那条
    规则看的是命中词紧邻前一个字（#177 补充裁定）。
    """
    needles, latin = _DIMENSION_NEEDLES[dimension.key]
    candidates = [
        (position, order, word)
        for order, word in enumerate(dimension.keywords)
        if (position := _first_position(sentence, word, needles, latin)) is not None
    ]
    # 成像语境门（2026-12-01 第二轮）：只筛「颗粒」这类泛词——命中词谈的是材质/空气时，
    # 句里通常没有画面/摄影/渲染这类词。按**候选**筛而不是整句跳过，同句的「胶片」等
    # 明确风格词仍能命中（「胶片颗粒」不会被误杀）。别的维度没有这类词，此处自然不生效。
    candidates = [
        (position, order, word)
        for position, order, word in candidates
        if word not in _IMAGING_CONTEXT_GATED_KEYWORDS or _has_imaging_context(sentence)
    ]
    if not candidates:
        return None
    position, _order, word = min(candidates)
    return word, position


def _is_negated(sentence: str, position: int) -> bool:
    """这一句是不是禁令（含否定词；首字或命中词紧邻前一字是「无」）。

    「无」有两条口径，二者并存、不冲突：

    - **句首为无**（#167）：整句是禁令；
    - **紧邻命中词为无**（#177 补充裁定，2026-11-05）：``无文字``／``无包装``／
      ``无logo``／``无招牌`` 这一处命中跳过。真实设计正文写成
      ``**行动事实**：无对白、无字幕`` 时整句没有任何否定词表里的词、也不以「无」开头，
      冒号又不再是句边界，缺这条规则会整类误切。

    **只认紧邻**：``无数标签``（数不清的标签）是肯定，``无任何标签`` 也不在这一条里—
    —放宽成「句里有『无』就否定」会把肯定诉求一起吞掉；要覆盖中间夹字的形态得先改规格。

    否定词出现在命中词**之后**也算——判的是整句的极性，不是词的位置（#167）。
    """
    body = sentence.strip()
    if body.startswith("无"):
        return True
    if position > 0 and body[position - 1] == "无":
        return True
    if any(word in body for word in _NEGATION_ZH):
        return True
    return _NEGATION_LATIN.search(body) is not None


def _dimension_hit(dimension: CapabilityDimension,
                   *texts: str) -> TextCapabilityHit | None:
    """按某一维度的词表扫多段文本，回**命中的词与所在句**；没有 → None。

    多段文本（设计正文 ＋ 该资产提示词）按顺序扫，取**最先出现的那个肯定命中**；文本内部
    再按句切分，跳过含否定词的句。句顺序即文本顺序，所以「最先出现」与「先命中的句」是
    同一件事——不会因为否定跳过一处就跳到词表里排得靠前的词上。

    三个维度共用这一份走法（#377）：否定按句判定、「无X」紧邻窄规则、双语词表都是既有
    裁定，风格与人物两行不该另写一套近似实现（两套迟早只改到一边）。
    """
    for text in texts:
        for sentence in _SENTENCE_BREAKS.split(str(text or "")):
            body = sentence.strip()
            if not body:
                continue
            hit = _sentence_hit(body, dimension)
            if hit is None:
                continue
            word, position = hit
            if _is_negated(body, position):
                continue
            return TextCapabilityHit(word=word, sentence=body)
    return None


def text_capability_hit(*texts: str) -> TextCapabilityHit | None:
    """文字维度（画面内文字／排版）的命中；终端要念命中的词与句。"""
    return _dimension_hit(next(row for row in CAPABILITY_TABLE if row.key == "text"), *texts)


def style_capability_hit(*texts: str) -> TextCapabilityHit | None:
    """风格维度（审美风格／胶片颗粒／风格板）的命中 → Krea 2（#377）。"""
    return _dimension_hit(next(row for row in CAPABILITY_TABLE if row.key == "style"), *texts)


def character_capability_hit(*texts: str) -> TextCapabilityHit | None:
    """人物维度（参考图／转身板／多视图）的命中 → Qwen（#377）。"""
    return _dimension_hit(
        next(row for row in CAPABILITY_TABLE if row.key == "character"), *texts)


def _auto_assignment(kind: str, texts: Sequence[str]) -> dict[str, str] | None:
    """按能力表判定；都不命中 → None（调用方回落配置默认）。

    判定顺序（#377 B；也就是 ``CAPABILITY_TABLE`` 的行序）：

    - **人物类豁免**：``kind`` 在 ``AUTO_ROUTING_EXEMPT_KINDS`` 里时只认人物强项——
      文字与风格规则一概不碰它（身份板上的校名、臂章文字过去会把整张板切到 MOSS）。
    - **文字 > 风格**：功能性 > 审美性（文字画错就废，风格偏了还能用）。人物类不参与。
    - 都不命中 → 配置默认。

    每一维度的命中复用同一份按句否定判定（``_dimension_hit``）：判据在新增维度上
    不另写一套。
    """
    def _record(model: str, hit: TextCapabilityHit) -> dict[str, str]:
        # evidence 存**来源句**而不只是那个词：词单独一行时「包装」既可能是需求
        # 也可能是禁令，只有整句能让用户当场判断这次切档有没有道理（#167）。
        return {"model": model, "source": SOURCE_AUTO,
                "keyword": hit.word, "evidence": hit.sentence}

    if kind in AUTO_ROUTING_EXEMPT_KINDS:
        hit = character_capability_hit(*texts)
        return _record(_dimension_model("character"), hit) if hit is not None else None

    hit = text_capability_hit(*texts)
    if hit is not None:
        return _record(_dimension_model("text"), hit)
    hit = style_capability_hit(*texts)
    if hit is not None:
        return _record(_dimension_model("style"), hit)
    return None


def assignment(kind: str, *, texts: Sequence[str], manual: str | None = None) -> dict[str, str]:
    """判定这张资产用哪个模型（手动 > 自动 > 配置默认），返回可写进条目的记录。

    ``manual`` 是人在素材循环里选过的模型；写错值要响（``sd3`` 这类拼错静默回落，
    等于「人以为改了、实际一直按旧模型出词」，且产物不报错）。

    人物类**只认人物强项**（#377）：身份板上的校名与臂章文字会命中「文字」，把整张板
    切到不擅长四格身份板的 MOSS——文字与风格规则因此一概不碰它，只有参考图／转身板／
    多视图命中时才切到 Qwen。什么都没命中仍走配置默认档，手动指定照旧优先。
    """
    if manual is not None:
        if manual not in IMAGE_MODEL_KEYS:
            raise ValueError(
                f"生图模型无效：{manual!r}（只认 {', '.join(IMAGE_MODEL_KEYS)}）")
        return {"model": manual, "source": SOURCE_MANUAL, "keyword": "", "evidence": ""}
    value = _auto_assignment(kind, texts)
    if value is not None:
        return value
    return {"model": image_model_for(kind), "source": SOURCE_CONFIG, "keyword": "", "evidence": ""}


def _validated(raw: Mapping[str, Any]) -> dict[str, str]:
    """校验并规范化一份判定（``{model, source, keyword, evidence}``）。

    **读写同一套校验**：写口不收坏值、读口不吞坏值。两边一紧一松就是同一份形状的两处
    口径——写进去一个不存在的来源，读的时候还会被伪装成「按配置默认」（静默，且看起来
    完全正常）。认不出的模型更坏：后续 AI 改词会按别家的纪律改它。

    ``evidence`` 缺省空串：issue #167 之前写进 state 的记录没有这个键，旧会话要照常续跑。
    """
    model = str(raw.get("model") or "")
    if model not in IMAGE_MODEL_KEYS:
        raise ValueError(
            f"资产条目的生图模型无效：{model!r}"
            f"（只认 {', '.join(IMAGE_MODEL_KEYS)}）")
    source = str(raw.get("source") or "")
    if source not in SOURCES:
        raise ValueError(
            f"资产条目的模型来源无效：{source!r}（只认 {', '.join(SOURCES)}）")
    return {
        "model": model, "source": source,
        "keyword": str(raw.get("keyword") or ""),
        "evidence": str(raw.get("evidence") or ""),
    }


def put_assignment(entry: dict[str, Any], value: Mapping[str, str]) -> None:
    """把判定写进资产条目（形状规范化成四键；坏值当场响，不留坏形状给读口）。"""
    entry[ENTRY_KEY] = _validated(value)


def assignment_of(entry: Mapping[str, Any]) -> dict[str, str] | None:
    """读条目里的判定；旧条目没有这个字段 → None（调用方回落到配置默认）。"""
    raw = entry.get(ENTRY_KEY)
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise ValueError(
            f"资产条目的 {ENTRY_KEY} 字段错形：{raw!r}"
            "（应为 {model, source, keyword, evidence} 对象）")
    return _validated(raw)


def model_of(entry: Mapping[str, Any]) -> str | None:
    """条目记录的模型键；旧条目没有记录 → None。"""
    value = assignment_of(entry)
    return value["model"] if value is not None else None


def manual_model_of(entry: Mapping[str, Any]) -> str | None:
    """条目里**人选的**模型；自动判定与配置默认都回 None（节点重跑据此保留人的选择）。"""
    value = assignment_of(entry)
    if value is not None and value["source"] == SOURCE_MANUAL:
        return value["model"]
    return None


# Krea 2 的草稿档警示（#378）。文案逐字取票面：Krea 官方把 Turbo 定位成探索档
# （「Use Turbo when you are exploring a visual direction … before moving to Krea 2
# Medium or Krea 2 Large for a more polished pass」），明列 Avoid「You need the most
# detailed or polished Krea 2 output」「final photorealistic production work」；本机只
# 部署了开源 Turbo，没有 Medium / Large，用户不看到这一句就会拿草稿档当终稿用。
# **只挂 krea2**：每张图都印一句风险提示，真正路由到 Krea 2 的那一次反而被淹在噪音里。
KREA2_DRAFT_WARNING = "（草稿档，终稿建议人工复核）"

# 「哪些档是草稿档、该印哪一句」的**唯一声明**（#374 复审 2026-12-01）：``described``
# 按模型查这张表，不在呈现口写 ``if model == "krea2"``——``image_config.LICENSE_NOTES``
# 的注释已经写明这种写法的失败形态：加第二档草稿档（或给 krea2 改名）时，警示会
# **静默**消失，而终端照样打印一行看着完全正常的判定理由，谁也不会去查为什么少了半句。
# 键必须落在 ``IMAGE_MODEL_KEYS`` 里（守卫见 ``tests/test_image_model_routing.py``）：
# 写错键名时查表永远查不到，表看起来还在、警示已经没了。
DRAFT_TIER_NOTES: Mapping[str, str] = {"krea2": KREA2_DRAFT_WARNING}


def described(value: Mapping[str, str]) -> str:
    """终端那一行的人话：「命中『包装』→ MOSS-Image（来源：…）」／「手动指定 → …」／
    「按配置默认 → …」。

    **唯一写源**：节点出词时打的那一行与素材循环菜单展示的是同一件事，两处各拼一遍
    就会各自漂（一处说命中、一处说手动）。坏形状越过 ``_validated`` 就响——不认识的来源
    若被伪装成「按配置默认」，终端会理直气壮地报一个错的理由。

    来源句只在**有证据**时追加：旧记录（issue #167 之前）没有这个字段，印一个空的
    「（来源：）」比不印更像 bug。

    路由到 Krea 2 时行末追加草稿档警示（#378）：与来源是 auto / manual 无关——警示说的
    是**这一档本身**是草稿档。放在行末、来源句之后：先给切档理由、再给风险，顺序与
    用户阅读「为什么是它 → 它有什么限制」一致。
    """
    checked = _validated(value)
    label = image_model_label(checked["model"])
    if checked["source"] == SOURCE_AUTO:
        text = f"命中『{checked['keyword']}』→ {label}"
    elif checked["source"] == SOURCE_MANUAL:
        text = f"手动指定 → {label}"
    else:
        text = f"按配置默认 → {label}"
    if checked["evidence"]:
        text += f"（来源：{checked['evidence']}）"
    # 草稿档警示按表查（见 ``DRAFT_TIER_NOTES``）：写 ``== "krea2"`` 的话，加第二档
    # 草稿档时这里会静默不再提示，而终端行看上去完全正常。
    note = DRAFT_TIER_NOTES.get(checked["model"])
    if note:
        text += note
    return text


__all__ = [
    "AUTO_ROUTING_EXEMPT_KINDS", "CAPABILITY_TABLE",
    "CHARACTER_CAPABILITY_KEYWORDS", "CapabilityDimension", "DRAFT_TIER_NOTES",
    "ENTRY_KEY", "KREA2_DRAFT_WARNING", "SOURCES",
    "SOURCE_AUTO", "SOURCE_CONFIG", "SOURCE_MANUAL",
    "STYLE_CAPABILITY_KEYWORDS",
    "TEXT_CAPABILITY_KEYWORDS", "TEXT_CAPABILITY_MODEL", "TextCapabilityHit",
    "assignment", "assignment_of", "character_capability_hit", "described",
    "manual_model_of", "model_of", "put_assignment", "style_capability_hit",
    "text_capability_hit",
]
