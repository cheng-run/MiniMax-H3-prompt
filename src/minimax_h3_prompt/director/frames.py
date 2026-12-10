"""导演台帧数学（issue #102）：17k 网格、声明/导出帧换算、段类型与给图清单。

**纯函数模块，不做 I/O**：这里的每个值都由常量派生，供 ``planning.py`` 的段表、
``#104`` 的打包与出站清单共用——帧口径只住这一处（设计 §1「一个契约只住一处」）。

**不要复用既有档表** ``H3_TIER_FRAMES``（17k+5）：它有引导段导出恒为 17 的倍数，
与那张表永不相交（ADR 0024「分歧的算术」）。两套判据必须分住两条路线，否则将来
有人「顺手统一」会把另一条路线改坏。
"""
from __future__ import annotations

from dataclasses import dataclass
from collections.abc import Sequence

from ..brief_parser import DIRECTOR_MODES

FPS = 24

# 导演台插件的对齐函数是 17k+5，只向上取整（``ComfyUI_MiniMaxH3_Director/director/
# frame_align.py:8``）。这两个数是**插件契约**，插件升级要重核。
GRID_STEP = 17
GRID_OFFSET = 5

# 「保完整」（``continuityKeepTail``）常开时对齐补出的余量：有引导段导出帧 =
# align(声明帧) + 12。原因：declared 已在 17k+5 上，而上下文帧数 {5,22,39,56} 也
# 全部 ≡5 (mod 17)，相加恒 ≡10 → align 再补 12（ADR 0024）。
KEEP_TAIL_FRAMES = 12

# 六种段类型（spec「段类型与给图规则」＋ ADR 0043 的 hard_cut）。顺序即出站展示
# 顺序；**唯一声明**：引导开关、给图清单、plan.json 的合法性校验都从这里派生，
# 别在调用点各写一份。
SEGMENT_TYPES = ("opening", "hard_cut", "continue", "camera_same", "camera_cut", "ending")

# 各模式**允许**的段类型（ADR 0026，ADR 0043 2026-12-10 改写）。依据是插件执行分支，
# 不是风格偏好：
#
# 1. ``gen_timeline.py:304-310``：i2v 的**每一段**都必须自带源图——``GEN_IMAGE_KEYS``
#    （``:22``）只收 i2v，而我们的包写 ``timelineMode="prompt_batch"``，插件在
#    ``:393-394`` 把 ``edit_mode`` 强制成 ``"segment"``，于是 ``_resolve_gen_image_ref``
#    （``:126-144``）只读段内 ``genImage``/段级 ``imageFile``，「全局一张图」分支不可达。
# 2. ``executor_core.py:851-856``：``i2v_new_anchor = task_key == "i2v" and first_frame
#    is not None`` → ``use_motion_context`` 恒假。i2v 段必然有首帧图，于是**段间引导
#    对 i2v 永久失效**。
#
# 两条合起来＝i2v 的段与段之间只有硬切、没有「续接」这个语义。ADR 0043 的裁定是
# **把硬切做成段类型**而不是继续限死单段：i2v 按分镜切点拆 N 段，第 1 段 opening、
# 第 2 段起 hard_cut，每段用自己的段首帧图起跑（#382/#383 接线）。``continue`` /
# ``camera_same`` / ``camera_cut`` / ``ending`` 都靠「起点接上一段终点」或首尾帧
# 运镜，在 i2v 下是做不到的声明；它们仍属 fl2v。
# 没登记的模式（t2v/r2v/fl2v）＝除 i2v 专属类型外的全部段类型。从 ``SEGMENT_TYPES``
# 派生而不是另写一份字面量：再加 i2v 专属类型时不会漏改。注意 ``hard_cut`` 只属于
# i2v——它不在默认清单里，别的模式遇到它由 ``validate_segment_types`` 按名拒绝
# （ADR 0043），而不是被当成开场或续接静默放行。
_DEFAULT_SEGMENT_TYPES = tuple(
    segment_type for segment_type in SEGMENT_TYPES if segment_type != "hard_cut")
_SEGMENT_TYPES_BY_MODE: dict[str, tuple[str, ...]] = {
    "i2v": ("opening", "hard_cut"),
}

# 各模式段表**最多几段**（未登记＝不限）。ADR 0043 起 i2v 也不设上限：段数由体裁档
# 与分镜切点决定。字典保留是因为这里问的是「模式有没有登记段数上限」——将来若出现
# 真有硬上限的模式，仍然只在这一处登记。
_MODE_MAX_SEGMENTS: dict[str, int] = {}

