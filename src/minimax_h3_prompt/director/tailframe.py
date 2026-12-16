"""导演台尾帧变换提示词（issue #107）：三段式图生图提示词、触发集合、确定性检查。

**为什么它是第三种提示词产物**（CONTEXT.md「尾帧变换提示词」）：段提示词写的是**视频**
（壁纸一样从这一帧演到下一帧），首帧提示词是**文生图**，而这一份是**图生图**——输入是
本段起点画面（引导段＝上一段终点图，缺失时回退上一段视频末帧；切镜段＝本段首帧），
输出是「怎样把它变成本段终点画面」。终点画面不在
包里（设计 §3.1）：打包时上一段还没跑，图不存在，所以它只能由用户拿这份词现生成、
在导演台 UI 里逐段挂。混成文生图提示词，生成出来的图与成片不同源，接缝跳变会被下一段
的段间引导直接继承下去。

**触发集合从给图契约现算，不手抄字面量**：需要终点画面的段，正是「必填给图清单在
**任意模式**下都含终点画面」的那几类——``camera_same`` / ``camera_cut`` / ``ending``。
``opening`` 在 ``fl2v`` 下终点画面只是**可选**、``continue`` 一个图都不给，故都不触发。
另抄一份 ``("camera_same", "camera_cut", "ending")`` 会与 ``frames.give_images_for``
各自漂：段类型规则一改，这里就静默失效（本仓「规则在、接线不在」的老病）。

**三段式由代码拼、正文由 LLM 写**：段头是结构契约，模型的服从性不参与——它只写三段
正文，段头由 ``normalize_tailframe_output`` 按常量重排重贴；缺段由校验器点名。这与
``director/prompts.py`` 的「注记由组装器注入」是同一条纪律。

**纪律只在警告级**：裁定见 ADR 0018——把生图纪律做成 error 闸门会被合法写法误伤。
结构性缺陷（缺段、清单转述正文）才是 error，它触发**有界重写**（同段提示词），
重写预算用尽在**生产面停步报错、不交回原文**（#430：尾帧词不合格停在尾帧词步，
不再照常交回）——纪律级只有告警那条通道仍不阻断（``validate_tailframe_prompt``
 的 warning 定级不变）。

**按段账与重出（#431）**：尾帧词审批卡（#430）选修订只记了裁定、没有重出作业——
用户在卡上写了意见却永远等不到新词，卡片只会再挂一张审同一份旧词。本票按
``director/firstframe.py`` 的按段台账同形补一份尾帧账（``tailframe-revisions.json`` ＋
``tailframe-rounds.jsonl``）：意见按段号隔离、只开画面级（档名从 ``user_revisions.LAYER_FRAME``
派生，不抄第二份字面量）；重出走 ``redo_tailframe_prompt`` 单段口（基线＝盘上现词的
三段正文随请求下发，保留他段＝只动本段文件），不走批量口 ``write_tailframe_prompts``
（它逐段无条件覆盖、且不带意见注入面）。主流 fl2v 起点描述仍取已批帧词文本
（``start_frame_description`` 显参），本票不新开读图口。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

# 跨模块取这几个名字都是**刻意的复用**，不是抄近路：
# - ``_locked_hit`` 是「条目是不是正文原文片段」的唯一谓词（字面互为子串）。这里
#   重写一份判据，两处就会对「转述算不算命中」各执一词（本仓「同一契约不许两处口径」）。
# - ``_direct_write`` 是直调的唯一出口（看门狗 + 失败当场打印，ADR 0019 / issue #70）；
#   另写一遍就是第二套等待体验。
# - ``check_image_prompt`` 是生图纪律的唯一检查器（ADR 0018）；``edit_discipline_text``
#   是**图生图编辑**那一份纪律的读取口。它与文生图纪律同模型、不同任务：2026-10-31
#   实跑事故证明两份不能混用（文生图那份要求写完整画面、20 句，进了编辑请求就会让
#   模型把参考图当草稿重画），所以不能像旧注释说的那样「纪律只许一套」。
from ..asset_proofread import _locked_hit
from ..film_language import TAILFRAME_CONSUMER, tailframe_slice
from ..image_config import load_frame_image_model
from ..segment_prompts import MAX_SEGMENT_ATTEMPTS, _direct_write
from ..tools.h3_validator import ValidationIssue
from ..tools.image_prompt_discipline import check_image_prompt, edit_discipline_text
from ..tools.reference_auditor import describe_image
from ..user_revisions import LAYER_FRAME
from .frame_meta import (
    frame_meta_path,
    merge_frame_meta,
    read_frame_meta,
    sha256_file,
    sha256_text,
)
from .frames import (
    IMAGE_END,
    SEGMENT_TYPES,
    DirectorPlan,
    DirectorSegment,
    give_images_for,
    is_guided,
    segment_type_label,
)
# 段文件路径的唯一来源（`director/prompts.py`）：运镜与终点构图只住在那儿，
# 在这里再拼一次 `"segment-%02d.md"` 就会在改名时静默读不到（本仓「同一契约
# 不许两处口径」）。`prompts.py` 不 import 本模块，循环依赖不成立。
from .prompts import segment_path
# 产物目录名只取常量（复审 H1）：尾帧文档与末帧图必须和段表/段文件落在同一个
# ``GENxxx/director/``，硬写一份字面量会在常量改动时静默写到别处。
from .planning import DIRECTOR_DIRNAME

PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"
_INSTRUCTION_NAME = "tailframe_writer_director.md"

# 直调路径在事件与成本表里的角色名：**必须**与写段角色分开（ADR 0019）——尾帧提示词
# 是图生图那条钱的出口，混进写段就分不清钱花在「写视频词」还是「生成终点画面」上。
DIRECTOR_TAILFRAME_WRITER_ROLE = "role_director_tailframe_writer"

# 三段式的段头。``### `` 前缀跟的是**产品**里的既有形态：资产提示词产物的锁死清单就是
# 三级标题（``generation.py:1109``），尾帧文档是同一类给人复制粘贴的产物，不该另造格式。
# 段头名只住这里：请求里下发、归一里重贴、校验里比对，三处全部现取（``tailframe_sections``），
# 重抄一份字面量就会在改名时静默失效（「永不为红＝没有」）。
SECTION_PREFIX = "### "
TRANSFORM_HEAD = f"{SECTION_PREFIX}变换指令"
PRESERVE_HEAD = f"{SECTION_PREFIX}保留项声明"
LOCKED_HEAD = f"{SECTION_PREFIX}锁死清单"

# 请求里的四块注记（只给模型看，不进产物）。读者不同，故与产物段头分开。
_START_READING_HEAD = "【起点画面读图结果】"
_SECTION_REQUIREMENT_HEAD = "【三段式段头】"
_SEGMENT_PROMPT_HEAD = "【本段视频提示词（运镜与终点构图）】"
_IDENTITY_HEAD = "【人物设计基线（身份以此为准）】"
_STATIC_BRANCH_HEAD = "【静态分支（本段机位不动，终点是姿态/状态变化）】"

# 读图指令：编辑模型要区分「会随镜头移动出画的近景」与「不随镜头移动的固定背景」——
# 前者不能进保留项，否则「人物走到街角」与「车还停在身后」会互相打架（2026-10-31
# 实跑事故）。默认读图指令面向角色一致性，问不到机位会改变哪些可见性。
_START_READING_INSTRUCTION = (
    "这张图是一段 AI 视频某一段的第一帧（也就是它的起点画面），之后要由视觉模型"
    "改写成该段的终点画面。终点画面必须有「走了多远」的距离感，所以读图要把"
    "可用来判断位移的锚点读出来。\n"
    "请只描述图里真实可见的内容，并分成四类：\n"
    "1) 主体：人数、朝向、姿态、服装颜色与款式、标志物；\n"
    "2) 起点地标：画面里可用来判断「走了多远」的东西（车辆、店面、路牌、柱子），"
    "说出它与人物或画面边缘的**可见关系**（在身后、在左前方、被谁挡住），不要给距离数字；\n"
    "3) 脚下地面：人物脚下的地面线、路缘、斑马线或停止线；\n"
    "4) 固定背景：远处建筑、招牌、光源方向与色温、地面材质等不随镜头移动改变的事实。\n"
    "用中文输出 4-6 句，不写心理活动与剧情。"
)

# 静态分支的读图指令（#150）：机位不动、终点只是姿态/状态变化时，问「走了多远」
# 会让读图把一个静物描述成路程（起了车、走了几步），写词模型照着写就编出位移。
# 所以静态段改问「现在什么样、能变成什么样」＋一个具名关系。
_STATIC_READING_INSTRUCTION = (
    "这张图是一段 AI 视频某一段的第一帧（也就是它的起点画面），之后要由视觉模型"
    "改写成该段的终点画面。这一段**机位不动**，终点只是主体的姿态/状态发生变化，"
    "所以读图要把「现在什么样、哪些状态能变」读出来。\n"
    "请只描述图里真实可见的内容，并分成四类：\n"
    "1) 主体：人数、朝向、站姿/坐姿、手臂与头部的位置、服装颜色与款式、标志物；\n"
    "2) 可变化的状态：手在做什么、面向哪里、手里或身上有什么、哪些东西开着或关着；\n"
    "3) 与主体的可见关系：脚下与地面/停止线/柜台的关系、正前方或旁侧的一个具名地标"
    "（门、柜台、路牌、柱子），不要给「几步」「几米」这类距离数字；\n"
    "4) 固定背景：远处建筑、招牌、光源方向与色温、地面材质等这一段不会变的事实。\n"
    "用中文输出 4-6 句，不写心理活动与剧情。"
)


def _reading_instruction(static: bool) -> str:
    """按「机位动没动」选读图指令：静态段问姿态/状态，运镜段问位移锚点（#150）。"""
    return _STATIC_READING_INSTRUCTION if static else _START_READING_INSTRUCTION

