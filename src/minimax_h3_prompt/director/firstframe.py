"""段首帧生图提示词：切镜段（fl2v ``camera_cut``）与 i2v 硬切段（ADR 0043）。

为什么需要这个生产者：L5 规格只给**全片** first/last 出词（`graph/nodes.py` 的
``fl2va_frame_prompts``），切镜段的起点不在上一段终点，它自己的首帧既没有出词口、
也不在导演包里；#137 实跑时用户被要求「首帧自备」，终端连词都不给。

这里复用 `frame_prompt_engineer` 角色（八步骨架、生图纪律与词表都在它的系统提示词里），
只问**一帧**：本段起点那一格。产出落 ``GENxxx/director/firstframe-NN.md``。

#381（ADR 0043）把这条线扩成 i2v 多段的三件事：分段规划后**批量**补齐段 2..N 的
首帧词（盘上已有就跳过）、**按段隔离**的意见清单（追加/撤销/重出，台账留痕）、
以及用户交回段首帧图后的**读图口**（描述 sidecar 落会话目录，按图指纹缓存）。

与 #140／#114 的口径一致：这一份只描述**本段起点画面**，不碰尾帧（尾帧仍走 L4 编辑链）。

**与 ``director/opening_still.py`` 严格分开**：那个模块读用户**已交来的开场首帧图**
（由图生描述，供规划/写段当画面事实）；本模块生产的是逐段首帧的**生图提示词**
（由词生图，用户拿它去 ComfyUI 出图）。#381 加进来的读图口只读**第 2..N 段的**
首帧图（用户在分段规划后逐段交回，先图后词）；开场首帧的读图仍归 ``opening_still``。
"""
from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..image_config import load_frame_image_model
from ..text_patterns import AT_TIMESTAMP as _SHOT_TIME
from ..user_revisions import LAYER_FRAME
from .frame_meta import (
    frame_meta_path,
    merge_frame_meta,
    read_frame_meta,
    sha256_text,
)
from .frames import DirectorPlan, DirectorSegment, needs_first_frame_image
from .planning import DIRECTOR_DIRNAME

FIRSTFRAME_FILENAME = "firstframe-{position:02d}.md"

# 用户挂过的段首帧图路径（#158 贴回画幅核对按它算期望值）。
# 为什么不另建一份文件：sidecar 的契约就是「与正文同生共死」，路径属于这份词的产物，
# 跟模型档、构图字段放一起，续跑读同一个口；换一份清单就多一处会与正文脱节的口径。
FIRST_FRAME_IMAGE_FIELD = "first_frame_image"

_SHOT_HEAD = re.compile(r"\*\*\[Shot\s+(\d+)\]\*\*")
_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


def firstframe_path(session_dir: str | Path, position: int) -> Path:
    """段首帧词的落点：``GENxxx/director/firstframe-NN.md``。"""
    return Path(session_dir) / DIRECTOR_DIRNAME / FIRSTFRAME_FILENAME.format(
        position=position)


def firstframe_meta_path(session_dir: str | Path, position: int) -> Path:
    """段首帧 sidecar 的落点（与正文同名，见 ``frame_meta``）。"""
    return frame_meta_path(firstframe_path(session_dir, position))


def record_first_frame_image(session_dir: str | Path, position: int,
                             image_path: str | Path) -> None:
    """把用户挂过的段首帧图路径写进段首帧 sidecar（#158）。

    贴回成片时项目要知道这一段该是什么画幅（票面：有锚图用锚图，没有才回落关键帧
    画布）。切镜段的首帧图是用户在陪跑里临时给的，盘上没有别的登记处——不记下来，
    续跑那一轮就只剩「元信息缺失」，核对等于没做。
    """
    path = firstframe_path(session_dir, position)
    # 合并而不是整份覆盖：路径与 vocabulary 分属两个写口，各写各的字段。
    merge_frame_meta(
        path,
        {FIRST_FRAME_IMAGE_FIELD: str(image_path)},
        defaults={"kind": "firstframe", "segment": position},
    )


# 逐段首帧读图（#381）：描述 sidecar 落在**会话目录**，不往用户交图的那个目录写。
# 用户的首帧图可以来自任意 ComfyUI 输出目录，往那里写项目 sidecar 等于污染用户文件。
FIRSTFRAME_STILL_KIND = "firstframe_still"
FIRSTFRAME_STILL_FAILURE_LABEL = "段首帧图读图失败"
FIRSTFRAME_STILL_FILENAME = "firstframe-{position:02d}.still.meta.json"


