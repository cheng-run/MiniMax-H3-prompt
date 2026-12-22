"""角色 agent 装配：每个角色 = langchain.agents.create_agent（模型 + 角色 system prompt + 工具）。

**为什么用 create_agent 而不是 deepagents.create_deep_agent**：
deepagents 的 base stack 无条件注入文件系统/execute/task 等内建工具（`ls`、`write_file`、
`execute` 等）。对本项目"单次产出文本"的角色这是负资产——模型会去调 `write_file`/`ls`
而不是直接返回文本，导致空产出。create_agent 是同一 LangChain 栈、无默认工具、轻量；
deepagents 的"有界圆桌/讨论"子图已随三场圆桌下线删除（#435，ADR 0045 决定 3）。
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from langchain.agents import create_agent
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.language_models import BaseChatModel
from langchain_core.tools import tool

from .. import film_language, image_config, model_factory
from ..brief_parser import Brief, RefItem
from ..config import config
# 路线事实唯一住户（#455/#456）：参考资产工具按能力描述符 uses_refs 装配（#458）。
from ..route_capabilities import route_capabilities
from ..route_query import uses_reference_tools
from ..observability import record_agent_call, reporter
from ..tools.h3_validator import (
    ALIGN_TEMPLATES,
    EDGE_STABILITY_SENTENCE,
    format_issues,
    validate_prompt,
)
from ..tools.image_prompt_discipline import DEFAULT_IMAGE_MODEL, discipline_text
from ..tools.ref_metadata import format_ref_meta, to_tuple

PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"

# 要逐字符照抄的官方原文，按角色声明；由加载处注入该角色提示词文末（issue #35）。
#
# 为什么注入而不写进 .md：官方原文在**代码里**的唯一可写来源是 ``tools/h3_validator`` 的两个
# 常量（校验侧与两条写段模板都从那里取），角色 .md 里再抄一份就是又一处可写来源——改常量时
# 它不会跟着动，而返回值里两份都在场，谁也看不出哪份是旧的（本仓吃过「同一句原文 3 份硬拷贝」
# 的亏）。指针留在 .md 里，原文由这里送过去。
#
# 这是**搬位置，不是改内容**：改前那份 .md 的「I2VA / FL2VA / L2VA 首行」三条与「edge-stability
# 原句」那一条逐字写着同样的四段原文，注入块里的字与它们逐字节相同（块本身不改写常量，
# 见 ``_official_verbatim_block``；对照见 output/issue35-evidence/two_arm_check.log）。
#
# 白名单是显式的，与电影语言词表同一纪律：**不声明即拿不到**。写段那两条路径是代码拼的
# 请求（``segment_prompts`` 直接插值常量），审查/质检角色是拿校验器工具去判，都不写
# 逐字符原文。整片提示词工程师（原同表成员）于 #410 随整片出口一并删除。
# 逐镜写词工程师（#406）同样写最终 H3 正文：一镜一条三段式，对齐行与末句要逐字
# 照抄，同理进白名单——它不进白名单时拿到的是「凭记忆抄官方句」，漂一字就是坏片。
OFFICIAL_VERBATIM_ROLES = frozenset({"per_shot_writer"})

# 注入块的标题，也是角色 .md 里指针句认的字。**只有这一处定义**：块标题、指针句、测试三处
# 各写一遍就是又一个会各自漂移的字面量——本票正是来消这个的。测试会逐字比对 .md 里的指针，
# 所以改标题时漏改某份 .md 会报红，改 .md 而不改这里也会。
OFFICIAL_VERBATIM_MARKER = "【官方逐字符原文】"

# 15 个角色，覆盖电影制作 + AIGC 双流程
ROLE_KEYS = [
    "producer",
    "director",
    "screenwriter",
    "art_director",
    "character_designer",
    "background_designer",
    "prop_designer",
    "image_prompt_engineer",
    "frame_prompt_engineer",
    "storyboard",
    "cinematographer",
    # sound_designer / composer 已于 #409 随独立声音步下线删除（复审补齐半删面）：
    # 链面与 state 字段当时已摘，装配清单漏删——每会话还在白构建两个没人调的 agent。
    # 声音事实改由分场剧本取数进逐镜词（#408），配乐意图只进全片锁定。
    "reference_consistency",
    "feasibility_reviewer",
    # 整片提示词工程师（原 ``prompt_engineer``）于 #410 删除：逐镜写词工程师
    # （#406 / ADR 0045）是写最终 H3 正文的唯一落笔角色，排在质检之前。
    "per_shot_writer",
    "qa",
]

# 需要 h3_validator 校验工具的角色（审查/组装/质检）
TOOL_ROLES = {"feasibility_reviewer", "qa"}  # 原整片工程师随出口删除（#410）
# 需要参考资产工具的角色（ref 模式下）
REF_TOOL_ROLES = {
    "producer",
    "art_director",
    "character_designer",
    "background_designer",
    "prop_designer",
    "reference_consistency",
    "feasibility_reviewer",
    "qa",
}  # 原整片工程师随出口删除（#410）：ref 素材清单工具只剩既有角色


def _role_wordlist(role: str) -> str:
    """该角色文末要附的词表切片；不在任何白名单里返回空串。

    **两份真源、两个读取口**（#31 视频侧 / #33 生图侧）：视频半管 H3 正文的选词与写法，
    生图半管静态画面。一个角色只属于其中一侧——同一个键同时出现在两张白名单里时，
    这里按「先视频后生图」取第一份非空的，视频侧会**静默**赢，生图半那份永远送不出去。
    两张白名单因此不许相交，由 ``tests/test_film_language.py`` 钉住。
    """
    return film_language.video_slice(role) or film_language.image_slice(role)


def _official_verbatim_block(role: str) -> str:
    """该角色文末要附的「官方逐字符原文」块；不在 ``OFFICIAL_VERBATIM_ROLES`` 里返回空串。

    文本逐字取自 ``h3_validator`` 的常量——本函数**只做搬运，不改写**（与电影语言切片
    同一纪律），所以块里的每个字都能回常量比对。
    """
    if role not in OFFICIAL_VERBATIM_ROLES:
        return ""
    align_lines = "\n".join(
        f"- {variant}：`{line}`" for variant, line in ALIGN_TEMPLATES.items()
    )
    return (
        f"{OFFICIAL_VERBATIM_MARKER}（产出里必须逐字符出现，不得改写、翻译或换行）\n"
        "- 帧变体首行对齐指令（I2VA 由程序在首行注入，模型**不要自行写**对齐行、"
        "也不要在正文里解释变体；T2VA 禁止出现对齐行。保留原文只为对齐程序口径，"
        "`N`=最终镜头号）：\n"
        f"{align_lines}\n"
        "- 每个镜头块的**最后一句**（多镜段里每块各加一次，由模型逐字符写出）：\n"
        f"`{EDGE_STABILITY_SENTENCE}`"
    )


# 资产图提示词工程师的角色键。它的 system prompt 按生图模型分支（issue #87），所以
# 装配后另有一组键 ``image_prompt_engineer:<模型>``（见 ``image_prompt_agent_key``）。
IMAGE_PROMPT_ROLE = "image_prompt_engineer"


def image_prompt_agent_key(model: str) -> str:
    """资产图提示词工程师按模型装配后的 agents 键。

    为什么键里带模型而不另开一个字典：``agents`` 是节点唯一的注入面（``make_nodes`` 只接它），
    多开一条通道就得改每一个节点工厂的签名。键的形式只在 ``build_role_agents`` 与
    取用它的节点两处出现，统一从这里派生，不各写一份。
    """
    if model not in image_config.IMAGE_MODEL_KEYS:
        raise ValueError(
            f"生图模型无效：{model!r}"
            f"（只认 {', '.join(image_config.IMAGE_MODEL_KEYS)}）")
    return f"{IMAGE_PROMPT_ROLE}:{model}"


def _image_discipline_block(role: str, image_model: str | None) -> str:
    """该角色文末要附的生图纪律块；只有资产图提示词工程师拿得到（issue #87）。

    **为什么按模型取**：同一段系统提示词里写两套相反的写法（中文／英文、写不写负面），
    模型只会挑一套——分支必须发生在装配处，不能靠公共段里「如果……则……」的条件句。
    ``image_model`` 为空时取历史默认档（Z-Image）：本票之前只有这一档，不带参数的
    调用点（AI 改词等）行为因此不变。
    """
    if role != IMAGE_PROMPT_ROLE:
        return ""
    model = image_model or DEFAULT_IMAGE_MODEL
    # 压盖语（#139，2026-11-02）：公共段写着「正文语言／默认不写负向」，而各档的纪律
    # 说的是各自的相反面（Qwen／MOSS 英文、MOSS 要负面标签）。issue #148 起公共段不再
    # 无条件写死中文，压盖语也从「正文中文」改成「正文语言」——它指向的是变量本身，
    # 不是某一个值。关键帧路径在**请求**里带了这句（``graph/nodes.py`` 的
    # ``_frame_discipline_block``），资产图路径走系统提示词，之前没有——32 条已落盘
    # 资产条目 100% 中文、moss 档 negative 全空，就是它没生效的现场。那句「以本节为准」
    # 只有排在公共段**之后**才是真话。
    from ..generation import IMAGE_FAMILY_LABELS  # noqa: PLC0415 - 避免入口期拉起生成栈
    family = IMAGE_FAMILY_LABELS.get(model, model)
    # 末尾补一个换行：拼进系统提示词后与下一块（词表）之间留一个空行——纪律块原先在
    # 角色 .md 末尾时，靠的是 .md 自带的收尾换行，搬出来后必须显式补上，否则
    # 「…元标签。」与词表标题会粘在一起（改动前的排版因此逐字保留）。
    return (
        f"以下为 {family} 的写词纪律；"
        "与角色提示词里「正文语言／默认不写负向」等通用条款冲突时，以本节为准。\n\n"
        f"{discipline_text(model)}\n")


def load_role_prompt(role: str, *, image_model: str | None = None) -> str:
    """读角色提示词；命中的角色在文末附上生图纪律块（#87）、电影语言词表切片（#31／#33）
    与官方原文块（#35）。

    三种附加都发生在**加载处**而不是各份 .md 里：它们都是逐字读入的纯文本，抄进角色 .md
    就等于同一份内容有 N 份硬拷贝（本仓吃过「同一句官方原文 3 份硬拷贝」的亏）。
    哪些角色拿哪几节词表由 ``film_language.VIDEO_SLICES`` / ``IMAGE_SLICES`` 声明，
    不声明的角色拿到空串——分段规划师尤其不能拿到（段尾钩子要留作锚帧语义校验的
    可判定对照物），关键帧生图提示词工程师只能拿生图半（静态图不写运镜）。
    哪些角色拿官方原文块由 ``OFFICIAL_VERBATIM_ROLES`` 声明（issue #35）。

    纪律块排在**词表之后**、原文块之前（issue #87 复核）：共用生图词表的「四条硬约束」
    写的是通用条款（正文语言按出图档、默认不输出负向），各档纪律说的是自己的那一面；
    块里那句「与另一档的差别以本节为准」只有在**后出现**时才是真话——排在词表之前等于
    让通用条款把模型条款盖掉。词表本身只在**有意**变更时改（issue #148 把「正文中文」
    改成「正文语言按出图档」是一次显式决定，两条路线的系统提示词同时变，基哈希一并更新，
    见 ``tests/test_base_prompt_bytes.py``）。

    ``{{QUALITY_CRITERIA}}`` 也在加载处替换（#402）：判据清单供导演阐述使用
    （创意圆桌的第二消费方已随子图删除，#435），抄进 ``director.md`` 就是第二份口径；与 #312 的写段纪律同一形态——
    .md 只留占位符，文本住 ``quality_criteria.py``。
    """
    prompt = (PROMPTS_DIR / f"{role}.md").read_text(encoding="utf-8")
    if "{{QUALITY_CRITERIA}}" in prompt:
        from ..quality_criteria import render_checklist

        prompt = prompt.replace("{{QUALITY_CRITERIA}}", render_checklist())
    wordlist = _role_wordlist(role)
    discipline = _image_discipline_block(role, image_model)
    # 原文块排在最后：角色 .md 里的指针写的是「见文末【官方逐字符原文】」
    verbatim = _official_verbatim_block(role)
    # 空块不加空行：不声明词表/原文/纪律的角色，提示词逐字与改动前一致
    return "\n".join(
        part for part in (prompt, wordlist, discipline, verbatim) if part)


def _make_tools(refs: list[RefItem], mode: str, duration: float, variant: str, role: str) -> list:
    tools: list = []
    ref_meta = to_tuple(refs)
    # 纯字符串装配口（签名不变，无 director_mode）：现拼只读 Brief 查能力表；
    # 旧判据是「ref 或帧变体元组」——director + I2VA/FL2VA 经此口仍应装工具，
    # 而合法路线是否装仍由描述符 uses_refs 决定（#464 复审恢复基线矩阵等价）。
    cap = route_capabilities(Brief(mode=mode, variant=variant))

    if role in REF_TOOL_ROLES and uses_reference_tools(cap, variant) and refs:

        @tool
        def list_reference_assets() -> str:
            """列出当前任务的参考资产（<Picture N> 映射）。ref/帧变体模式使用。"""
            return format_ref_meta(refs)

        tools.append(list_reference_assets)

    if role in TOOL_ROLES:
        run_mode = mode

        @tool
        def validate_h3_prompt(prompt: str, mode: str = "") -> str:
            """校验一段 H3 提示词是否符合官方格式，返回问题清单。mode 为 'ref' 或 'base'（留空取当前任务模式）。"""
            issues = validate_prompt(
                prompt, mode=mode or run_mode, duration=duration, variant=variant, ref_meta=ref_meta
            )
            return format_issues(issues)

        tools.append(validate_h3_prompt)

    return tools


def build_role_agents(
    model: BaseChatModel,
    refs: list[RefItem],
    mode: str,
    duration: float,
    variant: str,
) -> dict[str, object]:
    """构建各角色 agent。返回 ``{role_key: agent}``，外加资产图提示词工程师的按模型变体。

    资产图提示词工程师一个人跑**三种资产**（人物／道具／场景），每档的生图模型可以不同，
    而 system prompt 里的纪律块正是按模型写的——所以它按模型各装一个 agent，键是
    ``image_prompt_engineer:<模型>``（issue #87）。其余角色仍是一角色一个。

    **没有裸的 ``image_prompt_engineer`` 键**：它的 system prompt 必须绑一个模型才有
    意义，留一个「默认档」别名就是给后来者一条静默回落的路——取错档不报错、只是按另一
    家的写法出词。要它就按模型取（``nodes._image_prompt_agent`` 缺键即响）。

    ``name`` 仍是 ``role_image_prompt_engineer``：模型不是角色，成本表与进度事件按角色
    归集，不该因为换了模型就多出几行。
    """
    agents: dict[str, object] = {}
    for role in ROLE_KEYS:
        if role == IMAGE_PROMPT_ROLE:
            continue  # 按模型分支构建，见下
        tools = _make_tools(refs, mode, duration, variant, role)
        agents[role] = create_agent(
            model=model,
            system_prompt=load_role_prompt(role),
            tools=tools or None,
            name=f"role_{role}",
        )
    for model_key in image_config.IMAGE_MODEL_KEYS:
        # ``_make_tools`` 对资产图提示词工程师返回空表（它不在任何工具白名单里），
        # 这里显式传 None 与上面 ``tools or None`` 同形。
        agents[image_prompt_agent_key(model_key)] = create_agent(
            model=model,
            system_prompt=load_role_prompt(IMAGE_PROMPT_ROLE, image_model=model_key),
            tools=None,
            name=f"role_{IMAGE_PROMPT_ROLE}",
        )
    return agents


def _content_to_text(content: object) -> str:
    """把模型返回的 content（str 或 blocks 列表，如 DeepSeek 带 thinking）提取成纯文本。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict):
                if block.get("type") == "text":
                    parts.append(block.get("text", ""))
                elif isinstance(block.get("text"), str):
                    parts.append(block["text"])
            elif isinstance(block, str):
                parts.append(block)
        return "\n".join(p for p in parts if p)
    return str(content)