# 尾帧文档的落点：``GENxxx/director/tailframe-NN.md``（1 起，与 ``segment-NN.md`` 同目录）。
# 编号跟**段号**而不是第几个产物：用户是拿「第 3 段的终点画面」去挂导演台的，重编号会挂错槽。
TAILFRAME_FILENAME = "tailframe-{position:02d}.md"
# 一段缓存末帧的导出图：``GENxxx/director/frame-KK-last.png``（``KK`` 是**被取帧的那一段**，
# 即下一段的起点画面）。名字原先只写在 ``ui.wizard_tailframe.write_director_tailframe`` 里，
# 级联重跑（#106）要按同一个名字删，照抄一份就是两处会各自漂的口径（本条即为此抽出）。
LAST_FRAME_FILENAME = "frame-{segment:02d}-last.png"


def tailframe_segment_types(mode: str) -> tuple[str, ...]:
    """该模式下需要终点画面的段类型：**该模式的**必填给图清单里含终点画面。

    现算而不是常量快照：给图契约（``frames.give_images_for``）是唯一真源，这里只在它上面
    加一层筛选。调用时求值，改契约的用例才咬得住（测试用 monkeypatch 把 ``continue``
    改成要终点画面，断言触发集合跟着变）。

    为什么要 ``mode``（2026-10-30 用户裁定）：i2v 段内不要终点画面，触发集合随模式变空。
    原先按「所有可规划模式都含终点画面」筛选，是假设终点画面与模式无关——i2v 证伪了它。
    """
    return tuple(
        segment_type for segment_type in SEGMENT_TYPES
        if IMAGE_END in give_images_for(segment_type, mode)
    )


def needs_tailframe(segment_type: str, mode: str) -> bool:
    """该段类型在该模式下要不要终点画面；未知类型**报错**（同 ``frames.is_guided`` 的口径）。

    ``mode`` 不给默认值：默认值会让漏传的调用点在 i2v 下按别的模式判，静默多写一份
    用户拿不到对应图片的尾帧词（本仓「规则在、接线不在」的老形态）。
    """
    is_guided(segment_type)
    return segment_type in tailframe_segment_types(mode)


def tailframe_sections() -> tuple[str, str, str]:
    """三段式的段头与**出站顺序**（现取常量，便于变异检验改头即改口）。"""
    return (TRANSFORM_HEAD, PRESERVE_HEAD, LOCKED_HEAD)


def load_instruction() -> str:
    """尾帧变换的写作指令（角色提示词唯一一份，不按模式分节——这是图生图，与模式无关）。"""
    return (PROMPTS_DIR / _INSTRUCTION_NAME).read_text(encoding="utf-8")


def tailframe_path(session_dir: str | Path, position: int) -> Path:
    """第 ``position`` 段（1 起）的尾帧文档路径。"""
    return Path(session_dir) / DIRECTOR_DIRNAME / TAILFRAME_FILENAME.format(position=position)


def tailframe_meta_path(session_dir: str | Path, position: int) -> Path:
    """第 ``position`` 段尾帧词的 sidecar（模型 provenance，与正文同名）。"""
    return frame_meta_path(tailframe_path(session_dir, position))


def last_frame_png_path(session_dir: str | Path, segment: int) -> Path:
    """第 ``segment`` 段（1 起）缓存**末帧**的导出图路径。

    它是下一段的起点画面（设计 §3.3），所以这张图的编号是「被取帧的那一段」而不是
    「要用它的那一段」——级联重跑按同一编号删（#106），编号口径必须只有一个来源。
    """
    return Path(session_dir) / DIRECTOR_DIRNAME / LAST_FRAME_FILENAME.format(segment=segment)


# ---------------------------------------------------------------------------
# 请求 → 归一 → 校验（纯函数）
# ---------------------------------------------------------------------------

def _resolve_model(model: str | None) -> str:
    """本档生图模型：调用方没指定就**现读**配置（``config/image.yaml`` 的 ``frame:``）。

    为什么不在签名里写默认值：默认参数在 import 时求值，用户改了配置也不会生效
    （``image_config`` 的读取口就是为这个才坚持调用时取盘）。尾帧变换提示词与关键帧
    出自同一台本地生图模型，口径必须同一档——关键帧换成 Qwen 后，尾帧词还按
    Z-Image 的中文短句写就是「两份产物两个口径」。
    """
    return model or load_frame_image_model()


def _model_line(model: str) -> str:
    """请求里「本次按哪一档出词」的一行（#150 AC2）。

    角色声明、保留句句式与正文语言都按这一档的编辑纪律取。不说，模型会按角色提示词
    里举过的另一档写法出词——产物挂着 Qwen 的牌子、正文却是 Z-Image 的中文短句。
    """
    from ..generation import IMAGE_FAMILY_LABELS

    return (f"本次尾帧按 {IMAGE_FAMILY_LABELS[model]}（{model}）档出词："
            "角色声明、保留句句式与正文语言都取这一档的**图生图编辑**纪律"
            "（下面「编辑纪律」一节），不要混入别的档的写法。")


