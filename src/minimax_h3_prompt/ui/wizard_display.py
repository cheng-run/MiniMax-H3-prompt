"""向导的展示与资产提示词读写（2026-11-02 体检 P5：拆 ``wizard.py`` 第一刀）。

为什么单独成文件：``ui/wizard.py`` 6400 行、149 个顶层定义，是「读代码不全」的
最大一处。这一刀只搬**无问答、不改会话状态**的纯函数——移出去不会改变任何
monkeypatch 点（用例从不替这些名字打桩），因此行为可按原样对照。2026-11-03 #149
起，「打印可复制正文 / 点名全片尾帧落点」这类纯输出也搬到这里（只是 print，
不读输入、不写盘）。

留在 ``wizard.py`` 的是编排（谁在什么时候问、什么时候存）；这里只回答
「这句话怎么说」「这张素材的模型判定是什么」。新代码请加在本文件，别再把
纯展示逻辑塞回向导。
"""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # 只用于注解（运行时经函数级导入取，防环）
    from collections.abc import Mapping, Sequence

    from ..asset_loop import QueueItem
    from ..brief_parser import Brief


def render_director_segment_briefing(plan, segment, session_dir: Path,
                                      *, single_shot: bool = False,
                                      cache_directory: Path | None = None,
                                      cache_name: str = "",
                                      cache_notice: str = "") -> str:
    """一段的执行说明：段号、两种计划帧、给图清单、段文件、**勾段方式与证据入口**。

    「用 runSelection 只勾第 N 段」这句是**硬要求**（设计 §3.7 最后一条）：插件对
    选中段一律重采样，全片模式下点运行会把整条时间线重跑一遍——用户会以为「只补跑
    一段」，实际是几十分钟的整片重烧。

    #112 起证据统一为**成片视频**：简报不能说「数缓存帧数」，那会让用户以为缓存仍是
    判定依据（`raw` 编码现场就是这样被卡在第 1 段的）。但#112 复审（2026-10-31）
    要求多段仍印一行**段缓存目录**并当场标注它**只供定位、不是判定依据**——用户去
    找插件现场产物时需要这个路径，删掉只会让他自己翻 `output/`。
    单段计划（i2v）不印这一行：插件根本不为单段写缓存（2026-10-30 现场目录都不存在），
    印一个永远不存在的路径只会误导。
    """
    from ..director.frames import FIRST_SEGMENT_TYPE, needs_first_frame_image
    from ..director.pack import film_end_still
    from ..director.planning import render_give_images
    from ..director.prompts import segment_path
    from ..director.tailframe import needs_tailframe

    # 给图行与段表清单、打包报告同一口径：单段 fl2v 的全片尾帧会被挂成这一段的
    # 终点画面，多段时它属于最后一段（#147 AC2）。`pack` 在函数级导入——模块级
    # 会经 `pack -> prompts` 绕回来形成环。
    film_end = plan.mode == "fl2v" and film_end_still(session_dir) is not None
    give_images = render_give_images(segment, plan.mode,
                                     single_segment=len(plan.segments) == 1,
                                     film_end=film_end)

    lines = [
        "",
        "=" * 60,
        f"第 {segment.index}/{len(plan.segments)} 段（{segment.label}）  "
        f"计划：声明 {segment.declared_frames} 帧 / 导出 {segment.export_frames} 帧  "
        f"给图：{give_images}",
        f"段提示词：{segment_path(session_dir, segment.index)}",
    ]
    # 提示词正文**直接打在终端**（P6，2026-11-02 验收）：只给路径时用户要一边终端
    # 一边资源管理器翻文件，既打断节奏也容易复制错版本。
    prompt_path = segment_path(session_dir, segment.index)
    if prompt_path.is_file():
        lines += [
            "",
            "本段提示词（整段复制到导演台的提示词框）：",
            "-" * 60,
            prompt_path.read_text(encoding="utf-8").strip(),
            "-" * 60,
        ]
    if segment.type == "hard_cut":
        # i2v 硬切段（ADR 0043 / #385）：段间零依赖，插件对 i2v 恒关段间引导
        # （executor_core 的 i2v_new_anchor），所以「引用上段会多出 12 帧」的警告
        # 在 i2v 下不成立——照抄 fl2v 的措辞会让用户去关一个本来就不生效的开关。
        lines.append(
            "本段是硬切段：挂**本段首帧图**（这一段自己的起点画面）；"
            "i2v 下段间不引导，「引用上段」对它无效，也不会多出「保完整」尾。")
    elif segment.type != FIRST_SEGMENT_TYPE and needs_first_frame_image(
            segment.type, plan.mode):
        # 判据与给图契约同源（#145），再排除全片开场：opening 的首帧由阶段 1 全片
        # 首帧承担，段号也没有上一段可关引导。fl2v 的 camera_cut 有首帧槽，r2v 的
        # 同一类型没有——照类型名判会让 r2v 用户去找一张不存在、也挂不上的首帧图。
        # P4（2026-11-02 验收）：切镜段关引导。包内 continuityFromPrev=false，
        # 但 ComfyUI 里若被勾成「引用上段」，这一段会多出 12 帧「保完整」尾，
        # 帧数判定必挂（#137 段2 实测 136 帧 vs 应出 124）。
        lines.append(
            "本段是切镜段：挂**首帧**（本段起点画面），并把「引用上段」**关掉**——"
            "包内 continuityFromPrev=false；被勾上会当成续接，多出 12 帧「保完整」尾。")
    if needs_tailframe(segment.type, plan.mode):
        lines.append(
            "本段有终点画面：生成后把图片留着，跑完贴视频时会问它的路径"
            "（下一段拿它当参考图）。")
    if single_shot:
        lines.append(
            "→ 在导演台里直接点运行（时间线只有这一段），跑完回来贴路径。")
    else:
        lines += [
            f"→ 在导演台里用 runSelection **只勾第 {segment.index} 段**，然后点运行。",
            "  （全片模式下点运行会把整条时间线重跑一遍：插件对选中段一律重采样，",
            "    缓存命中也不会跳。）",
            # 2026-10-31 现场：导演包固定 exportMode="all"，跑完导出的是「前几段的
            # 合并视频」，用户贴回来的是 226 帧而不是本段的 187 帧。先说清，免得
            # 他以为自己跑错、或者去手动裁视频。
            "  导出是「全部导出」：跑完的视频含前面已有帧的段（未勾的段从缓存填），",
            "  把那条路径贴回来即可，不用自己裁。",
        ]
        if cache_directory is not None:
            # 只印路径、不印「数帧」：判定证据是用户贴回的成片视频（#112），缓存帧只
            # 用来定位插件现场产物。标注写在同一行，免得用户只看到路径就以为要核对它。
            lines.append(
                f"段缓存目录：{cache_directory}（只供定位，不是判定依据："
                "判定按你贴回的成片视频）")
        if cache_name:
            # P5（2026-11-02 验收）：包内的缓存名与节点性能组的字段是两处输入；
            # 节点留空时缓存落到以 node id 命名的目录，账行路径与现场对不上。
            lines.append(
                f"节点性能组的 cache_name 也填：{cache_name}"
                "（留空会让段缓存目录名与账行对不上）")
    if cache_notice:
        # 打包时段缓存核验删了本段（#396）：点名段号 + 原因，让用户知道这一段导出时
        # 会缺席、要不要重跑补回。文案由核验件统一渲染（cache_verify），这里只落行。
        lines.append(cache_notice)
    lines.append("跑完把本段成片视频路径贴回来（我按这条视频数帧判定）。")
    lines.append("=" * 60)
    return "\n".join(lines)