# 「还在等」事件的节流间隔。它**不是超时**（别并进 model_factory 的超时常量区）：
# 流式下一个大请求能吐上千块，逐块上报会把事件总线和终端刷爆；而用户需要的只是
# 「它还活着」的节奏感。10 秒一次与首字节线的量级一致（issue #59 实测健康块间
# gap 最大 0.62 秒，所以 10 秒没消息本身就是强信号）。#62 按这个节奏渲染。
_WAIT_PROGRESS_INTERVAL_SECONDS = 10.0


class FirstByteHandler(BaseCallbackHandler):
    """记录「首字节到了」并按节流上报生成进度（issue #61）。

    为什么靠回调、不看返回值：流式下每个 token 到达就是「服务端在干活」的唯一
    活体信号，而 invoke 的返回值要等整段结束才有。也不重构既有的「取最后一个
    非空 AI 消息」逻辑——那段约定有大量既有用例依赖（spec #59 决定 6）。

    事件契约（#62 照着渲染，字段定死）：
    - first_byte: {type, role, state, elapsed}
    - generating: {type, role, state, elapsed, chunks, bytes}
      ``chunks`` 是块数；``bytes`` 是这些块的 **UTF-8 字节数**，不是字符数
      （复审实测 ``"你好世界"`` 4 个字符 = 12 字节）。渲染层按 kB 展示，单位必须
      真是字节，否则进度里的「kB」是假的。
    - stuck / retrying 由外层 ``run_agent`` 发（判定与动作都在那里）：
      stuck 带 ``elapsed`` 与刚失败的 ``attempt``；retrying 带 ``attempt``（即将
      发起的尝试序号）、``retry``（重试序号，1 起）与 ``remaining_budget``。
    ``elapsed`` 一律是「从本次调用开始到此刻的秒数」。
    """

    def __init__(self, role: str) -> None:
        self.role = role
        self._started_at = time.monotonic()
        # 读模块常量而不是写成默认参数：默认参数在 import 时就固定了，
        # 测试 monkeypatch 常量会失效（守卫会变成永不为红）。原先还有个
        # ``interval`` 形参，全仓无调用方——留着它等于给测试开一条绕过常量
        # 的私路，删掉。
        self._interval = _WAIT_PROGRESS_INTERVAL_SECONDS
        self._last_progress_at = self._started_at
        self.first_byte_at: float | None = None
        self.chunks = 0
        # 累计的是 UTF-8 字节数：流式块是 str，``len`` 只数码点，中文一块 3 字节
        # 会算成 1（实测「你好世界」4 字符 = 12 字节）。字段名与渲染层的 kB
        # 都按字节说话，口径必须一致。
        self.bytes = 0

    def seconds_since_start(self) -> float:
        return time.monotonic() - self._started_at

    def seconds_since_first_byte(self) -> float:
        if self.first_byte_at is None:
            return 0.0
        return time.monotonic() - self.first_byte_at

    # 签名对齐 langchain 的 ``LLMManagerMixin.on_llm_new_token``：至少要有
    # keyword-only 的 ``chunk``，否则父类调用约定一变就静默不触发（首字节信号消失）。
    def on_llm_new_token(self, token: object, *, chunk: object = None,
                         run_id: object = None, parent_run_id: object = None,
                         tags: object = None, **kwargs: object) -> None:
        now = time.monotonic()
        if self.first_byte_at is None:
            self.first_byte_at = now
            reporter.emit({
                "type": "agent_wait", "role": self.role, "state": "first_byte",
                "elapsed": now - self._started_at,
            })
        self.chunks += 1
        # UTF-8 字节数，不是 ``len(token)``（那数码点：中文一字 1、字节却是 3）。
        # 父类签名允许 list 形态的 token；这里只把 str 计入（list 是「一批片段」，
        # 计数本来就是启发式），也避免对 list 调 .encode 直接崩。
        piece = token if isinstance(token, str) else ""
        self.bytes += len(piece.encode("utf-8"))
        if now - self._last_progress_at >= self._interval:
            self._last_progress_at = now
            reporter.emit({
                "type": "agent_wait", "role": self.role, "state": "generating",
                "elapsed": now - self._started_at,
                "chunks": self.chunks, "bytes": self.bytes,
            })


