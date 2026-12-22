"""分段规划师（segment planner）：把整条视频拆成可执行的 4-10s 整秒分段。

两步法的第一步：只规划边界与衔接，不写正文。正文由每段独立调
prompt_engineer 产出（见 ``wizard._run_segmented_flow``）。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .route_capabilities import route_capabilities

PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"
# 规划验收闸的时长档**分路线**（ADR 0012）：
# - 多参（ref）：4–15 整数秒——59- 工作流时长节点实测契约 min=4/max=15
#   （issue #46；旧「下拉只有 4-10」对该节点已过时）；
# - 首尾帧链（base）：4–10 保守档**硬闸**保持不动——工作流 62 的节点档未复核，
#   解析闸放过去就是让不听话的 LLM 规划出 ComfyUI 可能选不出时长的段（ADR 0012）。
# 注意这不是 preflight 的执行段/交接校验（那两处按 AC6 已扩到 4–15 节点网格），
# 是「规划产物验收」——规划档按路线分，校验档按节点能力走。
MIN_SEG_S = 4
MAX_SEG_S = 15
BASE_MAX_SEG_S = 10


@dataclass
class _RouteQuery:
    """规划入口收 mode 字符串（base/ref）；补出能力表查询需要的最小 brief 形状（#460）。

    不 import Brief：分段规划是阶段 1/多参共用的低层模块，不该被 brief 解析依赖拖住；
    非冻结 dataclass 是为了与 ``_BriefLike`` 的可写协议成员相容（mypy 协议检查）。
    """
    mode: str
    variant: str = "T2VA"
    director_mode: str = ""


def _segment_prompt_family(mode: str) -> str:
    """把规划入口的 mode 字符串经路线能力表归一成段提示词族（#460）。

    为什么不再写 ``mode == "ref"``：指令文件、时长档、start_state 必填与边界方向
    四处分叉必须问同一张能力表；否则表一改、这里仍按旧 mode 字面量分流，
    就是「同一契约两处口径」。
    """
    return route_capabilities(_RouteQuery(mode=mode)).segment_prompt_family

# 注入规划请求的「关键帧实际画面」块标题（有读图结果时才出现）
FRAME_CONTEXT_HEADER = "【关键帧实际画面（用户提交的图片读图结果，**唯一事实源**；与分镜表冲突时以画面为准）】"


@dataclass(frozen=True)
class SegmentPlan:
    index: int
    start_s: int
    end_s: int
    shots_in_segment: tuple[int, ...]
    summary: str
    end_hook: str  # 本段结束时画面必须达到的具体状态（首尾帧链：下段首帧锚）
    # 多参分段（issue #46）：无桥接帧，start_state 与 end_hook 一起作为「起止状态声明」
    # 进每段提示词正文（段间叙事衔接的显式依据）。首尾帧链不用它（默认空）。
    start_state: str = ""
    # 本段参考素材子集（issue #75）：段内新号 → 整片原号（＋素材名/正本路径）。
    # **必须随 plan.json 落盘**：续跑重写某段时要照**当初定案的一张表**改写，按 Shot
    # 原文重算是另一套结果（素材邻接关系一样，但重算的边界一旦与交付时不同，新写出的
    # 段就与已通过的段数着不同的号）。旧 plan.json 没有这一键 → None＝整片定义原样。
    assets_in_segment: dict[str, Any] | None = None

    @property
    def duration_s(self) -> int:
        return self.end_s - self.start_s

    def to_dict(self) -> dict:
        data = {
            "index": self.index,
            "start_s": self.start_s,
            "end_s": self.end_s,
            "shots_in_segment": list(self.shots_in_segment),
            "summary": self.summary,
            "end_hook": self.end_hook,
            "start_state": self.start_state,
        }
        # 只有存在子集映射时才写这一键：≤15s 直出（整片＝一段）没有段内子集，
        # 多一个 `null` 只会让旧形态的 plan.json 变得不好认。
        if self.assets_in_segment is not None:
            data["assets_in_segment"] = self.assets_in_segment
        return data

    @classmethod
    def from_dict(cls, raw: dict) -> "SegmentPlan":
        """``to_dict`` 的逆操作，供**续接**读回已落盘的 ``segments/plan.json``。

        为什么需要它：``plan_segments`` 是 LLM 调用，重跑会得到另一套分段边界，
        而 ``progress.json`` 的 ``done=N`` 只对产出它的那套分段有意义。续接必须用
        同一套分段，就得能把 plan.json 读回来——GEN005 当初是手抄一份绕过去的
        （``resume_gen005.py``，issue #17）。
        """
        # 延迟导入：段内素材子集只服务多参路线，首尾帧链的 plan.json 读回不必把它
        # （连同工作流配置的 yaml 解析）拉进 import 图。
        from .segment_refs import SegmentAssetScope  # noqa: PLC0415

        return cls(
            index=int(raw["index"]),
            start_s=int(raw["start_s"]),
            end_s=int(raw["end_s"]),
            shots_in_segment=tuple(int(s) for s in raw["shots_in_segment"]),
            summary=str(raw["summary"]),
            # issue #95：旧 plan.json 的末态声明可能**整个键都没有**（当时首尾帧链
            # 不强制声明）。兼容读旧档是续跑的唯一入口，不能因为严格化就把用户的
            # 进度读废；新写规划的空末态在 ``parse_segment_plan`` 就拒收，两道口
            # 各管一头（读旧档＝兼容，写新档＝契约），不要混成一层。
            end_hook=str(raw.get("end_hook", "")),
            # 旧 plan.json 没有这个键：缺省空串（首尾帧链的既有产物）
            start_state=str(raw.get("start_state", "")),
            # issue #75：旧 plan.json 没有 assets_in_segment → None（整片定义原样兼容）。
            # 形态坏了要响（ValueError）——续跑照错表改写就是接错线。
            assets_in_segment=(
                SegmentAssetScope.from_dict(raw["assets_in_segment"]).to_dict()
                if raw.get("assets_in_segment") is not None else None),
        )


def _normalize_shot_windows(shots, total_s: int) -> list[tuple[int, int]]:
    """校验镜头窗序列：整数、递增、无缝覆盖 [0, total_s]；不合格抛 ValueError。"""
    windows = [(int(s), int(e)) for s, e in shots]
    if not windows:
        raise ValueError("shots 为空：无镜头窗可拆")
    if windows[0][0] != 0 or windows[-1][1] != total_s:
        raise ValueError(f"镜头窗必须覆盖 0–{total_s}，实际 {windows[0][0]}–{windows[-1][1]}")
    for (s0, e0), (s1, e1) in zip(windows, windows[1:]):
        if not s0 < e0:
            raise ValueError(f"镜头窗 {s0}-{e0} 非正时长")
        if e0 != s1:
            raise ValueError(f"镜头窗有缺口/重叠：{s0}-{e0} 之后是 {s1}-{e1}")
    if not windows[-1][0] < windows[-1][1]:
        raise ValueError(f"镜头窗 {windows[-1]} 非正时长")
    return windows


def _split_overlong_blocks(windows: list[tuple[int, int]], min_s: int,
                           max_s: int) -> list[tuple[int, int]]:
    """把超过 max_s 的单镜窗镜内切成 ≤max_s 的整数块（末块吸收余数）。

    镜内切是「边界落在镜头切点」的唯一合法例外——长镜头装不进任何执行窗口
    （CONTEXT.md「Segment」：一个长于执行窗口的 Shot 会被拆成多个 Segment）。
    切块口径复用 project_models._plan_segment_durations（末段吸收余数一处真源）。
    """
    from .project_models import _plan_segment_durations  # noqa: PLC0415 - 避免顶层循环导入

    blocks: list[tuple[int, int]] = []
    for start, end in windows:
        length = end - start
        if length <= max_s:
            blocks.append((start, end))
            continue
        cursor = start
        for duration in _plan_segment_durations(length, min_seconds=min_s, max_seconds=max_s):
            step = int(duration)
            blocks.append((cursor, cursor + step))
            cursor += step
        blocks[-1] = (blocks[-1][0], end)  # 防浮点残差，末块对齐镜尾
    return blocks


def pack_shots_into_segments(shots, total_s: int, *, min_s: int | None = None,
                             max_s: int | None = None) -> list[tuple[int, int]]:
    """把镜头窗「不均匀硬切」成 4–15s 整数执行段：边界尽量落在镜头切点。

    多参分段（issue #46）的确定性底座，规划失败回退也走它。规则：

    - 窗口优先在**镜头切点**收口；时长落在 [min_s, max_s]；
    - 单镜超 max_s：镜内再切（唯一允许的非切点边界）；
    - 碎窗（< min_s）装不下下一块时从下一块借秒数（下块必然较长，否则贪心已合并）；
    - 末窗 < min_s：先并回上一段（≤max_s），并不动就从上段挪秒（上段保住 min_s）；
    - 总长 ≤ max_s：原样单段（打包入口只服务 >15s 的片长，行为照样定死）。
    """
    min_s = int(MIN_SEG_S if min_s is None else min_s)
    max_s = int(MAX_SEG_S if max_s is None else max_s)
    windows = _normalize_shot_windows(shots, int(total_s))
    if int(total_s) <= max_s:
        return [(0, int(total_s))]
    blocks = _split_overlong_blocks(windows, min_s, max_s)

    segments: list[tuple[int, int]] = []
    cur_s, cur_e = blocks[0]
    for b_s, b_e in blocks[1:]:
        if (cur_e - cur_s) + (b_e - b_s) <= max_s:
            cur_e = b_e  # 贪心吞并整块（切点收口）
            continue
        if (cur_e - cur_s) >= min_s:
            segments.append((cur_s, cur_e))
            cur_s, cur_e = b_s, b_e
            continue
        # 当前窗 < min_s 且装不下整块：从 b 借到 min_s（b 的长度 > max_s - min_s ≥ need）
        need = min_s - (cur_e - cur_s)
        cur_e = b_s + need
        segments.append((cur_s, cur_e))
        cur_s, cur_e = cur_e, b_e

    if (cur_e - cur_s) < min_s and segments:
        prev_s, prev_e = segments[-1]
        if (prev_e - prev_s) + (cur_e - cur_s) <= max_s:
            segments[-1] = (prev_s, cur_e)  # 并回上一段
            cur_s = cur_e
        else:
            need = min_s - (cur_e - cur_s)
            move = min(need, (prev_e - prev_s) - min_s)  # 上段保住 min_s（组合 >max 时必够挪）
            segments[-1] = (prev_s, prev_e - move)
            cur_s = prev_e - move
    if cur_e > cur_s:
        segments.append((cur_s, cur_e))
    return segments


def _load_instruction(mode: str = "base") -> str:
    """规划指令真源。ref（多参）与 base（首尾帧）各一份：两者的锚定语义不同
    （多参无桥接帧、起止状态进提示词），塞一个文件里改一处漏半处。

    #460：用能力表提示词族选文件，不再直接比较 mode 字面量。"""
    name = ("segment_planner_ref.md"
            if _segment_prompt_family(mode) == "ref" else "segment_planner.md")
    path = PROMPTS_DIR / name
    return path.read_text(encoding="utf-8")