def render_rerun_notice(mode: str) -> str:
    """陪跑首问「要重跑哪一段」前面的代价说明（#106／#384／#385）。

    i2v 硬切段段间零依赖（ADR 0043）：只作废本段。这条文案若照抄 fl2v 的「及其后
    所有段」，用户会以为尾巴也要重跑、不敢直接回导演台。
    """
    if mode == "i2v":
        return ("\n[重跑] 若某段要重做，现在告诉我段号：只作废**该段**的通过记录"
                "并删掉它的段缓存（i2v 硬切段互不依赖，其它段不动）。")
    return ("\n[重跑] 若某段要重做，现在告诉我段号：我会作废该段及其后所有段的"
            "通过记录，并删掉它们的段缓存（**前面的段不动**）。")


def asset_assignment(state: dict, item: QueueItem) -> dict[str, str]:
    """这一张当前的模型判定：条目里记的那一份，旧条目（issue #88 之前）回落到配置默认。

    回落**走同一个判定函数**（``image_routing.assignment``，不给文本＝不命中）：手搓一个
    ``{model, source, keyword, evidence}`` 字面量就是同一份记录的第二个写点，形状一改就漂。
    """
    from ..image_routing import assignment, assignment_of

    value = assignment_of(find_prompt_entry(state, item))
    if value is not None:
        return value
    return assignment(item.kind, texts=())