def _is_timeout_error(exc: BaseException) -> bool:
    """异常是不是「超时」——httpx 与 openai 内嵌的 httpx2 两代都要咬得住。

    **不能** ``isinstance(exc, httpx.ReadTimeout)``：openai 自带的 http 栈是
    vendored 的 ``httpx2``。实测（openai 3.0.0 + langchain-openai 1.5.0）：
    - 首字节前卡住 → ``openai.APITimeoutError``；
    - 流到一半卡住 → ``httpx2.ReadTimeout``，它对 ``httpx.ReadTimeout``、
      内建 ``TimeoutError``、``APITimeoutError`` **全是 False**；
    - 两代栈唯一的交集是 MRO 里名为 ``TimeoutException`` 的基类，故按类名判。
      这样将来 openai 切回真 httpx 也不会静默漏判（漏判＝卡住不再止损）。
    """
    try:
        from openai import APITimeoutError
    except ImportError:  # pragma: no cover - openai 是硬依赖，留作防御
        _api_timeout_error = None
    else:
        _api_timeout_error = APITimeoutError
    if _api_timeout_error is not None and isinstance(exc, _api_timeout_error):
        return True
    return any(cls.__name__ == "TimeoutException" for cls in type(exc).__mro__)


# 被服务端内容审核拦截后重试时追加的提示。为什么带一句「更克制」而不是原样重发：
# 同输入重采样未必换掉触发点（模型往往沿同一思路写），一句话把措辞往安全区带，
# 又不改变设计信息与输出格式（issue #65 实测：MiniMax 1027 拦的是**产出**）。
_SENSITIVE_NUDGE = (
    "\n\n（上一次产出被服务端内容审核拦截了。请保持原有设计信息与输出格式，换一种更克制"
    "的措辞重新输出，避免任何可能触发内容审核的描写。）"
)