def _segment_kind_line(segment: DirectorSegment) -> str:
    """本段是硬切段还是引导段（#150 AC2）：写词起点不同，不说模型会写反。"""
    if is_guided(segment.type):
        return (f"本段是引导段（{segment_type_label(segment.type)}）："
                "起点就是上一段终点，从请求给的起点画面接上，不另起场景、不换地点。")
    return ("本段是硬切段（运镜·切镜）：起点在别处，不与上一段画面衔接；"
            "参考图是本段首帧，按这个新起点写，不承接上一段的构图与人物位置。")


def build_tailframe_request(segment: DirectorSegment, *, mode: str,
                            start_image: str | Path | None,
                            start_frame_description: str,
                            segment_prompt: str | None = None,
                            identity_baseline: str | None = None,
                            model: str | None = None) -> str:
    """组装一次图生图写作请求（入参全部显式，不依赖 state——issue #26 的教训）。

    起点画面的内容由**视觉模型读图**给出（``describe_image`` 是读图唯一口），写词模型
    拿到的是一段可复述的事实文本：让它凭空想「上一段结束时画面里有什么」，保留项声明
    就会写成设计稿而不是这张图上真有的东西。

    ``segment_prompt`` 是**本段视频提示词**（``director/segment-NN.md``）：运镜怎么走、
    终点构图长什么样，只住在那份文本里。只给 ``end_hook``（一句中文终点状态）时，
    写词模型算不出「运镜之后」的取景，只能把起点画面铺开再贴一句终点——2026-10-31
    实跑事故就是这么来的。传 None 只用于还没写段文件的批量演示路径。

    ``identity_baseline`` 是**人物设计基线**（``stage_state.character_design``）：
    读图结果给的是「参考图里现在长什么样」，而上游视频每段都会漂一点；身份（脸、发型、
    胡须、墨镜/帽子、制服配饰）必须回到设计文件，否则读图会把已漂移的墨镜、胡子当成
    事实写进保留项，逐段放大（2026-10-31 实跑：第 3 段起戴墨镜、第 4 段长胡子，
    而设计写明「干净无胡须」「不戴帽子、墨镜或口罩」）。

    ``mode`` 是**触发判据的一部分**（i2v 下运镜/收尾段不要终点画面，2026-10-30 用户裁定），
    所以它必填：默认值会让「忘了传」在 i2v 会话上静默按别的模式产词。
    """
    model = _resolve_model(model)
    if not needs_tailframe(segment.type, mode):
        raise ValueError(
            f"第 {segment.index} 段类型 {segment.type!r}（{segment_type_label(segment.type)}）"
            f"在 {mode} 下不需要终点画面：尾帧变换只对运镜段与收尾定格段产出"
            f"（触发集合：{'/'.join(tailframe_segment_types(mode)) or '空'}）")
    heads = "\n".join(tailframe_sections())
    # 视频词只取运镜与终点构图：不写明用途，模型会把声音、时间码、连续运动过程
    # 一起抄进静态图提示词（角色提示词也禁，但请求里点名更不容易被忽略）。
    video_block = ""
    if segment_prompt is not None and str(segment_prompt).strip():
        video_block = (
            f"\n{_SEGMENT_PROMPT_HEAD}\n"
            "（这是本段**视频**提示词：只取运镜方向与终点构图；不写声音、脚步声、"
            "时间码、连续运动过程，也不要照抄视频语言。）\n"
            f"{str(segment_prompt).strip()}\n"
        )
    identity_block = ""
    if identity_baseline is not None and str(identity_baseline).strip():
        identity_block = (
            f"\n{_IDENTITY_HEAD}\n"
            "（身份以此为准：读图结果里的脸、发色发型、胡须、眼镜/帽子、制服与配饰与"
            "这里冲突时，以这里为准，并在变换指令或保留句里写纠正（如「面部无遮挡、"
            "干净无胡须、不戴墨镜/帽子」）。读图只取姿态、背景与光线。）\n"
            f"{str(identity_baseline).strip()}\n"
        )
    # 静态分支说明必须进请求：真源切片默认要求 A→B 位移，不点明这一段是静的，
    # 模型会照着切片把一张静物词写成人物走了十米（#150）。
    static = is_static_segment(
        segment_prompt=segment_prompt, end_hook=segment.end_hook)
    static_block = ""
    if static:
        static_block = (
            f"\n{_STATIC_BRANCH_HEAD}\n"
            "（本段视频词里读不出运镜、落定画面是姿态/状态变化：终点是静态的，"
            "**不要编 A→B 位移**。只写两样：**可见状态变化**（转身、抬头、"
            "坐下、伸手、开合）＋**一个具名关系**（终点与一个具名地标的可见关系："
            "脚下 / 正前方 / 旁侧）。）\n"
        )
    return (
        f"{load_instruction()}\n\n"
        "---\n"
        f"本段编号：Segment {segment.index}\n"
        f"段类型：{segment_type_label(segment.type)}\n"
        f"{_model_line(model)}\n"
        f"{_segment_kind_line(segment)}\n"
        f"本段剧情概述（中文，仅供你理解剧情，不得写进提示词）：{segment.summary}\n"
        f"本段落定的画面（终点画面必须落到这个状态）：{segment.end_hook}\n"
        f"起点画面（参考图，本段起点；终点画面由它变换而来）："
        f"{start_image if start_image else '已批帧词文本'}（#430 主流口：以帧词文本为准，不读图）\n"
        f"\n{_START_READING_HEAD}\n{str(start_frame_description).strip()}\n"
        f"{identity_block}"
        f"{video_block}"
        f"{static_block}"
        f"\n{_SECTION_REQUIREMENT_HEAD}（逐字照抄、顺序不变）：\n{heads}\n"
        # 真源切片必须排在模型纪律**之前**：纪律块里那句「与另一档的差别以本节为准」
        # 只有后出现时才是真话（agents.load_role_prompt 的拼接纪律，#119）。
        # 顺序：角色指令 → 真源切片 → 模型纪律 → 段头契约。
        f"\n{tailframe_slice(TAILFRAME_CONSUMER)}\n"
        f"\n{edit_discipline_text(model)}\n"
    )


def split_tailframe_sections(text: str) -> dict[str, str]:
    """按段头切三段；只收**行首整行**等于段头的那几行（产物形态，不做模糊归一）。

    段头缺失时不编内容：返回的字典就少那几个键，由 ``validate_tailframe_prompt`` 点名。
    """
    raw = str(text or "")
    found: list[tuple[int, int, str]] = []
    for head in tailframe_sections():
        match = re.search(rf"^{re.escape(head)}\s*$", raw, re.MULTILINE)
        if match:
            found.append((match.start(), match.end(), head))
    found.sort()
    sections: dict[str, str] = {}
    for position, (_, end, head) in enumerate(found):
        stop = found[position + 1][0] if position + 1 < len(found) else len(raw)
        sections[head] = raw[end:stop].strip()
    return sections


def normalize_tailframe_output(text: str) -> str:
    """LLM 产出 → 自包含的三段式文档：按常量重排、重贴段头、丢掉段外杂话。

    与 ``director/prompts.normalize_segment_output`` 同一条纪律：模型只提供正文，段头与
    顺序由代码保证。一段都没解析出来时**原样交回**（不拼假段），让校验器把缺段点名。
    """
    raw = str(text or "").strip()
    sections = split_tailframe_sections(raw)
    if not sections:
        return raw
    blocks = [f"{head}\n{sections[head]}".rstrip()
              for head in tailframe_sections() if head in sections]
    return "\n\n".join(blocks).strip()