def render_asset_model_line(state: dict, item: QueueItem) -> str:
    """出词横幅里那两行：模型与理由（＋ 受限模型的许可提示）。**唯一写源**（issue #88）。

    内容从条目里记的判定现读，不重新判一遍：重新判会在提示词被改写后给出与当初不同的
    答案（同 ``image_routing`` 模块注释里那条理由）。

    许可提示按模型查 ``image_config.LICENSE_NOTES``：写死 ``== "qwen"`` 的话，加第二档
    受限模型时横幅会静默不再提示。
    """
    from ..image_config import LICENSE_NOTES
    from ..image_routing import described

    value = asset_assignment(state, item)
    lines = [f"[生图模型] {item.name}：{described(value)}"]
    note = LICENSE_NOTES.get(value["model"])
    if note:
        lines.append(f"[许可] {note}")
    return "\n".join(lines)


def find_prompt_entry(state: dict, item: QueueItem) -> dict:
    """按语义名定位 state 里的资产条目（读/写两处共用这一遍走法）；找不到响错不吞。"""
    rows = state.get(f"{item.kind}_image_prompts")
    if isinstance(rows, list):
        for entry in rows:
            if isinstance(entry, dict) and entry.get("name") == item.name:
                return entry
    raise ValueError(f"找不到资产提示词条目：{item.kind}/{item.name!r}")


def current_prompt_text(state: dict, item: QueueItem) -> str:
    """取该资产当前的 positive_prompt（改写后即最新版）。"""
    return str(find_prompt_entry(state, item).get("positive_prompt") or "")


def update_prompt_text(state: dict, item: QueueItem, new_text: str) -> None:
    """把改写后的提示词写回 state 的资产条目（下游对照底本/登记描述同源最新版）。"""
    find_prompt_entry(state, item)["positive_prompt"] = new_text


def locked_features(state: dict, brief: Brief, name: str) -> Sequence[str]:
    """取一张素材的锁死清单（issue #53）：判偏差的唯一判据。

    抽成一处是因为它有两个消费者（AI 改词、回灌对齐）——两处各写一遍 ``next(...)``
    就是第二份会漂的取法（复审 T5）：将来 ``image_prompt_variants`` 的字段改名或
    清单来源改口径，漏改一处就会静默退回空清单（＝不收窄），而空清单是合法值，
    没有任何东西会报红。旧条目没有这一键时返回空元组（不收窄），与对照器同口径。
    """
    from ..generation import image_prompt_variants

    return next((v.locked_features for v in image_prompt_variants(state, brief.canvases)
                 if v.name == name), ())


def clean_path_input(raw: str) -> str:
    """清洗交互输入的文件路径：剥空白与首尾成对引号。

    Windows 资源管理器"复制为路径"自带双引号，直接 Path(raw) 会得到
    不存在的路径。只剥"首尾成对"的引号，路径中间内容原样保留——
    无引号输入的行为与清洗前完全一致。
    """
    text = raw.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
        text = text[1:-1].strip()
    return text


