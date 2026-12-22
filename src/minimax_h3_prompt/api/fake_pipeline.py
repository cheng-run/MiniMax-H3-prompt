"""确定性桩管线（D4 spec §11）：没有真实模型也能跑完整闭环。

只为 Playwright CI 与本地调试存在：开关**只认环境变量** ``MINIMAX_FAKE_PIPELINE``
（默认关、无 HTTP 入口），``JobRunner`` 在桩模式下根本不调用 ``run_stage1`` /
``run_stage2``——真实与桩互斥，不是「真实路径里多一个 if 换掉回复」。

桩产出的状态与产物仍走**真实落盘路径**（``store.write_text_artifact``），所以浏览器
看到的是和真实跑一样的产物形状；唯一的差别是内容固定。修订会把用户意见拼进固定稿，
让「重跑后文件同步更新」在桩上也可观察。
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..segment_planner import SegmentPlan

from ..kinds import ASSET_KIND_FIELDS, ASSET_MANIFEST_FIELDS
from ..route_capabilities import route_capabilities

# 开关名是启动日志里要被点名的那一个，调用方从常量取，不重抄字符串。
FAKE_PIPELINE_ENV = "MINIMAX_FAKE_PIPELINE"
# 桩阶段 1 造几件资产（D7 修订 #279）：素材集合改由阶段 1 定之后，桩不能再从
# ``brief.refs`` 数件数——阶段 1 的 ref 路线已经拿不到 refs，照旧读会造出 0 件，
# 整条素材循环与 E2E 直接断（假绿：跑完了但一条素材都没经过）。
FAKE_ASSET_COUNT_ENV = "MINIMAX_FAKE_ASSET_COUNT"
FAKE_ASSET_COUNT_DEFAULT = 2
# 故意让「出词节点」漏掉第 K 件（1 起，逗号分隔可多件）：清单里还在、资产图词里没有，
# 用来造出对账失败（缺件）的真实样例。阶段 1 收尾的对账必须当场硬失败并点名。
FAKE_ASSET_DROP_ENV = "MINIMAX_FAKE_ASSET_DROP"
# H3 产物是 736×1280@24fps（帧数表与尺寸同住 ``tools.preflight``）；桩造的视频要与
# 真实产物同档，否则段校验判它不合格——那时只剩「放宽闸门」一条路，而那是 CI 假绿。
H3_VIDEO_FPS = 24
_TRUTHY = frozenset({"1", "true", "yes", "on"})


def fake_pipeline_enabled() -> bool:
    """环境变量开着吗：只认明确真值，其它取值（含空串）一律当关。"""
    return os.environ.get(FAKE_PIPELINE_ENV, "").strip().lower() in _TRUTHY


def segment_video_frames(seconds: float) -> int:
    """这一段该有多少帧：只认 H3 实测档位（4/5/6 秒），档外直接报错。

    桩造件是「用户从 ComfyUI 跑完回交」的替身，而 H3 只有这几档可生成。档外秒数要么是
    规划错了、要么是测试写错了；静默按帧率折算会造出一段只拿得到「无法确证档位」warning
    的视频，CI 会误以为档位已被真实闸门验证（那是假绿）。
    """
    from ..tools.preflight import H3_TIER_FRAMES

    tier = int(round(seconds))
    if tier not in H3_TIER_FRAMES or abs(seconds - tier) > 1e-6:
        raise ValueError(
            f"桩管线只造 H3 实测档位的视频（{sorted(H3_TIER_FRAMES)} 整秒），"
            f"收到 {seconds:g} 秒")
    return H3_TIER_FRAMES[tier]


def ref_segment_video_frames(seconds: float) -> int:
    """多参执行段的帧数：段长是 H3 单体 4–15 秒的整数档，按 24fps 折算。

    与 ``segment_video_frames`` 有意分开：帧数表只校准到 6 秒，7–15 秒档没有实测样本。
    桩按帧率折算造件，真实闸门会给「无法确证档位」的 warning——这是**诚实**的，不冒充
    「档位已核对」；把 7–15 秒也塞进首尾帧链那张表反而是假绿。
    """
    from ..tools.preflight import SEGMENT_MAX_S, SEGMENT_MIN_S

    tier = int(round(seconds))
    if abs(seconds - tier) > 1e-6 or not (SEGMENT_MIN_S <= tier <= SEGMENT_MAX_S):
        raise ValueError(
            f"桩管线只造 {SEGMENT_MIN_S:g}–{SEGMENT_MAX_S:g} 整数秒的多参执行段，"
            f"收到 {seconds:g} 秒")
    return tier * H3_VIDEO_FPS


def _encode_stub_video(path: Path, frames: int) -> Path:
    """用 ffmpeg 现造一段合规 mp4：帧数由调用方按路线算好。

    编码器用 ffmpeg 内置的 ``mpeg4``——不赌发行版带没带 x264，容器仍是真 mp4
    （``ftyp``），读图剥尾帧与拼接都读得动。产物要过**真实**的
    ``preflight.check_segment_video``，桩不为它开后门。
    """
    import subprocess  # noqa: PLC0415 - 只有桩造件这一处需要拉子进程

    from ..tools.preflight import EXPECTED_VIDEO_SIZE
    from ..tools.seam_audit import find_ffmpeg

    width, height = EXPECTED_VIDEO_SIZE
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [str(find_ffmpeg()), "-y", "-hide_banner", "-loglevel", "error",
         "-f", "lavfi", "-i",
         f"testsrc=size={width}x{height}:rate={H3_VIDEO_FPS}",
         "-frames:v", str(frames), "-c:v", "mpeg4", "-q:v", "3",
         "-pix_fmt", "yuv420p", str(target)],
        capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise RuntimeError(
            f"桩管线造段视频失败（ffmpeg 退出 {proc.returncode}）：{proc.stderr[-800:]}")
    return target


def write_segment_video(path: Path, seconds: float) -> Path:
    """首尾帧链的桩段视频（D6-7）：帧数只认 H3 实测档位。"""
    return _encode_stub_video(path, segment_video_frames(seconds))


def write_ref_segment_video(path: Path, seconds: float) -> Path:
    """多参执行段的桩段视频（D7-6）：4–15 整数秒档，帧数按 24fps 折算。"""
    return _encode_stub_video(path, ref_segment_video_frames(seconds))


def write_director_segment_video(path: Path, frames: int) -> Path:
    """导演台段视频的桩件（#264）：帧数由调用方**直传**。

    为什么不复用 ``segment_video_frames``：那张表只认 H3 的 4/5/6 秒档，而导演台的
    执行契约是 17k+5 网格（有引导段导出恒为 17 的倍数）。为让桩也能造件而去放宽档位
    校验，等于把 CI 的档位判据换成桩自己的口径（假绿）。这里只借真实的编码封装。
    """
    if isinstance(frames, bool) or not isinstance(frames, int) or frames <= 0:
        raise ValueError(f"桩导演台视频需要正整数帧数，收到 {frames!r}")
    return _encode_stub_video(path, frames)


def _frame_roles(variant: str) -> tuple[tuple[int, str], ...]:
    # 变体 → 需要的帧位那份知识只住 ``frame_auditor.required_frames``（真实读图也用它）；
    # 桩不另立一张表，否则插进新变体时两边会各说各话。
    from ..tools.frame_auditor import required_frames

    return required_frames(variant)


def _frame_bundle(brief: Any, round_no: int) -> dict[str, Any] | None:
    """按**有效帧变体**要的帧位造一份合法 bundle；无帧路线返回 None。

    #452：不能照 ``brief.variant`` 取——导演台的 variant 是 T2VA 占位（ADR 0024），
    照读会让桩 i2v/fl2v 与真实节点分叉（真实节点用 ``director_frame_variant``
    产根首/尾帧词，桩却一个根帧词都不产，重出入口也就无处可落）。判据与真实
    节点同取 ``director_frame_variant`` 一处，非导演台返回值与原来逐字相同。
    """
    # #459：路线判据统一读能力描述符，桩与真实节点共用一个来源；brief 缺省时
    # 保守按无帧处理（与原委托对空入参返回空串一致）。
    variant = "" if brief is None else route_capabilities(brief).frame_variant
    roles = [role for _picture, role in _frame_roles(variant)]
    if not roles:
        return None
    anchor = f"{brief.plot}，雨夜老城街口，霓虹灯在积水里反光"
    frames: dict[str, list[dict[str, Any]]] = {"first": [], "last": []}
    for role in roles:
        label = "开场" if role == "first" else "收束"
        frames[role].append({
            "frame": role,
            "model_family": "z_image",
            "positive_prompt": (
                f"{brief.plot}，桩管线第 {round_no} 稿的{label}画面，"
                "人物居中，中景，冷蓝霓虹侧逆光，写实电影感"),
            "composition": "中景，人物居中",
            "lighting": "冷蓝霓虹侧逆光",
            "scene_anchor": anchor,
        })
    return {
        "prompt_node_id": "187",
        "scene_anchor": anchor,
        "continuity_constraints": ["人物服装与道具在画面内保持一致"],
        "first": frames["first"],
        "last": frames["last"],
    }


def fake_asset_count() -> int:
    """桩阶段 1 造几件资产：``MINIMAX_FAKE_ASSET_COUNT``（默认 2，0 合法）。

    坏值**直接报错**，不回落默认：这个旋钮是用来造「零资产」与「漏一件」样例的，
    静默回落会让那条用例悄悄测回默认那档，绿得毫无意义（本仓「绝不静默降级」）。
    """
    raw = os.environ.get(FAKE_ASSET_COUNT_ENV, "").strip()
    if not raw:
        return FAKE_ASSET_COUNT_DEFAULT
    try:
        count = int(raw)
    except ValueError as exc:
        raise ValueError(
            f"{FAKE_ASSET_COUNT_ENV} 必须是非负整数，收到 {raw!r}") from exc
    if count < 0:
        raise ValueError(
            f"{FAKE_ASSET_COUNT_ENV} 必须是非负整数，收到 {raw!r}")
    return count


def fake_asset_drops() -> tuple[int, ...]:
    """桩「出词节点」故意漏掉的件号（1 起）；默认空。坏值同样直接报错。"""
    raw = os.environ.get(FAKE_ASSET_DROP_ENV, "").strip()
    if not raw:
        return ()
    drops: list[int] = []
    for part in raw.split(","):
        text = part.strip()
        if not text:
            continue
        try:
            number = int(text)
        except ValueError as exc:
            raise ValueError(
                f"{FAKE_ASSET_DROP_ENV} 只收逗号分隔的件号，收到 {raw!r}") from exc
        if number < 1:
            raise ValueError(
                f"{FAKE_ASSET_DROP_ENV} 的件号从 1 起，收到 {raw!r}")
        drops.append(number)
    return tuple(drops)


def clarification_questions(topic: str, limit: int) -> list[str]:
    """桩澄清问题（#339 / spec #332 E1）：桩模式下不建模型，返回固定问句。

    为什么桩必须覆盖这个端点：创建表单现在**每次提交前都先问一次**，而 E2E 整套
    跑在桩管线上。桩若不接管，澄清端点会去建真模型——CI（无密钥）当场 502、本机
    （有密钥）真的往网关发请求，「桩管线一个模型都不建」这条不变量当场破掉。
    返回的问句写成问号收尾、形状与真实一致（``parse_questions`` 的判据是行内有问号）。
    """
    if limit <= 0:
        return []
    subject = str(topic).strip() or "这个主题"
    questions = [
        f"{subject}——主要人物与关键环境物（窗、门、桌、床）各自在画面的左／右／前／后？",
        "主要人物面朝哪个方向、身体朝向哪一面？",
        "这个场景发生在什么时代、什么季节？",
    ]
    return questions[:limit]


def asset_prompt_text(name: str) -> str:
    """桩资产图词：按语义名固定成一句可直接复制的画面描述（D7-6）。

    词由 ``stage1_state`` 按台账语义名写进 state，出词 job 再经真实的
    ``generation.asset_prompt_for`` 取出来落盘——桩只换「词是谁写的」，取数与落盘
    仍是真实那一份，所以产物的形状与真实跑一致。
    """
    return (f"{name}：成年女性全身正面，米色风衣，黑色长柄伞，雨夜老城街口，"
            "中景，冷蓝霓虹侧逆光，写实电影感（桩管线固定词）")


def asset_proofread_verdict(
    number: int, first_number: int, round_no: int,
) -> tuple[bool, str, dict[str, list[dict[str, str]]]]:
    """桩校对结论：**第 1 件的第一轮**不通过，其余一律通过（D7-6 / #287 / #288）。

    必须确定性：随机或按调用次数会在重跑/续跑时换结论，E2E 就时红时绿。判据用台账
    轮次（``round == 0`` 才是第一轮，与 ``_settle_asset`` 的转移规则同源），不数调用。
    差异清单要提到「词里是什么、图里是什么」，否则卡片上的红框没有内容可读。
    桩**不改写任何词**（#287）：不通过只让这一件退回重交，与真实路径同形。

    第三个返回值是**结构化的**校对结论（#288）：改词作业按它驱动，与真实路径给出的
    ``deviations/omissions`` 同形。引文逐字取自 :func:`asset_prompt_text`。
    """
    if number != first_number or round_no > 0:
        return True, "", {"deviations": [], "omissions": []}
    conclusion = {
        "deviations": [
            {"aspect": "外套", "prompt_quote": "米色风衣", "observed": "深灰外套"},
            {"aspect": "伞", "prompt_quote": "黑色长柄伞", "observed": "透明塑料伞"},
        ],
        "omissions": [],
    }
    return False, (
        "差异清单（桩管线）：词里写的是「米色风衣、黑色长柄伞」，"
        "图里人物穿深灰外套、撑透明塑料伞——外套颜色与伞的材质不一致。"
        "重新生成一张，再交回这一件。"
    ), conclusion


def asset_reword_text(
    prompt: str, deviations: list[dict[str, str]],
) -> str:
    """桩 AI 改词（#288）：只做加法，锁死条目因此逐字仍在。

    真实路径的纪律是「按偏差清单强化原意」；桩用固定句式把偏差涉及的部位写显式，
    判据不依赖模型——E2E 要能确定性走完「校对不通过 → 改词再掷 → 重交 → 定稿」。
    """
    aspects = "、".join(
        str(item.get("aspect") or "").strip() for item in deviations
        if str(item.get("aspect") or "").strip())
    return f"{str(prompt).strip()}；把{aspects or '偏差部位'}的样子写得更具体（桩管线改词）"


def _fake_assets(brief: Any) -> list[tuple[int, str]]:
    """桩阶段 1 造出的资产：``(编号, 语义名)``，编号＝剧本出场序。

    走素材台账的路线（ref 与导演台 r2v）的素材集合**都由阶段 1 自己定**（D7 修订
    #279；r2v 于 2026-12-17 对齐零素材起跑）：件数取 ``MINIMAX_FAKE_ASSET_COUNT``，
    名字按编号起。不产资产图词的路线一件都不造。
    """
    # #459：只认能力表的资产提示词能力，ref 与导演台 r2v 为真、其余路线为假。
    if brief is None or not route_capabilities(brief).emits_asset_prompts:
        return []
    return [(number, f"桩素材{number}")
            for number in range(1, fake_asset_count() + 1)]


def _mainstream_shot_first_frame_bundles(
    brief: Any, round_no: int, shot_numbers: list[int],
) -> list[dict[str, Any]]:
    """桩逐镜首帧词（base I2VA）：每镜一份合法首帧 bundle，与镜头表同号。

    每镜正文带镜号标记，E2E 能断言「第 2 镜首帧词不是第 1 镜那份」；形状与真实
    state 的 ``shot_first_frame_bundles`` 一致（``{"number", "bundle"}`` 列表）。
    """
    base = _frame_bundle(brief, round_no)
    if not isinstance(base, dict):
        return []
    out: list[dict[str, Any]] = []
    for number in shot_numbers:
        one = json.loads(json.dumps(base, ensure_ascii=False))
        for row in one.get("first") or []:
            if isinstance(row, dict) and row.get("positive_prompt"):
                row["positive_prompt"] = (
                    f"第 {number} 镜开场画面（桩管线第 {round_no} 稿）："
                    f"{row['positive_prompt']}")
        out.append({"number": int(number), "bundle": one})
    return out


def _mainstream_per_shot_prompts(brief: Any, round_no: int) -> list[dict[str, Any]]:
    """桩逐镜词（#406）：两镜两份自包含正文，与 ``stage1_state`` 的两镜分镜同号。

    桩只替「谁写这句话」：条目形状与真实逐镜节点一致（``number``/``prompt``），
    落盘仍走 ``jobs._write_per_shot_artifacts`` 那一份真实路径，所以工作台看到的
    逐镜文件形状与真实跑完全一致。第 N 镜的正文带第 N 镜的标记——E2E 要能断言
    「改的是这一镜、文件是这一镜的」。

    I2VA 锚行走与真实节点同一份 ``apply_shot_frame_anchor``：桩不能自己抄一锚行，
    否则真实归一器改了、桩仍按旧形态过 QC，E2E 的绿就是假绿。
    """
    from ..shot_frame_anchor import apply_shot_frame_anchor

    # #459：逐镜锚行变体从能力描述符取；空 brief 保持原委托空串兜底。
    variant = (
        "" if brief is None else route_capabilities(brief).shot_prompt_frame_variant)
    rows = [
        {"number": 1, "prompt": (
            "integrated_multimodal_description:\n"
            "[Shot 1] At 00:00.000, a medium shot of the woman with a black umbrella "
            f"crossing the rainy street（桩管线第 {round_no} 稿逐镜词）。\n\n"
            "overall_soundscape:\n"
            "雨声与脚步声（桩管线）。\n\n"
            "non_diegetic_music:\n"
            "低频弦乐铺底（桩管线）。")},
        {"number": 2, "prompt": (
            "integrated_multimodal_description:\n"
            "[Shot 2] At 00:00.000, a closer shot as she lowers the umbrella and "
            f"looks up（桩管线第 {round_no} 稿逐镜词）。\n\n"
            "overall_soundscape:\n"
            "雨声渐弱，伞面收拢的水声（桩管线）。\n\n"
            "non_diegetic_music:\n"
            "低频弦乐铺底（桩管线）。")},
    ]
    return [
        {"number": row["number"],
         "prompt": apply_shot_frame_anchor(str(row["prompt"]), variant)}
        for row in rows
    ]


def mainstream_rewrite_shots(
    prompts: list[dict[str, Any]], targets: list[int],
    feedback_by_shot: dict[int, str],
) -> list[dict[str, Any]]:
    """桩定向返工（#407）：只动被点名镜，其余条目逐字不变。

    改写只在文末追加一行确定的返工标记（带意见文本）——E2E 与集成用例要
    能断言「第 2 镜改了、其余镜一个字节没动」，标记就是这条断言的物证；
    未命中的镜连字典都原样返回，不重建一份看着像的条目。
    """
    wanted = {int(n) for n in targets or []}
    out: list[dict[str, Any]] = []
    for row in prompts or []:
        if not isinstance(row, dict) or int(row.get("number") or 0) not in wanted:
            out.append(row)
            continue
        feedback = str(feedback_by_shot.get(int(row["number"]), "") or "").strip()
        text = str(row.get("prompt") or "").rstrip()
        marker = f"\n\n（返工：{feedback}）" if feedback else "\n\n（返工：按意见重掷）"
        out.append({"number": int(row["number"]), "prompt": text + marker})
    return out


def mainstream_rewrite_shot_first_frames(
    bundles: list[dict[str, Any]], target: int, feedback: str,
) -> list[dict[str, Any]]:
    """桩逐镜首帧重出：只动目标镜的首帧词，其余镜条目原对象返回。

    与 ``mainstream_rewrite_shots`` 同形（只追加确定标记，E2E 要能断言「目标镜
    变了、其余镜一个字节没动」）；这里存在是为了让续段的桩路径与真实路径共用
    「其余镜逐字节不变」的断言面。
    """
    wanted = int(target)
    marker = (f"\n\n（返工：{feedback.strip()}）" if str(feedback or "").strip()
              else "\n\n（返工：按意见重掷）")
    out: list[dict[str, Any]] = []
    for entry in bundles or []:
        if not isinstance(entry, dict) or int(entry.get("number") or 0) != wanted:
            out.append(entry)
            continue
        one = json.loads(json.dumps(entry, ensure_ascii=False))
        changed = False
        for row in (one.get("bundle") or {}).get("first") or []:
            if isinstance(row, dict) and isinstance(row.get("positive_prompt"), str):
                row["positive_prompt"] = row["positive_prompt"].rstrip() + marker
                changed = True
        if not changed:
            raise RuntimeError(
                f"第 {wanted} 镜首帧包没有可改写的前向提示词，拒绝落盘")
        out.append(one)
    return out


def mainstream_rewrite_shot_table(
    table: str, targets: list[int], feedback_by_shot: dict[int, str],
    fallback_feedback: str = "",
) -> str:
    """桩镜头表定向改写（#450）：只给被点名镜追加确定返工标记，其余块原样。

    与 ``mainstream_rewrite_shots`` 同形：标记是 API/E2E 断言「第 2 镜改了、
    第 1 镜一个字节没动」的物证；用共享的 ``shot_block_line_spans`` 切块，
    与真实路径 ``splice_shot_table_row`` 同一口径，不另写一份切法。
    """
    from ..text_patterns import shot_block_line_spans

    wanted = {int(number) for number in targets or []}
    raw = str(table or "")
    spans = shot_block_line_spans(raw)
    if not spans:
        raise RuntimeError("镜头表为空或没有 [Shot N] 标记，无法按镜重写。")
    missing = sorted(wanted - {number for number, _start, _end in spans})
    if missing:
        raise RuntimeError(f"镜头表里找不到被点名的镜：{missing}")
    pieces: list[str] = []
    cursor = 0
    replaced = 0
    for number, start, end in spans:
        pieces.append(raw[cursor:start])
        block = raw[start:end]
        if number in wanted:
            feedback = str(feedback_by_shot.get(number) or "").strip()
            if not feedback and fallback_feedback.strip():
                feedback = fallback_feedback.strip()
            marker = f"\n（返工：{feedback}）" if feedback else "\n（返工：按意见重掷）"
            body = block.rstrip()
            trailing = block[len(body):]
            block = body + marker + trailing
            replaced += 1
        pieces.append(block)
        cursor = end
    pieces.append(raw[cursor:])
    if replaced == 0:
        raise RuntimeError(f"镜头表里找不到被点名的镜：{sorted(wanted)}")
    return "".join(pieces)


def stage1_state(
    brief: Any, previous: dict[str, Any] | None = None, *,
    shot_table_override: str = "",
) -> dict[str, Any]:
    """固定阶段 1 的 state；轮次与用户意见从 ``previous`` 里现读。

    轮次取「累积修订条数 + 1」而不是 ``_progress``：后者是续跑书签、不保证存在，
    而修订清单是 ``record_user_revision`` 真写进 state 的事实。

    ``shot_table_override``（#450）：镜头表审普通 revise 改过的镜头表在续段
    批准写词时不能被本函数按原稿重出覆盖——覆盖进 ``update["shot_table"]``
    之后，逐镜首帧词、PRE/POST 报告都在同一份修订后的表上重算。
    """
    state = dict(previous or {})
    revisions = [
        str(entry.get("text", "")).strip()
        for entry in state.get("user_revisions") or []
        if isinstance(entry, dict) and str(entry.get("text", "")).strip()
    ]
    round_no = len(revisions) + 1
    # #459：阶段 1 各分支（资产词、逐镜首帧、主流面、逐镜变体、导演台 t2v 形状）
    # 全部从同一个描述符派生；桩不另拼路线判据，才能与真实管线同源。
    capability = route_capabilities(brief)

    assets = _fake_assets(brief)
    script_lines = [
        f"# 分场剧本（桩管线第 {round_no} 稿）",
        "",
        f"主题：{brief.plot}",
        "",
        "分场 1：雨夜街口，人物撑伞走过积水，霓虹在积水里反光。",
        "分场 2：人物停在旧楼门前，收起伞，抬头看向窗内的灯。",
    ]
    if assets:
        script_lines += ["", "参考素材：", *[
            f"- <Picture {number}> {name}" for number, name in assets]]
    if revisions:
        script_lines += ["", "本轮修订：", *[f"- {text}" for text in revisions]]
    shot_lines = [f"# 分镜镜头表（桩管线第 {round_no} 稿）", ""]
    if assets:
        # 多参分镜表按台账语义名与 `<Picture N>` 写（D7 §10）：素材循环与段内子集
        # 都靠这个名字对号，桩不另编一套指称。
        shot_lines += [
            f"[Shot {index}] At 00:{2 * index:02d}.000, a medium shot featuring "
            # #435：r2v 也进统一链 QC 前检，桩镜头行必须带动作词，否则
            # missing_action 阻断项会拦在镜头审（桩不替真实模型造不合规词）。
            f"{name} <Picture {number}> who walks across the wet street, "
            "neon reflecting in the puddles."
            for index, (number, name) in enumerate(assets, 1)]
    else:
        shot_lines += [
            "[Shot 1] At 00:00.000, a medium shot of the woman under a black umbrella "
            "crossing the rainy street.",
            "[Shot 2] At 00:02.000, a closer shot as she lowers the umbrella and looks up.",
        ]
    # 新主干平行链（#406）/ 圆桌声音下线（#409）：判据走能力描述符的
    # ``stage1_mainstream_surface``。命中时同时给出镜头表独立键与逐镜条目；圆桌与
    # 独立声音的字段已随节点下线（#409 全删裁定），桩不再为任何路线写它们——桩与
    # 真实图同源。
    _mainstream = capability.stage1_mainstream_surface
    update: dict[str, Any] = {
        "production_plan": "制作计划：4 秒竖屏短视频，双场景呈现（桩管线）。",
        "director_brief": f"导演阐述：围绕「{brief.plot}」的写实电影感，低饱和冷调（桩管线）。",
        "script": "\n".join(script_lines),
        "character_design": "人物设计：一位成年女性，米色风衣，黑伞（桩管线）。",
        "background_design": "背景设计：雨夜老城街口，霓虹与积水（桩管线）。",
        "prop_design": "道具设计：一把黑伞、一封旧信（桩管线）。",
        "art_design": "美术统筹：冷蓝主调，霓虹点缀，湿反光（桩管线）。",
        "shot_table": "\n".join(shot_lines),
        "visual_design": "画面细化：手持跟随，冷蓝侧逆光，浅景深（桩管线）。",
    }
    if str(shot_table_override or "").strip():
        # #450：镜头表审普通 revise 后的表要在批准写词时原样带过去（见 docstring）。
        update["shot_table"] = str(shot_table_override).strip()
    if capability.emits_asset_prompts:
        # 资产图词一件一份，语义名是台账与阶段 1 之间的唯一对号键（D7 §7）：出词
        # job 用真实的 ``asset_prompt_for`` 按名字取，取不到就硬失败而不是拿邻件顶替。
        # 三类提示词键都**显式**写：整键缺失在 ``image_prompt_variants`` 里是「旧会话」，
        # 会回退设计正文凭空造出道具／场景条目，对账就会算出「多件」。
        drops = set(fake_asset_drops())
        update[ASSET_KIND_FIELDS["character"][0]] = [
            {"name": name, "positive_prompt": asset_prompt_text(name),
             "negative_prompt": "", "locked_features": ["米色风衣", "黑色长柄伞"]}
            for number, name in assets if number not in drops]
        update[ASSET_KIND_FIELDS["prop"][0]] = []
        update[ASSET_KIND_FIELDS["scene"][0]] = []
        # 设计端清单（机器口径）照样列全：漏件只发生在**出词节点**（``MINIMAX_FAKE_ASSET_DROP``
        # 就是照这个形态造样卡的），清单里那一件还在——阶段 1 收尾的对账因此能点名缺件。
        update[ASSET_MANIFEST_FIELDS["character"]] = [name for _n, name in assets]
        update[ASSET_MANIFEST_FIELDS["prop"]] = []
        update[ASSET_MANIFEST_FIELDS["scene"]] = []
    bundle = _frame_bundle(brief, round_no)
    if _mainstream and capability.emits_per_shot_first_frames:
        from ..segment_prompts import shot_blocks

        shot_numbers = [n for n, _s, _t in shot_blocks(update["shot_table"])]
        update["shot_first_frame_bundles"] = (
            _mainstream_shot_first_frame_bundles(brief, round_no, shot_numbers))
    elif bundle is not None:
        update["fl2va_prompt_bundle"] = bundle
    # 新主干平行链（#406）：命中时同时给出镜头表独立键与逐镜条目，落盘走
    # ``jobs._write_stage1_artifacts`` 的真实路径（镜头表落 ``shot-table.md``、逐镜落
    # ``shots/shot-NN.md``）。判据复用上面的 ``_mainstream`` 一处结果，
    # 不另抄一份路线判断。
    if _mainstream:
        update["per_shot_prompts"] = _mainstream_per_shot_prompts(brief, round_no)
        # QC 三门报告（#407）：桩与真实图同源——判据走 ``qc_gates`` 同一份纯函数，
        # 桩只替「谁写词」，不自己发明一份报告形状。报告随 state 落盘，
        # 检查点裁定入口读的是这一份，与真实路径无差别。
        from ..film_lock import FilmLockCard
        from ..qc_gates import (
            entry_shape_inputs, evaluate_post, evaluate_pre, evaluate_sequence)

        table_text = update["shot_table"]
        prompts = update["per_shot_prompts"]
        card = FilmLockCard.from_dict((previous or {}).get("film_lock"))
        # 形状入参同真实图节点一条派生口（#420）：桩只替「谁写词」，接线面与
        # 真实路径同源——桩自写一份 mode 派生就是第二份口径。
        # 文生事实从能力描述符派生（#427 / #459）：只有表内可选的导演台 t2v 才是
        # 无帧、无参考的导演台路线；未知/非法组合的兜底行 selectable=False，保守按
        # 非 t2v，不因夹带的 director_mode 字符串误开 t2v 段形状。
        _director_t2v = bool(
            capability.selectable
            and capability.stage1_mainstream_surface
            and capability.post_stage1_flow == "director_stage2_pack"
            and not capability.emits_frame_prompts
            and not capability.uses_refs)
        shape, duration_s = entry_shape_inputs(
            prompts, table_text, total_duration_s=float(brief.duration),
            director_t2v=_director_t2v)
        reports = {
            "pre": evaluate_pre(table_text).to_dict(),
            "post": evaluate_post(
                table_text, prompts, lock_clauses=tuple(card.appearance),
                entry_shape=shape, segment_duration_s=duration_s,
                frame_variant=capability.shot_prompt_frame_variant).to_dict(),
            "sequence": evaluate_sequence(table_text, prompts).to_dict(),
        }
        update["qc_reports"] = reports
    state.update(update)
    return state



def _tier_durations(total_s: int) -> list[int] | None:
    """把总时长拆成 H3 实测档位（``H3_TIER_FRAMES`` 的 4/5/6 秒），段数取最少。

    DP 而不是贪心：贪心在 13 秒会先拿 6 再卡在 7（拆不出 4/5/6），DP 得 5+4+4。
    总时长 ≤60，这个规模可以忽略。拆不出（如 7 秒）返回 None，由调用方退回等分。
    """
    from ..tools.preflight import H3_TIER_FRAMES

    tiers = tuple(sorted(H3_TIER_FRAMES))
    best: list[list[int] | None] = [None] * (total_s + 1)
    best[0] = []
    for part in range(1, total_s + 1):
        for tier in tiers:
            if tier > part:
                continue
            # 取到局部变量再收窄：mypy 不对下标表达式做 None 收窄
            head = best[part - tier]
            if head is None:
                continue
            candidate = [*head, tier]
            current = best[part]
            if current is None or len(candidate) < len(current):
                best[part] = candidate
    return best[total_s]


def director_plan(mode: str, total_s: float) -> Any:
    """桩导演台规划：帧网格自洽、Σ 导出＝总帧，读回不炸（#262 / #266）。

    长片 ``fl2v``（>10 秒）走**三段**（开场 / 切镜 / 收尾）：E2E 要覆盖切镜段的
    段首图交接与两种按需词，单段表根本走不到那些分支。短 ``fl2v`` 与其余模式仍是
    单段开场——既有用例只验证「有段表」，多造段只会让它们多等几个后台 job。

    帧数取 107/107/119：首两段无引导（声明＝导出 107，17×6+5），收尾有引导（声明
    107 → 导出 119＝17×7），合计 333。目标总帧常不可达（96 帧不在网格上），单段分支
    仍按 ``align_frames`` 向上吸附。
    """
    from types import SimpleNamespace

    from ..director.frames import (
        FPS, DirectorPlan, DirectorSegment, align_frames, give_images_for, is_guided)

    # #459：导演台模式分支改由能力描述符派生，不再裸比 mode 字面量。
    # 只按身份三元组查表：未知/非法模式命中兜底行（selectable=False），不崩，
    # 保守落单段开场且给图槽归零，避免 give_images_for 对键外模式抛错。
    capability = route_capabilities(SimpleNamespace(
        mode="director", variant="T2VA", director_mode=mode))
    _is_i2v = (
        capability.requires_opening_still
        and capability.root_frame_redo_frames == ("first",))
    _is_fl2v = (
        capability.requires_opening_still
        and capability.root_frame_redo_frames == ("first", "last"))

    def _segment(index: int, segment_type: str, start: int,
                 declared: int, export: int) -> Any:
        give_images = (
            give_images_for(segment_type, mode) if capability.selectable else ())
        return DirectorSegment(
            index=index, type=segment_type, guided=is_guided(segment_type),
            start_frame=start, end_frame=start + export,
            declared_frames=declared, export_frames=export,
            summary=f"桩管线导演台第 {index} 段：雨夜街口",
            end_hook=f"桩管线：第 {index} 段结束时画面落定",
            give_images=give_images,
        )

    if _is_i2v and float(total_s) > 24:
        # 三段形态（#386 的 N≥3 分支）：只用来验证「一段交图后其余段的审批卡仍在」，
        # 不追求时长精确——段表校验在规划期已经通过，这里只造形状。
        i2v_triple = (
            _segment(1, "opening", 0, 107, 107),
            _segment(2, "hard_cut", 107, 107, 107),
            _segment(3, "hard_cut", 214, 107, 107),
        )
        return DirectorPlan(mode=mode, total_frames=321, segments=i2v_triple)
    if _is_i2v and float(total_s) > 10:
        # #386：i2v 多段必须先走「先图后词」——段 1 开场 + 段 2 硬切，两段各 107 帧
        # （17×6+5，无引导导出＝声明）。单段分支保持原样：短 i2v 用例（4 秒）走的是
        # 「阶段 2 直接进视频待办」的旧路径，多造段会让那些用例多等两轮审批。
        i2v_pair = (
            _segment(1, "opening", 0, 107, 107),
            _segment(2, "hard_cut", 107, 107, 107),
        )
        return DirectorPlan(mode=mode, total_frames=214, segments=i2v_pair)
    if _is_fl2v and float(total_s) > 10:
        segments = (
            _segment(1, "opening", 0, 107, 107),
            _segment(2, "camera_cut", 107, 107, 107),
            _segment(3, "ending", 214, 107, 119),
        )
        return DirectorPlan(mode=mode, total_frames=333, segments=segments)
    landed = align_frames(round(float(total_s) * FPS))
    segment = _segment(1, "opening", 0, landed, landed)
    return DirectorPlan(mode=mode, total_frames=landed, segments=(segment,))


def director_segment_prompt(plan: Any, segment: Any) -> str:
    """桩导演台段词（#262）：三字段外壳齐全的固定正文，不建模型。

    桩不与真实写段抢道（桩模式 ``build_chat_model`` 一调就抛）：落盘仍走工作台
    执行器那一份真实路径，形状与浏览器看到的完全一致。
    """
    return (
        "integrated_multimodal_description:\n"
        f"[Shot 1] At 00:00.000, a fixed stub establishing shot for director "
        f"segment {segment.index}/{len(plan.segments)}.\n\n"
        "overall_soundscape:\nRain and footsteps (stub).\n\n"
        "non_diegetic_music:\nLow sustained strings (stub)."
    )


def director_rewritten_prompt() -> str:
    """桩改词回复（#397）：带意见改词的合格正文，与 CLI 改词用例同一份形状。

    相对本段起点的时间戳、注记留给组装器注入——过的是同一道真实校验器
    （``validate_director_segment``），不是桩给自己放行。
    """
    return (
        "integrated_multimodal_description:\n"
        "The camera holds on the rain-soaked street outside the shop.\n"
        "[Shot 1] A woman in a grey trench coat turns toward the awning.\n"
        "[Shot 2] At 00:01.000, she opens the envelope and looks up.\n"
        "\noverall_soundscape:\n"
        "Rain taps on the awning while a car passes in the distance.\n"
        "\nnon_diegetic_music:\nN/A"
    )


def director_firstframe_prompt(segment: Any) -> str:
    """桩段首帧词（#264）：不建模型，正文形状与真实产物一致（可直接复制给生图模型）。

    真实写词要走 ``frame_prompt_engineer`` 角色与读图；桩只替「谁写这句话」，落盘与
    产物登记仍走执行器那一份真实路径。
    """
    return (
        f"第 {segment.index} 段段首帧（桩管线）：雨夜老城街口，撑黑伞的成年女性，"
        "中景，冷蓝霓虹侧逆光，写实电影感")


def director_firstframe_still_description(segment: Any) -> str:
    """桩段首帧读图结果（#386）：真实路径读用户交回的图，桩给固定的画面事实。

    读取结果只喂给写段请求的「本段起点画面」块（#382）；桩不建视觉模型、也不打开
    文件，正文仍走真实写段落盘路径。
    """
    return (
        f"第 {segment.index} 段首帧图（桩管线）：雨夜老城街口，撑黑伞的成年女性，"
        "中景，冷蓝霓虹侧逆光，写实电影感")


def director_tailframe_prompt(segment: Any, start_image: str | Path | None) -> str:
    """桩尾帧词（#264）：三段式外壳齐全，起点画面路径原样点出。

    真实路径会先用视觉模型读起点画面再写变换；桩把这一步换成固定文案，避免在 CI
    里建模型或读图。``start_image`` 仍由执行器按真实规则选（本段首帧/上一段末帧）；
    主流 fl2v（#430）执行器不传图（走已批帧词文本口）时这里出文本口文案，不拿
    ``None`` 当路径炸——桩与真实路径同形：有图点名图、没图点名已批文本。
    """
    start_name = Path(start_image).name if start_image else "已批帧词文本"
    return "\n".join([
        f"### 变换指令（第 {segment.index} 段，桩管线）",
        f"以起点画面 {start_name} 为参考，把人物转为回望姿态。",
        "",
        "### 保留项声明",
        "人物服装、道具与场景地标保持不变。",
        "",
        "### 锁死清单",
        "米色风衣；黑色长柄伞。",
    ])


def director_ref_sections(registry: Any) -> Any:
    """桩 r2v 全片定义块（D8-8 / #268）：确定性英文两节，每张登记图都被定义。

    真实路径要走一次模型调用把阶段 1 的中文 ``subject_defs`` 改写成英文；桩只替
    「谁写这句话」，产物形态与 ``refdefs.RefSections`` 完全一致（续跑缓存、登记表
    比对与写段拼装都走真实代码）。语言按校验器口径写成英文，避免 ``BODY_NOT_ENGLISH``。
    """
    from ..director.refdefs import RefSections

    rows = [(int(item[0]), str(item[1])) for item in registry]
    definitions = "\n".join(
        f"<Picture {number}> is a registered reference image for the scene."
        for number, _name in rows)
    retention = "\n".join(
        f"<Picture {number}> fully_preserved." for number, _name in rows)
    return RefSections(
        subject_definitions=definitions,
        retention_analysis=retention,
        registry=tuple(rows),
    )


def director_segment_reply() -> str:
    """桩 r2v 写段回复：只给模型写的那几节，定义块与时间轴注记由真实组装器注入。

    ``<Picture 1>`` 是随手引用的登记图——单段桩片子的登记表至少有一张（起跑闸门
    保证）；段内子集因此由真实的 ``compute_segment_scope`` 算出来，而不是桩另编。
    """
    return (
        "summary:\n"
        "target_video: 4 秒雨夜街口（桩管线）。\n\n"
        "detailed_description:\n"
        "[Shot 1] At 00:00.000, a medium shot of the subject <Picture 1> in the "
        "rainy street, neon reflecting in the puddles.\n\n"
        "overall_soundscape:\n"
        "Rain on the pavement and steady footsteps (stub).\n\n"
        "non_diegetic_music:\n"
        "Low sustained strings (stub)."
    )


class StubChatModel:
    """写段直调用的最小桩：``invoke`` 返回固定正文，不建客户端、不走网络。

    形状按 ``run_direct_call`` 的唯一要求（``invoke(request, config=…)`` →
    带 ``content`` 的对象）裁剪；用量字段缺省即 0（桩不该产生成本数字）。

    ``requests`` 记录每次 ``invoke`` 收到的请求正文（#379 复审 B）：i2v 多段的
    工作台完整写段现在走真实 ``write_director_segments`` + 本桩，端到端用例只能在
    「请求进模型那一刻」断言第 2 段的写段请求带了本段读图描述与累积修订。只加这个
    记录属性，返回值不变——桩仍不参与语义、不改产物。
    """

    def __init__(self, reply: str) -> None:
        self._reply = reply
        self.requests: list[str] = []

    def invoke(self, request: Any, config: Any = None) -> Any:
        from langchain_core.messages import AIMessage

        self.requests.append(str(request))
        return AIMessage(content=self._reply)


def segment_plan(total_s: int) -> list[SegmentPlan]:
    """桩分段规划（D6-1）：把总时长拆成实测帧数表里的档位（4/5/6 秒）。

    真实规划允许 4–10 秒，H3 节点本身支持 4–15 秒整数档；桩只用**实测帧数表**里的档位
    造件，是为了让 CI 能精确判定档位合规，不是生成能力的上限。桩若仍按 10 秒上限等分，
    18 秒会拆成 2×9、24 秒拆成 3×8，这些段在真实闸门上只能拿到「无法确证档位」的
    warning，CI 就证明不了档位合规。拆不出档位组合的时长（如 7 秒）退回等分，让真实
    闸门照常判定——桩不假装合规。``shots_in_segment`` 留空：桩不编造分镜归属。
    """
    from ..segment_planner import BASE_MAX_SEG_S, SegmentPlan

    durations = _tier_durations(int(total_s))
    if not durations:
        count = max(1, math.ceil(total_s / BASE_MAX_SEG_S))
        base = total_s // count
        durations = [base] * count
        durations[-1] += total_s - base * count
    plans = []
    start = 0
    for index, duration in enumerate(durations):
        plans.append(SegmentPlan(
            index=index,
            start_s=start,
            end_s=start + duration,
            shots_in_segment=(),
            summary=f"桩管线第 {index + 1} 段",
            end_hook=f"桩管线：第 {index + 1} 段结束时画面落定",
        ))
        start += duration
    return plans


def segment_prompt(
    plan: SegmentPlan, all_plans: list[SegmentPlan], state: dict[str, Any],
) -> str:
    """桩写段（D6 #246）：不建模型，给一段形状合法、可展示的固定提示词。

    桩不与真实写段抢道：真实路径 ``write_segment_v2`` 会调模型，桩模式
    ``build_chat_model`` 一调就抛。段号与末态声明从规划里现读，让每段正文不同、
    段尾钩子可核对，但不在这里做语义检查（那一步由 ``judge_segment_end_hook``
    桩掉，只产出提示、不阻断段通过，ADR 0039）。
    """
    number = int(plan.index) + 1
    total = len(all_plans)
    lines = [
        f"[Shot 1] At 00:00.000, a fixed stub establishing shot for segment {number}/{total}.",
        f"[Shot 1] At 00:02.000, the stub action settles toward: {plan.end_hook}",
    ]
    return "\n".join(lines)


def segment_tail_description(plan: Any) -> str:
    """桩读图（D6 #246）：尾帧画面固定落在本段末态声明上——供桩管线走通「通过」这一档。"""
    return f"桩读图：第 {int(plan.index) + 1} 段尾帧，画面落在「{plan.end_hook}」。"