# 参考图绑定：结果必须写明「来自输入图」。不绑定的话，编辑模型会把参考图当草稿
# 重画一遍——2026-10-31 实跑的产出整篇没有一处指向参考图，人物与陈设全漂了。
# 正则收中英两套常见写法，宁可漏报也不把合法措辞判死（漏报由角色提示词兜底）。
_REFERENCE_HINT = re.compile(
    r"input image|input sketch|reference image|reference photo|source image|"
    r"from the input|as in the input|"
    r"输入图|参考图|原图|以这张图|这张图为参考",
    re.IGNORECASE,
)

# 终点机位：运镜段的终点画面必须写镜头停在哪。只警告不拦产出——模型可能用
# "The final composition shows ..." 这类措辞，启发式判死会误伤合法写法。
_CAMERA_HINT = re.compile(
    r"\bcamera\b|\bframing\b|\bview\b|\bshot\b|机位|镜头|取景|构图",
    re.IGNORECASE,
)

# A→B 位移：起点地标现在在哪（A 锚点）＋ 终点与一个具名地标的**可见关系**（B）。
# 只有终点机位、没有位移时，人物会看起来原地踏步（2026-10-31 实跑：第 3 段起
# 「camera now at ...」写得对，但画面像没走动）。两类各命中一处才算写了位移。
_DISPLACEMENT_FROM = re.compile(
    r"behind|out of frame|no longer|left behind|gone|vanished|past\b|"
    # #150：L4-07 点名允许「被谁挡住」作为起点锚点。blocked by 与中文「被…挡住」
    # 都要收——否则合法写法会被重写成「身后」，把遮挡关系改掉。
    r"blocked by|occluded by|obscured by|hidden behind|"
    r"身后|出画|已经过去|离开画面|消失|挡住|遮挡|遮住|被[^。\n]{0,12}挡",
    re.IGNORECASE,
)

# 姿态/状态变化词（#150）：静态分支的判据与校验都用这一份。
# 只收**看得见的身体/物体状态**（转身、起身、抬手、开合、放下），不收情绪、动机与
# 剧情——那些本来就不许进终点画面。判定「本段是不是静态」时它用在 ``end_hook`` 上：
# 规划者写的落定画面是「他转过身去」这类状态，才是静态收束；「镜头推到门口」不是。
_STATE_CHANGE = re.compile(
    r"\bturn(?:s|ed|ing)?\b|\bpivot(?:s|ed|ing)?\b|\bkneel(?:s|ed|ing)?\b|"
    r"\bsit(?:s|ting)?\b|\bris(?:e|es|ing|n) up\b|\braise(?:s|d|ing)?\b|"
    r"\blower(?:s|ed|ing)?\b|\blift(?:s|ed|ing)?\b|\blean(?:s|ed|ing)?\b|"
    r"\breach(?:es|ed|ing)?\b|\bopen(?:s|ed|ing)?\b|\bclos(?:e|es|ed|ing)\b|"
    r"\bbend(?:s|ing)?\b|\bcrouch(?:es|ed|ing)?\b|\bnod(?:s|ded|ding)?\b|"
    r"\bwave(?:s|d|ing)?\b|\bset(?:s|ting)? down\b|\bput(?:s|ting)? down\b|"
    r"\bpick(?:s|ed|ing)? up\b|\bhand(?:s|ed|ing)? over\b|"
    r"转身|转过身|回头|抬头|低头|转头|起身|站起|站定|坐下|蹲下|跪下|"
    r"伸手|举起|抬起|放下|合上|打开|关上|握住|松开|递出|摘下|戴上|"
    r"靠在|倚着|停住|停下|停在|面向|背对|侧身|看向|望向|闭眼|睁眼|交叉双臂",
    re.IGNORECASE,
)

# 2026-11-01 换判据（#123 Q5 / L4-07）：`steps?` / `paces?` / `strides?` / `meters?` /
# `yards?` 与中文「几步 / 几米 / 不远 / 米处」从 TO 里**删掉**。它们是步态词与长度单位，
# 量的不是「起点地标现在在哪」——实测四份存量尾帧里 `tailframe-03` 正是靠 `mid-stride`
# 过闸的，而全文没有一处看得见的位移关系。新口径只收「具名地标 + 一个可见关系」：
# 脚下 / 停止线 / 正前方 / 前景 / 与人物或画面边缘的左右关系。
# 仍然宁可漏报也不把合法措辞判死（漏报由角色提示词兜底，见 ADR 0018 的同一口径）。
_DISPLACEMENT_TO = re.compile(
    # 关系词本身（自带宾语，或锚在人物脚下／前景上）
    r"ahead|foreground|near distance|directly in front|in front of|"
    r"beside|next to|alongside|against the|beyond the|past the|at the edge of|"
    r"under (?:his|her|their|the)|at (?:his|her|their) feet|beneath|below|"
    # 具名地标 + 一个关系（只出现地标名不算：那正是旧判据量错的地方）
    r"(?:at|on|before|past|beyond|beside|near|by)\s+the\s+"
    r"(?:stop(?:ping)? line|crosswalk|traffic (?:light|signal)|street sign|"
    r"street corner|intersection|curb)"
    r"|(?:停止线|斑马线|红绿灯|信号灯|路牌|街角|路口|路缘|店门|招牌)"
    r"(?:前|后|旁|边|处|上|下|内侧|外侧|左侧|右侧)"
    # 中文方位关系
    r"|前方|正前方|面前|身前|旁边|左侧|右侧|边缘|脚下|前景",
    re.IGNORECASE,
)

# 角色声明是**必写句**（L4-01），但它本身就是负向表述（NOT / 不是）。生图纪律的负向
# 检查是为产品正文写的（不写「不要动」这类指令），把这句必写的话判成违规，只会让
# 每一份 Z-Image 尾帧词都带一条假警告。检查前先剥掉这句，其余照判——不改共享检查器
# （它还要判资产图与关键帧，那里没有这句）。
_ROLE_DECLARATION = re.compile(
    r"This is an IMAGE EDIT, NOT A REGENERATION\.?|"
    r"这是对输入图的编辑，不是重新生成。?",
    re.IGNORECASE,
)

# 「机位动不动」按 L4-04 由**写词模型自己读运镜句判**；下面两个正则只是校验器拿
# 请求里的段词做一次**回退复核**，不是第二套判定口径。误判不该拦产出，所以只告警。
#
# 为什么需要复核：机位在动时保留项要求「背景相对位置保持原样」，等于给模型两个互斥
# 目标——机位一动，背景相对位置必然变（2026-10-31 实跑：段词是 the camera tracks
# backward，保留项却写 unchanged in their established spatial relationships）。
_CAMERA_MOVE_HINT = re.compile(
    r"\b(?:track(?:s|ing)?|pan(?:s|ning)?|doll(?:y|ies|ying)|crane(?:s|ing)?|"
    r"zoom(?:s|ing)?|orbit(?:s|ing)?|truck(?:s|ing)?|push(?:es|ing)? in|"
    r"pull(?:s|ing)? (?:back|out)|camera (?:moves?|travels?|follows?|rises?|"
    r"falls?|circles?|sweeps?|rotates?))\b|"
    r"推镜|拉镜|摇镜|移镜|跟拍|升降|运镜|镜头(?:推进|拉远|横移|上摇|下摇|环绕|跟随)",
    re.IGNORECASE,
)