# 单段模式的时长上限：全仓「单段视频 4–15 秒」的口径住 ``tools/preflight.py:32-33``。
# 这里刻意不 import 它——preflight 会拉 cv2/numpy，而本模块是纯算术件。两个 15 由用例
# ``test_single_segment_max_matches_preflight`` 交叉校验：改一处不改另一处当场报红。
SINGLE_SEGMENT_MAX_S = 15.0

# 单段执行下限 4 秒，同一个口径。这里只用它回答一个问题：这一段的**规划窗口**
# 是否承诺了 4 秒以上（#141 的落位下限）。与 15 秒同法交叉校验，不直接 import。
SEGMENT_MIN_S = 4.0


def segment_types_for_mode(mode: str) -> tuple[str, ...]:
    """该模式允许的段类型清单；规划请求、解析与读回校验**都从这里取**。

    为什么要有这一层：清单若在解析处与请求处各写一份，改一处漏一处，模型照着旧清单
    产出的段类型会在读回时才被判红——用户已经为那次规划付过钱。未登记的模式取
    ``_DEFAULT_SEGMENT_TYPES``（六型去掉 i2v 专属的 ``hard_cut``）。
    """
    return _SEGMENT_TYPES_BY_MODE.get(mode, _DEFAULT_SEGMENT_TYPES)


def max_segments_for_mode(mode: str) -> int | None:
    """该模式段表最多几段；``None``＝不限。

    ADR 0043 起 i2v 也不限（按分镜切点拆 N 段）。这个入口保留，是为了让向导与规划层
    问「本模式有没有段数上限」而不是各自写 ``mode == "i2v"``。
    """
    return _MODE_MAX_SEGMENTS.get(mode)


def max_total_seconds_for_mode(mode: str) -> float | None:
    """该模式整片最多多少**秒**；``None``＝不限。

    整片上限只从「段数上限 × 单段上限」派生：ADR 0043 起没有模式登记段数上限，所以
    现在恒为 ``None``。保留派生式而不是直接写死 ``return None``——将来若出现真有硬
    上限的模式，仍然只改 ``_MODE_MAX_SEGMENTS`` 一处。用秒而不是帧，是因为这道闸要
    拦在用户刚答完总时长的时候——那时手上只有秒，还没有段表。
    """
    return SINGLE_SEGMENT_MAX_S if max_segments_for_mode(mode) == 1 else None

SEGMENT_TYPE_LABELS = {
    "opening": "开场",
    "hard_cut": "硬切",
    "continue": "续接",
    "camera_same": "运镜·同场景",
    "camera_cut": "运镜·切镜",
    "ending": "收尾定格",
}

# 引导开＝起点就是上一段终点（类型语义里「引用上段」）。段间引导四个条件之一是
# 段号 > 0，所以首段**只能**是 opening——这条规则在 ``validate_segment_types`` 里
# 把「做不到的声明」拦在规划期，而不是让它到插件里静默降级成硬切。
GUIDED_SEGMENT_TYPES = frozenset({"continue", "camera_same", "ending"})
FIRST_SEGMENT_TYPE = "opening"

# 出站给图清单的 token（plan.json 里 ``give_images`` 的取值）；中文显示由
# ``planning.render_plan_listing`` 一处翻译。
IMAGE_FIRST = "first"
IMAGE_END = "end"
IMAGE_ASSETS = "assets"

# 可做**叙事规划**的模式（#102）。#170 收口后四种模式全部走叙事规划，所以这里直接
# 取 ``brief_parser.DIRECTOR_MODES``——模式值只有一处声明，分头写两张表迟早一边漏改。
PLAN_MODES = DIRECTOR_MODES

# 一段最少要有一个网格格（17 帧 ≈ 0.71s）：比这还短的段在导演台里没有执行意义，
# 也凑不进 17 的倍数。
MIN_SEGMENT_FRAMES = GRID_STEP


def _require_positive_int(value: object, what: str) -> int:
    """帧数只接受正整数；``bool`` 是 ``int`` 的子类，也要挡住。"""
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{what} 必须是正整数帧，实际 {value!r}")
    return value


def align_frames(frames: int) -> int:
    """把帧数向上吸附到插件网格 ``17k+5``（最小 5）。

    只向上取整是插件的行为（``frame_align.py:8``）：采样窗口补到网格上、补出来的
    帧是模型真生成的画面，所以**不能**向下贴——向下等于替插件裁掉句尾（ADR 0024）。
    """
    if isinstance(frames, bool) or not isinstance(frames, int):
        raise ValueError(f"帧数必须是整数，实际 {frames!r}")
    if frames < 0:
        raise ValueError(f"帧数不能为负：{frames}")
    steps = (frames - GRID_OFFSET + GRID_STEP - 1) // GRID_STEP
    return max(GRID_OFFSET, steps * GRID_STEP + GRID_OFFSET)