def firstframe_still_sidecar_path(session_dir: str | Path,
                                  position: int) -> Path:
    """本段首帧读图 sidecar 的**完整路径**（会话目录内，与词 sidecar 分开）。"""
    return Path(session_dir) / DIRECTOR_DIRNAME / FIRSTFRAME_STILL_FILENAME.format(
        position=position)


def get_segment_first_frame_description(
        session_dir: str | Path, position: int, *,
        image_path: str | Path | None = None) -> str | None:
    """取本段段首帧图的画面描述（#381）：盘上没有登记图/文件不在返回 ``None``。

    缓存契约复用 ``director.still_description``：图指纹一致就复用、图换了重读并
    覆盖。读图**失败**抛 ``RuntimeError`` 且不落半份 sidecar——调用方要停在写段
    之前，绝不带着「起点画面全靠猜」的段词往下跑（与开场首帧同一口径）。

    ``image_path`` 不给时读本段首帧词 sidecar 里登记的路径（``#158`` 的同一个
    字段），入口在用户交图后已把它记进去；显式传入则用于「刚收图、还没登记」的
    即时读图。
    """
    from .still_description import get_still_description  # noqa: PLC0415 - 避免入口期拉起配置

    if image_path is None:
        meta = read_frame_meta(firstframe_path(session_dir, position)) or {}
        raw = str(meta.get(FIRST_FRAME_IMAGE_FIELD) or "")
        if not raw:
            return None
        image_path = raw
    image = Path(image_path)
    if not image.is_file():
        return None
    return get_still_description(
        image, kind=FIRSTFRAME_STILL_KIND,
        failure_label=FIRSTFRAME_STILL_FAILURE_LABEL,
        sidecar_path=firstframe_still_sidecar_path(session_dir, position))


# 段首帧修订的按段台账（#381）。为什么不塞进全局 ``user_revisions``：那是阶段 1
# 首帧环节的意见真源，按轮累积、整片生效；逐段首帧词要的是「第 2 段的意见只改第 2
# 段」，两者键不同（段号 vs 轮次）、生命周期也不同（重规划后段号会变）。ADR 0043
# 明确「修订按段隔离、不做跨段批量修订」，所以单独一份文件、以段号为键。
FIRSTFRAME_REVISIONS_FILENAME = "firstframe-revisions.json"
# 重出留痕：追加式，只增不改（与 ``frame-rounds.jsonl`` 同一思路，但键是段号）。
FIRSTFRAME_ROUNDS_FILENAME = "firstframe-rounds.jsonl"
# 只开画面级（父 spec US16）：设定问题回阶段 1 重跑，不在这一层改人设/剧情。
# 档名**从 ``user_revisions.LAYER_FRAME`` 派生**，不另写一份 "frame" 字面量（#379 复审
# Standards）：两份字面量里改一份漏一份，工作台按旧档名放行、CLI 按新档名拒绝，同一
# 条修订在两个入口得到两种结论。
FIRSTFRAME_REVISION_LAYER = LAYER_FRAME
# 重出底稿块头（#429）：与尾帧重出的 ``_REDO_BASELINE_HEAD``（tailframe.py）同款纪律——
# 块头只住一处，守卫与留痕问它，不各抄一份字面量（抄错一份、变异锚不到就是假守卫）。
_REDO_BASELINE_HEAD = "【当前首帧词底稿（上一版，本次重出保留其正确部分）】"
# sidecar 里记录**首帧词自身哈希**的字段名（父 spec：原 ``segment_prompt_sha256``
# 因「先图后词」改变了时序，语义改为记录首帧词）。不沿用旧名：尾帧 sidecar 里
# ``segment_prompt_sha256`` 仍指本段视频词，同名不同义会在复审与续跑时互相误读。
FIRSTFRAME_PROMPT_HASH_FIELD = "firstframe_prompt_sha256"


def firstframe_revisions_path(session_dir: str | Path) -> Path:
    """按段修订台账的落点：``GENxxx/director/firstframe-revisions.json``。"""
    return Path(session_dir) / DIRECTOR_DIRNAME / FIRSTFRAME_REVISIONS_FILENAME


