"""设置端点（#390 / spec #388「设置端点」）：四份配置原文读写与版本保护。

判据面就是 HTTP 契约本身（spec #388 Testing Decisions）：状态码、问题详情落盘前
拦截、保存后各真实读取口取到的新值。不断言锁与回滚算法的中间步骤。
端点路径一律经 ``paths`` 现算口取——本夹具把数据根覆盖到临时目录并把三份现读盘
配置的模块级路径变量对齐到**同一份文件**，于是「保存即生效」可以直接用
``image_model_for`` / ``workflow_settings`` / ``library_settings`` 断言。
"""
# fast-tier: excluded — 跨进程用例与多轮保存/备份轮转是秒级以上工作量，放快档会把 fast 拖到不可用
from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from minimax_h3_prompt import image_config, library_config, paths, workflow_config
from minimax_h3_prompt.api.app import create_app
from minimax_h3_prompt.api.routes import settings as settings_route
from workbench_client import workbench_client

REPO_AGENT_YAML = (
    Path(__file__).resolve().parents[1] / "config" / "agent.yaml")

AGENT_SEED = """\
# 头注释保留（#390 用例哨兵）
pipeline:
  default_duration: 5
  output_path: output/final_prompt.txt   # 输出落点注释
  stages_path: output/stages
defaults:
  style: "Cinematic"
  sessions_root: "output/sessions"   # 会话根注释
logging:
  retention_days: 7
"""

IMAGE_SEED = """\
# 生图分配注释哨兵
character: qwen
prop: z_image
scene: z_image
frame: qwen
"""

WORKFLOW_SEED = """\
# 工作流登记注释哨兵
ref_workflow_name: "wf-test"
slots:
  picture: 9
  video: 3
  audio: 3
refs_per_segment: 9
"""

LIBRARY_SEED = "root: 'D:\\\\素材库-旧'\n"


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _backups(cfg_dir: Path, filename: str) -> list[Path]:
    return sorted(p for p in cfg_dir.glob(f"{filename}.*.bak") if p.is_file())


@pytest.fixture
def settings_env(tmp_path, monkeypatch):
    """临时数据根 + 四份种子文件 + 带凭据客户端。"""
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir()
    # 端点每次调用经 paths 现算路径；模块级路径变量是读取口在测试里的既有替换姿势。
    # 两口在生产同指一份文件，这里把它们对齐成同一物理文件。
    monkeypatch.setattr(paths, "_data_root_override", tmp_path)
    files = {
        "agent": cfg_dir / "agent.yaml",
        "image": cfg_dir / "image.yaml",
        "workflow": cfg_dir / "workflow.yaml",
        "library": cfg_dir / "library.yaml",
    }
    files["agent"].write_text(AGENT_SEED, encoding="utf-8")
    files["image"].write_text(IMAGE_SEED, encoding="utf-8")
    files["workflow"].write_text(WORKFLOW_SEED, encoding="utf-8")
    files["library"].write_text(LIBRARY_SEED, encoding="utf-8")
    monkeypatch.setattr(image_config, "IMAGE_CONFIG_PATH", files["image"])
    monkeypatch.setattr(workflow_config, "WORKFLOW_CONFIG_PATH", files["workflow"])
    monkeypatch.setattr(library_config, "LIBRARY_CONFIG_PATH", files["library"])
    app = create_app(sessions_root=tmp_path / "sessions")
    return {
        "app": app, "client": workbench_client(app), "tmp": tmp_path,
        "cfg": cfg_dir, "files": files,
    }


def _get(client: TestClient, name: str) -> dict:
    resp = client.get("/api/v1/settings")
    assert resp.status_code == 200, resp.text
    listing = {f["name"]: f for f in resp.json()["files"]}
    assert name in listing
    return listing[name]


def _put(client: TestClient, name: str, content: str, version: str):
    return client.put(f"/api/v1/settings/{name}",
                      json={"content": content, "version": version})


# ---------------------------------------------------------------------------
# 读取面
# ---------------------------------------------------------------------------