def target_frames_for(total_s: float) -> int:
    """总时长秒 → 目标总帧（``总秒数 × FPS``，四舍五入）。

    这是**目标**，不是 ``plan.json`` 里落位后的 ``total_frames``：17k+5 对齐会让实际
    落位与目标差几帧（ADR 0025），详情页说明正是拿两者做差。规划器与详情页都必须从
    这一处取——两处各写一份 ``round(total_s * FPS)`` 时，改口径漏一处不报错，用户在
    页面上看到的目标会与规划时用的目标各说各话（「同一契约两处口径」）。
    """
    return round(float(total_s) * FPS)


def is_guided(segment_type: str) -> bool:
    """段类型 → 引导开关。未知类型**报错**，不回落（票面硬约束）。"""
    if segment_type not in SEGMENT_TYPES:
        raise ValueError(
            f"未知段类型：{segment_type!r}（应为 {'/'.join(SEGMENT_TYPES)} 之一）")
    return segment_type in GUIDED_SEGMENT_TYPES


def segment_type_label(segment_type: str) -> str:
    """段类型 → 中文显示（出站清单用）；未知类型报错。"""
    is_guided(segment_type)  # 复用合法性校验，报错文案同一份
    return SEGMENT_TYPE_LABELS[segment_type]


def mode_scope_error(segment_type: str, mode: str, position: int) -> str:
    """「第 position 段的类型不在本模式允许清单里」的报错正文（**唯一一份**）。

    规划解析、plan.json 读回与整表校验三处都会遇到同一条违规；各写一份文案，口径一
    散就会出现一边放行一边拒绝（本仓「同一契约只许一处口径」）。报错还要写清依据：
    i2v 的段间没有引导是插件事实（``executor_core.py:851-856``），不是风格偏好；
    ``hard_cut`` 反过来只在 i2v 合法（ADR 0043）。
    """
    if mode == "i2v":
        return (
            f"第 {position} 段类型 {segment_type!r} 不属于 i2v 模式：i2v 的段间只有"
            "硬切、没有段间引导（插件里 i2v 段带首帧图就强制关引导，"
            "executor_core.py:851-856），所以只允许第 1 段 opening、第 2 段起 "
            "hard_cut；continue/camera_same/camera_cut/ending 都要求「起点接上一段"
            "终点」或首尾帧运镜，属 fl2v（ADR 0043）")
    return (
        f"第 {position} 段类型 {segment_type!r} 不属于 {mode} 模式：本模式只允许 "
        f"{'/'.join(segment_types_for_mode(mode))}"
        "（运镜与切镜段要首尾帧才能钉住起止点，属于 fl2v；硬切段 hard_cut 只在 "
        "i2v 多段里可用——ADR 0043）")


def validate_segment_types(types: Sequence[str], mode: str) -> None:
    """校验整条段表类型序列：非空、类型属于**本模式允许清单**、首段必须是开场。

    i2v 多段（ADR 0043）：第 1 段只能是 ``opening``，第 2 段起只能是 ``hard_cut``。
    首段约束不是风格要求：段间引导要求「段数 ≥ 2、段号 > 0、引用上段」三条同时
    成立（CONTEXT 术语「段间引导」），首段写成引导型等于声明一件插件做不到的事，
    且插件会**静默硬切**——正是本仓要抢在它前面报错的那类降级。

    ``mode`` 必填（ADR 0026 / ADR 0043）：同一张段表在不同模式下合法性不同。不静默
    改判成别的类型（改判会擅改用户内容），也不留给打包时才发现——那时用户已经为
    规划付过钱。
    """
    if not types:
        raise ValueError("段表为空：导演台至少要有一段")
    # 段数上限：ADR 0043 起没有模式登记上限（i2v 也按切点分段）。分支保留，将来真有
    # 硬上限的模式仍只登记在 ``_MODE_MAX_SEGMENTS`` 一处。
    limit = max_segments_for_mode(mode)
    if limit is not None and len(types) > limit:
        raise ValueError(
            f"{mode} 模式的段表最多 {limit} 段，实际 {len(types)} 段（ADR 0043）")
    allowed = segment_types_for_mode(mode)
    for index, segment_type in enumerate(types, 1):
        if segment_type not in SEGMENT_TYPES:
            raise ValueError(
                f"第 {index} 段类型非法：{segment_type!r}"
                f"（应为 {'/'.join(SEGMENT_TYPES)} 之一）")
        if segment_type not in allowed:
            raise ValueError(mode_scope_error(segment_type, mode, index))
        if mode == "i2v" and index > 1 and segment_type != "hard_cut":
            raise ValueError(
                f"第 {index} 段类型 {segment_type!r} 在 i2v 下不合法：只有第 1 段是 "
                "opening，第 2 段起必须是 hard_cut（硬切段：起点不在上一段终点、"
                "只给本段首帧、关段间引导——ADR 0043）")
    if types[0] != FIRST_SEGMENT_TYPE:
        raise ValueError(
            f"第 1 段必须是 {FIRST_SEGMENT_TYPE}（开场），实际 {types[0]!r}："
            "段间引导在段号 0 上不生效，引导型首段会被插件静默降级成硬切；"
            "i2v 的硬切段也只能从第 2 段起（ADR 0043）")


