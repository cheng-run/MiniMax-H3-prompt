"""verify-workbench helper 证据命名守卫（retro 2026-12-17）。

为什么单测这个私有函数：2026-12-17 base-fl2va 实跑同一审查卡连续改两轮时，
``review`` 的固定证据名被后一轮覆盖，前一轮 before/after 截图静默消失（证据
路径会被同一流程再写一次，旧轮次就被顶掉）。修复用 ``_free_stem`` 递增
``-r2``/``-r3`` 轮次后缀；helper 在 ``tests`` 之外没有别的守卫，故钉在这里并挂快档。
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / ".cursor" / "skills" / "verify-workbench" / "scripts" / "wb_verify.py"


def _load_helper():
    spec = importlib.util.spec_from_file_location("wb_verify_under_test", HELPER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # 同 ``tests/test_mutation_anchors.py``：dataclass 解析模块时回查 sys.modules。
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_free_stem_advances_round_suffix_instead_of_overwriting(tmp_path: Path):
    """同名证据已存在时依次换成 -r2、-r3；前一轮文件不得被覆盖。"""
    helper = _load_helper()
    evidence = tmp_path
    assert helper._free_stem(evidence, "wait-abc", (".json",)) == "wait-abc"

    (evidence / "wait-abc.json").write_text("first", encoding="utf-8")
    stem2 = helper._free_stem(evidence, "wait-abc", (".json",))
    assert stem2 == "wait-abc-r2"
    (evidence / f"{stem2}.json").write_text("second", encoding="utf-8")

    assert helper._free_stem(evidence, "wait-abc", (".json",)) == "wait-abc-r3"
    assert (evidence / "wait-abc.json").read_text(encoding="utf-8") == "first"


def test_free_stem_checks_every_tail_for_the_round_name(tmp_path: Path):
    """轮次判据看整组后缀：只撞了 before 截图也要换名，否则 after/json 也会被覆盖。"""
    helper = _load_helper()
    evidence = tmp_path
    tails = ("-before.png", "-before.aria.txt", "-after.png", "-after.aria.txt", ".json")
    (evidence / "review-shot-revise-ab12cd34-before.png").write_bytes(b"old")
    stem = helper._free_stem(
        evidence, "review-shot-revise-ab12cd34", tails)
    assert stem == "review-shot-revise-ab12cd34-r2"


def test_free_stem_covers_artifact_text_and_meta_pair(tmp_path: Path):
    """artifact 的 .txt 与 .txt.meta.json 成对占名：任一存在就换轮次。"""
    helper = _load_helper()
    evidence = tmp_path
    tails = (".txt", ".txt.meta.json")
    (evidence / "artifact-shots__shot-01.txt.meta.json").write_text(
        "{}", encoding="utf-8")
    stem = helper._free_stem(evidence, "artifact-shots__shot-01", tails)
    assert stem == "artifact-shots__shot-01-r2"


# ---------------------------------------------------------------------------
# 现行八路线审查卡选择器（#442，父 spec #437；#452 补尾帧词卡）
# ---------------------------------------------------------------------------
# 为什么钉在这里：2026-12-18 八路线口径对齐时，手册与验收 skill 的矛盾点集中在
# 「哪张审查卡是现行、哪张只属于旧会话」。helper 的 ``review`` 子命令只对前端
# 确有卡片的五种审查工作：主流两卡（base 与导演台共用）、ref 的阶段 1 审查卡、
# 导演台段首帧词审批卡与段尾帧词审批卡（#452 补位，不再只能用生产 API resolve）。
# 其中 ``stage1_review`` 是 ref 现行卡、不是旧链残留——它在统一链里只由 ref 路线挂出
# （``_finish_succeeded`` 回退到 ``ACTION_STAGE1_REVIEW``）。把这五张卡的存在钉成
# 守卫，后续有人删卡或改名时会当场红，而不是等真实验收才发现走不通。期望值来自
# 前端 ReviewTab 与各卡组件的实际选择器（独立真源），不从 helper 自身常量派生。
REVIEW_CARD_SELECTORS = {
    "mainstream_shot_review": {
        "section": "section[data-mainstream-shot-review]",
        "approve_button": "通过，开始逐镜写词",
        "textarea": "#mainstream-shot-revision-text",
        # #450：镜头表审 revise 只重写镜头表条目，按钮文案与终审卡区分开。
        "revise_submit": "提交意见并重写镜头表条目",
    },
    "mainstream_prompt_review": {
        "section": "section[data-mainstream-prompt-review]",
        "approve_button": "通过，交付",
        "textarea": "#mainstream-prompt-revision-text",
        "revise_submit": "提交意见并重写被点名镜",
    },
    "stage1_review": {
        "section": "section[aria-label='阶段 1 审查']",
        "approve_button": "通过",
        "textarea": "textarea[name='revision-text']",
        "revise_submit": "提交意见",
    },
    "director_firstframe_review": {
        "section": "section[data-director-firstframe-review]",
        "approve_button": "通过",
        "textarea": "#firstframe-revision-text",
        "revise_submit": "提交意见并重出本段",
    },
    "director_tailframe_review": {
        "section": "section[data-director-tailframe-review]",
        "approve_button": "通过",
        "textarea": "#tailframe-revision-text",
        "revise_submit": "提交意见并重出本段",
    },
}


def test_review_selectors_cover_the_five_live_review_cards():
    """``review`` 子命令支持现行五卡；尾帧词审批卡（#452）已在 UI 有卡、不再只能 resolve。

    这条守卫两个方向都要咬：删掉 ``stage1_review``（ref 现行卡）或
    ``director_tailframe_review``（#452 补的尾帧词卡）都会红；把无卡的待办塞进
    ``review`` 也会红——它只能走 ``resolve``，混进来会让验收报告冒充界面已验。
    """
    helper = _load_helper()
    assert dict(helper._REVIEW_SELECTORS) == REVIEW_CARD_SELECTORS
    assert "stage1_review" in helper._REVIEW_SELECTORS
    assert "director_tailframe_review" in helper._REVIEW_SELECTORS


# ---------------------------------------------------------------------------
# 活文档口径守卫（#442，父 spec #437）
# ---------------------------------------------------------------------------
# 为什么钉在这里：2026-12-18 对齐前，工作台手册自相矛盾——一处写
# 「``stage1_review`` 只存在于旧会话」、紧接着又写 ref 走该卡；验收表还把已删
# 的 ``creative_lock`` 末尾判据核对段当现行核对产物。这类矛盾静态检查不响，
# 只有人读到时才发现。守卫钉三件事：其一手册明说 ref 现行 ``stage1_review``；
# 其二已删的 ``creative_lock`` 核对段细节不再进手册验收表；其三手册的验收入口指向
# 现行验收 skill 而不是旧脚本。期望值来自票面 AC 与源码事实（``creative_lock``
# 在 ``src/`` 无定义、判据核对职责已前置到导演阐述），不抄手册原文。
WORKBENCH_MANUAL = ROOT / "docs" / "agents" / "workbench.md"


def test_workbench_manual_states_ref_stage1_review_is_live():
    """手册不再说 ``stage1_review`` 只旧会话；明说 base 两卡、ref 现行挂该卡。"""
    text = WORKBENCH_MANUAL.read_text(encoding="utf-8")
    assert "只存在于旧会话" not in text
    assert "ref 是素材循环" not in text
    assert "base 主流三档与导演台四模式走两张主流卡" in text
    assert "ref 现行走 `stage1_review` 一张卡" in text
    assert "不是旧会话残留" in text
    assert "stage1_review" in text


def test_workbench_manual_drops_unreachable_creative_lock_acceptance():
    """已删的 ``creative_lock`` 末尾核对段不再当现行验收项；改钉现行可核产物。"""
    text = WORKBENCH_MANUAL.read_text(encoding="utf-8")
    assert "creative_lock" not in text
    assert "末尾判据核对段" not in text
    assert "核对段七项齐" not in text
    # 不是把这一行删空：现行 ref 验收项必须指向仍可核的派生素材台账与镜头表。
    assert "source=derived" in text
    assert "asset_manifest_derived=true" in text


def test_workbench_manual_points_acceptance_at_live_skill_not_legacy_scripts():
    """手册验收入口指向现行 skill；旧脚本与旧 E2E 不再作现行配方路径。"""
    text = WORKBENCH_MANUAL.read_text(encoding="utf-8")
    assert ".cursor/skills/verify-workbench/" in text
    assert "wb_verify.py" in text
    # 现行配方段不得再以旧脚本命令为步骤（历史脚本小节可保留存在，但
    # 「真实跑」现行段改为 skill 流程）。
    assert "真实跑：主树、`python -m minimax_h3_prompt.api` 另开终端，再跑 `scripts/accept_d2.py`" not in text
    for gone in ("scripts/accept_d2.py", "scripts/accept_d4.py", "scripts/accept_d6.py",
                 "delivery.spec.ts", "longfilm.spec.ts"):
        assert gone not in text, gone
    # 保留的手动媒体驱动仍要能被找到。
    assert "scripts/accept_d3.py" in text


# ---------------------------------------------------------------------------
# 八条路线配方守卫（#442，父 spec #437）
# ---------------------------------------------------------------------------
# 为什么钉在这里：2026-12-18 对齐前，skill 与八份 recipe 里仍留着旧
# 「预上传参考素材」残句，以及「阶段 2 在开场首帧之后才跑」的旧时序表述。
# 这些句子不是语法错误，静态守卫也不扫 .cursor/；只有真跑时才会按错流程停等。
# 守卫从现行源码事实出发（零素材起跑、阶段 2 在开场首帧卡之前落盘），
# 不抄某一份 recipe 的原文当期望来源。
VERIFY_SKILL = ROOT / ".cursor" / "skills" / "verify-workbench"


def _verify_skill_feature_docs() -> list[Path]:
    features = sorted(
        path for path in (VERIFY_SKILL / "features").glob("*.md")
        if path.name != "README.md")
    assert len(features) == 8, [path.name for path in features]
    return [
        VERIFY_SKILL / "SKILL.md",
        VERIFY_SKILL / "features" / "README.md",
        *features,
    ]


def test_verify_workbench_docs_drop_pre_upload_residue():
    """验收 skill 与八份配方不得再出现「预上传 / 预传」旧口径残句。"""
    for path in [*_verify_skill_feature_docs(), WORKBENCH_MANUAL]:
        text = path.read_text(encoding="utf-8")
        for word in ("预上传", "预传"):
            assert word not in text, f"{path.name} 仍残留旧口径词：{word}"


def test_verify_workbench_docs_pin_zero_asset_start_and_stage2_timing():
    """零素材起跑与阶段 2 时序必须写成现行事实，而不是旧流程措辞。"""
    docs = {path.name: path.read_text(encoding="utf-8")
            for path in _verify_skill_feature_docs()}

    # ref 与 r2v 都是零素材起跑（素材集合由阶段 1 派生），不需要先上传素材。
    for name in ("base-ref.md", "director-r2v.md"):
        assert "零素材即可起跑" in docs[name], name
    assert "素材清单由阶段 1 派生" in docs["director-r2v.md"]
    assert "零素材起跑" in docs["SKILL.md"]
    assert "零素材起跑" in docs["README.md"]

    # 两审查卡通过后先跑阶段 2 规划、再挂开场首帧卡；不能写成开场首帧之后才跑。
    assert "开场首帧提交前阶段 2 已跑完" in docs["director-i2v.md"]
    fl2v = docs["director-fl2v.md"]
    assert "后端**立刻**跑阶段 2 规划" in fl2v
    assert "阶段 2 规划已在开场首帧卡之前落盘，不重跑规划" in fl2v
    assert "阶段 2 落盘后" not in fl2v
    # fl2v 的 motion word 在段首帧图交回后补写、尾帧词批准后才挂段视频卡。
    assert "尾帧词批准后才出现该段的 `segment_video` 待办" in fl2v
    assert "批准后（步进机补写运动词后）才出现" not in fl2v

    # README 的两条导演台摘要顺序也必须先「阶段 2 规划」再「开场首帧」。
    for feature in ("director-i2v.md", "director-fl2v.md"):
        line = next(
            line for line in docs["README.md"].splitlines()
            if feature in line)
        assert line.index("阶段 2 规划") < line.index("开场首帧"), line


def test_verify_workbench_docs_state_tailframe_card_and_root_frame_redo_live():
    """#452：尾帧词审批有界面卡、整片根帧词有改词入口；旧「无卡/无入口」残句不得回潮。"""
    docs = {path.name: path.read_text(encoding="utf-8")
            for path in _verify_skill_feature_docs()}
    fl2v = docs["director-fl2v.md"]
    i2v = docs["director-i2v.md"]
    manual = WORKBENCH_MANUAL.read_text(encoding="utf-8")
    context = (ROOT / "CONTEXT.md").read_text(encoding="utf-8")

    # 五张审查卡：skill 的 review 枚举与 fl2v 的实际界面卡选择器/文案必须同步。
    assert "director_tailframe_review>" in docs["SKILL.md"]
    assert "section[data-director-tailframe-review]" in fl2v
    assert "#tailframe-revision-text" in fl2v
    assert "提交意见并重出本段" in fl2v
    assert "DirectorTailframeReviewCard.vue" in manual
    # 根帧词改词入口：fl2v 双帧、i2v 仅首帧，均走终审卡单帧重出；手册明写路线矩阵来源。
    assert "首帧重出：" in fl2v and "尾帧重出：" in fl2v
    assert "first-frame-prompt.md" in i2v and "首帧重出" in i2v
    assert "root_frame_redo_frames" in manual
    # 旧缺口口径不能回到现行手册/配方/CONTEXT（研究文档属历史记录，不在本守卫范围）。
    stale_phrases = (
        "前端无卡", "前端尚无卡", "前端暂无卡", "无改词/重出入口",
        "根词无入口", "唯一无前端卡", "唯一无卡",
    )
    for name, text in (
        ("director-fl2v.md", fl2v),
        ("director-i2v.md", i2v),
        ("workbench.md", manual),
        ("CONTEXT.md", context),
    ):
        for stale in stale_phrases:
            assert stale not in text, f"{name} 仍残留旧缺口口径：{stale}"