def _extract_json(text: str) -> dict | None:
    """从 LLM 输出抓 JSON：允许 ```json 围栏或裸 JSON。"""
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    candidate = m.group(1) if m else text
    try:
        return json.loads(candidate)
    except json.JSONDecodeError:
        # 尝试截取第一个 { 到最后一个 }
        start, end = candidate.find("{"), candidate.rfind("}")
        if 0 <= start < end:
            try:
                return json.loads(candidate[start:end + 1])
            except json.JSONDecodeError:
                return None
    return None


def parse_segment_plan(text: str, total_s: int, *, mode: str = "base",
                       shot_cuts: tuple[int, ...] | None = None) -> list[SegmentPlan] | None:
    """解析并校验 segment planner 输出。失败返回 None。

    时长上限分路线（ADR 0012）：base 4–10（首尾帧链规划保守档，硬闸不动），
    ref 4–15（59- 节点契约）。两条路线都要求：

    - ``end_hook`` 非空——它是本段「动作落定成什么样」的唯一声明：写段请求拿它
      当约束（issue #95，此前写段器完全看不到），锚帧语义校验拿它当判据；
    - ref 另外要求 ``start_state`` 也非空——多参没有桥接帧，起止状态声明是段间
      叙事衔接的唯一显式依据，缺一个整段产物就不合格（拒收→调用方回退机械拆分）；
    - 给定 ``shot_cuts``（镜头切点表）时两条路线**方向相反**（#343 / spec #342）：
      ref 要求内部段边界落在切点上（「不均匀硬切，边界落在镜头切点」；唯一例外是
      镜头本身超过执行窗口（> MAX_SEG_S）时允许镜内切——长镜头拆段本来就没有切点
      可用）；base 要求内部段边界**避开**切点（段间接缝落在镜头内部，桥接帧作为
      first_frame 才是上一镜的延续，不会与段词打架）。

    严格化只作用于**新写的**规划（本函数解析模型输出）；已落盘的旧 plan.json
    走 ``SegmentPlan.from_dict``，缺键读成空串，不在此处拒收（issue #95）。

    #460：时长档、start_state 必填与边界方向都从能力表提示词族派生，不再裸比较 mode。
    """
    family = _segment_prompt_family(mode)
    limit = MAX_SEG_S if family == "ref" else BASE_MAX_SEG_S
    data = _extract_json(text)
    if not isinstance(data, dict):
        return None
    raw_segments = data.get("segments")
    if not isinstance(raw_segments, list) or not raw_segments:
        return None

    plans: list[SegmentPlan] = []
    for i, item in enumerate(raw_segments):
        try:
            start = int(item["start_s"])
            end = int(item["end_s"])
        except (KeyError, TypeError, ValueError):
            return None
        duration = end - start
        # 硬约束：边界整数（int() 已保证）、时长在本路线档内、递增连续覆盖
        if duration < MIN_SEG_S or duration > limit:
            return None
        if i == 0 and start != 0:
            return None
        if plans and plans[-1].end_s != start:
            return None
        shots = item.get("shots_in_segment", [])
        if isinstance(shots, str):
            shots = [shots]  # 容错
        start_state = str(item.get("start_state", ""))
        end_hook = str(item.get("end_hook", ""))
        # issue #95：末态声明两条路线都必填——写段请求要拿它要求「动作在本段时长内
        # 落定」，锚帧语义校验也要拿它判尾帧到没到；空串放过去等于每段自己随意收尾。
        if not end_hook.strip():
            return None
        if family == "ref" and not start_state.strip():
            return None
        plans.append(SegmentPlan(
            index=i,
            start_s=start,
            end_s=end,
            shots_in_segment=tuple(int(s) for s in shots if isinstance(s, (int, str))),
            summary=str(item.get("summary", "")),
            end_hook=end_hook,
            start_state=start_state,
        ))
    # 最后一段 end 可以略超 total（留余量）但不许欠
    if plans[-1].end_s < total_s:
        return None
    if shot_cuts is not None:
        # 两条路线的边界规则**方向相反**（#343 / spec #342）：多参要求内部段边界落在
        # 切点上（不均匀硬切）；base 要求避开切点（段间接缝落在镜头内部，桥接帧作为
        # first_frame 才是上一镜的延续）。各自只在自己的提示词族里判，别串成一条。
        if family == "ref":
            if not _boundaries_on_cuts(plans, shot_cuts):
                return None
        # 显式点名 base：将来第三条路线传 ``shot_cuts`` 时不许被静默套上 base 语义
        # （``elif not …`` 会把所有非 ref 族都当 base）；family 从能力表来，未知路线兜底
        # 由表统一决定。
        elif family == "base" and not _base_boundaries_off_cuts(plans, shot_cuts):
            return None
    return plans