def give_images_for(segment_type: str, mode: str) -> tuple[str, ...]:
    """该段**必填**给图清单（出站清单，不是打包清单；设计 §3.1 表）。

    尾帧（终点画面）打包时还不存在：它由 #107 的尾帧变换提示词产出、用户在导演台
    UI 里逐段挂。``t2v`` 在任何段类型下都给不出图——它的语义就是纯文字，需要终点
    画面锚点应选 ``fl2v``；``opening`` 段在其余模式里按模式分派。``fl2v`` 的尾帧是
    **可选**的，见 ``optional_images_for``。``r2v`` 没有帧槽（首/尾帧是 fl2v 的槽位），
    它的画面来源只有参考素材，所以每段都**必填**参考素材、没有可选图。``i2v`` 的每一段
    （开场与硬切段）都只要本段首帧、不要终点画面（见下方分支）。
    """
    if mode not in PLAN_MODES:
        raise ValueError(
            f"导演台模式无效：{mode!r}（应为 {'/'.join(PLAN_MODES)} 之一，精确小写）")
    is_guided(segment_type)  # 类型合法性
    # r2v **每一段**都挂自己那几张参考图（2026-11-01 用户裁定 + 插件上限核实）：
    # 参考图是这一模式的唯一画面来源，运镜段与收尾段也不例外——它们没有首尾帧可挂
    # （首/尾帧是 fl2v 的槽位）。每段挂的**张数**由段内素材表决定（≤ MAX_PICTURES），
    # 给图清单只说「有参考素材」，不在这里猜张数。
    if mode == "r2v":
        return (IMAGE_ASSETS,)
    # t2v 提前归零：这个模式一个图槽都没有（#199／#200）。放在段类型分支之前而不是
    # 每支各写一次——运镜段与收尾段若继续索要终点画面，就会白跑一次生图，写段模型
    # 还会据此编出不存在的 Picture N。想用终点画面锚点，请选 fl2v。
    if mode == "t2v":
        return ()
    # i2v 多段（ADR 0043）：段与段之间硬切、没有段间引导，所以**每一段**都要靠
    # 自己的首帧图起跑——开场段与硬切段的给图清单都是 ``first``。其余类型在本模式下
    # 不允许出现（``segment_types_for_mode`` 只放行这两型），这里不替不可达情形发明
    # 规则（给不可达分支写规则就是下一个误读源）。
    if mode == "i2v":
        return (IMAGE_FIRST,) if segment_type in ("opening", "hard_cut") else ()
    # hard_cut 只在 i2v 合法（由 ``validate_segment_types`` 按名拒绝）。给图契约在这里
    # 返回空清单而不是抛错：``mode_has_image_slots`` / ``tailframe_segment_types`` 会
    # 遍历全部段类型，对「本模式不认识的类型」抛错会让整型扫描凭空崩掉。
    if segment_type == "hard_cut":
        return ()
    if segment_type == "continue":
        return ()
    if segment_type == "camera_same":
        return (IMAGE_END,)
    if segment_type == "camera_cut":
        return (IMAGE_FIRST, IMAGE_END)
    if segment_type == "ending":
        return (IMAGE_END,)
    # opening：走到这里只剩 fl2v 一种有图槽的模式。i2v 在上方已按段类型返回、r2v 与
    # t2v 也早已提前返回，所以字典里不再列它们——留着就是不可达的死键，会让上面
    # 「不发明不可达规则」的说法变成空话。字典形态保留：将来若有新模式带图槽却漏了
    # 这里，KeyError 当场报红，不会静默沿用别人的给图规则。
    return {"fl2v": (IMAGE_FIRST,)}[mode]