def test_four_files_read_back_verbatim_with_paths_and_versions(settings_env):
    client, files = settings_env["client"], settings_env["files"]
    resp = client.get("/api/v1/settings")
    assert resp.status_code == 200, resp.text
    listing = resp.json()["files"]
    assert [f["name"] for f in listing] == ["agent", "image", "workflow", "library"]
    seeds = {"agent": AGENT_SEED, "image": IMAGE_SEED,
             "workflow": WORKFLOW_SEED, "library": LIBRARY_SEED}
    for entry in listing:
        path = files[entry["name"]]
        assert entry["path"] == str(path), entry
        assert entry["exists"] is True
        assert entry["content"] == seeds[entry["name"]], "注释须逐字读回"
        assert entry["version"] == _sha(entry["content"])


def test_missing_file_reports_absent_without_affecting_others(settings_env):
    client, files = settings_env["client"], settings_env["files"]
    files["library"].unlink()
    entry = _get(client, "library")
    assert entry["exists"] is False
    assert entry["content"] == ""
    assert entry["version"] == ""
    assert _get(client, "agent")["content"] == AGENT_SEED


def test_whitelist_outside_name_is_404(settings_env):
    client = settings_env["client"]
    resp = _put(client, ".env", "SECRET=x\n", "")
    assert resp.status_code == 404, resp.text
    assert resp.json()["code"] == "settings_file_not_found"
    resp = _put(client, "agent.yaml.bak", "x: 1\n", "")
    assert resp.status_code == 404


def test_settings_requires_local_token(settings_env):
    """设置端点不在鉴权豁免面上：无凭据直接 401（spec #388）。"""
    anonymous = TestClient(settings_env["app"], base_url="http://127.0.0.1")
    resp = anonymous.get("/api/v1/settings")
    assert resp.status_code == 401, resp.text
    assert resp.json()["code"] == "auth_required"


# ---------------------------------------------------------------------------
# 校验与版本保护
# ---------------------------------------------------------------------------

def test_unknown_key_is_422_and_file_untouched(settings_env):
    client, files = settings_env["client"], settings_env["files"]
    before = files["agent"].read_bytes()
    bad = AGENT_SEED.replace("default_duration: 5", "provder_duration: 5")
    resp = _put(client, "agent", bad, _sha(AGENT_SEED))
    assert resp.status_code == 422, resp.text
    assert resp.json()["code"] == "settings_invalid"
    assert "provder_duration" in resp.json()["detail"]
    assert files["agent"].read_bytes() == before


def test_wrong_type_retention_days_is_422_and_secret_not_echoed(settings_env):
    """错类型点名字段；被提交文本里的密钥样值绝不能出现在问题详情里。"""
    client, files = settings_env["client"], settings_env["files"]
    before = files["agent"].read_bytes()
    fake_secret = "sk-FAKESECRETKEY-0123456789abcdef"
    bad = AGENT_SEED.replace("retention_days: 7", f"retention_days: {fake_secret}")
    resp = _put(client, "agent", bad, _sha(AGENT_SEED))
    assert resp.status_code == 422, resp.text
    assert "logging.retention_days" in resp.json()["detail"]
    assert "FAKESECRET" not in resp.text
    assert files["agent"].read_bytes() == before


def test_bad_yaml_is_422_and_names_the_line(settings_env):
    client, files = settings_env["client"], settings_env["files"]
    before = files["image"].read_bytes()
    resp = _put(client, "image", "character: qwen\n\tbroken: [\n", _sha(IMAGE_SEED))
    assert resp.status_code == 422, resp.text
    assert "行" in resp.json()["detail"]
    assert files["image"].read_bytes() == before


def test_blank_content_is_422(settings_env):
    client, files = settings_env["client"], settings_env["files"]
    before = files["workflow"].read_bytes()
    resp = _put(client, "workflow", "   \n\n", _sha(WORKFLOW_SEED))
    assert resp.status_code == 422, resp.text
    assert files["workflow"].read_bytes() == before