def _base_boundaries_off_cuts(plans: list[SegmentPlan],
                              shot_cuts: tuple[int, ...]) -> bool:
    """base：每个内部段边界都**不得**落在镜头切点上。

    只判内部边界（``plans[:-1].end_s``）：末段的终点就是全片时长，它本来就在切点表里。
    与多参相反，这里**没有**「超长镜头镜内切」例外需要处理——边界避开切点从来不与
    「长镜头装不进执行窗口」冲突，段边界落在镜头内部正是这条规则要的形态。
    """
    cuts = set(shot_cuts)
    return all(plan.end_s not in cuts for plan in plans[:-1])


def shot_cut_starts(shot_table: str, total_s: float) -> list[int]:
    """从分镜表 ``[Shot N]`` 时间戳抽**镜头起点**（整数秒、钳在 ``[0, total)``）。

    抽取复用 ``segment_prompts.shot_blocks``——base 的切点表与多参的机械窗口都由
    这一份起点派生（spec #342：「切点抽取只有一处实现」）。两套路线的边界规则方向
    相反，但「切点在哪」必须是同一个答案，各写一份迟早改一处漏一处。

    返回**起点序列**而不是完整的切点表：首点非 0 时补 0（``[Shot 1]`` 的起点就是
    0），一个起点都抽不出时返回 ``[]``。这里**不**做「起点不足两个即不可信」的降级
    ——那是 base 切点表自己的口径（见 ``shot_cuts_from_table``），多参拿到空序列时
    退化成整片一个窗口。
    """
    # 延迟导入：本模块被 --brief 快路径直接 import，抽取器拉起的正则与提示词栈
    # 不该压在入口期（理由同 ``plan_segments`` 的延迟导入）。
    from .segment_prompts import shot_blocks  # noqa: PLC0415

    total_int = int(round(total_s))
    if total_int <= 0:
        return []
    blocks = shot_blocks(shot_table)
    # 钳进 [0, total)：时间戳已由 shot_blocks 四舍五入，这里再 round 一次只为读起来
    # 不像是截断（ComfyUI 只有整数时长档，与 shot_blocks 同口径）。
    starts = sorted({int(round(at)) for _n, at, _t in blocks if 0 <= int(round(at)) < total_int})
    if starts and starts[0] != 0:
        starts = [0, *starts]
    return starts