def firstframe_rounds_path(session_dir: str | Path) -> Path:
    """重出留痕的落点：``GENxxx/director/firstframe-rounds.jsonl``（追加式）。"""
    return Path(session_dir) / DIRECTOR_DIRNAME / FIRSTFRAME_ROUNDS_FILENAME


def _load_revision_store(session_dir: str | Path) -> dict:
    """读按段修订台账；缺失返回空表，损坏**报错**（意见丢了不能静默）。"""
    path = firstframe_revisions_path(session_dir)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"rounds": {}, "segments": {}}
    except (OSError, ValueError) as exc:
        raise ValueError(f"段首帧修订台账读不回来：{path}：{exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"段首帧修订台账格式不对（应为对象）：{path}")
    data.setdefault("rounds", {})
    data.setdefault("segments", {})
    if not isinstance(data["rounds"], dict) or not isinstance(data["segments"], dict):
        raise ValueError(f"段首帧修订台账格式不对（rounds/segments 应为对象）：{path}")
    return data


def _save_revision_store(session_dir: str | Path, store: dict) -> Path:
    path = firstframe_revisions_path(session_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(store, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def _segment_entries(store: dict, position: int) -> list[dict]:
    """台账里某段的条目（含已撤销的；调用方自己按 ``revoked`` 过滤）。"""
    entries = store["segments"].setdefault(str(position), [])
    if not isinstance(entries, list):
        raise ValueError(f"段首帧修订台账第 {position} 段的条目不是列表")
    return entries


def _next_round(store: dict, position: int) -> int:
    """该段下一个**重出**轮次（1 起、只增不减，与 ``user_revisions.begin_round`` 同义）。

    计数器单独存、且**不参考意见条目的序号**：提意见与重出是两件事（可以攒几条再
    一次重出），共用一只计数器会让「第一次重出」显示成第 2 轮。撤销也改条目但不该
    回收轮次号，否则台账里会出现两行同号，事后无法按轮对齐「这一版是哪一轮产出的」。
    """
    key = str(position)
    next_round = int(store["rounds"].get(key, 0)) + 1
    store["rounds"][key] = next_round
    return next_round


def firstframe_revisions_for(session_dir: str | Path,
                             position: int) -> list[dict]:
    """某段**仍生效**的意见清单（副本）；没有就是空列表。"""
    store = _load_revision_store(session_dir)
    return [dict(entry) for entry in _segment_entries(store, position)
            if not entry.get("revoked")]


def add_firstframe_revision(session_dir: str | Path, position: int, text: str,
                            *, layer: str = FIRSTFRAME_REVISION_LAYER) -> dict:
    """给某段追加一条首帧词意见（只开画面级），返回写入的条目。"""
    if str(layer) != FIRSTFRAME_REVISION_LAYER:
        raise ValueError(
            f"段首帧词只开画面级修订（layer={FIRSTFRAME_REVISION_LAYER}），"
            f"收到 {layer!r}：设定问题请回阶段 1 重跑（父 spec US16）")
    content = str(text).strip()
    if not content:
        raise ValueError("段首帧词修订不能为空")
    store = _load_revision_store(session_dir)
    entries = _segment_entries(store, position)
    # 意见条目自己的序号，与「重出轮次」分开：提意见不等于重出（用户可以攒几条
    # 再一次重出），拿同一只计数器会让「第一次重出」显示成第 2 轮。
    entry_round = max((int(item.get("round", 0)) for item in entries), default=0) + 1
    entry = {
        "round": entry_round,
        "layer": FIRSTFRAME_REVISION_LAYER,
        "text": content,
        "at": datetime.now(timezone.utc).isoformat(),
    }
    entries.append(entry)
    _save_revision_store(session_dir, store)
    return dict(entry)


def revoke_firstframe_revision(session_dir: str | Path, position: int,
                               screen_number: Any) -> dict:
    """按**当前生效清单的 1 起编号**撤销一条，返回被撤销的条目。

    编号取生效清单的位置而不是提出时的轮次：用户照着屏幕念号，撤掉一条后其余条
    重排——与 ``user_revisions.remove_user_revision`` 同一条规则。越界与非法编号
    报错，不静默忽略（否则用户以为撤了、重出后改动还在）。
    """
    store = _load_revision_store(session_dir)
    entries = _segment_entries(store, position)
    active = [entry for entry in entries if not entry.get("revoked")]
    try:
        index = int(screen_number)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"撤销编号必须是数字：{screen_number!r}") from exc
    if not 1 <= index <= len(active):
        raise ValueError(
            f"撤销编号超界：第 {position} 段现有 {len(active)} 条意见，收到 {index}")
    victim = active[index - 1]
    victim["revoked"] = True
    victim["revoked_at"] = datetime.now(timezone.utc).isoformat()
    _save_revision_store(session_dir, store)
    return dict(victim)


def _prompt_body_hash(text: str) -> str:
    """盘上正文（正向提示词 + 换行）的 sha256——与 ``firstframe-NN.md`` 逐字节可比。"""
    return sha256_text(text + "\n") or ""


def _log_round(session_dir: str | Path, row: Mapping[str, object]) -> Path:
    path = firstframe_rounds_path(session_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(dict(row), ensure_ascii=False) + "\n")
    return path


def redo_firstframe_prompt(segment: DirectorSegment, *, llm,
                           shot_table: str, brief,
                           session_dir: str | Path,
                           model: str | None = None,
                           state: Mapping[str, object] | None = None) -> str | None:
    """按本段累积意见重出段首帧词，并把这一轮追加进留痕台账（#381）。

    意见清单按段号取（``firstframe_revisions_for``），重出只写本段——ADR 0043 的
    段间零依赖在产词层的落点。产出失败返回 ``None``（不写半份）；轮次号已经推进，
    台账宁可多一行失败前的轮次也不回退（只增不减）。

    带基线（#429）：请求由 ``write_firstframe_prompt`` 内的
    ``build_firstframe_request`` 拼装，本函数把盘上上一版正文先读出来、以
    ``baseline_text`` 传进去——没有底稿，意见重的只是「从上一版改哪里」这件事模型
    读不到，会从白纸重写，用户上一版满意的部分全丢（与尾帧重出 ``redo_tailframe_prompt``
    同一条纪律）。底稿只系本段，他段原文一字节不读不写。
    """
    resolved_model = model or load_frame_image_model()
    revisions = firstframe_revisions_for(session_dir, segment.index)
    store = _load_revision_store(session_dir)
    round_index = _next_round(store, segment.index)
    _save_revision_store(session_dir, store)
    baseline_path = firstframe_path(session_dir, segment.index)
    baseline_text = (
        baseline_path.read_text(encoding="utf-8")
        if baseline_path.is_file() else "")
    text = write_firstframe_prompt(
        segment, llm=llm, shot_table=shot_table, brief=brief,
        session_dir=session_dir, model=resolved_model, state=state,
        revisions=revisions, revision_round=round_index,
        baseline_text=baseline_text or None)
    if text is None:
        return None
    _log_round(session_dir, {
        "at": datetime.now(timezone.utc).isoformat(),
        "segment": segment.index,
        "action": "redo",
        "round": round_index,
        "revisions": [str(entry.get("text", "")).strip() for entry in revisions],
        "model": resolved_model,
        "prompt_sha256": _prompt_body_hash(text),
    })
    return text


def _shot_blocks(shot_table: str) -> list[tuple[int, float, str]]:
    """``[(镜头号, 起点秒, 原文块)]``；第一镜没有时间戳，起点记 0。"""
    matches = list(_SHOT_HEAD.finditer(shot_table))
    blocks: list[tuple[int, float, str]] = []
    for position, match in enumerate(matches):
        end = matches[position + 1].start() if position + 1 < len(matches) else len(shot_table)
        text = shot_table[match.start():end]
        stamp = _SHOT_TIME.search(text)
        start = 0.0
        if stamp:
            minute, second, millis = (int(part) for part in stamp.groups())
            start = minute * 60 + second + millis / 1000.0
        blocks.append((int(match.group(1)), start, text.strip()))
    return blocks


def _window_blocks(shot_table: str, start_s: float,
                   end_s: float) -> list[tuple[int, float, str]]:
    """本段窗口覆盖到的镜头块（``_shot_blocks`` 的同一份解析结果）。

    切片与镜头号**共用这一份选择**（#299）：两处各写一套边界判断，迟早出现
    「块首写 Shot 2、分镜表节选却从 Shot 1 起」这种自相矛盾的请求。
    """
    blocks = _shot_blocks(shot_table)
    selected: list[tuple[int, float, str]] = []
    for position, block in enumerate(blocks):
        _, shot_start, _ = block
        next_start = (blocks[position + 1][1]
                      if position + 1 < len(blocks) else float("inf"))
        if next_start <= start_s:
            continue
        if shot_start >= end_s:
            break
        selected.append(block)
    return selected


def window_shot_excerpt(shot_table: str, start_s: float,
                        end_s: float) -> tuple[str, bool]:
    """本段窗口覆盖到的镜头原文，以及**是否真的切过**（#301）。

    第二个值供写段请求选措辞：True 表示给的是窗口内切片的镜头，可以说「只取本段
    窗口内」；False 表示解析不出镜头块或窗口内没有镜头，给的是**整表**——调用方
    必须如实说明，不能声称「窗口外镜头已省略」。

    「真的切过」按**是否选出了镜头块**判定，而不是按「原文是否变化」：窗口覆盖全片
    时选中的就是全部镜头，那仍是本段窗口的结论（没有窗口外的镜头可省略），措辞无需
    回落；原文按块重排空行则会让「变化」这个判据随机抖动。
    """
    selected = _window_blocks(shot_table, start_s, end_s)
    if not selected:
        return shot_table.strip(), False
    return "\n\n".join(text for _, _, text in selected), True


def shot_excerpt_for_window(shot_table: str, start_s: float, end_s: float) -> str:
    """本段窗口覆盖到的镜头原文（含起点所在那一镜）。

    段边界按 17k+5 网格落位，经常**切在某个镜头中间**——起点所在那一镜必须收进来，
    否则首帧词会按下一镜写，画面直接从段中开始。

    节选本身委托 ``window_shot_excerpt``（#301）：写段请求与首帧词共用同一次切片，
    两处各切一套就会出现「写段说 Shot 2、首帧词写了 Shot 1」。对外行为逐字不变。
    """
    return window_shot_excerpt(shot_table, start_s, end_s)[0]


def window_shot_numbers(shot_table: str, start_s: float,
                        end_s: float) -> tuple[int, ...]:
    """本段窗口覆盖到的镜头号（含起点所在那一镜）；解析不出镜头块时为空元组。

    #299：画面决策块的块首句「本段只取 Shot N」取这里。空元组由共享渲染器回落成
    「本段时间窗内的镜头」的笼统措辞——不编造一个不存在的镜头号。
    """
    return tuple(number for number, _, _ in _window_blocks(shot_table, start_s, end_s))


def build_firstframe_request(segment: DirectorSegment,
                             shot_table: str, brief, model: str,
                             *, state: Mapping[str, object] | None = None,
                             revisions: Iterable[dict] | None = None,
                             baseline_text: str | None = None) -> str:
    """只问**一帧**的请求：本段起点那一格，不要 last、不要中间节点。

    ``state`` 是阶段 1 的会话状态：分场剧本、人物/道具/背景设计、美术统筹、镜头
    评审锁定、画面细化、身份一致性锁定都在那里。切镜段是新场景，缺了这些设计事实，
    模型只能按剧情摘要自己想一个人——那正是 #137 实跑里「新场景换脸换装」的来源
    （#152）。

    ``state`` 里的 ``user_revisions`` 是**阶段 1 累积的用户修订**：ADR 0043 要求
    逐段首帧词吸收它们，否则用户在开场首帧提的意见到第 2 段就丢了（父 spec US14）。
    ``revisions`` 是**本段自己的**意见清单（按段号隔离，重出时喂进来）；两者分开
    渲染，模型才知道哪些是「整个会话都成立」、哪些只改这一段。

    ``baseline_text``（#429）：本段上一版首帧词正文（重出时的地基）。给了才拼底稿块
    ——首产没有底稿可带，拼一块「当前底稿」空块只会让模型对着空地基猜；重出不带
    底稿，意见重的「从上一版改哪里」模型读不到、从白纸重写（与尾帧重出同一条纪律）。
    块头常量 ``_REDO_BASELINE_HEAD`` 只住此处一处，重出留痕与守卫都问它，不另抄一份。
    """
    # 画布／出图模型／场景词三块与关键帧节点同一份真源（节点侧是私有函数，但两边
    # 描述的是同一件事；另写一份就会各漂）。
    from ..graph.nodes import (  # noqa: PLC0415 - 延迟导入，避免入口期拉起图栈
        _ctx, _frame_canvas_line, _frame_discipline_block, _frame_model_line,
        _scene_terms_block,
    )
    # 修订块的渲染与阶段 1 首帧同一处（编号、累积语义那句话都只住在这里）。
    from ..user_revisions import (  # noqa: PLC0415 - 与节点侧同源
        pending_revisions, render_revision_block,
    )

    state = state or {}
    start_s = segment.start_frame / 24.0
    end_s = segment.end_frame / 24.0
    excerpt = shot_excerpt_for_window(shot_table, start_s, end_s)
    # 八项设计上下文与全片关键帧节点**同名同源**（`state` 键），不另立一套名字：
    # 另立一套就等于同一份设计有两个读法，改一处漏一处时首帧词会按旧设计写。
    design_context = _ctx(
        语言=str(brief.language or ""),
        分场剧本=str(state.get("script") or ""),
        人物设计=str(state.get("character_design") or ""),
        道具设计=str(state.get("prop_design") or ""),
        背景设计=str(state.get("background_design") or ""),
        美术统筹=str(state.get("art_design") or ""),
        画面细化=str(state.get("visual_design") or ""),
    )
    # 两块修订分开说：会话级的是阶段 1 累积（开场首帧提过的意见），段级的是本段
    # 重出时用户针对这一格提的意见。合并成一块会让模型分不清「整片口径」与
    # 「只改这一段」，也违背 ADR 0043「修订按段隔离」。
    revision_blocks: list[str] = []
    session_revisions = render_revision_block(pending_revisions(state))
    if session_revisions:
        revision_blocks.append(
            "【用户累积修订（阶段 1，对整片成立）】\n" + session_revisions)
    segment_revisions = render_revision_block(revisions)
    if segment_revisions:
        revision_blocks.append(
            f"【本段首帧修订（第 {segment.index} 段，历史累积）】\n"
            + segment_revisions)
    revision_section = ("\n\n" + "\n\n".join(revision_blocks)
                        if revision_blocks else "")
    # 重出底稿块（#429）：上一版正文在最前面、标明「保留其正确部分」，意见块随后——
    # 次序即语义：模型先知道地基长什么样，再知道要在哪儿动刀。首产（baseline 为空）
    # 不拼这一块，见函数 docstring。
    baseline_section = ""
    if baseline_text and str(baseline_text).strip():
        baseline_section = (
            f"\n\n{_REDO_BASELINE_HEAD}\n{str(baseline_text).strip()}\n")
    return (
        "只生成**一张**静态生图提示词：下面这一段的**段首帧**（本段第一格画面）。\n"
        "本段是切镜段：起点不在上一段终点（换了空间或时间），所以这一帧必须按本段的\n"
        "镜头描述独立构图，不要延续上一段的画面状态。\n"
        "只输出 `first` 一帧，不要 `last`，不要中间节点。\n\n"
        "【本段】"
        f"第 {segment.index} 段（{segment.type}），"
        f"{start_s:.3f}s–{end_s:.3f}s\n"
        f"【本段剧情】{segment.summary}\n"
        "【本段终点（不要画成首帧）】"
        f"{segment.end_hook}\n"
        "（这是本段**结束时**才达到的落定画面，用来说明运动终点；段首帧要画的是"
        "这一段的**起点**，不要把完成态画进开场。）\n\n"
        f"{design_context}{revision_section}{baseline_section}\n\n"
        f"【本段镜头（分镜表节选）】\n{excerpt}\n\n"
        "【整片分镜表（对照用）】\n"
        f"{shot_table}\n\n"
        "【画布】\n"
        f"{_frame_canvas_line(model, brief.canvases)}\n"
        f"【出图模型】\n{_frame_model_line(model)}\n"
        f"【生图纪律】\n{_frame_discipline_block(model)}\n"
        "【场景词】\n"
        f"{_scene_terms_block(brief)}\n"
        "【原始主题】\n"
        f"{brief.plot}\n"
        "【起步澄清】\n"
        f"{brief.clarifications or '（无）'}\n"
        f"【时长】{brief.duration:g}s\n"
        f"【视觉风格】{brief.style}\n\n"
        "只输出一个 JSON 对象（不要 markdown 围栏）：\n"
        '{"scene_anchor": "…", "first": {"<模型子键>": '
        '{"positive_prompt": "…", "negative_prompt": "", '
        '"composition": "…", "lighting": "…"}}, "continuity_constraints": ["…"]}\n'
    )


@dataclass(frozen=True)
class FirstframeWriteResult:
    """批量产词里**一段**的结果（外部可观察：段号、状态、正文、失败原因）。

    为什么把失败也做成返回值而不是抛异常：ADR 0043 的段是**零依赖**的——一段写不出来
    不该拦住其余段的词（它们各自出图、各自起跑）。失败信息必须带段号回给调用方，
    调用方据此提示用户「补哪一段」；批次本身不整批回滚。
    """

    position: int
    status: str  # "written" | "skipped" | "failed"
    text: str | None = None
    error: str | None = None


def write_firstframe_prompts(plan: DirectorPlan, *, llm,
                             shot_table: str, brief,
                             session_dir: str | Path,
                             model: str | None = None,
                             state: Mapping[str, object] | None = None,
                             ) -> tuple[FirstframeWriteResult, ...]:
    """分段规划后一次补齐**段 2..N** 的段首帧词（#381，ADR 0043）。

    段 1 不在批量范围：它沿用阶段 1 收集的开场首帧图，词早就在那份图之前出过了。
    盘上已有该段的词就跳过——用户可能已经拿它生成过图，重写会让「挂着的那张图」
    与文件里的词不再对应（与尾帧词同一条纪律）。

    **失败不拦后续段**：写不出来的一段记 ``failed`` 并点名段号，已写出的文件原样
    保留、后面的段照常写。这正是「段间零依赖」在产词层的落点。
    """
    resolved_model = model or load_frame_image_model()
    results: list[FirstframeWriteResult] = []
    for segment in plan.segments:
        # 只有真有首帧槽的段才产词；段 1 另走开场首帧图。
        if segment.index <= 1 or not needs_first_frame_image(segment.type, plan.mode):
            continue
        path = firstframe_path(session_dir, segment.index)
        if path.is_file():
            results.append(FirstframeWriteResult(
                position=segment.index, status="skipped",
                text=path.read_text(encoding="utf-8").strip()))
            continue
        try:
            text = write_firstframe_prompt(
                segment, llm=llm, shot_table=shot_table, brief=brief,
                session_dir=session_dir, model=resolved_model, state=state)
        except Exception as exc:  # noqa: BLE001 - 病因原样交回，点名段号再继续
            message = f"第 {segment.index} 段段首帧词写不出来：{exc}"
            print(f"[错误] {message}", flush=True)
            results.append(FirstframeWriteResult(
                position=segment.index, status="failed", error=message))
            continue
        if text is None:
            message = f"第 {segment.index} 段段首帧词没有产出（调用失败或回复里没有正文）"
            print(f"[错误] {message}", flush=True)
            results.append(FirstframeWriteResult(
                position=segment.index, status="failed", error=message))
            continue
        results.append(FirstframeWriteResult(
            position=segment.index, status="written", text=text))
    return tuple(results)


def extract_first_frame(raw: str, model: str) -> dict | None:
    """从角色回复里取出 ``first`` 那一格（含 composition/lighting/negative）。

    返回的是**模型给出的 holder 字典**，不是拼好的正文：正文进可复制文件，其余字段
    进 sidecar（#152）。取不到返回 ``None``。
    """
    text = _FENCE.sub("", raw.strip()).strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return None
    first = data.get("first")
    if isinstance(first, list):
        first = first[0] if first else None
    if not isinstance(first, dict):
        return None
    # 模型档子键优先；其次任何带 positive_prompt 的 dict（角色举例子键与配置不符时）。
    holders = [first.get(model), first]
    holders.extend(value for value in first.values() if isinstance(value, dict))
    for holder in holders:
        if isinstance(holder, dict):
            prompt = holder.get("positive_prompt")
            if isinstance(prompt, str) and prompt.strip():
                return holder
    return None


def extract_first_prompt(raw: str, model: str) -> str | None:
    """从角色回复里取出 ``first`` 的正向提示词；取不到返回 ``None``。"""
    frame = extract_first_frame(raw, model)
    if frame is None:
        return None
    return str(frame["positive_prompt"]).strip()


def write_firstframe_prompt(segment: DirectorSegment, *, llm,
                            shot_table: str, brief, session_dir: str | Path,
                            model: str | None = None,
                            state: Mapping[str, object] | None = None,
                            revisions: Iterable[dict] | None = None,
                            revision_round: int | None = None,
                            baseline_text: str | None = None) -> str | None:
    """为切镜段产出段首帧词并落盘；调用失败返回 ``None``（不写半份）。

    正文只落正向提示词（用户说「复制给生图模型」的就是这一段）；composition /
    lighting / negative_prompt 与模型 provenance 落同名 sidecar，见 ``frame_meta``。

    ``revisions`` 是本段意见清单：调用方（重出）显式传入就用它，否则从按段台账
    现读——批量补缺与重出因此共用同一条注入路径，不会出现「重出带意见、批量不带」。
    ``baseline_text``（#429）是上一版正文：重出时由 ``redo_firstframe_prompt`` 现读
    盘上文件传入，首产恒 ``None``（没有上一版可带）。透传给 ``build_firstframe_request``
    拼底稿块，两处签名同增同改，不在一处藏私货。
    """
    from ..agents import build_role_agents, run_agent  # noqa: PLC0415
    from ..tools.image_prompt_discipline import (  # noqa: PLC0415 - 与写词路径同层
        check_image_prompt, check_self_contained,
    )

    model = model or load_frame_image_model()
    if revisions is None:
        revisions = firstframe_revisions_for(session_dir, segment.index)
    request = build_firstframe_request(
        segment, shot_table=shot_table, brief=brief, model=model, state=state,
        revisions=revisions, baseline_text=baseline_text)
    agents = build_role_agents(
        llm, brief.refs, brief.mode, brief.duration, brief.variant)
    raw = run_agent(agents["frame_prompt_engineer"], request)
    frame = extract_first_frame(raw, model)
    if frame is None:
        print("[警告] 段首帧词没有解析出 first 帧的正向提示词，"
              "原文不落盘（半份词比没有更糟）。")
        return None
    prompt = str(frame["positive_prompt"]).strip()
    # 警告级、不拦产出（ADR 0018 同口径）：生图纪律按档判，自包含对所有档成立。
    # 打在产出那一刻，与尾帧词同一位置——等到出站再报，用户已经拿它去生图了。
    for warning in (*check_image_prompt(prompt, model=model),
                    *check_self_contained(prompt)):
        print(f"[警告] 第 {segment.index} 段段首帧词 "
              f"{warning.code}: {warning.message}", flush=True)
    path = firstframe_path(session_dir, segment.index)
    # 先读旧正文再覆盖：重写（重出）时把上一版的哈希留进 history，事后能回答
    # 「用户挂的那张图是按哪一版词生成的」——先图后词之后，图与词的时间顺序不再是
    # 显然的，provenance 必须落在 sidecar 里（ADR 0043）。
    previous_meta = read_frame_meta(path) or {}
    previous_body = path.read_text(encoding="utf-8") if path.is_file() else None
    stored_history = previous_meta.get("history")
    history = list(stored_history) if isinstance(stored_history, list) else []
    if previous_body is not None:
        history.append({
            "prompt_sha256": sha256_text(previous_body),
            "model": previous_meta.get("model"),
            "revision_round": previous_meta.get("revision_round"),
            "recorded_at": previous_meta.get("at"),
            "replaced_at": datetime.now(timezone.utc).isoformat(),
        })
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(prompt + "\n", encoding="utf-8")
    # 合并而不是整份覆盖：sidecar 的契约是「与正文同生共死」，不是「这一次写什么
    # 就只剩什么」。#158 把用户挂过的首帧图路径记在同一份 sidecar 里，整份覆盖会
    # 静默抹掉它——续跑时尾帧词已在盘上会早退、不再问首帧图，画幅核对就只剩
    # 「元信息缺失」可回落。未知字段一并保留，别的写口将来加字段也不被这里吃掉。
    payload: dict[str, object] = {
        "kind": "firstframe",
        "segment": segment.index,
        "model": model,
        "composition": str(frame.get("composition") or ""),
        "lighting": str(frame.get("lighting") or ""),
        "negative_prompt": str(frame.get("negative_prompt") or ""),
        # 先图后词（ADR 0043）之后，这份 sidecar 记录的是**首帧词自身**的哈希，
        # 与本段视频词无关；尾帧 sidecar 的同名字段仍指视频词，所以这里换新名
        # （父 spec 把字段名交给实现票定）。
        FIRSTFRAME_PROMPT_HASH_FIELD: _prompt_body_hash(prompt),
        "revision_round": revision_round,
        "at": datetime.now(timezone.utc).isoformat(),
        # 段首帧是文生图，没有起点图；保留字段让首帧/尾帧 sidecar 同形（#153）。
        "start_image_sha256": None,
    }
    if history:
        payload["history"] = history
    merge_frame_meta(path, payload)
    return prompt