# ---------------------------------------------------------------------------
# #437 retro：upload/resolve 同秒覆盖、wait 超时提示、doctor 模型探测
# ---------------------------------------------------------------------------

def test_upload_and_resolve_evidence_stems_never_overwrite_within_same_second(
        tmp_path: Path, monkeypatch):
    """同一秒两次上传/两笔 resolve 的证据 JSON 不得互相覆盖（走 _free_stem 轮次）。"""
    helper = _load_helper()
    monkeypatch.setattr(helper, "_stamp", lambda: "20261219T063200Z")

    first = helper.evidence_stem(tmp_path, "upload-abcd1234")
    (tmp_path / f"{first}.json").write_text("{}", encoding="utf-8")
    second = helper.evidence_stem(tmp_path, "upload-abcd1234")

    assert first == "upload-abcd1234-20261219T063200Z"
    assert second == "upload-abcd1234-20261219T063200Z-r2"


def test_wait_timeout_hint_tells_caller_the_session_is_still_running():
    """wait 超时且会话仍 running 时必须提示「可再 wait」，不让人误判为失败。"""
    helper = _load_helper()
    assert "可再 wait" in helper.wait_timeout_hint("running")
    assert "可再 wait" in helper.wait_timeout_hint("awaiting_human")
    assert helper.wait_timeout_hint("failed") == ""