def mode_has_image_slots(mode: str) -> bool:
    """该模式有没有**任何**图槽——由给图契约现算，调用点别再写 ``mode == "t2v"``。

    写段守卫（t2v 段词不得点名图片）与旧段表读回归一问的是同一件事；三处各写一份
    字面判断，加一个模式、或 t2v 哪天有了图槽，就会漏改一处（CONTEXT「模式差异只住
    给图契约一处」）。``give_images_for`` 仍负责模式合法性校验，这里直接复用。
    """
    return any(give_images_for(segment_type, mode) for segment_type in SEGMENT_TYPES)


def needs_first_frame_image(segment_type: str, mode: str) -> bool:
    """该段在本模式下**有没有首帧槽**——判据只有一条：给图清单里有没有 ``first``。

    为什么不在调用点写 ``segment.type == "camera_cut"``：r2v 的 ``camera_cut`` 没有
    首帧槽（首/尾帧是 fl2v 的槽位，r2v 每段只挂参考素材），照类型名判会让 r2v 会话
    产出一份没有槽位可挂的首帧词、简报还会让用户去挂一张不存在的图。首帧词生产与
    切镜简报共用这个函数，模式差异只住 ``give_images_for`` 一处。
    """
    return IMAGE_FIRST in give_images_for(segment_type, mode)


def optional_images_for(segment_type: str, mode: str, *, single_segment: bool = False,
                        film_end: bool = False) -> tuple[str, ...]:
    """该段**可选**给图（设计 §3.1 表：只有 ``fl2v`` 的开场尾帧可选）。

    ``r2v`` **没有可选首帧**（2026-11-01 真实现场）：首/尾帧是 fl2v 的帧槽，r2v 的
    画面来源只有参考素材；以前这里写着「首帧（可选）」，出站清单于是对每条 r2v 片子
    说一句没有槽位可挂的话，用户照着找槽位只会找到 fl2v 的字段。

    开场尾帧**只在单段片子里算这一段的**（#147）：全片尾帧是多段片子最后一段的终点，
    打包器也只对单段把它挂到 ``assets/01/end``（``pack._plan_media``）。所以单段且
    盘上真有 ``film-end`` 时它才是「本段可选尾帧」；多段开场只有首帧。
    """
    give_images_for(segment_type, mode)  # 复用模式/类型合法性校验
    if segment_type != "opening":
        return ()
    if mode != "fl2v":
        return ()
    return (IMAGE_END,) if single_segment and film_end else ()


def declared_frames_for_export(export_frames: int, *, guided: bool) -> int:
    """导出帧 → 声明帧（写包用）：有引导段减 12，无引导段相等。"""
    _require_positive_int(export_frames, "导出帧")
    if not guided:
        return export_frames
    if export_frames % GRID_STEP:
        raise ValueError(
            f"有引导段的导出帧必须是 {GRID_STEP} 的倍数（17k），实际 {export_frames}；"
            "导出帧凑不出 17k+5 网格（ADR 0024）")
    declared = export_frames - KEEP_TAIL_FRAMES
    if declared <= 0:
        raise ValueError(f"导出帧 {export_frames} 太小，减掉保完整余量后没有声明帧")
    return declared


def export_frames_for_declared(declared_frames: int, *, guided: bool) -> int:
    """声明帧 → 导出帧（读回校验用）：有引导段 align(声明) + 12，无引导段相等。"""
    _require_positive_int(declared_frames, "声明帧")
    if not guided:
        return declared_frames
    return align_frames(declared_frames) + KEEP_TAIL_FRAMES


def is_on_grid(frames: int) -> bool:
    """帧数是否落在 ``17k+5`` 上（ADR 0025：声明帧一律必须在网格上）。"""
    return isinstance(frames, int) and not isinstance(frames, bool) \
        and frames >= GRID_OFFSET and (frames - GRID_OFFSET) % GRID_STEP == 0