def _is_sensitive_output_error(exc: BaseException) -> bool:
    """异常是不是服务端内容审核拦截（MiniMax 1027 / ``output new_sensitive``）。

    为什么单独判：它不是超时、也不是本地契约错误。langchain-openai 把流里的 SSE
    error 事件重抛成 ``APIError("output new_sensitive (1027)")``，``body`` 里带着
    原始 error 映射；不同 SDK 版本对 body 的保留程度不同，所以结构化字段优先、
    展示串兜底。**不认裸的 "1027"**：那会把任何消息里恰好带这串数字的异常当成
    审核拦截，重试错方向。
    """
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        if str(body.get("code")) == "1027":
            return True
        if "new_sensitive" in str(body.get("message", "")):
            return True
    return "new_sensitive" in str(exc)


def _sensitive_failure(role: str, *, attempts: int) -> RuntimeError:
    """审核拦截用尽重试后的报错：说清「服务端拦了产出」，别伪装成超时或校验失败。"""
    return RuntimeError(
        f"{role} 调用失败：网关 {_gateway_name()} 连续 {attempts} 次以内容审核拦截了产出"
        "（MiniMax 1027 / output new_sensitive）。"
        "\n这不是超时，也不是本地网络问题：模型已经生成了内容，被服务端的安全过滤拦下，"
        "每次拦截都换过一次更克制的措辞重试。"
        "\n下一步：重跑一次（换采样可能通过）；若反复被拦，把剧情／人物外观／服化道描述里"
        "的敏感措辞改克制些，或换一个模型。"
    )