def is_static_segment(*, segment_prompt: str | None, end_hook: str | None) -> bool:
    """本段是否走**静态分支**（#150）：视频词里读不出运镜，且落定画面是姿态/状态变化。

    两个条件缺一不可：少了「无运镜」，运镜段的终点图会被写成静物；少了「状态变化」，
    把一张真的需要位移的画面（人走到街角）放行成静物词。段词缺失时按**在动**处理
    ——与角色提示词「判不出来按在动」同一口径，宁可要求位移，不静默降级。
    """
    if not segment_prompt or not str(segment_prompt).strip():
        return False
    if _CAMERA_MOVE_HINT.search(str(segment_prompt)):
        return False
    return bool(_STATE_CHANGE.search(str(end_hook or "")))


# 只认「背景相对位置不变」这一类句式，不认毯式句「保持输入图原样」——后者正是
# L4-09 要求的写法，机位在动时也合法（约束的是「描述得越具体越容易漂」）。
_BACKGROUND_FROZEN = re.compile(
    r"unchanged in (?:their|its) (?:established |original )?spatial relationships?"
    r"|(?:相对位置|空间关系)[^。\n]{0,30}?(?:保持|不变|原样|一致)"
    r"|(?:保持|保留)[^。\n]{0,30}?(?:相对位置|空间关系)[^。\n]{0,20}?(?:不变|原样)",
    re.IGNORECASE,
)


def _locked_entries(section: str) -> tuple[str, ...]:
    """锁死清单小节 → 条目元组。只认列表行（``- x`` / ``* x`` / ``• x``）。"""
    entries: list[str] = []
    for line in str(section).splitlines():
        matched = re.match(r"^[-*•]\s*(.+)$", line.strip())
        if matched and matched.group(1).strip():
            entries.append(matched.group(1).strip())
    return tuple(entries)


def validate_tailframe_prompt(text: str, *,
                              model: str | None = None,
                              segment_prompt: str | None = None,
                              end_hook: str | None = None
                              ) -> list[ValidationIssue]:
    """三段式尾帧提示词的确定性检查（票面 AC1/AC3）。

    两类结论分开定级：

    1. **结构性**（error）：缺段 / 空段 / 清单为空 / 清单条目不是正文原文片段。
       最后一条是 ADR 0016 的不变式——条目是**判据**，转述了就读图校对永远不命中，
       报告照写「干净」（静默失效），所以它必须能触发重写。
    2. **内容质量**（warning，ADR 0018）：只写看得见的事实、一律正向陈述等，由
       ``check_image_prompt`` 按档现判；违规不阻断产出，用户看得到即可。

    ``segment_prompt`` 是本段**视频**提示词（可选）：给了才做「机位在动却要求背景
    相对位置不变」的回退复核。机位动没动按 L4-04 由写词模型自己判，这里只用运镜词
    做一次启发式复核；误判不该拦产出，所以那条是 warning。

    ``end_hook`` 是本段落定画面：与 ``segment_prompt`` 一起判定**静态分支**（#150）。
    静态段（机位不动 + 落定是姿态/状态变化）改收「可见状态变化 + 一个具名关系」，
    不再逼 A→B 位移——强行要求起点地标出画，会让一张静物词写成人物走了十米。

    判据方向与 ``asset_proofread._locked_hit`` 同一口径：条目与正文**字面互为子串**即算
    命中（同一谓词，不写第二套）；正文取变换指令与保留项声明两节，**不含清单自己**——
    拿整篇去比，条目当然在自己里，判据恒真。
    """
    model = _resolve_model(model)
    static = is_static_segment(
        segment_prompt=segment_prompt, end_hook=end_hook)
    body = str(text or "").strip()
    if not body:
        return [ValidationIssue(
            "error", "TAILFRAME_EMPTY",
            "尾帧变换提示词为空：用户拿不到任何可执行的图生图指令")]

    sections = split_tailframe_sections(body)
    issues: list[ValidationIssue] = []

    missing = [head for head in tailframe_sections() if head not in sections]
    if missing:
        issues.append(ValidationIssue(
            "error", "TAILFRAME_SECTION_MISSING",
            f"缺三段式段头：{'、'.join(missing)}"
            f"（应为 {' → '.join(tailframe_sections())}，缺一段这份文档就不完整）"))

    empty = [head for head in tailframe_sections()
             if head in sections and not sections[head].strip()]
    if empty:
        issues.append(ValidationIssue(
            "error", "TAILFRAME_SECTION_EMPTY",
            f"三段式小节为空：{'、'.join(empty)}——段头在、内容没写"))

    transform = sections.get(TRANSFORM_HEAD, "").strip()
    if transform:
        # 绑定参考图是**结构性**缺陷：不绑定，这份词就是文生图提示词，产物换了个
        # 任务（2026-10-31 事故）。必须触发有界重写，不能只告警。
        if not _REFERENCE_HINT.search(transform):
            issues.append(ValidationIssue(
                "error", "TAILFRAME_NO_REFERENCE",
                "变换指令没有绑定参考图：要写明结果来自输入图（如 "
                "「from the input image」/「以这张输入图为参考」）——不绑定，"
                "模型会把参考图当草稿重画，人物与陈设全部漂移"))
        # 终点机位只警告：合法写法可能不含这几个词，启发式不能拦产出（ADR 0018）。
        # 静态分支不查：机位本来就不动，要求「镜头停在哪」会把静物词逼成运镜词。
        if not static and not _CAMERA_HINT.search(transform):
            issues.append(ValidationIssue(
                "warning", "TAILFRAME_NO_CAMERA_ENDPOINT",
                "变换指令没写终点机位/取景（camera / 机位 / 镜头 / 取景）：运镜段"
                "需要写明镜头停在哪，否则模型不知道终点取景"))
        # 位移是**结构性**要求：运镜段的终点画面如果只有 B、没有 A→B，用户拿到的
        # 就是一张「原地踏步」的图（2026-10-31 实跑）。触发有界重写，不是告警。
        # 静态段（#150）不要求 A→B：终点就是那个姿态，改收「可见状态变化 + 一个
        # 具名关系」——两样缺一仍然 error，否则放行一份没有任何变化的静物词。
        if static:
            if not (_STATE_CHANGE.search(transform)
                    and _DISPLACEMENT_TO.search(transform)):
                issues.append(ValidationIssue(
                    "error", "TAILFRAME_NO_STATE_CHANGE",
                    "静态段的变换指令没有写出「可见状态变化 + 一个具名关系」："
                    "本段机位不动、落定画面是姿态/状态变化，所以要写相对输入图"
                    "看得见的变化（转身、抬头、坐下、伸手、开合），再给终点与一个"
                    "具名地标的可见关系（脚下 / 正前方 / 旁侧）。"
                    "静态段不要把 A→B 位移当成必填"))
        elif not (_DISPLACEMENT_FROM.search(transform)
                  and _DISPLACEMENT_TO.search(transform)):
            issues.append(ValidationIssue(
                "error", "TAILFRAME_NO_DISPLACEMENT",
                "变换指令没有写出 A→B 的位移：要写起点地标现在在哪"
                "（身后 / 出画 / blocked by / 被…挡住），"
                "以及终点与一个具名地标的可见关系（脚下踩在停止线前 / 正前方是"
                "路口那根红绿灯杆）。不写「前方几步」「几米」这类量不出来的程度词。"
                "只写「camera now at B」会让画面看起来原地踏步"))

    preserved = sections.get(PRESERVE_HEAD, "").strip()
    if (segment_prompt and _CAMERA_MOVE_HINT.search(segment_prompt)
            and _BACKGROUND_FROZEN.search(preserved)):
        issues.append(ValidationIssue(
            "warning", "TAILFRAME_BACKGROUND_FROZEN",
            "机位在动（本段运镜句有运镜词），保留项却要求背景相对位置保持原样："
            "机位一动背景相对位置必然变，两条要求互斥。机位在动时只保留身份、"
            "光源方向与材质，背景不列；机位不动时才允许把背景逐项列全（L4-05）"))

    locked = _locked_entries(sections.get(LOCKED_HEAD, ""))
    if LOCKED_HEAD in sections and not locked:
        issues.append(ValidationIssue(
            "error", "TAILFRAME_LOCKED_EMPTY",
            "锁死清单没有条目：清单是之后核对终点画面有没有跑偏的唯一判据，"
            "空清单等于放弃这道核对"))
    source = "\n".join(
        sections.get(head, "") for head in (TRANSFORM_HEAD, PRESERVE_HEAD)).strip()
    # 正文两节都空时不再报「条目不是原文片段」：缺段／空段那两条已经点名，
    # 同一个毛病报三次只会把重写请求刷成噪声（用户要的是该改哪一处）。
    if source:
        paraphrased = [entry for entry in locked if not _locked_hit(entry, (source,))]
        if paraphrased:
            issues.append(ValidationIssue(
                "error", "TAILFRAME_LOCKED_NOT_VERBATIM",
                f"锁死清单条目不是正文原文片段：{'、'.join(paraphrased)}"
                "——条目要逐字摘自变换指令或保留项声明，转述会让判据永远不命中"
                "（ADR 0016）"))

    for warning in check_image_prompt(
            _ROLE_DECLARATION.sub("", body), model=model):
        issues.append(ValidationIssue("warning", warning.code, warning.message))
    return issues