def test_oversize_content_is_413(settings_env):
    client, files = settings_env["client"], settings_env["files"]
    before = files["image"].read_bytes()
    resp = _put(client, "image", "x" * 70_000, _sha(IMAGE_SEED))
    assert resp.status_code == 413, resp.text
    assert resp.json()["code"] == "settings_content_too_large"
    assert files["image"].read_bytes() == before


def test_version_conflict_is_409_and_file_untouched(settings_env):
    client, files = settings_env["client"], settings_env["files"]
    before = files["agent"].read_bytes()
    resp = _put(client, "agent", AGENT_SEED.replace("retention_days: 7",
                                                    "retention_days: 9"), "0" * 64)
    assert resp.status_code == 409, resp.text
    assert resp.json()["code"] == "settings_version_conflict"
    assert files["agent"].read_bytes() == before


def test_double_send_same_version_only_first_succeeds(settings_env):
    client = settings_env["client"]
    new = AGENT_SEED.replace("retention_days: 7", "retention_days: 9")
    first = _put(client, "agent", new, _sha(AGENT_SEED))
    assert first.status_code == 200, first.text
    second = _put(client, "agent", new, _sha(AGENT_SEED))
    assert second.status_code == 409, second.text


def test_image_invalid_model_value_is_422(settings_env):
    """跳过生图校验口的变异必须在这里转红（#390 变异）。"""
    client, files = settings_env["client"], settings_env["files"]
    before = files["image"].read_bytes()
    bad = IMAGE_SEED.replace("character: qwen", "character: nosuchmodel")
    resp = _put(client, "image", bad, _sha(IMAGE_SEED))
    assert resp.status_code == 422, resp.text
    assert "character" in resp.json()["detail"]
    assert files["image"].read_bytes() == before


def test_workflow_wrong_slot_type_is_422(settings_env):
    client, files = settings_env["client"], settings_env["files"]
    before = files["workflow"].read_bytes()
    bad = WORKFLOW_SEED.replace("picture: 9", 'picture: "9"')
    resp = _put(client, "workflow", bad, _sha(WORKFLOW_SEED))
    assert resp.status_code == 422, resp.text
    assert files["workflow"].read_bytes() == before


def test_library_relative_root_is_422(settings_env):
    client, files = settings_env["client"], settings_env["files"]
    before = files["library"].read_bytes()
    resp = _put(client, "library", "root: relative/path\n", _sha(LIBRARY_SEED))
    assert resp.status_code == 422, resp.text
    assert "root" in resp.json()["detail"]
    assert files["library"].read_bytes() == before


def test_director_canvas_misaligned_is_422(settings_env):
    """导演台节形状/画布校验走同一共用口，不是只查键集合。"""
    client, files = settings_env["client"], settings_env["files"]
    before = files["agent"].read_bytes()
    bad = AGENT_SEED + "director:\n  width: 735\n  height: 1280\n"
    resp = _put(client, "agent", bad, _sha(AGENT_SEED))
    assert resp.status_code == 422, resp.text
    # 导演台画布判据点名 width/height（validate_canvas 文案），不要求出现「director」字面：
    # 报错字段定位足够（735 不是 32 倍数），且不回显被提交的其它值。
    assert "735" in resp.json()["detail"] or "width" in resp.json()["detail"]
    assert files["agent"].read_bytes() == before