def _gateway_name() -> str:
    """报错文案里的网关名：优先 base_url 的 host，取不到退回 provider。

    为什么从配置派生：原文案写死 ``"DashScope"``，用户换过网关后它仍把排查方向
    指向 DashScope（spec #59 user story 15）。host 比 provider 更能指认实际节点
    （换端点正是本票的重试机制），所以 host 优先。
    """
    settings = config.primary_model
    if settings.base_url:
        host = urlparse(settings.base_url).hostname
        if host:
            return host
    return settings.provider or "未知网关"


def _call_failure(
    role: str,
    *,
    phase: str,
    elapsed: float,
    attempts: int,
    remaining: float,
) -> RuntimeError:
    """构造「这次调用为什么失败、下一步怎么办」的中文错误——**唯一一份**文案。

    两个分支共用同一段结尾：同一句话只写一处，否则改一处漏一处（本仓「同一契约
    不许两处口径」的老毛病）。网关名与所有数字都从配置/常量派生（issue #61）：
    常量一改文案跟着改，测试以 monkeypatch 常量来验这条接线。
    """
    gateway = _gateway_name()
    read_timeout = model_factory._LLM_READ_TIMEOUT_SECONDS
    budget = model_factory._LLM_CALL_BUDGET_SECONDS
    max_attempts = model_factory._LLM_MAX_ATTEMPTS
    if phase == "midstream":
        head = (
            f"{role} 调用失败：网关 {gateway} 已返回首字节、流了 {elapsed:.1f} 秒后断流。"
            f"\n首字节之后断流不自动重试——已经流了一半，重来一遍是纯浪费（已试 {attempts} 次）。"
        )
    else:
        # 两个「卡住」分支的前两句逐字相同，只写这一处再拼各自的尾句：复审抓到
        # 它们被复制成两份，改一处漏一处就是又一份会各自漂移的文案。拼出来与
        # 拆前逐字节一致（``stuck_head`` 以句号结尾，尾句自带 ``\n``）。
        stuck_head = (
            f"{role} 调用失败：网关 {gateway} 连续 {attempts} 次在 {read_timeout:.0f} 秒内"
            f"没有返回首字节（判定卡住），最后一次等了 {elapsed:.1f} 秒。"
        )
        if attempts >= max_attempts:
            head = stuck_head + f"\n已到尝试次数上限（{max_attempts} 次），不再重试。"
        else:
            head = (
                stuck_head
                + f"\n本次调用的 {budget:.0f} 秒预算只剩 {max(remaining, 0.0):.0f} 秒，"
                f"不够再等一次首字节线，不再重试。"
            )
    return RuntimeError(
        head
        + "\n这通常是网关节点卡住或请求被挂起，不是本地网络问题。"
        + "\n下一步：稍后重试；若反复卡在同一节点，换一个 base_url 节点或检查网关状态。"
    )