def test_llm_probe_classifies_quota_and_auth_failures():
    """doctor 最小模型探测：200 通过；429 周限额/401 鉴权失败当场点名。"""
    helper = _load_helper()
    assert helper.classify_llm_probe(200, "{}")[0] is True
    ok429, note429 = helper.classify_llm_probe(429, "You've reached your weekly usage limit")
    assert ok429 is False and "429" in note429
    ok401, note401 = helper.classify_llm_probe(401, "invalid api key")
    assert ok401 is False and "401" in note401
    ok_exc, note_exc = helper.classify_llm_probe(None, "ConnectError: refused")
    assert ok_exc is False and "ConnectError" in note_exc


def test_llm_probe_target_reads_key_from_env_file(tmp_path: Path, monkeypatch):
    """探测目标从生效配置 + .env 读：model/base_url 来自 yaml，key 来自 .env。"""
    helper = _load_helper()
    cfg = tmp_path / "agent.yaml"
    cfg.write_text(
        "models:\n  primary:\n    base_url: https://api.example.test/v1\n"
        "    model: deepseek-flash\n    api_key_env: DEMO_API_KEY\n",
        encoding="utf-8")
    env = tmp_path / ".env"
    env.write_text('DEMO_API_KEY="sk-demo"\n', encoding="utf-8")
    monkeypatch.delenv("DEMO_API_KEY", raising=False)

    target = helper._llm_probe_target(cfg, env)
    assert target == {
        "base_url": "https://api.example.test/v1",
        "model": "deepseek-flash",
        "api_key": "sk-demo",
    }