# ---------------------------------------------------------------------------
# 写与落盘（直调唯一出口 + 有界重写）
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class WrittenTailframe:
    """一段尾帧文档的落盘结果：路径、正文、三段内容与**定稿时**的检查结论。"""

    index: int
    type: str
    path: Path
    text: str
    transform: str
    preserved: str
    locked: tuple[str, ...]
    issues: tuple[ValidationIssue, ...]
    # 本份词按哪一档写的（#150 AC2）：终端打印档名要用**写时**的档，不是打印时
    # 现读的配置——续跑途中用户可能已经改过 ``frame:``，现读会把旧词标成新档。
    model: str

    @property
    def errors(self) -> tuple[ValidationIssue, ...]:
        return tuple(issue for issue in self.issues if issue.severity == "error")


def write_tailframe_prompt(segment: DirectorSegment, *, mode: str, llm,
                           start_image: str | Path | None,
                           start_frame_description: str,
                           segment_prompt: str | None = None,
                           identity_baseline: str | None = None,
                           model: str | None = None) -> str | None:
    """写一段尾帧文档（直调看门狗 + 有界重写）。调用失败返回 ``None``（调用方据此大声报错）。

    内容不合格带着问题清单重写到 ``MAX_SEGMENT_ATTEMPTS`` 次，仍不合格**抛错停步**
    （#430）：不再交回原文照常落盘——坏尾帧词进了包等于终点画面拿错词生成，
    静默放行只会让下一段引导锚错图。抛错类型与文案点名段号和问题码，与
    「调用失败返回 None」分开（那是网关的事，这条是模型写歪了、要用户重推）。
    """
    base_request = build_tailframe_request(
        segment, mode=mode, start_image=start_image,
        start_frame_description=start_frame_description,
        segment_prompt=segment_prompt, identity_baseline=identity_baseline,
        model=model)
    request = base_request
    text: str | None = None
    for attempt in range(MAX_SEGMENT_ATTEMPTS):
        raw = _direct_write(
            llm, request, role=DIRECTOR_TAILFRAME_WRITER_ROLE,
            label=f"第 {segment.index} 段尾帧变换提示词")
        if raw is None:
            return None
        text = normalize_tailframe_output(raw)
        errors = [issue for issue in validate_tailframe_prompt(
                      text, model=model, segment_prompt=segment_prompt,
                      end_hook=segment.end_hook)
                  if issue.severity == "error"]
        if not errors:
            return text
        if attempt + 1 == MAX_SEGMENT_ATTEMPTS:
            # 重试预算用尽（#430）：停步报错，不交回原文——问题码点名到段号，
            # 调用方（``write_tailframe_prompts`` / 工作台尾帧步）原样透出，
            # 会话停在尾帧词步等用户重推，而不是拿坏词继续往下走。
            raise RuntimeError(
                f"第 {segment.index} 段尾帧词不合格（有界重写 {MAX_SEGMENT_ATTEMPTS} 次"
                f"仍未通过结构校验）："
                + "；".join(f"{issue.code}: {issue.message}" for issue in errors))
        request = (
            f"{base_request}\n\n"
            "【上一次产出被校验器判为不合格，请按下列问题修正后重写】\n"
            + "\n".join(f"- {issue.code}: {issue.message}" for issue in errors)
        )
    return text  # pragma: no cover - 循环内每轮必返或抛（到达这里＝预算耗尽已抛）


def _read_segment_prompt(session_dir: str | Path,
                         segment: DirectorSegment) -> str | None:
    """本段视频提示词：运镜与终点构图只住在这里（``director/segment-NN.md``）。

    读不到就**在终端点名**并返回 ``None``：批量演示路径（#107）可能还没写段文件，
    硬报错会让那条路径跑不起来；但静默跳过会让尾帧词又只剩 ``end_hook`` 可依——
    那正是 2026-10-31 事故的成因，所以至少要让用户看见这一行。
    """
    path = segment_path(session_dir, segment.index)
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        print(f"[警告] 第 {segment.index} 段视频提示词不在盘上：{path}"
              "——尾帧词只能按落定画面写，运镜终点可能不准", flush=True)
        return None


def validate_written_tailframe(text: str, segment: DirectorSegment,
                               session_dir: str | Path, *,
                               model: str | None = None
                               ) -> list[ValidationIssue]:
    """校验盘上**已有**的一段尾帧词：段词现读，``end_hook`` 与段型一起参与（#150）。

    续跑沿用旧词时也要复核——静态分支的判据只接在写词路径上时，盘上的静态词会被
    按运镜段重判、挂一堆假位移错误。读段词与取 ``end_hook`` 的组合只住这里，调用点
    不必各写一遍（``ui/wizard.py`` 只用它，向导文件不许再长）。
    """
    return validate_tailframe_prompt(
        text, model=model,
        segment_prompt=_read_segment_prompt(session_dir, segment),
        end_hook=segment.end_hook)