def _retry_allowed(attempt_no: int, remaining: float) -> bool:
    """还能不能再发一次：**次数上限与剩余预算两道界**（与调用本身同源）。

    只看预算的话，1200 ÷ 30 = 40 次，最坏延迟仍不可接受；只看次数的话，每次都可能
    耗满读超时，同样没有硬顶（ADR 0015）。重试还要求剩余预算**撑得起一次首字节线**
    ——连 30 秒都等不起的剩余预算没有意义。

    抽成一个函数是因为它有三处消费者（``run_agent`` 的卡住分支、审核拦截分支与
    直调入口）。抄三份就是三处会各自漂移的口径：改上限时漏一处，那条路径会**静默**
    多重试或少重试（本仓「同一契约不许两处口径」）。
    """
    return (
        attempt_no < model_factory._LLM_MAX_ATTEMPTS
        and remaining >= model_factory._LLM_READ_TIMEOUT_SECONDS
    )


def _emit_retrying(role: str, attempt_no: int, remaining: float) -> None:
    """发一条 ``retrying`` 事件（issue #62 的字段契约）。

    **派生只在这一处**：``attempt``＝即将发起的尝试序号（已试次数 + 1）、
    ``retry``＝重试序号（1 起）＝``attempt - 1``。它原先在「卡住重试」与「审核拦截
    重试」两处各写一份，改口径时漏一处就会静默错位（复审 T2，本仓「同一契约不许
    两处口径」）。调用方必须先过 ``_retry_allowed``——本函数只负责发事件，不判能不能重试。
    """
    reporter.emit({
        "type": "agent_wait", "role": role, "state": "retrying",
        "attempt": attempt_no + 1,
        "retry": attempt_no,
        "remaining_budget": max(0.0, remaining),
    })


def _emit_stuck_then_maybe_retry(
    role: str, *, elapsed: float, attempt_no: int, remaining: float,
) -> bool:
    """发 ``stuck``，够条件再发 ``retrying`` 并返回 True（调用方继续下一轮）。

    事件字段是 issue #62 定死的契约：``stuck.attempt``＝刚失败的尝试序号；
    ``retrying`` 的三个字段由 ``_emit_retrying`` 统一派生（复审 T2）。
    """
    reporter.emit({
        "type": "agent_wait", "role": role, "state": "stuck",
        "elapsed": elapsed, "attempt": attempt_no,
    })
    if not _retry_allowed(attempt_no, remaining):
        return False
    _emit_retrying(role, attempt_no, remaining)
    return True


@dataclass(frozen=True)
class DirectCallResult:
    """一次直调的结果（issue #67 / ADR 0019）：**不抛异常、不返回 None**。

    为什么要一个结果对象而不是继续返回 ``None``：静默降级的根源就是调用方分不清
    「调失败了」与「调成功了但内容空」，于是只能一律回退且一句话不说。病因与尝试
    次数必须能随结果一起回到调用方手里，由**调用方**决定回退（拆段回退机械拆分、
    写段保持原词）——回退本身是对的，静默才是错的（ADR 0019）。
    """

    ok: bool
    # 成功时的原始响应对象：调用方还要用它取 ``.content`` 与 ``usage_metadata``，
    # 入口不替它做归一化（各调用点的取文本口径不相同，见 #70）。
    response: object | None = None
    # 失败时面向用户的一段话（含网关、尝试次数、下一步）；成功时为 None。
    error: str | None = None
    # 真正发起过几次调用（含首次）。调用方拿它打印「已试 N 次」。
    attempts: int = 1
    duration: float = 0.0
    # 失败原因是不是「超时（卡住/断流）」（issue #71）。读图客户端据此决定要不要回退
    # 非流式：卡住说明网关根本没在干活，回退只会把 900 秒白等藏回去；不支持流式才是
    # 那条路要治的病。**不从错误文案反推**——那等于让调用方解析人话。
    timed_out: bool = False
    # HTTP 状态码（异常带的话）。有些 4xx 是**入口/鉴权配错**，换非流式打的还是同一个
    # URL，回退纯属再花一次配额把同一个错重演一遍（2026-10-24 实测：视觉 base_url 多打
    # 一个 1，先被报成「网关可能不支持流式」）。调用方要能分开这两种病因，所以状态码
    # 随结果回来，而不是让调用方去 ``error`` 人话里正则反推。
    # openai 的 APIStatusError 带 status_code；非 HTTP 异常没有，保持 None。
    status_code: int | None = None

    @property
    def text(self) -> str:
        """成功时的纯文本；失败时空串。

        取法与各直调调用点改动前**逐字相同**（``str(getattr(resp, "content", resp))``）：
        这是同一个「取最终文本」约定，别在这里另立一套归一口径。
        """
        if self.response is None:
            return ""
        return str(getattr(self.response, "content", self.response))


