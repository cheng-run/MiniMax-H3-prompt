"""打包时段缓存三字段核验（#396 / spec #394 缺陷二）：开跑前清掉不属于本片的残留段。

为什么在这里：2026-12-11 实测同一 ComfyUI 节点被两个会话先后使用、缓存名留空时
共用同一缓存目录，片 A 第 2 段旧缓存被拼进片 B 第一段导出（插件
``exportMode="all"`` 的过期填充只记一行日志、帧照样拼）。项目侧必须在打包（开跑前）
核一次：逐段比对插件段缓存元数据的提示词全文 + 起始帧 + 结束帧对本片段表/段文件，
对不上的段用现行删除件整套硬删。

**这是部分核验，写死在注释里防误读**：画幅、参考图槽、任务模式等指纹字段核不出来
——本仓算不出插件那侧的期望值（如 ``width/task_key/refs`` 含用户在导演台 UI 里的
手改）。所以「核验通过」只证明三字段对得上，**不证明缓存干净**。将来有人想把这道
核验当全量指纹校验用，先读这段。

三条口径（spec #394 Implementation Decisions 锁定，不在此自选）：

- 已通过的段**不核验**（成片证据已交回，缓存只是现场线索）——误删已通过段的缓存
  会动交回的证据链。
- 定位不到缓存根 → 跳过并明写「未能核验段缓存」，不报错、不删、不静默。
- 对不上就整套硬删（``cache.delete_segment_cache``：校验先行、越界零删除、幂等）。
  不做暂存、不设确认钮、无回滚——误杀的代价是导出跳过该段、重跑补回，删除事实由
  返回的核验记录留痕（调用方写进简报/打包报告）。

字段口径经插件源码核实（HEAD ``4c6245e``，2026-12-11 复核）：

- meta 文件 ``seg_{idx:04d}.meta.json``（终稿指纹），键含 ``index/start/end/prompt``。
- ``start/end`` 是**声明坐标**累计帧（``gen_timeline._gen_segment_ranges`` 按
  ``frameCount`` 顺序累加、忽略段内 ``start``）；本仓段表的 ``start_frame/end_frame``
  是导出坐标（成片坐标），逐段差 12 帧——直接拿它比对会把每段都判错位。
- ``prompt`` 是 timeline 段的 ``prompt`` 原文（``SegmentPlan.prompt``，执行期只读，
  指纹在构造时焊死）。本仓打包写进 timeline 的正是段文件全文（strip 后），故逐字
  比对成立。三模式同口径——不存在「某模式提示词经插件剥装饰后不逐字」的豁免：
  spec #394 只许三字段，无模式例外；曾有 fl2v 豁免的说法（2026-12-11 第一棒实现
  时写入）无插件源码依据，已于合并时删（协调会话裁定）。若真实会话里出现 fl2v
  缓存提示词被剥导致误杀，那是以真实物证收窄口径的时机，而不是现在凭注释豁免。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class CacheDeletion:
    """一段被核为「不属于本片」的删除留痕：段号 + 原因 + 对不上的字段（给简报/段卡点名）。"""

    segment: int
    reason: str
    # 对不上的字段名（prompt/start/end 子集）；元数据读不出来时为空元组，原因在 reason 里。
    mismatched_fields: tuple[str, ...] = ()


@dataclass(frozen=True)
class CacheVerification:
    """一次全局核验的结果。

    ``checked=False`` 表示定位不到缓存根、整轮跳过（调用方须明写「未能核验段缓存」），
    与「核了但什么都没删」是两个不同的事实，不许混成一份空清单。
    """

    checked: bool
    deletions: tuple[CacheDeletion, ...] = ()

    @property
    def deleted_segments(self) -> tuple[int, ...]:
        return tuple(item.segment for item in self.deletions)


def declared_range(plan, segment_index: int) -> tuple[int, int]:
    """第 ``segment_index`` 段（1 起）在插件坐标下的 (start, end)：声明帧累计区间。

    为什么不用段表现成的 ``start_frame/end_frame``：那是导出坐标（成片坐标），插件
    指纹里的 ``start/end`` 是声明坐标——两套坐标各段差 12 帧，直接比对等于把每一
    段都判成残留。累计口径与 ``pack._build_timeline`` 写 timeline 时同一条：按段表
    顺序累加 ``declared_frames``。
    """
    start = 0
    for segment in plan.segments:
        end = start + segment.declared_frames
        if segment.index == segment_index:
            return (start, end)
        start = end
    raise ValueError(f"段表里没有第 {segment_index} 段：核验无从下手")


def load_segment_meta(cache_directory: str | Path, segment: int) -> dict | None:
    """读一段插件终稿指纹 meta；文件不在返回 ``None``（没跑过生成，不是残留）。

    坏 JSON 由调用方按「无法证明属于本片」处理——能读到但对不上，与读不到，
    在「留着它拼进成片」这件事上是同一个风险。
    """
    from .cache import _segment_stem

    path = Path(cache_directory) / f"{_segment_stem(segment)}.meta.json"
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"段缓存元数据不是对象：{path}")
    return data


def expected_identity(session_dir: str | Path, plan, segment_index: int) -> dict:
    """本片这一段的期望三字段：提示词全文（段文件 strip 后，与打包写包时同一口径）+ 声明区间。"""
    from .prompts import segment_path

    start, end = declared_range(plan, segment_index)
    text = segment_path(session_dir, segment_index).read_text(encoding="utf-8").strip()
    return {"prompt": text, "start": start, "end": end}


def _mismatched_fields(expected: dict, meta: dict) -> tuple[str, ...]:
    """期望三字段与 meta 实测的差集，按 prompt→start→end 固定序（留痕文案稳定）。

    字段缺失也算对不上（``meta.get`` 取 None 与期望不等）——插件升级删了某键时，
    缺键的旧缓存正是最该清的那种。三字段全模式同口径核（#396 裁定删 fl2v 豁免后
    无模式开关，理由见模块 docstring）。
    """
    return tuple(name for name in ("prompt", "start", "end") if meta.get(name) != expected[name])


def _field_label(mismatched: tuple[str, ...]) -> str:
    labels = {"prompt": "提示词全文", "start": "起始帧", "end": "结束帧"}
    return "、".join(labels[name] for name in mismatched)


def verify_segment_cache(session_dir: str | Path, plan, *,
                         cache_directory: str | Path | None,
                         passed_segments: frozenset[int]) -> CacheVerification:
    """打包时全局核验一次段缓存目录：对不上的段整套硬删并留痕（#396）。

    ``passed_segments`` 由调用方按快照状态给（已通过段不核验）；``cache_directory``
    为 ``None`` 表示定位不到根，整轮跳过（``checked=False``）。删除走
    ``cache.delete_segment_cache``——校验先行、越界抛错由调用方翻码，本函数不吞。

    一采 meta（``.pre.meta.json``）不在核验面内：终稿 meta 对不上时整套删除件会把
    一采一并删（``segment_cache_files`` 含 ``.pre.*``），一采单独残留但终稿缺失时
    插件不会用它拼导出。
    """
    from .cache import delete_segment_cache

    if cache_directory is None:
        return CacheVerification(checked=False)
    directory = Path(cache_directory)
    deletions: list[CacheDeletion] = []
    for segment in plan.segments:
        if segment.index in passed_segments:
            continue
        try:
            meta = load_segment_meta(directory, segment.index)
        except (OSError, ValueError):
            delete_segment_cache(directory, segment.index)
            deletions.append(CacheDeletion(
                segment=segment.index, reason="段缓存元数据无法读取"))
            continue
        if meta is None:
            continue
        expected = expected_identity(session_dir, plan, segment.index)
        mismatched = _mismatched_fields(expected, meta)
        if not mismatched:
            continue
        delete_segment_cache(directory, segment.index)
        deletions.append(CacheDeletion(
            segment=segment.index,
            reason=f"段缓存与本片不符（{_field_label(mismatched)}对不上），已整套删除",
            mismatched_fields=mismatched))
    return CacheVerification(checked=True, deletions=tuple(deletions))


def render_cache_verification_lines(verdict: CacheVerification) -> list[str]:
    """核验结论给简报/打包报告看的话：删了哪几段、为什么；没删就不出现删除字样。

    「无残留的正常盘面简报不出现核验删除字样」（#396 AC）：核过且零删除时返回空表，
    不写一句「核验通过」——正常盘面不该被一段核验记录污染，删除留痕才值得占版面。
    定位不到根例外：必须明写未核验（checked=False），不许静默。
    """
    if not verdict.checked:
        return ["未能核验段缓存：定位不到缓存根，本次开跑没有这道保护"
                "（段缓存可能混入其它片子的残留，导出时留意）。"]
    return [
        f"打包时核验段缓存：第 {item.segment} 段{item.reason}。"
        for item in verdict.deletions
    ]


def cache_deletion_notice(verdict: CacheVerification, segment_index: int) -> str:
    """某一段的删除点名（段卡用）：没删返回空串，删了给「第 N 段：核验删除，原因…」。

    与 ``render_cache_verification_lines`` 同源同一句原因，两处措辞分家等于用户在
    简报和段卡上看到两个版本的「为什么删」。
    """
    for item in verdict.deletions:
        if item.segment == segment_index:
            return f"第 {item.segment} 段：打包时核验删除（{item.reason}）。"
    return ""