def announce_film_end_still(directory: Path, plan) -> None:
    """点名全片尾帧该挂到**哪一段**（多段 fl2v 的唯一用途）。

    它在打包时**不进包**（设计 §3.4.1 第 3 条：非开场段的终点画面由用户逐段挂），
    所以用户必须在这里被告知落点——否则这张图在盘上，却没人知道该挂哪一段。
    单段 fl2v 例外：打包器会把它挂成那一段的终点画面（``pack._plan_media``）。
    """
    from ..director.frames import segment_type_label
    from ..director.pack import film_end_still

    if plan.mode != "fl2v":
        return
    path = film_end_still(directory)
    if path is None:
        return
    ending = next((seg for seg in plan.segments if seg.type == "ending"), plan.segments[-1])
    print(f"\n[尾帧] 全片终点画面：{path}")
    if len(plan.segments) == 1:
        print(f"       单段片子：打包时已挂成第 {ending.index} 段的终点画面。")
    else:
        print(f"       多段片子：请在导演台把它挂到第 {ending.index} 段"
              f"（{segment_type_label(ending.type)}）的尾帧槽——中间段的终点画面"
              "由尾帧变换提示词逐段产出。")


def print_tailframe_document(text: str, *, index: int, path: Path,
                             note: str = "", model: str | None = None) -> None:
    """打印**可直接复制给生图模型**的正文（2026-10-31 用户裁定，同日修订）。

    锁死清单是生成之后的核对表，不是生成指令：它逐字摘自正文，粘给模型是冗余，
    还可能让模型把清单当成额外约束逐条照做。用户明确要求终端只展示正文；
    完整三段式仍写盘（``tailframe-NN.md``），核对时打开文件即可。

    **拼成一段而不是两节**：Qwen-Image-2.1 的单图编辑口径就是一段 prompt
    （官方示例 ``Create a photorealistic photograph ... from the input sketch ...``），
    带两个 ``###`` 段头粘过去等于把指令拆成文档。段头只留在文件里给校验器用。
    正文用分隔线包住，方便整段复制；路径留在标题里，事后仍可定位文件。

    ``model`` 是这份词**写时**的档（#150 AC2）：用户据此知道该开哪个工作流，也免得
    把 Qwen 的词拿到 MOSS 工作流里出图。沿用旧词时传 sidecar 里的档，不是当前配置。
    """
    from ..director.tailframe import (
        PRESERVE_HEAD, TRANSFORM_HEAD, split_tailframe_sections,
    )

    header = f"[尾帧] 第 {index} 段可直接复制给生图模型"
    if note:
        header += f"（{note}）"
    print(f"{header}（{path}）：")
    if model is None:
        # 沿用盘上旧词时没人在调用点知道它按哪档写的：sidecar 才是**写时**的档。
        # 现读配置会把旧词标成新档（用户中途换过 ``frame:`` 时，#150）。
        from ..director.frame_meta import read_frame_meta

        model = str((read_frame_meta(path) or {}).get("model") or "") or None
    if model:
        # 展示名取配置层的对照表（与 #88 的出词横幅同源），不另写一份中文名。
        from ..image_config import IMAGE_MODEL_LABELS

        print(f"本次按 {IMAGE_MODEL_LABELS.get(model, model)}（{model}）档出词："
              "角色声明与保留句按这一档的图生图编辑纪律写。")
    print("-" * 60)
    sections = split_tailframe_sections(text)
    blocks = [sections.get(head, "").strip()
              for head in (TRANSFORM_HEAD, PRESERVE_HEAD)
              if sections.get(head, "").strip()]
    if blocks:
        print("\n\n".join(blocks))
    else:
        # 极端情况下两节都没解析出来（模型产出了坏文档）：**不要**原样打印全文——
        # 全文可能带着锁死清单，而用户要求终端不展示它。完整内容在文件里，
        # 下方的校验问题会点名缺了哪一节。
        print("（没有解析出「变换指令 / 保留项声明」两节；完整内容在文件里，"
              "请看下方校验问题。）")
    print("-" * 60)
    print("锁死清单已留在文件里，生成后核对用（不粘给模型）。")
    print("生成后把这张终点图的路径留着：跑完这一段会问，下一段拿它当参考图"
          "（带起点地标，才有距离感）。")