def run_direct_call(llm, request: object, *, role: str) -> DirectCallResult:
    """包装**一次直接模型调用**（``llm.invoke``），接上与 ``run_agent`` 同一份看门狗。

    ``request`` 通常是一条字符串请求，但圆桌传的是 ``BaseChatModel`` 的消息列表
    （issue #67 之后新增的消费者，复审 S1）——入口只负责透传，不改形、不猜类型。

    判据与 ``run_agent`` 逐条同源（ADR 0015/#61），不另立第二套：

    - **首字节前**超时 → 判卡住 → 可重试（重试新建连接会触发 DNS 重解析，实测换到过
      另一个网关节点，被卡住的那次重试确实救回来过）；
    - **首字节后**超时 → 不重试，直接给带病因的失败结果；
    - 尝试上限 ``_LLM_MAX_ATTEMPTS`` 与调用预算 ``_LLM_CALL_BUDGET_SECONDS`` 并列成
      两道界，且重试还要求剩余预算撑得起一次首字节线；
    - 其他异常 → 不重试、不抛出，原样把病因放进结果（调用方据此报人话或回退）。

    事件契约与角色调用**同形**（``agent_start`` / ``agent_wait`` 的 first_byte、
    generating、stuck、retrying / ``agent_done``），所以既有的 ``TextProgress`` 与
    ``LiveProgress`` 不用改就能渲染它（issue #62 把事件与渲染分开的那笔投资）。

    token 记账走 ``record_agent_call``：直调路径此前整个在成本表外，统一入口后顺带
    进账（ADR 0019「后果」第一条，成本数字上升属预期变化）。
    """
    reporter.emit({"type": "agent_start", "role": role})
    started = time.monotonic()
    deadline = started + model_factory._LLM_CALL_BUDGET_SECONDS
    attempt_no = 0
    while True:
        attempt_no += 1
        # 每次尝试都换一个 handler：stuck/midstream 的 ``elapsed`` 都以本次尝试为起点计时，
        # 与 run_agent 相同（跨尝试累计的耗时由结果对象的 duration 承担）。
        handler = FirstByteHandler(role)
        try:
            response = llm.invoke(request, config={"callbacks": [handler]})
        except Exception as exc:  # noqa: BLE001 - 失败的判定在这里分派，交出结果而不是异常
            now = time.monotonic()
            if not _is_timeout_error(exc):
                return DirectCallResult(
                    ok=False,
                    error=(
                        f"{role} 调用失败：{type(exc).__name__}: {exc}"
                        "\n这不是超时（看门狗只管「卡住」），原样重发大概率同样失败，故不重试。"
                    ),
                    attempts=attempt_no,
                    duration=now - started,
                    status_code=getattr(exc, "status_code", None),
                )
            if handler.first_byte_at is not None:
                return DirectCallResult(
                    ok=False,
                    error=str(_call_failure(
                        role,
                        phase="midstream",
                        elapsed=handler.seconds_since_first_byte(),
                        attempts=attempt_no,
                        remaining=deadline - now,
                    )),
                    attempts=attempt_no,
                    duration=now - started,
                    timed_out=True,
                )
            elapsed = handler.seconds_since_start()
            remaining = deadline - now
            if _emit_stuck_then_maybe_retry(
                role, elapsed=elapsed, attempt_no=attempt_no, remaining=remaining
            ):
                continue
            return DirectCallResult(
                ok=False,
                error=str(_call_failure(
                    role,
                    phase="stuck",
                    elapsed=elapsed,
                    attempts=attempt_no,
                    remaining=remaining,
                )),
                attempts=attempt_no,
                duration=time.monotonic() - started,
                timed_out=True,
            )
        out = str(getattr(response, "content", response))
        duration = time.monotonic() - started
        # 与 run_agent 同一条记账口：token 计量 + agent_done（duration 含全部重试）。
        record_agent_call(role, [response], out, duration)
        return DirectCallResult(
            ok=True, response=response, attempts=attempt_no, duration=duration)