def _grid_floor(value: int) -> int:
    """不大于 ``value`` 的最大 ``17k+5``（可能小于 5，调用处按最小段长过滤）。"""
    return ((value - GRID_OFFSET) // GRID_STEP) * GRID_STEP + GRID_OFFSET


def _grid_candidates(value: int, *, minimum: int = MIN_SEGMENT_FRAMES) -> tuple[int, ...]:
    """``value`` 附近的两个网格值（下、上），且都不低于 ``minimum``。"""
    floor_value = _grid_floor(value)
    return tuple(v for v in (floor_value, floor_value + GRID_STEP) if v >= minimum)


def _nearest_grid(raw_frames: int) -> int:
    """把提议帧吸附到最近的网格值（同距取上界：保完整别主动吞句尾，ADR 0024）。"""
    candidates = _grid_candidates(raw_frames)
    if not candidates:
        # raw 小到连一个网格格都撑不到：直接抬到最小网格段
        return _grid_floor(MIN_SEGMENT_FRAMES) + GRID_STEP
    return min(candidates, key=lambda v: (abs(v - raw_frames), -v))


def _min_export_for(segment_type: str, raw_frames: int) -> int:
    """落位下限（#141）：规划窗口 ≥4s 的段，落位不得低于 4s。

    raw 是窗口折成的帧数，用它判断这一段当初承诺了多长——窗口本身在
    ``parse_director_plan`` 已按 4–15 秒校验过，但网格吸附可能把合规窗口压小。
    网格不一定能正好落在 96 帧上，所以取该类型的**下一个**合法导出值：
    有引导段导出恒为 17 的倍数（102），无引导段 ≡5 (mod 17)（107）。
    短于 4s 的窗口不享受这条下限，仍按最小段长处理。
    """
    min_frames = round(SEGMENT_MIN_S * FPS)
    if raw_frames < min_frames:
        return MIN_SEGMENT_FRAMES
    if is_guided(segment_type):
        return ((min_frames + GRID_STEP - 1) // GRID_STEP) * GRID_STEP
    return align_frames(min_frames)


def _min_declared_for(segment_type: str, min_export: int) -> int:
    """导出下限 → 声明帧下限（声明帧必须落在 ``17k+5`` 网格上）。"""
    floor = min_export - KEEP_TAIL_FRAMES if is_guided(segment_type) else min_export
    return align_frames(max(MIN_SEGMENT_FRAMES, floor))


def duration_sec_for_declared(declared_frames: int) -> float:
    """声明帧 → 包内要写的 ``durationSec``（1 位小数），两者**严格自洽**（ADR 0025）。

    自洽判据就是插件的换算：``align(round(sec × 24)) == 声明帧``（``gen_timeline.py:80-99``
    与 ``minimax_gen_timeline.js:93-107``）。ADR 的样例：107 ↔ 4.0s、141 ↔ 5.8s——
    超过 4.0 的下一个 0.1s（4.5s）会吸附成 124，就与声明帧对不上了。

    取值规则：能取整秒就取整秒（UI 上干净），否则取**最大**的合法 0.1s。口径只住这里，
    #104 打导演包时从这里取，不要另写一份换算（同一契约两处口径）。
    """
    _require_positive_int(declared_frames, "声明帧")
    if not is_on_grid(declared_frames):
        raise ValueError(
            f"声明帧 {declared_frames} 不在 17k+5 网格上，反演不出自洽的 durationSec"
            "（ADR 0025：声明帧必须在网格上）")
    # 搜索区间：合法时段宽度小于 1 秒，留 2 秒余量即可覆盖全部候选。
    limit = declared_frames * 10 // FPS + 20
    valid = [
        tenth
        for tenth in range(1, limit + 1)
        # 与 JS 的 ``Math.round`` 同口径（半值向上），避免 Python 银行家舍入。
        if align_frames((tenth * FPS + 5) // 10) == declared_frames
    ]
    whole_seconds = [tenth for tenth in valid if tenth % 10 == 0]
    if whole_seconds:
        return max(whole_seconds) / 10
    if not valid:  # 理论上不可达：网格值一定有反演秒
        raise ValueError(f"声明帧 {declared_frames} 反演不出任何 0.1s 秒值")
    return max(valid) / 10


def _export_of(segment_type: str, declared_frames: int) -> int:
    return export_frames_for_declared(declared_frames, guided=is_guided(segment_type))


def length_note(target_frames: int, total_frames: int, unguided: int) -> str | None:
    """目标总帧不可达时的说明：**唯一文案**，规划器与详情页都调它。

    两处各写一段「目标 / 实际 / 差几帧」的句子，改一处漏一处就会让用户在页面上看到
    与规划时不同的解释（本仓「同一契约两处口径」已咬过两次）。返回 ``None`` ＝ 目标
    就是实际落位，没有说明可写。

    ``unguided`` 是**无引导段数**：可达总量恒 ≡ ``GRID_OFFSET × unguided (mod 17)``，
    这句话解释了「为什么取不到目标」，不能省成一句「取了最近值」。
    """
    if total_frames == target_frames:
        return None
    return (
        f"总帧目标 {target_frames} 帧，实际落位 {total_frames} 帧"
        f"（差 {abs(target_frames - total_frames)} 帧）："
        f"声明帧全部落在 {GRID_STEP}k+{GRID_OFFSET} 网格上，{unguided} 段无引导时"
        f"可达总量恒 ≡ {(GRID_OFFSET * unguided) % GRID_STEP} (mod {GRID_STEP})"
        "，目标值不可达，取最近可达值（ADR 0025）")


def land_exports(types: Sequence[str], raw_frames: Sequence[int],
                 target_frames: int, *, mode: str) -> tuple[list[int], str | None]:
    """把每段声明帧落到 17k+5 网格，并让导出合计尽量逼近 ``target_frames``（AC1/AC4）。

    ADR 0025 的两条硬规则决定这里不能「先均分再四舍五入」：

    1. **每段声明帧都必须在 ``17k+5`` 上**（后端与 UI 都按 ``durationSec`` 吸附，非网格
       值会被改写，总长静默漂走）；
    2. 导出帧 = 声明帧（无引导）或声明帧 + 12（有引导）→ 有引导段导出恒为 17 的倍数，
       于是 **n 段总量恒 ≡ 5×无引导段数 (mod 17)**：目标总量常常**不可达**（30 秒 / 5 段
       的 720 ≡ 6 就取不到）。所以这里枚举可达总量，取与目标差最小者（最大差 8 帧）。

    做法：每段先吸附到最近的网格值；最后一个无引导段（余额吸收者）吃 ``目标 − 其余
    之和``。余额低于最小段长时，把**代价最小**的段往下挪一格再试（提议边界可能挤得
    放不下余额）。余额本身再吸附到最近网格——同距取上界，保住句尾。

    返回值第二项是**总长说明**：落位与目标不等时给出「目标 / 实际 / 差几帧」，相等时
    为 None。这条路线不可能精确到任意秒（ADR 0025「后果」），说明必须出站，不能静默。
    """
    types = list(types)
    validate_segment_types(types, mode)
    raw = [_require_positive_int(value, f"第 {index} 段提议帧")
           for index, value in enumerate(raw_frames, 1)]
    if len(raw) != len(types):
        raise ValueError(f"提议帧数 {len(raw)} 与段数 {len(types)} 不一致")
    target_frames = _require_positive_int(target_frames, "目标总帧")
    if target_frames < MIN_SEGMENT_FRAMES * len(types):
        raise ValueError(
            f"目标总帧 {target_frames} 装不下 {len(types)} 段"
            f"（每段至少 {MIN_SEGMENT_FRAMES} 帧）")

    unguided = [index for index, segment_type in enumerate(types) if not is_guided(segment_type)]
    # 首段必须是 opening（validate_segment_types 已保证），所以这里一定有无引导段；
    # 防将来有人放宽首段规则时落进「全引导 → 总量恒 17 的倍数」的不可达死路。
    if not unguided:
        raise ValueError("段表里没有无引导段：总量只能取 17 的倍数，任何目标都可能凑不出")
    balancer = unguided[-1]
    others = [index for index in range(len(types)) if index != balancer]

    # 每段的落位下限（#141）：规划窗口 ≥4s 的段不得被余额吸附压到 4s 以下。
    # 之前只有「余额装不下最小段长（17 帧）」才回退，于是 20s/4 段里 72 帧余额
    # 全压给段1、选最近网格 73（3.042s）——总长对了，契约错了。
    min_export = {index: _min_export_for(types[index], raw[index])
                  for index in range(len(types))}
    min_declared = {index: _min_declared_for(types[index], min_export[index])
                    for index in range(len(types))}

    declared: dict[int, int] = {
        index: max(_nearest_grid(raw[index]), min_declared[index])
        for index in others
    }

    def export_of(index: int, declared_frames: int) -> int:
        return _export_of(types[index], declared_frames)

    def others_total() -> int:
        return sum(export_of(index, declared[index]) for index in others)

    def deviation(candidate: int) -> int:
        """整条段表离提议帧的总偏差：同样接近目标时，取改动最小的分配。"""
        total = sum(abs(export_of(index, declared[index]) - raw[index]) for index in others)
        return total + abs(export_of(balancer, candidate) - raw[balancer])

    best: tuple[tuple, int, int, dict[int, int]] | None = None
    shrinks = 0
    while True:
        current_total = others_total()
        ideal = target_frames - current_total
        # 候选＝理想余额附近的两个网格值，外加本段下限本身。余额低于下限时，
        # 下限仍是合法落位（总量会比目标多，但合规窗口不被压穿）。
        candidates = set(_grid_candidates(ideal))
        candidates.add(min_declared[balancer])
        for candidate in candidates:
            if candidate < min_declared[balancer] or candidate < MIN_SEGMENT_FRAMES:
                continue
            total = current_total + export_of(balancer, candidate)
            # 排序键：先总量最接近目标，再**少动别的段**（719 的固定落位靠这一位），
            # 再整表偏差最小，最后总量大者优先（同距取上界，ADR 0024）。
            key = (abs(total - target_frames), shrinks, deviation(candidate), -total)
            if best is None or key < best[0]:
                best = (key, candidate, total, dict(declared))
        # 余额低于下限时只能让别的段各退一格 17 帧；每退一格总量降 17。
        # 但只在总量确实更接近目标时才采纳（由排序键决定），不为分布好看推远总量。
        shrinkable = [index for index in others
                      if declared[index] - GRID_STEP >= min_declared[index]]
        if not shrinkable:
            break

        def shrink_cost(index: int) -> int:
            """往下挪一格对「离提议多远」的代价：挪最便宜的段，别动已经偏很多的。"""
            return (abs(declared[index] - GRID_STEP - raw[index])
                    - abs(declared[index] - raw[index]))

        cheapest = min(shrinkable, key=lambda index: (shrink_cost(index), index))
        declared[cheapest] -= GRID_STEP
        shrinks += 1

    if best is None:
        raise ValueError(f"目标总帧 {target_frames} 无法落位：余额 {ideal} 附近没有合法网格值")

    _, balancer_declared, total, best_declared = best
    declared = best_declared
    declared[balancer] = balancer_declared
    exports = [export_of(index, declared[index]) for index in range(len(types))]

    if total == target_frames:
        return exports, None
    # 文案只住 ``length_note``：详情页的总长说明调的是同一个函数。
    return exports, length_note(target_frames, total, len(unguided))


@dataclass(frozen=True)
class DirectorSegment:
    """``plan.json`` 里的一段（设计 §3.2）。秒是**派生值**：从帧现算，不落第二份真源。"""

    index: int              # 1-based：与账本 ``segment`` 字段、ADR 里的「段1」同号
    type: str
    guided: bool
    # 累计**导出帧**（成片坐标，ADR 0025 的两套坐标之一）。导演台 timeline 的
    # ``start``/``totalFrames`` 用声明坐标（累加 declared_frames），#104 打包时换算。
    start_frame: int
    end_frame: int
    declared_frames: int
    export_frames: int
    summary: str
    end_hook: str
    give_images: tuple[str, ...]

    @property
    def start_s(self) -> float:
        return self.start_frame / FPS

    @property
    def end_s(self) -> float:
        return self.end_frame / FPS

    @property
    def label(self) -> str:
        return SEGMENT_TYPE_LABELS[self.type]

    def to_dict(self) -> dict:
        return {
            "index": self.index,
            "type": self.type,
            "guided": self.guided,
            "start_frame": self.start_frame,
            "end_frame": self.end_frame,
            "declared_frames": self.declared_frames,
            "export_frames": self.export_frames,
            "start_s": self.start_s,
            "end_s": self.end_s,
            "summary": self.summary,
            "end_hook": self.end_hook,
            "give_images": list(self.give_images),
        }


@dataclass(frozen=True)
class DirectorPlan:
    """导演台的段表（``GENxxx/director/plan.json``，设计 §3.2 2026-10-29 修订）。

    与 ``segment_planner.SegmentPlan`` **是两套契约**：后者按整数秒、被 base/ref 两处
    规划与成片覆盖判据共用（设计 §3.2「不碰 SegmentPlan」）。这里以帧为真源。
    """

    mode: str
    total_frames: int
    segments: tuple[DirectorSegment, ...]
    # 规划期生成的总长说明（目标与可达总量的差）。**不写进 plan.json**：它是「这一次
    # 规划怎么定的」，读回的表不该带上一轮的说明（同一契约两处口径）。
    notes: tuple[str, ...] = ()

    @property
    def total_s(self) -> float:
        return self.total_frames / FPS

    def to_dict(self) -> dict:
        return {
            "route": "director",
            "mode": self.mode,
            "fps": FPS,
            "total_frames": self.total_frames,
            "segments": [segment.to_dict() for segment in self.segments],
        }