def shot_cuts_from_table(shot_table: str, total_s: float) -> tuple[int, ...] | None:
    """从分镜表 ``[Shot N]`` 时间戳抽镜头切点表（含 0 与总时长）；抽不出返回 None。

    起点由 ``shot_cut_starts`` 提供（与多参机械窗口同一份实现）；本函数只补上自己的
    口径：起点不足两个（没有内部切点）、总时长非正时切点表不可信，返回 None。

    None 是**降级口径**（与多参一致）：分镜表没有时间戳、只规划出单镜、或时间戳彼此
    重合（取整后只剩一个起点）时，切点表不可信，调用方按「不做边界约束」处理——
    约束悄悄变成「所有边界都不合格」和「约束从来没生效」是两种同样坏的静默失效。
    """
    total_int = int(round(total_s))
    if total_int <= 0:
        return None
    starts = shot_cut_starts(shot_table, total_s)
    if len(starts) < 2:
        return None
    return tuple([*starts, total_int])


def _boundaries_on_cuts(plans: list[SegmentPlan], shot_cuts: tuple[int, ...]) -> bool:
    """每个内部段边界要么落在镜头切点上，要么落在超长镜头（> MAX_SEG_S）内部。"""
    cuts = set(shot_cuts)
    spans = sorted((shot_cuts[i], shot_cuts[i + 1]) for i in range(len(shot_cuts) - 1))
    for boundary in (p.end_s for p in plans[:-1]):
        if boundary in cuts:
            continue
        inside_overlong = any(s < boundary < e and (e - s) > MAX_SEG_S for s, e in spans)
        if not inside_overlong:
            return False
    return True


