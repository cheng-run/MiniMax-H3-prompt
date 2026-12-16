"""级联重跑（issue #106，设计 §3.8）：改一段之后，让项目侧的「已通过」真正失效。

**为什么必须由项目侧做**：插件的缓存指纹**不含父段身份**（插件勘察 §5.2、§四 第 22
条），改了上游段，下游缓存照样命中——不删就是「重跑」什么都没发生，而界面上一切都
正常。这条是本模块存在的全部理由。

三段口径，各自只住一处（设计 §1 第 3 条）：

- 删哪几个文件 → ``cache.delete_segment_cache``（清单在 ``cache.py``）；
- 作废行怎么写 → ``ledger.log_director_invalidate``（行格式在 ``ledger.py``）；
- 「作废谁、删谁、前 N-1 段不动」→ 本模块。

「子集引用反查」（#434）：素材替换时不能用段号区间算半径——引用关系是
``director/assets-in-segment.json`` 里每段的子集记录（``original``＝全局登记号），
哪个段挂了这件素材就作废哪个段。区间式级联（第 N..末段）与它并存、互不替代：
前者的半径来自段序依赖，后者的半径来自子集引用——两处各问各的来源。

「fl2v 换图三档」（#431）：换图作废的半径既不是段号区间也不是子集引用，而是
**帧槽语义**——开场图是开场段的起点、某段尾帧图是本段终点兼紧邻下一引导段的
起点、全片终帧图是末段的终点。三档各问各的槽位事实（``needs_first_frame_image``
/ ``needs_tailframe`` / ``is_guided`` 现推），判定只住 ``fl2v_image_swap_*`` 三个纯
函数一处，执行复用 ``subset_cascade_rerun`` 的先校验后删纪律；换图点名的词文件
（段词/首帧词/尾帧词）在 ``fl2v_image_swap_derived`` 里扩收，只删缓存不删词等于
让旧词继续生效，「作废」三字才落得了地。

「i2v 换图两档」（#429）：同样的帧槽语义、不同的半径事实——i2v 硬切段互不引用
（ADR 0043 决定 3），换任一段首帧图只废本段、换开场图只废开场段，两档都不级联。
判定只住 ``i2v_image_swap_*`` 纯函数一处：开场档半径可复用 ``fl2v_image_swap_opening``
（同一「只有第 1 段」事实，不另抄一份），段首帧档问给图契约现推首帧槽、不抄
``hard_cut`` 字面量。派生件收录与 fl2v 同口——只收被废段自己的段词与首帧词，
不收尾帧词（i2v 无尾帧槽），不收紧邻下一段任何文件（硬切不引用，收录即越界）。

**第 N 段自己也要作废＋删**（设计只写了「第 N+1..」，这里按票面口径扩到含 N）：

- 不作废 N 的通过行：陪跑按账跳过它，用户输入的「重跑第 N 段」被静默吞掉；
- 不删 N 的缓存：陪跑下一次回车时读到**旧**帧文件，照样判通过（更坏——假绿）。

**「不追随下游」选项**（``follow_downstream=False``，#384）：i2v 多段的执行段从**自己的**
段首帧起跑、段间零依赖（ADR 0043 决定 3），重跑第 k 段不改变第 k+1..N 段的输入——
把下游一并作废只会让用户为整条尾巴重付。该模式下只作废/删本段，且**不删尾帧派生件**
（它们锚在上一段的末帧上，重跑本段不会让它们过期；i2v 硬切段本来也不产尾帧词）。
默认 ``True`` 保持旧口径，fl2v 的连续段级联逐字不变。
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from . import cache, ledger


@dataclass(frozen=True)
class CascadeResult:
    """一次级联做了什么。``deleted`` / ``derived_deleted`` 都是**实际**删掉的路径。

    分两栏：「缓存」是插件的段缓存（在 ComfyUI output 下），「派生件」是项目侧由旧末帧
    写出的尾帧文档与末帧导出图（在会话目录下）。两处根不同，删失败时能直接看出是哪边。

    ``follow_downstream`` 记这次走的是哪条口径（#384）——出站文案要靠它决定是念
    「第 N..末段」还是只念本段；默认 ``True`` 与旧级联一致。
    """

    from_segment: int
    total_segments: int
    invalidated: tuple[int, ...]
    deleted: tuple[Path, ...]
    derived_deleted: tuple[Path, ...] = ()
    follow_downstream: bool = True


def _validate_range(from_segment: int, total_segments: int) -> None:
    """段号与段数的合法性（作废、删缓存、删派生件三处共用同一判据）。"""
    if (isinstance(total_segments, bool) or not isinstance(total_segments, int)
            or total_segments < 1):
        raise ValueError(f"段数必须是正整数，实际 {total_segments!r}")
    if (isinstance(from_segment, bool) or not isinstance(from_segment, int)
            or not 1 <= from_segment <= total_segments):
        raise ValueError(
            f"要重跑的段号必须在 1..{total_segments} 之间，实际 {from_segment!r}"
            "（越界会删到段表之外的段，或让整条时间线看起来像没跑过）")


def affected_segments(from_segment: int, total_segments: int, *,
                      follow_downstream: bool = True) -> tuple[int, ...]:
    """这次级联波及的段号：默认第 N..末段；``follow_downstream=False`` 时只有本段（纯函数）。

    作废与删除必须走**同一个区间**：两处各写一份 range，将来改一处就会长出
    「作废了但没删」这类半失效状态，而它看起来一切正常。

    不追随下游只作废本段（#384）：i2v 多段的执行段段间零依赖（ADR 0043 决定 3），
    上游/下游的通过行与缓存都是**下一次重跑的有效输入**，不该跟着作废。
    """
    if not follow_downstream:
        return (from_segment,)
    return tuple(range(from_segment, total_segments + 1))


def referencing_segments(
        subsets: Mapping[int, Sequence[Mapping[str, object]]],
        *, original: int) -> tuple[int, ...]:
    """按子集引用反查：哪些段的段内子集里挂着全局登记号 ``original`` 这件素材（#434，纯函数）。

    反查的来源只有一份——写段期落的 ``director/assets-in-segment.json``
    （``load_segment_assets`` 的输出），不维护第二份引用表：第二份表迟早会与子集表
    分家，接口「引用集 == 作废集」就只剩各自绿（同一语义一处口径）。

    认 ``original`` 不认 ``name``：语义名只是台账的显示字段，改名就对不上；登记号
    是子集与预算对齐的键（CONTEXT「段内素材子集」）。登记号无法对数字段号——
    坏了就按「没挂」读而不是抛错：子集表坏段已被打包期点名，替换入口不该再炸
    第二次。
    """
    hits: list[int] = []
    for segment, entries in subsets.items():
        for entry in entries:
            raw = entry.get("original")
            if isinstance(raw, bool) or not isinstance(raw, int):
                continue
            if raw == original:
                hits.append(int(segment))
                break
    return tuple(sorted(hits))


def subset_cascade_derived(
        directory: str | Path, segments: Sequence[int], *,
        segment_types: Mapping[int, str], mode: str) -> tuple[Path, ...]:
    """子集反查级联要一起删的项目侧派生件（纯函数：只算路径，不碰磁盘，#434）。

    只收**被作废段自己的**尾帧文档（该段类型在本模式下要终点画面时）与
    **锚在它末帧上的**末帧导出图（下一段也要写尾帧词时——导出图只为下一段的
    尾帧词生产而存在，见 ``jobs._director_start_image`` 的引导段分支）——与区间级联
    的 ``cascade_derived_artifacts`` 同一派生件命名口，两处各写一份文件名就是两份
    口径。判据问 ``tailframe.needs_tailframe``，不写类型字面量：r2v 没有 fl2v 的帧槽
    （``give_images_for`` 对 r2v 恒只给参考素材），照类型名判会把不在本模式的派生件
    也排进来。段类型不在表里按「没有」读——那是坏段表，打包期会先点名；这里默默
    补一个不存在的类型只会把错误藏深。
    """
    from .tailframe import last_frame_png_path, needs_tailframe, tailframe_path

    total = max(segment_types) if segment_types else 0
    documents: list[Path] = []
    images: list[Path] = []
    for segment in segments:
        segment_type = segment_types.get(segment)
        if segment_type is not None and needs_tailframe(segment_type, mode):
            documents.append(tailframe_path(directory, segment))
        nxt = segment_types.get(segment + 1)
        if segment < total and nxt is not None and needs_tailframe(nxt, mode):
            images.append(last_frame_png_path(directory, segment))
    return tuple(documents + images)


def subset_cascade_rerun(
        directory: str | Path, *, segments: Sequence[int],
        segment_types: Mapping[int, str], mode: str,
        cache_directory: str | Path | None = None,
        reason: str | None = None) -> CascadeResult:
    """只作废 ``segments`` 这几段（子集引用反查的结果，#434）：作废通过行＋删缓存与派生件。

    与区间级联（``cascade_rerun``）同纪律、先校验再删、最后写作废行：校验跑完
    之前一个文件都不删，删除失败时一行作废都不写（理由见 ``cascade_rerun`` 的
    docstring，这里不复述）。差别只有半径来源——调用方先反查出引用段集合，这里
    只执行它给的集合，不自己再按段号区间扩：扩区间就是把「只废引用段」写回
    「废整条尾巴」，本票要防的正是这个。

    ``CascadeResult.from_segment`` 记集合里最小的段号（空集记 0）：这个字段是
    区间级联的旧口径，只在出站文案里决定念法；子集级联的真实半径看
    ``invalidated`` 与已删派生件，不读 ``from_segment`` 推区间。
    """
    ordered = tuple(sorted({int(segment) for segment in segments}))
    if not ordered:
        return CascadeResult(
            from_segment=0, total_segments=max(segment_types, default=0),
            invalidated=(), deleted=(), derived_deleted=(),
            follow_downstream=False)
    total = max(segment_types)
    for segment in ordered:
        if not 1 <= segment <= total:
            raise ValueError(
                f"要作废的段号 {segment} 不在 1..{total} 之间"
                "（越界会删到段表之外的段，或让整条时间线看起来像没跑过）")
    cache_targets = (
        [path for segment in ordered
         for path in cache.segment_cache_files(cache_directory, segment)]
        if cache_directory is not None else [])
    derived_targets = subset_cascade_derived(
        directory, ordered, segment_types=segment_types, mode=mode)
    if cache_directory is not None:
        cache.assert_files_inside(cache_directory, cache_targets, what="缓存目录")
    cache.assert_files_inside(directory, derived_targets, what="会话目录")

    deleted = (
        cache.delete_files_under(cache_directory, cache_targets, what="缓存目录")
        if cache_directory is not None else ())
    derived_deleted = cache.delete_files_under(
        directory, derived_targets, what="会话目录")

    passed = ledger.passed_director_rows(directory)
    invalidated = tuple(segment for segment in ordered if segment in passed)
    note = reason or "素材替换：子集引用反查作废（#434）"
    for segment in invalidated:
        ledger.log_director_invalidate(directory, segment=segment, reason=note)

    return CascadeResult(
        from_segment=ordered[0], total_segments=total,
        invalidated=invalidated, deleted=deleted,
        derived_deleted=derived_deleted, follow_downstream=False)


# ---------------------------------------------------------------------------
# fl2v 换图三档（#431）：半径只问帧槽契约，不抄段类型字面量
# ---------------------------------------------------------------------------

def fl2v_image_swap_opening(
        segment_types: Mapping[int, str], *, mode: str,
) -> tuple[int, ...]:
    """换开场图作废的段（#431 第一档，纯函数）：只有开场段（第 1 段）。

    开场图是开场段的起点画面，开场段词与开场帧词（首帧词档）都按它写的——换图
    只废第 1 段，不级联（#429 的 i2v 开场档同口径、同一半径来源）。
    """
    first = min(segment_types) if segment_types else 0
    return (first,) if first == 1 else ()


def fl2v_image_swap_segment_tail(
        segment_types: Mapping[int, str], *, segment: int, mode: str,
) -> tuple[int, ...]:
    """换某段尾帧图作废的段（#431 第二档，纯函数）：本段＋紧邻下一引导段。

    本段尾帧图既是本段终点画面、也是紧邻下一引导段的首帧语义（引导段起点即上一段
    终点）——下一段若是引导段，它的段词与尾帧词都按这张旧图写的，留着等于拿旧锚
    点继续出片。下一段不是引导段（切镜/开场类，起点不在上一段终点）时不连带：
    半径问 ``is_guided`` 现推，不抄类型表。
    """
    from .frames import is_guided

    total = max(segment_types) if segment_types else 0
    if not 1 <= segment <= total:
        raise ValueError(
            f"要换尾帧图的段号 {segment} 不在 1..{total} 之间"
            "（越界会把作废半径引到段表之外）")
    hits = [segment]
    nxt_type = segment_types.get(segment + 1)
    if nxt_type is not None and is_guided(nxt_type):
        hits.append(segment + 1)
    return tuple(hits)


def fl2v_image_swap_film_end(
        segment_types: Mapping[int, str], *, mode: str,
) -> tuple[int, ...]:
    """换全片终帧图作废的段（#431 第三档，纯函数）：只有末段。

    全片终帧图是末段承诺的终点画面（``pack._plan_media`` 单段挂开场段、多段挂
    末段的同一口径）——只废末段承诺终点画面的部分（末段尾帧词与末段段词），
    其它段一字不动。
    """
    last = max(segment_types) if segment_types else 0
    return (last,) if last >= 1 else ()


def fl2v_image_swap_derived(
        directory: str | Path, segments: Sequence[int], *,
        segment_types: Mapping[int, str], mode: str) -> tuple[Path, ...]:
    """换图三档要删的**词文件**（纯函数：只算路径，不碰磁盘，#431）。

    三类，按档点名、不摊到半径外任何一段：

    - **段词**（``segment_path``）：被废段的运动词按旧图写的画面事实，必须删了
      才算作废——只删缓存留词，段循环下一判读到词在盘上直接跳过重产，作废等于
      没发生（与区间级联删派生件同一条纪律）。
    - **首帧词**（``firstframe_path``）：只在该段有首帧槽（``needs_first_frame_image``
      现推）时收——开场段无独立首帧词文件（开场画走阶段 1 的开场首帧），把它列
      进来只会删一个不存在的文件并误导人以为开场有这一档。
    - **尾帧词**（``tailframe_path``）：沿用 ``subset_cascade_derived`` 的既有收录
      口（该段类型在本模式下要终点画面时）——同一派生件命名口只住一处，
      ``needs_tailframe`` 现问给图契约，不在此另写类型字面量。

    末帧导出图不进这张表：它由下一段尾帧词生产时按需重导出（``_director_start_image``
    口），换图不改变上一段视频本身，留着它无害——删它等于逼下一段重走一次剥帧。
    与 ``subset_cascade_derived`` 并存而非改它：#434 的派生件清单是 r2v 素材替换的
    验收面，动它会把两票的半径混成一份口径。
    """
    from .firstframe import firstframe_path
    from .frames import needs_first_frame_image
    from .prompts import segment_path
    from .tailframe import needs_tailframe, tailframe_path

    ordered = tuple(sorted({int(segment) for segment in segments}))
    paths: list[Path] = []
    for segment in ordered:
        segment_type = segment_types.get(segment)
        if segment_type is None:
            continue
        # 段词收录行须与 i2v ``i2v_image_swap_derived`` 的同名行可区分（#431 变异锚
        # 唯一性）：下一行挂 fl2v 三档特有的尾帧词收录，锚点选三行连文唯一命中。
        paths.append(segment_path(directory, segment))
        if needs_first_frame_image(segment_type, mode):
            paths.append(firstframe_path(directory, segment))
        if needs_tailframe(segment_type, mode):
            paths.append(tailframe_path(directory, segment))
    return tuple(paths)


def fl2v_image_swap_rerun(
        directory: str | Path, *, segments: Sequence[int],
        segment_types: Mapping[int, str], mode: str,
        cache_directory: str | Path | None = None,
        reason: str | None = None) -> CascadeResult:
    """换图三档执行（#431）：删词文件＋作废通过行＋删段缓存，与 ``subset_cascade_rerun`` 同纪律。

    先校验再删、最后写作废行——校验跑完之前一个文件都不删，删除失败时一行作废
    都不写（理由见 ``subset_cascade_rerun`` 的 docstring，这里不复述）。差别只有
    删除面：``subset_cascade_rerun`` 删的是派生件（尾帧文档＋末帧图），换图还要
    删**段词与首帧词**——不删，步进机下一判读到旧词在盘上会直接放行，作废落空。

    ``CascadeResult.deleted`` 记段缓存（插件侧），``derived_deleted`` 记项目侧词
    文件与末帧导出图，两栏分开供上层文案点名。``from_segment`` 记集合最小段号
    （空集记 0），与子集级联同一旧口径，不从它推区间。
    """
    ordered = tuple(sorted({int(segment) for segment in segments}))
    if not ordered:
        return CascadeResult(
            from_segment=0, total_segments=max(segment_types, default=0),
            invalidated=(), deleted=(), derived_deleted=(),
            follow_downstream=False)
    total = max(segment_types)
    for segment in ordered:
        if not 1 <= segment <= total:
            raise ValueError(
                f"要作废的段号 {segment} 不在 1..{total} 之间"
                "（越界会删到段表之外的段，或让整条时间线看起来像没跑过）")
    cache_targets = (
        [path for segment in ordered
         for path in cache.segment_cache_files(cache_directory, segment)]
        if cache_directory is not None else [])
    derived_targets = tuple(
        fl2v_image_swap_derived(
            directory, ordered, segment_types=segment_types, mode=mode)
        + subset_cascade_derived(
            directory, ordered, segment_types=segment_types, mode=mode))
    if cache_directory is not None:
        cache.assert_files_inside(cache_directory, cache_targets, what="缓存目录")
    cache.assert_files_inside(directory, derived_targets, what="会话目录")

    deleted = (
        cache.delete_files_under(cache_directory, cache_targets, what="缓存目录")
        if cache_directory is not None else ())
    derived_deleted = cache.delete_files_under(
        directory, derived_targets, what="会话目录")

    passed = ledger.passed_director_rows(directory)
    invalidated = tuple(segment for segment in ordered if segment in passed)
    note = reason or "换图：帧槽半径作废（#431）"
    for segment in invalidated:
        ledger.log_director_invalidate(directory, segment=segment, reason=note)

    return CascadeResult(
        from_segment=ordered[0], total_segments=total,
        invalidated=invalidated, deleted=deleted,
        derived_deleted=derived_deleted, follow_downstream=False)


# ---------------------------------------------------------------------------
# i2v 换图两档（#429）：硬切互不引用——半径恒单段，问给图契约现推首帧槽
# ---------------------------------------------------------------------------

def i2v_image_swap_opening(
        segment_types: Mapping[int, str], *, mode: str,
) -> tuple[int, ...]:
    """换开场图作废的段（#429 第一档，纯函数）：只有开场段（第 1 段）。

    半径事实与 fl2v 开场档同一条（「开场图是开场段的起点」），直接委托
    ``fl2v_image_swap_opening``——另写一份 ``return (1,)`` 就是第二份口径，
    两处各改一处迟早分家（本仓「同一语义只许一处口径」）。硬切段起点不在
    上一段终点（ADR 0043），所以不连带任何下游段。
    """
    return fl2v_image_swap_opening(segment_types, mode=mode)


def i2v_image_swap_segment_first_frame(
        segment_types: Mapping[int, str], *, segment: int, mode: str,
) -> tuple[int, ...]:
    """换任一段首帧图作废的段（#429 第二档，纯函数）：只有本段。

    本段首帧图是本段唯一画面来源（硬切段零依赖，ADR 0043 决定 3）——换图只废
    本段段词与本段首帧词，不连带紧邻下一段：下一段起点是它自己的首帧词与首帧图，
    与本段像素无关。是否真有首帧槽问 ``needs_first_frame_image`` 给图契约现推，
    不在此抄 ``hard_cut`` 字面量（开场段同样有首帧槽，统一走这一档判定）。
    无首帧槽的段抛 ``ValueError``——调用方翻成 422 点名「没有首帧图槽」。
    """
    from .frames import needs_first_frame_image

    total = max(segment_types) if segment_types else 0
    if not 1 <= segment <= total:
        raise ValueError(
            f"要换首帧图的段号 {segment} 不在 1..{total} 之间"
            "（越界会把作废半径引到段表之外）")
    segment_type = segment_types.get(segment)
    if segment_type is None or not needs_first_frame_image(segment_type, mode):
        raise ValueError(
            f"第 {segment} 段（{segment_type or '未知类型'}）没有首帧图槽："
            "这类段在本模式下不起跑于本段首帧图，换图无从作废。")
    return (segment,)


def i2v_image_swap_derived(
        directory: str | Path, segments: Sequence[int], *,
        segment_types: Mapping[int, str], mode: str) -> tuple[Path, ...]:
    """i2v 换图两档要删的**词文件**（纯函数：只算路径，不碰磁盘，#429）。

    两类，按档点名、不摊到半径外任何一段：

    - **段词**（``segment_path``）：被废段的运动词按旧首帧图写的画面事实；
    - **首帧词**（``firstframe_path``）：只在该段有首帧槽（``needs_first_frame_image``
      现推）时收——第 1 段（opening）同样有首帧槽，但它没有独立首帧词文件
      （``write_firstframe_prompts`` 只产段 2..N，盘上压根没有这一份）；列进来
      只会删一个不存在的文件并误导人以为开场有这一档。

    不收尾帧词：i2v 没有尾帧槽（``give_images_for`` 对 i2v 只给 ``first``），
    收录它等于替不存在的槽位扩半径。不收下一段的任何文件：硬切互不引用，
    「顺手连带」就是票面明文禁止的级联。
    """
    from .firstframe import firstframe_path
    from .frames import needs_first_frame_image
    from .prompts import segment_path

    ordered = tuple(sorted({int(segment) for segment in segments}))
    paths: list[Path] = []
    for segment in ordered:
        segment_type = segment_types.get(segment)
        if segment_type is None:
            continue
        paths.append(segment_path(directory, segment))
        if segment > 1 and needs_first_frame_image(segment_type, mode):
            paths.append(firstframe_path(directory, segment))
    return tuple(paths)


def i2v_image_swap_rerun(
        directory: str | Path, *, segments: Sequence[int],
        segment_types: Mapping[int, str], mode: str,
        cache_directory: str | Path | None = None,
        reason: str | None = None) -> CascadeResult:
    """换图两档执行（#429）：删词文件＋作废通过行，与 ``fl2v_image_swap_rerun`` 同纪律。

    先校验再删、最后写作废行——校验跑完之前一个文件都不删，删除失败时一行作废
    都不写（理由见 ``subset_cascade_rerun`` 的 docstring，这里不复述）。差别只有
    删除面：``i2v_image_swap_derived`` 只收段词与首帧词，不收 ``subset_cascade_derived``
    的尾帧文档与末帧导出图（i2v 无尾帧槽位，收录即越界删他段派生件）。

    ``from_segment`` 记集合最小段号（空集记 0），与子集级联同一旧口径，不从它推区间。
    """
    ordered = tuple(sorted({int(segment) for segment in segments}))
    if not ordered:
        return CascadeResult(
            from_segment=0, total_segments=max(segment_types, default=0),
            invalidated=(), deleted=(), derived_deleted=(),
            follow_downstream=False)
    total = max(segment_types)
    for segment in ordered:
        if not 1 <= segment <= total:
            raise ValueError(
                f"要作废的段号 {segment} 不在 1..{total} 之间"
                "（越界会删到段表之外的段，或让整条时间线看起来像没跑过）")
    cache_targets = (
        [path for segment in ordered
         for path in cache.segment_cache_files(cache_directory, segment)]
        if cache_directory is not None else [])
    derived_targets = i2v_image_swap_derived(
        directory, ordered, segment_types=segment_types, mode=mode)
    if cache_directory is not None:
        cache.assert_files_inside(cache_directory, cache_targets, what="缓存目录")
    cache.assert_files_inside(directory, derived_targets, what="会话目录")

    deleted = (
        cache.delete_files_under(cache_directory, cache_targets, what="缓存目录")
        if cache_directory is not None else ())
    derived_deleted = cache.delete_files_under(
        directory, derived_targets, what="会话目录")

    passed = ledger.passed_director_rows(directory)
    invalidated = tuple(segment for segment in ordered if segment in passed)
    note = reason or "换图：帧槽半径作废（#429）"
    for segment in invalidated:
        ledger.log_director_invalidate(directory, segment=segment, reason=note)

    return CascadeResult(
        from_segment=ordered[0], total_segments=total,
        invalidated=invalidated, deleted=deleted,
        derived_deleted=derived_deleted, follow_downstream=False)


def cascade_derived_artifacts(directory: str | Path, *, from_segment: int,
                              total_segments: int,
                              follow_downstream: bool = True) -> tuple[Path, ...]:
    """这次级联要一起删的**项目侧派生件**（纯函数：只算路径，不碰磁盘）。

    两类，都是「由旧末帧派生出来的东西」：

    - ``director/tailframe-NN.md``，N ∈ [N, 末段]。它写的是「怎么把第 N-1 段的末帧变成
      第 N 段终点画面」；末帧变了，这份词就对不上了。不删，#105 的「已在盘上就沿用、
      不重付」会让陈旧词一直生效——用户看不出问题，因为文件在、词也在。
    - ``director/frame-KK-last.png``，KK ∈ [N-1, 末段-1]（N=1 时从 1 起）。重跑第 N..末段
      会改变这些锚的像素。**KK=N-1 也在内**：第 N-1 段自己的缓存与通过行不动，但它的
      末帧导出图是给第 N 段用的派生件，必须重生成。末段那张不在内——没有下一段用它。

    文件名一律经 ``tailframe.tailframe_path`` / ``last_frame_png_path`` 取：编号口径
    只住一处，级联与写词的落点必须永远指同一个文件。

    不追随下游时返回空（#384）：这些派生件锚在**上一段**的末帧上，上一段不动它们就
    不过期；i2v 硬切段本身也不产尾帧变换词（ADR 0043 决定 4）。删了反而是让用户
    为一份仍有效的词重付。
    """
    from .tailframe import last_frame_png_path, tailframe_path

    # 越界判据两路共用同一处（#384 AC 4）：选项不改变什么算合法段号。
    _validate_range(from_segment, total_segments)
    if not follow_downstream:
        return ()
    documents = [tailframe_path(directory, segment)
                 for segment in affected_segments(from_segment, total_segments)]
    # 末帧图从「第 N-1 段」起（N=1 时没有第 0 段，从第 1 段起），到末段的前一段为止。
    first_anchor = max(1, from_segment - 1)
    images = [last_frame_png_path(directory, segment)
              for segment in range(first_anchor, total_segments)]
    return tuple(documents + images)


def cascade_rerun(directory: str | Path, *, from_segment: int, total_segments: int,
                  cache_directory: str | Path | None = None,
                  reason: str | None = None,
                  follow_downstream: bool = True) -> CascadeResult:
    """从第 ``from_segment`` 段起重跑：作废通过行 ＋ 删该段及其后的缓存与派生件。

    ``directory`` 是会话目录（账与派生件在那里），``cache_directory`` 是插件缓存目录
    （帧文件在那里）——两者分开传，因为账跟着会话走、缓存跟着 ComfyUI 的 output 走。
    ``cache_directory=None`` 表示**定位不到缓存根**（配置缺失/路径非法）：跳过缓存
    删除，账与派生件照常作废——缓存只用于定位（#112 起证据是用户贴回的成片视频），
    不该让「这段通没通过」的判定失败（#265）。路径**越界**不走这条路：那会抛
    ``ValueError``，由调用方翻成稳定错误码，且一个文件都不删。

    **先校验、再删、最后写作废行**：校验（越界/符号链接）必须在任何删除之前全部跑完，
    否则「删了一半抛错」既没法回滚、也没法告诉用户该重跑哪一段。删除失败则一行作废
    都不写：反过来（先作废再删）账上已是「这块没通过」、缓存却还在——下一次陪跑会读到
    旧帧数直接判通过，比什么都不做更难查。

    只对**现在算通过**的段写作废行：从没跑过的段本来就没有通过行可作废，凭空写一行
    会让账上的「作废」与真实发生过的通过对不上（账是证据，不是日志）。

    派生件（尾帧文档＋末帧导出图）与段缓存走**同一个区间**（第 N..末段；末帧图从第
    N-1 段起）：它们都是按旧末帧算出来的东西，缓存重跑而派生件留着，等于给下一段喂
    旧锚点。

    ``follow_downstream=False``（#384，i2v 硬切段）只作废/删第 N 段自己的缓存与通过行，
    不碰派生件：段间零依赖（ADR 0043 决定 3），下游仍是有效输入。
    """
    _validate_range(from_segment, total_segments)
    affected = affected_segments(
        from_segment, total_segments, follow_downstream=follow_downstream)
    cache_targets = (
        [path for segment in affected
         for path in cache.segment_cache_files(cache_directory, segment)]
        if cache_directory is not None else [])
    derived_targets = cascade_derived_artifacts(
        directory, from_segment=from_segment, total_segments=total_segments,
        follow_downstream=follow_downstream)

    # 两个根各校验一遍，都在**删第一个文件之前**完成（见 docstring 第二段）。
    if cache_directory is not None:
        cache.assert_files_inside(cache_directory, cache_targets, what="缓存目录")
    cache.assert_files_inside(directory, derived_targets, what="会话目录")

    deleted = (
        cache.delete_files_under(cache_directory, cache_targets, what="缓存目录")
        if cache_directory is not None else ())
    derived_deleted = cache.delete_files_under(
        directory, derived_targets, what="会话目录")

    passed = ledger.passed_director_rows(directory)
    invalidated = tuple(segment for segment in affected if segment in passed)
    note = reason or f"级联重跑：用户要求从第 {from_segment} 段起重跑（#106）"
    for segment in invalidated:
        ledger.log_director_invalidate(directory, segment=segment, reason=note)

    return CascadeResult(
        from_segment=from_segment, total_segments=total_segments,
        invalidated=invalidated, deleted=deleted, derived_deleted=derived_deleted,
        follow_downstream=follow_downstream)


def render_cascade_notice(result: CascadeResult) -> str:
    """把级联结果念给用户，**并说清两条操作路径的差别**（票面 AC3）。

    为什么要在出站里分开念：两条路径对项目侧完全一样（都是「从第 N 段重跑」），差别在
    用户手上——不改词是直接回导演台点运行；改词必须**先在导演台 UI 里**改，项目侧的
    ``seg-NN.md`` 不会反向同步进导演台（导演包是快照，插件读的是时间线里的词）。
    不说明白，用户改完项目里的文件再重跑，会得到一段「提示词没变」的旧视频。
    """
    first, total = result.from_segment, result.total_segments
    # 不追随下游时只有本段被作废，再念「第 N-末段」会让用户以为尾巴也被重跑了（#384）。
    span = (f"第 {first} 段"
            if not result.follow_downstream or first == total
            else f"第 {first}-{total} 段")
    invalidated = ("、".join(f"第 {segment} 段" for segment in result.invalidated)
                   if result.invalidated else "无（这几段本来就没通过）")
    lines = [
        f"[级联] 从{span}起重跑：作废通过行 {invalidated}；"
        f"删掉缓存文件 {len(result.deleted)} 个"
        + ("" if result.deleted else "（本来就不在，幂等跳过）") + "；"
        f"删掉项目侧派生件 {len(result.derived_deleted)} 个"
        + ("" if result.derived_deleted else "（还没有，幂等跳过）") + "。",
    ]
    if result.derived_deleted:
        # 点名到文件：用户可能正开着那份 tailframe-NN.md 在改，删了要当场知道。
        lines.append("  派生件（旧末帧写出来的词与图，重跑后要重写）："
                     + "、".join(path.name for path in result.derived_deleted))
    if first > 1:
        earlier = "第 1 段" if first == 2 else f"第 1-{first - 1} 段"
        lines.append(f"  {earlier}的通过行与缓存没动（它们仍是这次重跑的输入）。")
    if not result.follow_downstream and first < total:
        # 后面的段同样没动：不说出来，用户会以为它们也要重跑、不敢直接回导演台。
        later = (f"第 {first + 1} 段" if first + 1 == total
                 else f"第 {first + 1}-{total} 段")
        lines.append(f"  {later}的通过行与缓存没动"
                     "（i2v 硬切段互不依赖：重跑本段不级联）。")
    lines.extend([
        f"  · 不改词重跑：回到导演台，用 runSelection 只勾第 {first} 段点运行，"
        "跑完在陪跑里贴本段成片视频路径。",
        f"  · 改词重跑：在**导演台 UI 里**改第 {first} 段的提示词"
        f"（项目侧的 seg-{first:02d}.md 不会自动同步进导演台），或在陪跑里输入 e；"
        f"改完回到第 {first} 段重跑，跑完把本段成片视频路径贴回来。",
    ])
    return "\n".join(lines)