def print_firstframe_prompt(text: str, *, index: int, path: Path,
                            note: str = "", model: str | None = None,
                            tailframe: bool = True) -> None:
    """打印切镜段**段首帧**的可复制正文（用户要粘给生图模型）。

    与尾帧文档分开：首帧词是文生图的一段正文（没有三段式），粘过去就是一整段；
    加分隔线只是方便整段选中。

    ``tailframe=False`` 是 i2v 多段（ADR 0043 / #385）的出站口：这一段没有尾帧，
    收尾句不能再说「接着写的尾帧词会以这张图为参考」（i2v 下不存在那份词），
    改为先说清「段词要等这张图读完后才写」——先图后词的次序是票面 AC。

    ``model`` 是这份词**写时**的档（#150 AC2，与 ``print_tailframe_document`` 同一口径）：
    用户据此知道该开哪个工作流。没传时读 sidecar（写词处落的**写时**档，旧词也给对档），
    旧产物没有 sidecar 才回落当前 ``frame:``——**不能**直接现读配置，那会把旧词标成新档。
    """
    header = f"[首帧] 第 {index} 段可直接复制给生图模型"
    if note:
        header += f"（{note}）"
    print(f"{header}（{path}）：")
    if model is None:
        from ..director.frame_meta import read_frame_meta
        from ..image_config import load_frame_image_model

        model = str((read_frame_meta(path) or {}).get("model") or "") \
            or load_frame_image_model()
    if model:
        # 展示名取配置层的对照表（与出词横幅同源），不另写一份中文名。
        from ..image_config import IMAGE_MODEL_LABELS

        print(f"本次按 {IMAGE_MODEL_LABELS.get(model, model)}（{model}）档出词："
              "首帧词按这一档的写词纪律与画布出。")
    print("-" * 60)
    print(text.strip())
    print("-" * 60)
    if tailframe:
        print("用它先生成这一段的**首帧**，挂到导演台该段的「首帧」槽；"
              "接着写的尾帧词会以这张图为参考。")
    else:
        print("用它生成这一段的首帧图，挂到导演台该段的「首帧」槽；"
              "本段提示词要等你交回这张图、我读完图之后才写"
              "（段词的 0.00 秒以这张图为准）。")


def announce_frame_canvas_hints(
    frames: Mapping[str, Path | None], brief: Brief,
) -> None:
    """交回的关键帧图逐张核一次尺寸并打印提示（#365）：只提示、不阻断。

    为什么要有这一行：画布是**数据**（帧请求的【画布】块与构图词分套都按它走），
    而交回的图是不是按这块画布出的，此前全仓没有一处会看——图与画布对不上时，
    要等到成片裁切或锚点错位才被发现。判据本身在
    ``segment_validation.frame_canvas_warning_text``（工作台复用同一份），这里只负责
    「问一句、打出来」。相符时一声不响。

    期望画布取**当前关键帧档**的生效画布（``aspect_flow.frame_canvas``，与段规划
    预检、回贴核对同一份读法），不在向导里另算一份。

    逐帧算与降级都收在 ``segment_validation.frame_canvas_hints_for`` 一处（#363 复审
    A3）：提示是附言，配置读坏（``ConfigError``）也只该一声不响，不该把收尾交付带停。
    """
    from ..director.aspect_flow import frame_canvas
    from ..segment_validation import frame_canvas_hints_for

    try:
        expected = frame_canvas(brief.canvases)
    except Exception as exc:  # noqa: BLE001 - 画布读不出＝没有可核的期望值
        print(f"[提示] 关键帧尺寸核对跳过（取不到当前画布：{exc}）")
        return
    hints = frame_canvas_hints_for(dict(frames), expected)
    for line in hints.splitlines():
        if line.strip():
            print(f"[提示] {line}")


def semantic_reference(previous_text: str | None) -> str | None:
    """从一段提示词正文取「该达到的末态」参照：收尾句。

    v2 规划路径用 ``plan.end_hook``（规划层显式声明的末态）；机械拆分不产出它，
    所以回退路径退而取上一段正文的最后一行——官方格式下它就是该段最后一个动作节拍。
    展示时会标明是降级参照，不假装它是 end_hook。
    """
    if not previous_text:
        return None
    lines = [line.strip() for line in previous_text.strip().splitlines() if line.strip()]
    return lines[-1] if lines else None