# 直调路径在事件与成本表里的角色名（与 ``role_vision`` 同形）：分段规划此前绕过
# ``run_agent``，等待事件与 token 都不在账上（ADR 0019）。
SEGMENT_PLANNER_ROLE = "role_segment_planner"


def plan_segments(shot_table: str, total_s: float, llm, *, frame_context: str = "",
                  revision_context: str = "", mode: str = "base",
                  shot_cuts: tuple[int, ...] | None = None) -> list[SegmentPlan] | None:
    """调 LLM 规划分段；**回复不合格返回 None**（调用方回退机械拆分）。

    ``shot_table``：阶段 1 的「分镜设计」文本（[Shot N] 描述 + 切点）。
    ``frame_context``：真实关键帧图片的读图结果（``segment_prompts.frame_anchor_context``）。
    分镜表只是**计划**，用户可能复用/修改首帧图；两者冲突时以图片为准，否则
    plan 层会把「空店→猫进门」这类已被图片否定的状态固化进每一段。
    ``revision_context``：用户的累积修订 ＋ 注入优先序（``segment_prompts.render_revision_context``）。
    本函数**不依赖 state**——修订与帧锚一样经显式入参进来，于是「规划层到底看到了什么」
    在调用点一眼可见；issue #26 的断链正是「收了一个没人读的参数」那种形态。

    ``mode="ref"``（多参分段，issue #46）：换 ref 规划指令（镜头切点边界、4–15s、
    起止状态英文进提示词），解析侧同时启用 ref 契约（状态必填 + 切点对齐）。
    ``shot_cuts``：镜头切点表（含 0 与 total），供**方向相反**的两条路线做确定性
    边界校验——ref 要求内部边界**落在**切点上，base 要求**避开**切点；抽不出切点时
    传 None，只靠指令约束。

    **调用走直调等待看门狗**（issue #67 / ADR 0019）：首字节心跳、仅首字节前的卡住
    重试、调用预算与 token 记账都与角色调用同源。两种失败分开表达，别压成一句：

    - **调用失败**（卡住到上限 / 中流断流 / 其他异常）→ 抛 ``RuntimeError``，文案带
      病因与尝试次数。调用方拿它打印「为什么回退」——票面 AC 要求原因与次数可见。
    - **回复不合格**（非 JSON、时长档/切点/状态声明不合契约）→ 返回 None。这是内容
      病，重发同样的问题没有意义，交回调用方回退机械拆分。
    """
    total_int = int(round(total_s))
    frame_block = (
        f"\n{FRAME_CONTEXT_HEADER}\n{frame_context}\n"
        if frame_context.strip() else ""
    )
    revision_block = f"\n{revision_context}\n" if revision_context.strip() else ""
    request = (
        f"{_load_instruction(mode)}\n\n"
        f"视频总时长：{total_int}s\n"
        f"{frame_block}"
        f"{revision_block}"
        f"\n分镜表：\n{shot_table}"
    )
    # 延迟导入：agents 会拉起 langchain 的角色装配栈，而本模块也被 --brief 快路径
    # 直接 import；把这条依赖压在真正调用的那一刻，别拖慢入口。
    from .agents import run_direct_call  # noqa: PLC0415 - 避免入口期拉起角色装配栈

    result = run_direct_call(llm, request, role=SEGMENT_PLANNER_ROLE)
    if not result.ok:
        # 调用失败不可能是「回复不合格」：把带病因与次数的诊断原样交给调用方。
        raise RuntimeError(result.error)
    return parse_segment_plan(result.text, total_int, mode=mode, shot_cuts=shot_cuts)