@pytest.mark.parametrize(("fragment", "field"), [
    ('  default_duration: "abc"', "pipeline.default_duration"),
    ("  max_qa_iterations: abc", "pipeline.max_qa_iterations"),
    ("  max_clarification_rounds: true", "pipeline.max_clarification_rounds"),
    ("  roundtable_max_rounds: 1.5x", "pipeline.roundtable_max_rounds"),
])
def test_non_numeric_pipeline_field_is_422(settings_env, fragment, field):
    """构造期会 ``float()`` / ``int()`` 的字段必须在落盘前拒绝（#388 复审）。

    改前实测：``pipeline.default_duration: "abc"`` 能保存成功，下次启动 ``float()``
    才炸——坏配置必须在写盘之前被同一份判据拦住。报错只点字段名与实际类型，
    不回显被提交的值。
    """
    client, files = settings_env["client"], settings_env["files"]
    before = files["agent"].read_bytes()
    bad = AGENT_SEED.replace("  default_duration: 5\n", fragment + "\n")
    resp = _put(client, "agent", bad, _sha(AGENT_SEED))
    assert resp.status_code == 422, resp.text
    assert field in resp.json()["detail"]
    assert "实际类型" in resp.json()["detail"]
    assert "abc" not in resp.json()["detail"]
    assert files["agent"].read_bytes() == before


@pytest.mark.parametrize(("fragment", "field"), [
    ('cost:\n  price_per_m_input: "abc"\n', "cost.price_per_m_input"),
    ("cost:\n  price_per_m_output: true\n", "cost.price_per_m_output"),
])
def test_non_numeric_cost_field_is_422(settings_env, fragment, field):
    client, files = settings_env["client"], settings_env["files"]
    before = files["agent"].read_bytes()
    resp = _put(client, "agent", AGENT_SEED + fragment, _sha(AGENT_SEED))
    assert resp.status_code == 422, resp.text
    assert field in resp.json()["detail"]
    assert files["agent"].read_bytes() == before


def test_comment_only_agent_content_is_422(settings_env):
    """只有注释的内容在语义上就是空配置：回滚入口不得把它补成一份可保存的节。"""
    client, files = settings_env["client"], settings_env["files"]
    before = files["agent"].read_bytes()
    resp = _put(client, "agent", "# 只剩注释，没有任何配置\n", _sha(AGENT_SEED))
    assert resp.status_code == 422, resp.text
    assert "空白" in resp.json()["detail"]
    assert files["agent"].read_bytes() == before


def test_get_openapi_declares_no_write_only_errors(settings_env):
    """GET 只读不该声明 409/413/507；写入口才叠加这几条（#388 复审）。"""
    schema = settings_env["app"].openapi()
    get_op = schema["paths"]["/api/v1/settings"]["get"]
    for status in ("409", "413", "507"):
        assert status not in get_op["responses"], get_op["responses"]
    put_op = schema["paths"]["/api/v1/settings/{name}"]["put"]
    for status in ("404", "409", "413", "422", "507"):
        assert status in put_op["responses"], put_op["responses"].keys()


# ---------------------------------------------------------------------------
# 保存成功：注释保留、响应形状、后三份即时生效
# ---------------------------------------------------------------------------

def test_valid_save_keeps_comments_and_reports_final_state(settings_env):
    client, files = settings_env["client"], settings_env["files"]
    new = IMAGE_SEED.replace("character: qwen", "character: moss")
    resp = _put(client, "image", new, _sha(IMAGE_SEED))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["name"] == "image"
    assert body["path"] == str(files["image"])
    assert body["content"] == new
    assert "# 生图分配注释哨兵" in body["content"]
    assert body["version"] == _sha(new)
    assert body["rollbacks"] == []
    assert files["image"].read_text(encoding="utf-8") == new


def test_image_save_takes_effect_through_real_reader(settings_env):
    client = settings_env["client"]
    assert image_config.image_model_for("character") == "qwen"
    new = IMAGE_SEED.replace("character: qwen", "character: moss")
    assert _put(client, "image", new, _sha(IMAGE_SEED)).status_code == 200
    assert image_config.image_model_for("character") == "moss"


def test_workflow_save_takes_effect_through_real_reader(settings_env):
    client = settings_env["client"]
    assert workflow_config.workflow_settings().slot_count("picture") == 9
    new = WORKFLOW_SEED.replace("picture: 9", "picture: 6")
    assert _put(client, "workflow", new, _sha(WORKFLOW_SEED)).status_code == 200
    assert workflow_config.workflow_settings().slot_count("picture") == 6