# LangGraph 节点名 → 用户可读环节名（用于节点级进度）。
# 2026-11-19 从 ``wizard.py`` 搬来（#342 复审）：纯展示，且向导体量闸要求
# 「加代码必须用搬迁换」——这张表与它的打印正是最合适的一搬。
NODE_LABELS = {
    "producer": "制作人",
    "director": "导演",
    "screenwriter": "编剧",
    "parallel_designers": "人物/场景/道具设计",
    "art_director": "美术指导",
    "parallel_image_prompts": "资产图生图提示词",
    "parallel_visual": "摄影与一致性校验",
    "fl2va_frame_prompts": "首尾帧生图提示词",
    # 统一链新增节点（#435 收口后旧 storyboard 标签随旧节点删除）
    "mainstream_shots": "镜头表定版",
    "per_shot_prompts": "逐镜写词",
    "qc_pre": "QC 前检",
    "qc_post": "QC 词检",
    "qc_sequence": "QC 序列检",
    # finalize 节点随 #410 整片出口全删（#436 摘标签）：标签残留等于给已删环节留
    # 一个可达的显示口（NODE_LABELS 有读者才有意义，见 report_node）。
}


def report_node(node_name: str) -> None:
    """节点级进度行：把 LangGraph 内部名换成用户可读环节名再打印。"""
    label = NODE_LABELS.get(node_name, node_name)
    print(f"—— 环节：{label} ——", flush=True)


def ref_material_text(state: dict, brief: Brief) -> str:
    """ref 段规划取材文本：从 state 既有产物确定性拼装（#410）。

    为什么拼装而不是起整片 LLM：整片先写再拆出口已于 #410 删除——``prepare_ref_segmentation``
    与 ``single_segment_result`` 只需要 ``whole_prompt`` 做三件事：用 summary 定任务
    类型、用 detailed_description 抽镜头切点、用 subject_definitions 算段内素材子集。
    这三份事实统一链前半程已产出并登记在 state（``shot_table``／``subject_defs``／
    ``film_lock``），确定性拼装就够，不必再付一次整片先写再拆的钱。

    段头从 ``REF_SECTIONS`` 常量派生（不抄字面量）：校验器的段序判据与本拼装同源，
    改常量时两处一起动，不会静默漂移（本仓「同一契约两处口径」教训）。

    镜头行取 ``shot_table`` 原文：统一链前半程的分镜表本来就是 [Shot N] At 时间戳 形态
    （``_shot_blocks`` 的解析对象），逐行搬运即保切点；shot_table 为空则抛错——
    明确报错不静默降级成无切点规划（情况同已有 ``shot_table`` 为空的硬停在这里）。
    """
    shot_table = str(state.get("shot_table") or "").strip()
    if not shot_table:
        raise RuntimeError(
            "统一链前半程的分镜表为空，无法做 ref 分段规划（state 无 shot_table）"
        )
    from ..film_lock import FilmLockCard, render_card_text
    from ..tools.h3_validator import REF_SECTIONS

    subject_defs = str(state.get("subject_defs") or "").strip()
    card_text = render_card_text(FilmLockCard.from_state(state))
    parts: list[str] = []
    for section in REF_SECTIONS:
        if section == "subject_definitions":
            body = subject_defs
        elif section == "summary":
            body = f"reference generation\n{brief.plot}"
        elif section == "detailed_description":
            body = shot_table
        elif section == "retention_analysis":
            body = subject_defs
        elif section in ("overall_soundscape", "non_diegetic_music"):
            body = ""
        else:  # pragma: no cover - REF_SECTIONS 新增节时必须在这里表态
            raise RuntimeError(f"取材拼装未覆盖段头 {section!r}，请同步 ref_material_text")
        parts.append(f"{section}: {body}" if body else f"{section}:")
    text = "\n\n".join(parts)
    # 锁定卡只读块进取材：段写词的 ``film_lock`` 入参还会逐字注入一遍，这里带上只是让
    # 回退机械拼装路径在无锁定卡入参时也有卡面事实可读（同一份 state 同一个口）。
    if card_text:
        text = text + "\n\n" + card_text
    return text