def judge_segment_end_hook(end_hook: str, description: str, number: int) -> str:
    """桩语义判据（#270）：第 1 段固定产出一条差异说明，其余段无提示。

    桩管线只保证「通过 + 提示」这条闭环在 CI 有确定性的端到端证据（段卡片显示提示、
    会话仍能跑完拼接），不建模型、不联网。语义判据按 #270 只产出提示、不阻断流程——
    「有差异也照常通过」正是这条桩要证明的行为，不是它证不了闸门有牙齿。
    """
    if int(number) == 1:
        return "桩判据：第 1 段尾帧与本段末态有一处关键事实不一致（固定文案）"
    return ""



__all__ = [
    "FAKE_PIPELINE_ENV",
    "H3_VIDEO_FPS",
    "StubChatModel",
    "asset_prompt_text",
    "asset_proofread_verdict",
    "asset_reword_text",
    "clarification_questions",
    "director_firstframe_prompt",
    "director_ref_sections",
    "director_segment_reply",
    "director_tailframe_prompt",
    "fake_pipeline_enabled",
    "judge_segment_end_hook",
    "ref_segment_video_frames",
    "segment_plan",
    "segment_prompt",
    "segment_tail_description",
    "segment_video_frames",
    "stage1_state",
    "write_director_segment_video",
    "write_ref_segment_video",
    "write_segment_video",
]