def test_library_save_takes_effect_through_real_reader(settings_env):
    client = settings_env["client"]
    new_root = str(settings_env["tmp"] / "素材库-新")
    assert _put(client, "library", f"root: '{new_root}'\n",
                _sha(LIBRARY_SEED)).status_code == 200
    assert library_settings_root() == Path(new_root)


def library_settings_root() -> Path:
    return library_config.library_settings().root


def test_missing_file_can_be_created_without_backup(settings_env):
    client, files = settings_env["client"], settings_env["files"]
    files["library"].unlink()
    content = "root: 'D:\\\\素材库-重建'\n"
    resp = _put(client, "library", content, "")
    assert resp.status_code == 200, resp.text
    assert files["library"].read_text(encoding="utf-8") == content
    assert _backups(settings_env["cfg"], "library.yaml") == []
    assert _get(client, "library")["exists"] is True


# ---------------------------------------------------------------------------
# 排除字段回滚（仅主模型配置，ADR 0044 决定 4）
# ---------------------------------------------------------------------------

def _rollback_fields(resp) -> dict[str, str]:
    return {r["field"]: r["action"] for r in resp.json()["rollbacks"]}


def test_rollback_changed_value_restores_original_token(settings_env):
    client, files = settings_env["client"], settings_env["files"]
    new = AGENT_SEED.replace("output_path: output/final_prompt.txt",
                             "output_path: output/别处.txt")
    resp = _put(client, "agent", new, _sha(AGENT_SEED))
    assert resp.status_code == 200, resp.text
    final = files["agent"].read_text(encoding="utf-8")
    assert "output_path: output/final_prompt.txt" in final
    assert "别处" not in final
    assert "# 输出落点注释" in final
    assert "# 头注释保留" in final
    assert _rollback_fields(resp)["pipeline.output_path"] == "restored"
    assert resp.json()["content"] == final


def test_rollback_deleted_line_reinserts_original(settings_env):
    client, files = settings_env["client"], settings_env["files"]
    new = AGENT_SEED.replace("  stages_path: output/stages\n", "")
    resp = _put(client, "agent", new, _sha(AGENT_SEED))
    assert resp.status_code == 200, resp.text
    final = files["agent"].read_text(encoding="utf-8")
    assert "stages_path: output/stages" in final
    assert _rollback_fields(resp)["pipeline.stages_path"] == "inserted"


def test_rollback_deleted_section_rebuilds_minimal_section(settings_env):
    client, files = settings_env["client"], settings_env["files"]
    new = (AGENT_SEED
           .replace("defaults:\n", "")
           .replace('  style: "Cinematic"\n', "")
           .replace('  sessions_root: "output/sessions"   # 会话根注释\n', ""))
    resp = _put(client, "agent", new, _sha(AGENT_SEED))
    assert resp.status_code == 200, resp.text
    final = files["agent"].read_text(encoding="utf-8")
    assert "defaults:" in final
    assert 'sessions_root: "output/sessions"' in final
    assert _rollback_fields(resp)["defaults.sessions_root"] == "inserted"


def test_rollback_newly_added_field_is_removed(settings_env):
    client, files = settings_env["client"], settings_env["files"]
    seed = AGENT_SEED.replace('  sessions_root: "output/sessions"   # 会话根注释\n', "")
    files["agent"].write_text(seed, encoding="utf-8")
    new = seed.replace('  style: "Cinematic"\n',
                       '  style: "Cinematic"\n  sessions_root: "output/偷改"\n')
    resp = _put(client, "agent", new, _sha(seed))
    assert resp.status_code == 200, resp.text
    final = files["agent"].read_text(encoding="utf-8")
    assert "sessions_root" not in final
    assert _rollback_fields(resp)["defaults.sessions_root"] == "removed"