def base_material_text(state: dict, brief: Brief) -> str:
    """base 段陪跑取材文本：从 state 既有产物确定性拼装（#410，长／短片共用一处）。

    为什么拼装而不是起整片 LLM：段规划（``plan_segments``）只消费 ``shot_table``，
    回退机械拆分只消费 [Shot N] 时间戳块——两者都是统一链前半程已产出的事实，确定性
    拼装即够。整片先写再拆出口删除后不再有第二份「整片视频提示词」当段规划的输入。

    段头从 ``BASE_SECTIONS`` 常量派生（同 ``ref_material_text`` 的理由：与校验器
    同源，不抄字面量）。shot_table 为空抛错——明确报错，不静默降级成无切点规划。
    """
    shot_table = str(state.get("shot_table") or "").strip()
    if not shot_table:
        raise RuntimeError(
            "统一链前半程的分镜表为空，无法做 base 段规划（state 无 shot_table）"
        )
    from ..tools.h3_validator import BASE_SECTIONS

    parts: list[str] = []
    for section in BASE_SECTIONS:
        if section == "integrated_multimodal_description":
            body = shot_table
        elif section in ("overall_soundscape", "non_diegetic_music"):
            body = ""
        else:  # pragma: no cover - BASE_SECTIONS 新增节时必须在这里表态
            raise RuntimeError(f"取材拼装未覆盖段头 {section!r}，请同步 base_material_text")
        parts.append(f"{section}: {body}" if body else f"{section}:")
    return "\n\n".join(parts)