def write_tailframe_prompts(plan: DirectorPlan, *, llm, session_dir: str | Path,
                            start_image: str | Path | None,
                            identity_baseline: str | None = None,
                            model: str | None = None,
                            start_descriptions: dict[int, str] | None = None) -> list[WrittenTailframe]:
    """逐段产出 ``GENxxx/director/tailframe-NN.md``（只给触发的段写）。

    ``start_image`` 是**一张**起点画面（本票口径：演示用固定帧图，不接 #105 的缓存读取口）。
    同一张图只读一次——读图是真实计费调用，逐段重读同一张图只是在烧配额；生产里每段
    #430 主流 fl2v 例外：调用方不传图（``None``）而是把已批帧词文本放进
    ``start_descriptions``，批量口对这些段跳过读图直用文本——不许拿空串冒充图
    路径被误读，故给了描述的段在取图前先查映射（见循环内 prepared 支）。
    起点画面不同，缓存自然各读一次。缓存键带**静态分支**（#150）：同一张图若先给运镜段
    读、再给静态段读，两次要问的东西不同（位移锚点 vs 姿态/状态），不能复用。

    ``start_descriptions`` 是「已备起点描述」的显式映射（#430 读图第三关）：给到的段
    不再直调读图，起点画面以映射里的帧词文本为准（调用方负责保证文本来自已批帧词）；
    没给到的段照旧读图（旧链口径不变）。映射为空集＝逐段全部读图，与改前同形。

    出错就**停下并点名段号**：读图失败、调用失败都不写半份文档（半份尾帧比没有更糟——
    用户会拿它去生成终点画面）。
    """
    model = _resolve_model(model)
    image = Path(start_image) if start_image else None
    if image is None and not any(
            str((start_descriptions or {}).get(segment.index) or "").strip()
            for segment in plan.segments if needs_tailframe(segment.type, plan.mode)):
        raise ValueError(
            "起点画面不存在：未给起点图也没有已备帧词描述——尾帧变换要以该段第一帧"
            "为参考图（或它的已批帧词文本），没有它写出来的就是文生图提示词")
    if image is not None and not image.is_file():
        raise ValueError(
            f"起点画面不存在：{image}——尾帧变换要以该段第一帧为参考图，"
            "没有它写出来的就是文生图提示词")

    descriptions: dict[tuple[Path | None, bool], str] = {}
    written: list[WrittenTailframe] = []
    for segment in plan.segments:
        if not needs_tailframe(segment.type, plan.mode):
            continue
        if image is None and not str(
                (start_descriptions or {}).get(segment.index) or "").strip():
            raise RuntimeError(
                f"第 {segment.index} 段尾帧词缺起点画面也没有已备帧词描述"
                "（#430 主流口缺已批帧词文件）——停在尾帧词步，不拿空路径读图")
        segment_prompt = _read_segment_prompt(session_dir, segment)
        static = is_static_segment(
            segment_prompt=segment_prompt, end_hook=segment.end_hook)
        # #430 读图第三关：调用方给了本段已备描述就不再读图（起点以帧词文本为准）；
        # 没给映射的段照旧直调读图——只关主流，旧链一字不变。
        prepared = (start_descriptions or {}).get(segment.index)
        if prepared is not None and str(prepared).strip():
            descriptions[(image, static)] = str(prepared)
        key = (image, static)
        if key not in descriptions:
            if image is None:  # 已备描述缺席时的兜底：点名段号，不拿空路径读图
                raise RuntimeError(
                    f"第 {segment.index} 段尾帧词缺起点画面也没有已备帧词描述"
                    "（#430 主流口缺已批帧词文件）——停在尾帧词步，不拿空路径读图")
            try:
                descriptions[key] = describe_image(
                    image, instruction=_reading_instruction(static))
            except Exception as exc:  # noqa: BLE001 - 病因原样交回，段号在这里补
                raise RuntimeError(
                    f"第 {segment.index} 段起点画面读图失败：{exc}") from exc
        text = write_tailframe_prompt(
            segment, mode=plan.mode, llm=llm, start_image=image,
            start_frame_description=descriptions[key],
            segment_prompt=segment_prompt,
            identity_baseline=identity_baseline, model=model)
        if text is None:  # 不合格已在 ``write_tailframe_prompt`` 内抛错停步（#430）
            raise RuntimeError(
                f"第 {segment.index} 段尾帧变换提示词调用失败（已落盘 {len(written)} 段）："
                "失败原因见上一行警告；已落盘的段可续跑复用")
        path = tailframe_path(session_dir, segment.index)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text.rstrip() + "\n", encoding="utf-8")
        # provenance 与正文同批落盘（#153）：换 `frame:` 后，续跑要靠这份记录发现
        # 「盘上的词是按旧档写的」。段提示词指纹同时记录——改过段词，旧尾帧词的终点
        # 构图可能已经不对了。合并而不是整份覆盖：同一份 sidecar 上别的写口加的
        # 字段（例如 #158 的首帧图路径）不许被重写词抹掉（#157 复审）。
        merge_frame_meta(path, {
            "kind": "tailframe",
            "segment": segment.index,
            "model": model,
            "segment_prompt_sha256": sha256_text(segment_prompt),
            # 起点指纹（#430）：有图取文件指纹（原口径）；走已备帧词文本时取
            # 描述文本指纹——sidecar 要能证明词按哪份起点写的，空图时不许跳字段。
            "start_image_sha256": (
                sha256_file(image) if image is not None
                else sha256_text(descriptions[key])),
        })

        sections = split_tailframe_sections(text)
        issues = tuple(validate_tailframe_prompt(
            text, model=model, segment_prompt=segment_prompt,
            end_hook=segment.end_hook))
        for issue in issues:
            # 告警要在**产出那一刻**打在终端上：这份产物不进后续自动流程，
            # 只在 #105 的陪跑出站里被列出——那时用户已经在忙着生成图了。
            print(f"[警告] 第 {segment.index} 段尾帧变换提示词 "
                  f"{issue.severity.upper()} {issue.code}: {issue.message}", flush=True)
        written.append(WrittenTailframe(
            index=segment.index,
            type=segment.type,
            path=path,
            text=text,
            transform=sections.get(TRANSFORM_HEAD, ""),
            preserved=sections.get(PRESERVE_HEAD, ""),
            locked=_locked_entries(sections.get(LOCKED_HEAD, "")),
            issues=issues,
            model=model,
        ))
    return written


# ---------------------------------------------------------------------------
# 按段修订台账（#431，镜像 ``firstframe.py`` 的 #381 台账）：意见按段号隔离
# ---------------------------------------------------------------------------
# 为什么不塞进全局 ``user_revisions``：那是阶段 1 首帧环节的意见真源，按轮累积、
# 整片生效；尾帧词是图生图的逐段产物，用户在第 K 段审批卡上写的意见只该改第 K
# 段的尾帧词。档名从 ``user_revisions.LAYER_FRAME`` 派生（同 ``FIRSTFRAME_REVISION_LAYER``
# 的口径）：另写一份 "frame" 字面量，改名时漏改这份，工作台与 CLI 会对同一条修订
# 给出两种结论。台账文件名 ``tailframe-`` 前缀与产物 ``tailframe-NN.md`` 同族，
# 与 ``firstframe-revisions.json`` 对仗，一眼分得清是哪一档的账。
TAILFRAME_REVISIONS_FILENAME = "tailframe-revisions.json"
TAILFRAME_ROUNDS_FILENAME = "tailframe-rounds.jsonl"
TAILFRAME_REVISION_LAYER = LAYER_FRAME


def tailframe_revisions_path(session_dir: str | Path) -> Path:
    """尾帧按段修订台账的落点：``GENxxx/director/tailframe-revisions.json``。"""
    return Path(session_dir) / DIRECTOR_DIRNAME / TAILFRAME_REVISIONS_FILENAME


def tailframe_rounds_path(session_dir: str | Path) -> Path:
    """尾帧重出留痕的落点：``GENxxx/director/tailframe-rounds.jsonl``（追加式）。"""
    return Path(session_dir) / DIRECTOR_DIRNAME / TAILFRAME_ROUNDS_FILENAME