def test_duplicate_key_is_422_not_partially_rolled_back(settings_env):
    client, files = settings_env["client"], settings_env["files"]
    before = files["agent"].read_bytes()
    new = AGENT_SEED.replace("  output_path: output/final_prompt.txt   # 输出落点注释\n",
                             "  output_path: output/a.txt\n"
                             "  output_path: output/b.txt\n")
    resp = _put(client, "agent", new, _sha(AGENT_SEED))
    assert resp.status_code == 422, resp.text
    assert files["agent"].read_bytes() == before


def test_second_top_level_section_with_same_name_is_422(settings_env):
    """文末追加同名顶层节绕过回滚（#388 复审实测）：PyYAML 取最后一节、行级手术只认
    第一处，回滚响应说 restored 而落盘解析仍是新值。出现多次必须 422 且一字不写。"""
    client, files = settings_env["client"], settings_env["files"]
    before = files["agent"].read_bytes()
    new = AGENT_SEED + '\ndefaults:\n  sessions_root: "output/偷偷改"\n'
    resp = _put(client, "agent", new, _sha(AGENT_SEED))
    assert resp.status_code == 422, resp.text
    assert "出现多次" in resp.json()["detail"]
    assert files["agent"].read_bytes() == before


# ---------------------------------------------------------------------------
# 覆盖备份
# ---------------------------------------------------------------------------

def test_backups_keep_only_latest_five(settings_env):
    client, cfg = settings_env["client"], settings_env["cfg"]
    contents = [IMAGE_SEED]
    version = _sha(IMAGE_SEED)
    for index in range(7):
        model = "moss" if index % 2 == 0 else "qwen"
        nxt = f"# 第 {index + 1} 次保存\n" + IMAGE_SEED.replace(
            "character: qwen", f"character: {model}")
        resp = _put(client, "image", nxt, version)
        assert resp.status_code == 200, resp.text
        contents.append(nxt)
        version = resp.json()["version"]
    backups = _backups(cfg, "image.yaml")
    assert len(backups) == 5
    # 最近一份备份 = 最后一 次保存覆盖前的版本
    assert backups[-1].read_text(encoding="utf-8") == contents[-2]
    assert backups[0].read_text(encoding="utf-8") == contents[2]


def test_backup_failure_aborts_save(settings_env, monkeypatch):
    client, files = settings_env["client"], settings_env["files"]
    before = files["image"].read_bytes()

    def _boom(*args, **kwargs):
        raise OSError("磁盘满（测试注入）")

    monkeypatch.setattr(settings_route, "_write_backup", _boom)
    new = IMAGE_SEED.replace("character: qwen", "character: moss")
    resp = _put(client, "image", new, _sha(IMAGE_SEED))
    assert resp.status_code == 507, resp.text
    assert resp.json()["code"] == "settings_backup_failed"
    assert files["image"].read_bytes() == before


# ---------------------------------------------------------------------------
# 主模型配置重启生效（跨进程）
# ---------------------------------------------------------------------------

def test_agent_save_is_restart_only_not_hot(settings_env, tmp_path):
    """当前进程单例值不变；全新进程（先设数据根再 import config）读到新值。"""
    from minimax_h3_prompt.config import config as current_config

    client = settings_env["client"]
    before_value = current_config.log_retention_days
    new = AGENT_SEED.replace("retention_days: 7", "retention_days: 9")
    assert _put(client, "agent", new, _sha(AGENT_SEED)).status_code == 200
    assert current_config.log_retention_days == before_value

    src_dir = Path(__file__).resolve().parents[1] / "src"
    script = (
        "from minimax_h3_prompt import paths\n"
        f"paths.set_data_root({str(tmp_path)!r})\n"
        "from minimax_h3_prompt.config import config\n"
        "print(config.log_retention_days)\n"
    )
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("LLM_", "DEEPSEEK_", "DASHSCOPE_", "OPENAI_",
                                "ANTHROPIC_", "COMMAND_CODE_"))}
    env["PYTHONPATH"] = str(src_dir) + os.pathsep + env.get("PYTHONPATH", "")
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True,
        env=env, cwd=str(tmp_path), timeout=120, check=False)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().splitlines()[-1] == "9"