def load_or_make_summary(prompt: str, llm, directory: Path):
    """生成或复用中文摘要；结果持久化为 summary-zh.json / summary-zh.md。

    2026-12-13 自 ``wizard.py`` 搬来（#410 收口）：整片删除后向导短片收尾不再调本函数，
    它只剩续跑读缓存——纯展示落盘与本模块分工一致，搬出同时守住向导体量基线。

    续接（progress.json 已存在）时直接读 JSON，避免重复 LLM 调用。
    """
    import json

    from ..summary import PromptSummary, render_summary_zh, summarize_prompt_zh

    json_path = directory / "summary-zh.json"
    if json_path.is_file():
        try:
            payload = json.loads(json_path.read_text(encoding="utf-8"))
            if isinstance(payload, dict) and payload.get("overall"):
                raw_shots = payload.get("shots")
                return PromptSummary(
                    overall=str(payload["overall"]),
                    shots=[shot for shot in raw_shots if isinstance(shot, dict)]
                    if isinstance(raw_shots, list) else [],
                )
        except (OSError, ValueError):
            pass  # 损坏则重新生成
    summary = summarize_prompt_zh(prompt, llm)
    if summary is None:
        return None
    try:
        json_path.write_text(
            json.dumps({"overall": summary.overall, "shots": summary.shots},
                       ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        (directory / "summary-zh.md").write_text(render_summary_zh(summary) + "\n", encoding="utf-8")
    except OSError:
        pass  # 落盘失败不影响本次展示
    return summary


# ---------------------------------------------------------------------------
# 长视频分段陪跑（>10s：ComfyUI H3 时长选项只有 4-10s 整数档，必须逐段生成）
# ---------------------------------------------------------------------------


def render_fl2va_frame_markdown_from_bundle(
        bundle, frame: str, *, shot_number: int | None = None) -> str:
    """渲染单帧提示词（单模型 Z-Image，不依赖 GenerationResult）；空帧返回空串。

    Flux.2 已全链退役（issue #48）：旧产物里的 flux2 行在 bundle 解析处就弃读了，
    这里不再做第二道静默过滤——展示层只管渲染拿到的行。

    ``shot_number`` 非空时标题标出「第 N 镜」：base I2VA 每镜一份首帧词，文件里
    不标镜号时用户复制时认不出这是哪一镜的开场图。默认 None 保持旧整片标题逐字不变。
    """
    from ..generation import IMAGE_FAMILY_LABELS, canvas_display

    if frame not in {"first", "last"}:
        raise ValueError(f"帧类型无效：{frame}")
    rows = bundle.first if frame == "first" else bundle.last
    if not rows:
        return ""
    title = "首帧" if frame == "first" else "尾帧"
    if shot_number is not None:
        title = f"第 {int(shot_number)} 镜{title}"
    variant = "FL2VA" if (bundle.first and bundle.last) else "I2VA" if bundle.first else "L2VA"
    # 标题按**行里的家族**渲染：2026-10-30 起关键帧默认 Qwen-Image 2.1，写死
    # 「（Z-Image）」会让用户拿到一份挂着 Z-Image 牌子的英文长文提示词。
    families = "、".join(
        IMAGE_FAMILY_LABELS.get(item.model_family, item.model_family) for item in rows)
    parts = [f"# {variant} {title}生图提示词（{families}）", ""]
    for item in rows:
        parts.extend([
            # 画布行与请求【画布】块同取 `canvas_display`（issue #42 AC3）——本渲染器
            # 曾自写一份「推荐尺寸」排版，与 generation 的渲染层构成两个可写来源。
            f"- 画布：`{canvas_display(item.width, item.height)}`",
            f"- 提示词节点：`{item.prompt_node_id}`", "",
            "### Positive Prompt", "", item.positive_prompt, "",
        ])
        # 「操作说明」已删除（2026-10-24）：向导出站正是用户看到重复正文的那条路
        # （实测 instructions 被填成整段提示词）。理由与判据见 `generation.render_asset_rows`。
    return "\n".join(parts).rstrip()


def render_frame_prompt_markdowns(state: dict) -> list[str]:
    """渲染一轮的帧提示词文档列表（展示顺序：base I2VA 逐镜首帧优先）。

    base I2VA 用逐镜首帧 bundles（每镜一份，标题带第 N 镜）；旧会话只有
    fl2va_prompt_bundle 时仍渲染整片首／尾帧，只读兼容。
    """
    from ..generation import FL2VAPromptBundle

    shot_bundles = state.get("shot_first_frame_bundles")
    if isinstance(shot_bundles, list) and shot_bundles:
        rendered_list: list[str] = []
        for item in shot_bundles:
            if not isinstance(item, dict) or not isinstance(item.get("bundle"), dict):
                continue
            parsed_shot = FL2VAPromptBundle.from_dict(item["bundle"])
            number = item.get("number")
            rendered = render_fl2va_frame_markdown_from_bundle(
                parsed_shot, "first",
                shot_number=int(number) if isinstance(number, int) else None)
            if rendered:
                rendered_list.append(rendered)
        if rendered_list:
            return rendered_list
    bundle = state.get("fl2va_prompt_bundle")
    if not isinstance(bundle, dict):
        return []
    parsed = FL2VAPromptBundle.from_dict(bundle)
    out: list[str] = []
    for frame in ("first", "last"):
        rendered = render_fl2va_frame_markdown_from_bundle(parsed, frame)
        if rendered:
            out.append(rendered)
    return out


def frame_revision_baseline(state: dict) -> str | dict[int, str]:
    """取本轮「修订基线」入参块：base I2VA 按镜返回字典，旧根 bundle 渲染整片字符串。

    base I2VA 每镜只拿自己上一版基线（避免别镜提示词串进本镜请求）；空结果＝
    尚无上一版，由调用方摘键并如实记 ``base_used=False``。
    """
    from ..user_revisions import render_baseline_block

    current_bundles = state.get("shot_first_frame_bundles")
    if isinstance(current_bundles, list) and current_bundles:
        baseline_by_shot: dict[int, str] = {}
        for item in current_bundles:
            if not isinstance(item, dict) or not isinstance(item.get("number"), int):
                continue
            block = render_baseline_block(item.get("bundle"))
            if block:
                baseline_by_shot[item["number"]] = block
        return baseline_by_shot
    return render_baseline_block(state.get("fl2va_prompt_bundle"))