def _load_tailframe_store(session_dir: str | Path) -> dict:
    """读尾帧按段修订台账；缺失返回空表，损坏**报错**（意见丢了不能静默，与首帧账同口）。"""
    path = tailframe_revisions_path(session_dir)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"rounds": {}, "segments": {}}
    except (OSError, ValueError) as exc:
        raise ValueError(f"尾帧修订台账读不回来：{path}：{exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"尾帧修订台账格式不对（应为对象）：{path}")
    data.setdefault("rounds", {})
    data.setdefault("segments", {})
    if not isinstance(data["rounds"], dict) or not isinstance(data["segments"], dict):
        raise ValueError(f"尾帧修订台账格式不对（rounds/segments 应为对象）：{path}")
    return data


def _save_tailframe_store(session_dir: str | Path, store: dict) -> Path:
    path = tailframe_revisions_path(session_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(store, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def _tailframe_segment_entries(store: dict, position: int) -> list[dict]:
    """台账里某段的条目（含已撤销的；调用方自己按 ``revoked`` 过滤）。"""
    entries = store["segments"].setdefault(str(position), [])
    if not isinstance(entries, list):
        raise ValueError(f"尾帧修订台账第 {position} 段的条目不是列表")
    return entries


def _next_tailframe_round(store: dict, position: int) -> int:
    """该段下一个**重出**轮次（1 起、只增不减，与 ``_next_round`` 同义，计数器单独存）。"""
    key = str(position)
    next_round = int(store["rounds"].get(key, 0)) + 1
    store["rounds"][key] = next_round
    return next_round


def tailframe_revisions_for(session_dir: str | Path,
                            position: int) -> list[dict]:
    """某段**仍生效**的尾帧词意见清单（副本）；没有就是空列表。"""
    store = _load_tailframe_store(session_dir)
    return [dict(entry) for entry in _tailframe_segment_entries(store, position)
            if not entry.get("revoked")]


def add_tailframe_revision(session_dir: str | Path, position: int, text: str,
                           *, layer: str = TAILFRAME_REVISION_LAYER) -> dict:
    """给某段追加一条尾帧词意见（只开画面级），返回写入的条目。"""
    if str(layer) != TAILFRAME_REVISION_LAYER:
        raise ValueError(
            f"段尾帧词只开画面级修订（layer={TAILFRAME_REVISION_LAYER}），"
            f"收到 {layer!r}：设定问题请回阶段 1 重跑（与首帧账同一条线）")
    content = str(text).strip()
    if not content:
        raise ValueError("段尾帧词修订不能为空")
    store = _load_tailframe_store(session_dir)
    entries = _tailframe_segment_entries(store, position)
    entry_round = max((int(item.get("round", 0)) for item in entries), default=0) + 1
    entry = {
        "round": entry_round,
        "layer": TAILFRAME_REVISION_LAYER,
        "text": content,
        "at": datetime.now(timezone.utc).isoformat(),
    }
    entries.append(entry)
    _save_tailframe_store(session_dir, store)
    return dict(entry)


def _log_tailframe_round(session_dir: str | Path, row: dict) -> Path:
    path = tailframe_rounds_path(session_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(dict(row), ensure_ascii=False) + "\n")
    return path


_REDO_BASELINE_HEAD = "【当前尾帧词底稿（上一版，本次重出保留其正确部分）】"
_REDO_REVISIONS_HEAD = "【本段尾帧修订（历史累积，每一条都必须落实）】"


def redo_tailframe_prompt(segment: DirectorSegment, *, mode: str, llm,
                          session_dir: str | Path,
                          start_image: str | Path | None = None,
                          start_frame_description: str = "",
                          segment_prompt: str | None = None,
                          identity_baseline: str | None = None,
                          model: str | None = None) -> str | None:
    """按本段累积意见重出段尾帧词并落盘（#431 第 2 档：段尾帧词按段重出）。

    这是 ``_execute_director_tailframe`` 的单段同形口（同 ``llm``、同基线取法：
    ``session_dir`` 现读本段段词、上一版尾帧词现读作底稿），差别只有两处：

    1. 请求里追加**底稿块**（盘上上一版尾帧词正文）与**本段修订块**（``tailframe_revisions_for``
       现读，渲染走 ``user_revisions.render_revision_block`` 同一出口）——
       没有底稿，意见重的只是「从上一版改哪里」这件事模型读不到，会从白纸重写，
       用户上一版满意的部分全丢；没有修订块，意见根本到不了模型眼前（本仓老病
       「规则在、接线不在」的第几例）。
    2. 有界重写仍走 ``write_tailframe_prompt`` 同一套（结构校验、预算耗尽抛错停步
       #430 口径）：重出坏了也不能拿坏词冒充新词落盘。``write_tailframe_prompt``
       的请求构造不带修订——这里先把底稿/修订拼进 ``start_frame_description``
       的尾巴再调它（起点读图结果在前、底稿与修订在后），不改共享函数的签名去
       带这一票的私货；请求里「起点画面读图结果」的语义对重出段成立（重出以同一
       起点画面为变换起点）。

    落盘与 sidecar 沿用批量口同一形态（正文同文件、``merge_frame_meta`` 合并）；
    上一版正文的哈希先进 ``history``（与 ``write_firstframe_prompt`` 同纪律）：
    重出后要回答「用户挂的那张终点图是按哪一版词生成的」，没有这条历史答不上来。
    产出失败（调用失败）返回 ``None`` 且**不写文件**——半份词比没有更糟。
    轮次号推进后只增不减并记留痕一行（与首帧账同口径）。
    """
    from ..user_revisions import render_revision_block

    resolved_model = _resolve_model(model)
    session_dir = Path(session_dir)
    path = tailframe_path(session_dir, segment.index)
    baseline_text = path.read_text(encoding="utf-8") if path.is_file() else ""
    revisions = tailframe_revisions_for(session_dir, segment.index)
    store = _load_tailframe_store(session_dir)
    round_index = _next_tailframe_round(store, segment.index)
    _save_tailframe_store(session_dir, store)
    description = str(start_frame_description or "").strip()
    if baseline_text.strip():
        description = (
            f"{description}\n\n{_REDO_BASELINE_HEAD}\n{baseline_text.strip()}"
            if description else f"{_REDO_BASELINE_HEAD}\n{baseline_text.strip()}")
    revision_block = render_revision_block(revisions)
    if revision_block:
        description = (
            f"{description}\n\n{_REDO_REVISIONS_HEAD}\n{revision_block}"
            if description else f"{_REDO_REVISIONS_HEAD}\n{revision_block}")
    text = write_tailframe_prompt(
        segment, mode=mode, llm=llm, start_image=start_image,
        start_frame_description=description,
        segment_prompt=segment_prompt, identity_baseline=identity_baseline,
        model=resolved_model)
    if text is None:
        return None
    previous_meta = read_frame_meta(path) or {}
    stored_history = previous_meta.get("history")
    history = list(stored_history) if isinstance(stored_history, list) else []
    if baseline_text.strip():
        history.append({
            "prompt_sha256": sha256_text(baseline_text),
            "model": previous_meta.get("model"),
            "revision_round": previous_meta.get("revision_round"),
            "recorded_at": previous_meta.get("at"),
            "replaced_at": datetime.now(timezone.utc).isoformat(),
        })
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text.rstrip() + "\n", encoding="utf-8")
    payload: dict[str, object] = {
        "kind": "tailframe",
        "segment": segment.index,
        "model": resolved_model,
        "segment_prompt_sha256": sha256_text(segment_prompt),
        "start_image_sha256": (
            sha256_file(start_image) if start_image is not None
            else (sha256_text(str(start_frame_description or ""))
                  if str(start_frame_description or "").strip() else None)),
        "revision_round": round_index,
    }
    if history:
        payload["history"] = history
    merge_frame_meta(path, payload)
    _log_tailframe_round(session_dir, {
        "at": datetime.now(timezone.utc).isoformat(),
        "segment": segment.index,
        "action": "redo",
        "round": round_index,
        "revisions": [str(entry.get("text", "")).strip() for entry in revisions],
        "model": resolved_model,
        "prompt_sha256": sha256_text(text.rstrip() + "\n") or "",
    })
    return text