def run_agent(agent: Any, message: str, retry_empty: bool = True) -> str:
    """invoke 一个角色 agent，返回最终回答的纯文本。

    判据分派（issue #61，三种病走三条路）：
    - **首字节前**超时 → 判**卡住** → 可重试。重试会新建连接、触发 DNS 重解析，
      实测换到过另一个网关节点（``101.132.45.96`` → ``139.196.165.158``），
      被卡住的那次重试确实救回来过，所以别照搬「卡住不重试」；
    - **首字节后**超时 → 不重试，直接报错（已流了一半，重来是纯浪费）；
    - **空产出** → 走既有的 ``retry_empty`` 递归重试，判据独立（它是内容病），
      但并入同一份预算；
    - 其他异常 → 原样上抛（``raise``，不改类型）。

    ``agent_done.duration`` 报「从本函数开始到出结果」的总耗时（含全部超时重试），
    不是最后一次尝试的耗时——US5 问的是「这次调用总共花了多久」。

    预算与次数的分工：``_LLM_CALL_BUDGET_SECONDS`` 是墙钟硬顶（含全部重试），
    ``_LLM_MAX_ATTEMPTS`` 是次数硬顶。重试还要求**剩余预算撑得起一次首字节线**
    ——连 30 秒都等不起的剩余预算没有意义。并行节点里每个角色各调一次本函数，
    各算各的 deadline，天然互不牵连（不引入模块级共享状态）。
    """
    role = getattr(agent, "name", "agent")
    # 「开始」每**次产出**只发一次：挪到重试循环之外（issue #62 裁定 1）。发在
    # ``_run_agent_inner`` 里时，每次超时重试都会再打一行「正在处理……」，既看不出
    # 这是第几次（重试已有专属的 retrying 事件），又刷屏；超时重试路径上 agent_done
    # 本来只在成功时发一次，一举一收才对称。空产出重试同样不再重发——那是同一次产出
    # 内部的补一次（注意：那条路径上 agent_done 会发两次，属既有行为，#62 未动）。
    reporter.emit({"type": "agent_start", "role": role})
    started = time.monotonic()
    deadline = started + model_factory._LLM_CALL_BUDGET_SECONDS
    attempt_no = 0
    # 每次真正 invoke 都把 handler 放进来，外层靠 handlers[-1] 判断「首字节到没到」。
    # 空产出重试会递归再 invoke 一次，所以它必须是列表而不是单个对象。
    handlers: list[FirstByteHandler] = []
    while True:
        attempt_no += 1
        handlers.clear()
        try:
            return _run_agent_inner(
                agent, message, retry_empty=retry_empty,
                role=role, deadline=deadline, handlers=handlers,
                started=started,
            )
        except Exception as exc:
            if _is_sensitive_output_error(exc):
                # 审核拦截与超时共用同一份「尝试次数 + 墙钟预算」：它也是「这一次产出
                # 没拿到」，多来一轮的代价与首字节线同量级；但重试时**要改请求**——
                # 同输入重采样未必换掉触发点，所以追加一句「换更克制的措辞」。
                remaining = deadline - time.monotonic()
                if _retry_allowed(attempt_no, remaining):
                    # 与卡住重试共用同一处字段派生（复审 T2）：两处各写一份，
                    # 改 attempt/retry 口径时漏一处就是静默错位。
                    _emit_retrying(role, attempt_no, remaining)
                    if _SENSITIVE_NUDGE not in message:
                        message += _SENSITIVE_NUDGE
                    continue
                raise _sensitive_failure(role, attempts=attempt_no) from exc
            if not _is_timeout_error(exc):
                raise
            handler = handlers[-1] if handlers else None
            if handler is not None and handler.first_byte_at is not None:
                # 首字节到了才算「流了一半」；空产出重试里断掉的那次同样按此判。
                raise _call_failure(
                    role,
                    phase="midstream",
                    elapsed=handler.seconds_since_first_byte(),
                    attempts=attempt_no,
                    remaining=deadline - time.monotonic(),
                ) from exc
            elapsed = handler.seconds_since_start() if handler else time.monotonic() - started
            # attempt/retry 的语义与「次数 + 预算」两道界都住在
            # ``_emit_stuck_then_maybe_retry``（与直调入口共用同一份判据）。
            remaining = deadline - time.monotonic()
            if _emit_stuck_then_maybe_retry(
                role, elapsed=elapsed, attempt_no=attempt_no, remaining=remaining
            ):
                continue
            raise _call_failure(
                role,
                phase="stuck",
                elapsed=elapsed,
                attempts=attempt_no,
                remaining=remaining,
            ) from exc


def _run_agent_inner(
    agent: Any,
    message: str,
    retry_empty: bool = True,
    *,
    role: str,
    deadline: float,
    handlers: list[FirstByteHandler],
    started: float,
) -> str:
    """一次 LLM 调用本体；run_agent 的超时与预算层包裹在它外面。

    取文本逻辑原封不动搬自改动前：优先取「最后一个有非空文本的 AI 消息」，
    空产出且 retry_empty=True 时追加一句提示重试一次。空产出重试**也吃同一份
    预算**：``deadline`` 到了就不再来一轮（否则内容病能把调用预算撑穿）。

    ``started`` 是 ``run_agent`` 的起点（monotonic），**不是**本次尝试的起点：
    US5 要的「这次调用总共花了多久」含全部超时重试，每次尝试各自计时会让重试
    过的调用只报最后一次的耗时（复审实测）。空产出重试递归时把它原样传下去，
    于是内层那次 done 报的也是「从 run_agent 开始到现在」。
    """
    handler = FirstByteHandler(role)
    handlers.append(handler)
    result = agent.invoke(
        {"messages": [{"role": "user", "content": message}]},
        config={"callbacks": [handler]},
    )
    msgs = result.get("messages", [])

    out = ""
    for m in reversed(msgs):
        if getattr(m, "type", "") == "ai":
            txt = _content_to_text(m.content)
            if txt.strip():
                out = txt
                break
    if not out:
        for m in reversed(msgs):  # 兜底：任意最后一条非空消息
            txt = _content_to_text(m.content)
            if txt.strip():
                out = txt
                break
    if not out and retry_empty and time.monotonic() < deadline:
        out = _run_agent_inner(
            agent,
            f"{message}\n\n（你上一条回复是空的，请直接给出内容，不要空谈。）",
            retry_empty=False,
            role=role,
            deadline=deadline,
            handlers=handlers,
            started=started,
        )
    # duration 是「从 run_agent 开始到此刻」的总耗时（含已发生的超时重试），
    # token 计量口径不动（仍按本次返回的消息取 usage）。
    record_agent_call(role, msgs, out, time.monotonic() - started)
    return out
