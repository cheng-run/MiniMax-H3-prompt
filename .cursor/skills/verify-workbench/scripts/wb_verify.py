#!/usr/bin/env python
"""工作台（Workbench）真实验收驱动器 —— verify-workbench skill 的 helper。

把「起隔离实例 -> 体检 -> 用真实浏览器走用户路径 -> 保全证据 -> 只杀自己起的实例」
收成一条命令链；八条路线（base T2VA/I2VA/FL2VA/ref，director t2v/i2v/fl2v/r2v）的验收都
靠它取证或读它留下的盘面。子命令见下方 main 的 subparsers 注册。

凭证纪律（ADR 0033 第 7 条）：令牌只进内存请求头，绝不落盘、绝不打印；证据里只记状态码。
服务进程不继承 PYTHONIOENCODING（否则会盖住 GBK 现场缺陷），也绝不继承
MINIMAX_FAKE_PIPELINE（桩管线不是真实验收证据）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.parse
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[4]
RUNS_ROOT = ROOT / "output" / "verify-workbench"
SCRATCH_ROOT = ROOT / ".scratch" / "verify-workbench"
DEFAULT_PLOT = "清晨的竹林里，一只橘猫从石阶上醒来，伸了个懒腰，最后安静地坐好看向镜头。"
DEFAULT_PORT = 8140
FAKE_ENV = "MINIMAX_FAKE_PIPELINE"
CLARIFY_TIMEOUT_S = 240
REVIEW_TIMEOUT_S = 60


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _short(identifier: str) -> str:
    return hashlib.sha1(identifier.encode("utf-8")).hexdigest()[:8]


def _free_stem(evidence_dir: Path, base: str, tails: tuple[str, ...]) -> str:
    """同名证据已存在就换轮次名（base → base-r2 → base-r3…）。

    为什么：同一 run 里同一审查卡改两轮、同一产物前后抓两次时，固定名会被后一轮
    覆盖，前一轮的物证就没了（2026-12-17 base-fl2va 实跑实测：两次 revise 的
    before/after 截图只留下后一次）。
    """
    round_no = 1
    while True:
        candidate = base if round_no == 1 else f"{base}-r{round_no}"
        if not any((evidence_dir / f"{candidate}{tail}").exists() for tail in tails):
            return candidate
        round_no += 1


def wait_timeout_hint(status: str) -> str:
    """wait 超时提示（#437 retro）：慢模型下超时≠失败，会话可能还在跑。

    2026-12-19 fl2v-r2 免费模型实测：首个 ``wait --timeout 1800`` 超时返回 FAIL，
    会话实际仍 running，却让人误以为失败去查错。这里显式告诉调用方可以再 wait。
    """
    if status in ("running", "awaiting_human"):
        return "；会话仍在跑，可再 wait（不要重启或重建）"
    return ""


def evidence_stem(evidence_dir: Path, prefix: str) -> str:
    """带时间戳的证据名走 ``_free_stem``（#437 retro）：同一秒两次上传不再互相覆盖。

    2026-12-19 fl2v-r2 实测：连续上传成片与最终包落在同一秒，``upload-<short>-<stamp>.json``
    后一份把前一份覆盖，成片回执丢失。
    """
    return _free_stem(evidence_dir, f"{prefix}-{_stamp()}", (".json",))


def classify_llm_probe(status_code: int | None, body: str) -> tuple[bool, str]:
    """doctor 最小模型探测的判定（#437 retro）：提前暴露 429 周限额/鉴权失败。

    2026-12-19 首个 fl2v run 跑到阶段 1 才撞周限额 429（``You've reached your weekly
    usage limit...``），一轮真实环境白起。探测只发 max_tokens=1 的最小请求，结果
    按状态码归类；错误正文只截前 160 字（凭证/内部细节不落盘——正文里通常只有
    用量提示）。
    """
    if status_code is None:
        return False, f"请求异常：{body[:160]}"
    if status_code == 200:
        return True, "status=200"
    if status_code == 429:
        return False, f"429 限流/额度：{body[:160]}"
    return False, f"status={status_code} {body[:160]}"


def _llm_probe_target(config_path: Path, env_path: Path) -> dict[str, str] | None:
    """从生效配置与 .env 读最小探测所需的 endpoint/model/key（不打印 key）。"""
    try:
        import yaml
    except Exception:  # noqa: BLE001
        return None
    try:
        cfg = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    except Exception:  # noqa: BLE001
        return None
    primary = ((cfg.get("models") or {}).get("primary") or {})
    base_url = str(primary.get("base_url") or "").rstrip("/")
    model = str(primary.get("model") or "")
    key_env = str(primary.get("api_key_env") or "")
    if not (base_url and model and key_env):
        return None
    key = os.environ.get(key_env, "")
    try:
        for line in env_path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            name, _, value = stripped.partition("=")
            if name.strip() == key_env:
                key = value.strip().strip('"').strip("'")
                break
    except OSError:
        pass
    if not key:
        return None
    return {"base_url": base_url, "model": model, "api_key": key}


def run_llm_probe(target: dict[str, str]) -> tuple[bool, str]:
    """发一次 max_tokens=1 的最小 chat 请求；异常按失败归类不抛。"""
    try:
        with httpx.Client(timeout=30.0) as probe:
            response = probe.post(
                f"{target['base_url']}/chat/completions",
                headers={"Authorization": f"Bearer {target['api_key']}"},
                json={"model": target["model"],
                      "messages": [{"role": "user", "content": "ping"}],
                      "max_tokens": 1})
        return classify_llm_probe(response.status_code, response.text)
    except Exception as exc:  # noqa: BLE001
        return classify_llm_probe(None, f"{type(exc).__name__}: {exc}")


def _enc_path(identifier: str) -> str:
    """逐段 URL-encode：会话/产物 id 里带中文与斜杠，与前端 encodeSessionPath 一致。"""
    return "/".join(urllib.parse.quote(part, safe="") for part in str(identifier).split("/"))


def _run_dir(run_id: str) -> Path:
    return RUNS_ROOT / run_id


def _state_path(run_id: str) -> Path:
    return _run_dir(run_id) / "state.json"


def _evidence_dir(run_id: str) -> Path:
    return _run_dir(run_id) / "evidence"


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _load_state(run_id: str) -> dict[str, Any]:
    path = _state_path(run_id)
    if not path.is_file():
        raise SystemExit(f"[verify] 找不到 {path}：先跑 launch --run-id {run_id}")
    return json.loads(path.read_text(encoding="utf-8"))


def _save_state(run_id: str, state: dict[str, Any]) -> None:
    _write_json(_state_path(run_id), state)


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _pid_alive(pid: int) -> bool:
    if os.name == "nt":
        # 只读查存活：OpenProcess + GetExitCodeProcess，259(STILL_ACTIVE) 才是活的。
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, int(pid))
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
            return bool(ok) and code.value == 259
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _port_owner(port: int) -> int | None:
    """监听该端口的 PID；查不到返回 None。只信系统表，不按进程名猜。"""
    if os.name == "nt":
        try:
            proc = subprocess.run(
                ["netstat", "-ano", "-p", "tcp"], capture_output=True,
                text=True, encoding="utf-8", errors="replace", timeout=20)
        except Exception:
            return None
        for line in (proc.stdout or "").splitlines():
            parts = line.split()
            if len(parts) < 5 or parts[3].upper() != "LISTENING":
                continue
            if not parts[1].endswith(f":{port}"):
                continue
            try:
                return int(parts[-1])
            except ValueError:
                continue
        return None
    try:
        proc = subprocess.run(
            ["lsof", "-tiTCP:" + str(port), "-sTCP:LISTEN"],
            capture_output=True, text=True, timeout=20)
    except Exception:
        return None
    text = (proc.stdout or "").strip()
    return int(text.splitlines()[0]) if text else None


def _kill_pid(pid: int) -> None:
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=30)
        return
    try:
        os.kill(pid, 15)
    except OSError:
        return
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and _pid_alive(pid):
        time.sleep(0.2)
    if _pid_alive(pid):
        try:
            os.kill(pid, 9)
        except OSError:
            pass


def _token(client: httpx.Client, base_url: str) -> str:
    """令牌只存在内存里；调用方绝不把返回值写进日志或证据。"""
    response = client.get(f"{base_url.rstrip('/')}/api/v1/auth/token", timeout=10.0)
    if response.status_code != 200:
        raise RuntimeError(f"/api/v1/auth/token 返回 {response.status_code}")
    return str(response.json()["token"])


def _api_get(client: httpx.Client, base_url: str, tok: str, path: str) -> httpx.Response:
    return client.get(
        f"{base_url.rstrip('/')}{path}",
        headers={"X-Workbench-Token": tok}, timeout=30.0)


def _api_post(
    client: httpx.Client, base_url: str, tok: str, path: str,
    body: Any | None = None, idem: bool = True,
) -> httpx.Response:
    headers = {"X-Workbench-Token": tok}
    if idem:
        headers["Idempotency-Key"] = uuid.uuid4().hex
    return client.post(
        f"{base_url.rstrip('/')}{path}", headers=headers, json=body, timeout=60.0)


def _detail(client: httpx.Client, base_url: str, tok: str, session_id: str) -> dict[str, Any]:
    response = _api_get(client, base_url, tok, f"/api/v1/sessions/{_enc_path(session_id)}")
    if response.status_code != 200:
        raise RuntimeError(
            f"取会话详情 {session_id} 返回 {response.status_code}：{response.text[:400]}")
    return response.json()


def _pending_items(detail: dict[str, Any], kind: str | None = None) -> list[dict[str, Any]]:
    rows = [
        item for item in (detail.get("action_items") or [])
        if isinstance(item, dict) and item.get("status") == "pending"
    ]
    if kind:
        rows = [item for item in rows if item.get("kind") == kind]
    return rows


def _source_config_facts() -> dict[str, Any]:
    """生效配置的来源事实：绝对路径、sha256、端点/模型（绝不打印密钥值）。"""
    sys.path.insert(0, str(ROOT / "src"))
    from minimax_h3_prompt import config as config_module
    from minimax_h3_prompt import paths

    path = Path(str(config_module.CONFIG_PATH)).resolve()
    runtime = config_module.config
    primary = runtime.primary_model
    vision = runtime.vision_model
    return {
        "config_path": str(path),
        "config_bytes": path.stat().st_size if path.is_file() else 0,
        "config_sha256": _sha256(path) if path.is_file() else "",
        "env_path": str(paths.env_file_path()),
        "primary": {
            "provider": primary.provider,
            "model": primary.model,
            "base_url": primary.base_url or "",
            "api_key_env": primary.api_key_env,
        },
        "vision": {
            "model": vision.model,
            "base_url": vision.base_url or "",
            "api_key_env": vision.api_key_env,
        },
        "missing_keys": list(runtime.missing_api_keys()),
    }


def _print_config_facts(facts: dict[str, Any], label: str = "config") -> None:
    primary = facts.get("primary") or {}
    vision = facts.get("vision") or {}
    print(f"[{label}] 文件：{facts.get('config_path')} "
          f"（{facts.get('config_bytes')} 字节，sha256 {facts.get('config_sha256')}）")
    print(f"[{label}] 密钥文件：{facts.get('env_path')}；缺失变量={facts.get('missing_keys')}")
    print(f"[{label}] 主模型：provider={primary.get('provider')} "
          f"model={primary.get('model')} base_url={primary.get('base_url')}")
    print(f"[{label}] 视觉模型：model={vision.get('model')} base_url={vision.get('base_url')}")


def _open_page(pw: Any, base_url: str, headed: bool):
    channel = os.environ.get("PW_CHANNEL") or None
    try:
        browser = pw.chromium.launch(headless=not headed, channel=channel)
    except Exception as exc:  # noqa: BLE001 - 给可操作提示
        raise SystemExit(
            f"[verify] Playwright 浏览器启动失败：{exc}\n"
            "可设 PW_CHANNEL=chrome 复用系统 Chrome，或先装 Playwright 浏览器。")
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    page.goto(base_url, wait_until="load", timeout=60_000)
    return browser, context, page


def _capture(page: Any, evidence_dir: Path, name: str) -> dict[str, str]:
    """动作前后都存截图 + ARIA 快照：只看最终图不算证据。"""
    evidence_dir.mkdir(parents=True, exist_ok=True)
    png = evidence_dir / f"{name}.png"
    aria = evidence_dir / f"{name}.aria.txt"
    page.screenshot(path=str(png), full_page=True)
    try:
        text = page.locator("body").aria_snapshot()
    except Exception:  # noqa: BLE001 - 旧 Playwright 没有 aria_snapshot 时退回正文
        text = page.locator("body").inner_text()
    aria.write_text(text, encoding="utf-8")
    return {"screenshot": str(png), "aria": str(aria), "url": page.url}


def _session_url(base_url: str, session_id: str) -> str:
    return f"{base_url.rstrip('/')}/sessions/{_enc_path(session_id)}"


def cmd_launch(args: argparse.Namespace) -> int:
    run_id = args.run_id
    if _state_path(run_id).exists():
        print(f"[launch] {_state_path(run_id)} 已存在：先 cleanup --run-id {run_id}，或换 --run-id。")
        return 1
    facts = _source_config_facts()
    _print_config_facts(facts, "config")
    if facts["missing_keys"]:
        print(f"[launch] FAIL：生效配置仍缺密钥 {facts['missing_keys']}（真实模型跑不了）。")
        return 1
    if not facts["primary"]["model"] or not facts["primary"]["base_url"]:
        print("[launch] FAIL：生效配置里主模型或 base_url 为空。")
        return 1

    port = args.port
    pilot = _port_owner(port)
    if pilot is not None:
        print(f"[launch] FAIL：端口 {port} 已被 PID {pilot} 占用；换 --port 或等它退出。")
        return 1

    evidence_dir = _evidence_dir(run_id)
    evidence_dir.mkdir(parents=True, exist_ok=True)
    data_root = SCRATCH_ROOT / run_id / "data-root"
    if data_root.exists():
        shutil.rmtree(data_root)
    (data_root / "config").mkdir(parents=True, exist_ok=True)
    # 隔离数据根从本仓 config/ 整树复制：服务读同一份真实配置，但会话写进临时根，
    # 不污染用户主数据根。开发态 .env 固定从仓库根读，不用复制密钥。
    shutil.copytree(ROOT / "config", data_root / "config", dirs_exist_ok=True)
    target_config = data_root / "config" / "agent.yaml"
    target_sha = _sha256(target_config)
    if target_sha != facts["config_sha256"]:
        print(f"[launch] FAIL：复制后的 agent.yaml 哈希不一致 {target_sha} != "
              f"{facts['config_sha256']}")
        return 1

    run_dir = _run_dir(run_id)
    log_path = run_dir / "service.log"
    url = f"http://127.0.0.1:{port}"
    child_env = os.environ.copy()
    # 桩管线开关必须剥掉；PYTHONIOENCODING 不设，交给入口自己的 UTF-8 stdio 处理。
    child_env.pop(FAKE_ENV, None)
    child_env.pop("PYTHONIOENCODING", None)
    child_env.pop("H3_PORT", None)
    child_env.pop("H3_DATA_ROOT", None)
    child_env["PYTHONPATH"] = str(ROOT / "src")
    cmd = [sys.executable, "-m", "minimax_h3_prompt.api",
           "--port", str(port), "--data-root", str(data_root)]
    log_handle = log_path.open("wb")
    creationflags = 0
    start_new_session = False
    if os.name == "nt":
        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        start_new_session = True
    try:
        proc = subprocess.Popen(
            cmd, cwd=str(ROOT), env=child_env, stdin=subprocess.DEVNULL,
            stdout=log_handle, stderr=subprocess.STDOUT,
            creationflags=creationflags, start_new_session=start_new_session)
    finally:
        log_handle.close()
    started = time.monotonic()
    health_body: dict[str, Any] | None = None
    client = httpx.Client(timeout=10.0)
    try:
        while time.monotonic() - started < 90:
            if proc.poll() is not None:
                break
            try:
                response = client.get(f"{url}/api/v1/health")
                if response.status_code == 200 and response.json().get("status") == "ok":
                    health_body = response.json()
                    break
            except Exception:  # noqa: BLE001 - 还没起完，继续等
                pass
            time.sleep(0.5)
    finally:
        client.close()
    if health_body is None:
        tail = _read_text(log_path)[-2000:]
        if proc.poll() is None:
            _kill_pid(proc.pid)
        print(f"[launch] FAIL：90s 内没等到 /api/v1/health。服务日志尾部：\n{tail}")
        return 1
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and "地址=" not in _read_text(log_path):
        time.sleep(0.2)
    # Windows venv 的 python.exe 是启动器，会再起一个同名子进程真正监听端口；
    # 记下实际监听者（若是直接进程则与 proc.pid 相同），doctor 与 cleanup 都认这两个。
    listener_pid = _port_owner(port) or proc.pid
    state = {
        "run_id": run_id,
        "repo": str(ROOT),
        "run_dir": str(run_dir),
        "evidence_dir": str(evidence_dir),
        "data_root": str(data_root),
        "port": port,
        "url": url,
        "pid": proc.pid,
        "listener_pid": listener_pid,
        "started_at": _now_iso(),
        "service_log": str(log_path),
        "config": {
            "source_config_path": facts["config_path"],
            "source_config_sha256": facts["config_sha256"],
            "target_config_path": str(target_config.resolve()),
            "target_config_sha256": target_sha,
            "env_path": facts["env_path"],
            "primary": facts["primary"],
            "vision": facts["vision"],
        },
        "fake_pipeline_stripped": True,
        "cleaned": False,
    }
    _save_state(run_id, state)
    _write_json(evidence_dir / "config-source.json", facts)
    _write_json(evidence_dir / "launch.json", {
        "started_at": state["started_at"],
        "url": url,
        "pid": proc.pid,
        "health": health_body,
        "command": cmd,
        "cli_env": {"PYTHONPATH": child_env["PYTHONPATH"]},
        "stripped_env": [FAKE_ENV, "PYTHONIOENCODING", "H3_PORT", "H3_DATA_ROOT"],
    })
    print(f"[launch] PASS {url} pid={proc.pid}")
    print(f"[launch] 数据根：{data_root}")
    print(f"[launch] 证据：{evidence_dir}")
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    state = _load_state(args.run_id)
    url = state["url"]
    port = int(state["port"])
    pid = int(state["pid"])
    data_root = Path(state["data_root"]).resolve()
    target_config = Path(state["config"]["target_config_path"]).resolve()
    expected_sha = state["config"]["target_config_sha256"]
    checks: list[tuple[str, bool, str]] = []

    def add(name: str, ok: bool, detail: str = "") -> None:
        checks.append((name, bool(ok), detail))

    alive = _pid_alive(pid)
    add("pid-alive", alive, f"pid={pid}")
    listener_pid = int(state.get("listener_pid") or pid)
    owner = _port_owner(port)
    add("port-owned-by-us", owner in (pid, listener_pid),
        f"port={port} owner={owner} pid={pid} listener_pid={listener_pid}")
    client = httpx.Client(timeout=10.0)
    health: dict[str, Any] = {}
    try:
        status_code = 0
        try:
            response = client.get(f"{url}/api/v1/health")
            status_code = response.status_code
            if response.status_code == 200:
                health = response.json()
        except Exception as exc:  # noqa: BLE001
            add("health", False, f"{type(exc).__name__}: {exc}")
        if status_code:
            add("health-200", status_code == 200, f"status={status_code}")
        if health:
            add("health-status-ok", health.get("status") == "ok", str(health.get("status")))
            try:
                hr = Path(str(health.get("data_root") or "")).resolve()
            except Exception:  # noqa: BLE001
                hr = Path("")
            add("health-data-root", hr == data_root, f"reported={health.get('data_root')}")
            try:
                hc = Path(str(health.get("config_path") or "")).resolve()
            except Exception:  # noqa: BLE001
                hc = Path("")
            add("health-config-path", hc == target_config, f"reported={health.get('config_path')}")
            try:
                envp = Path(str(health.get("env_path") or "")).resolve()
            except Exception:  # noqa: BLE001
                envp = Path("")
            add("health-env-path", envp == Path(state["config"]["env_path"]).resolve(),
                f"reported={health.get('env_path')}")
            add("health-no-missing-keys", list(health.get("missing_keys") or []) == [],
                str(health.get("missing_keys")))
            base = str(health.get("base_url") or "").rstrip("/")
            add("health-base-url", base == url.rstrip("/"), f"reported={health.get('base_url')}")
            add("health-version", bool(str(health.get("version") or "")),
                str(health.get("version")))
        if target_config.is_file():
            actual_sha = _sha256(target_config)
            add("config-sha256", actual_sha == expected_sha,
                f"actual={actual_sha} expected={expected_sha}")
        else:
            add("config-sha256", False, f"缺失 {target_config}")
        log_text = _read_text(Path(state["service_log"]))
        add("log-no-fake-pipeline", "[桩管线]" not in log_text)
        add("log-real-pipeline", "真实阶段 1/2" in log_text, "启动日志须声明桩管线未开启")
        add("log-startup-line", f"地址={url}" in log_text, "启动日志应含自报地址")
        # 鉴权：取令牌只记状态码；令牌只在内存里发一次只读请求，不落盘。
        try:
            token_resp = client.get(f"{url}/api/v1/auth/token")
            add("auth-token-200", token_resp.status_code == 200, f"status={token_resp.status_code}")
            tok = token_resp.json().get("token") if token_resp.status_code == 200 else ""
            if tok:
                api_resp = client.get(
                    f"{url}/api/v1/sessions", headers={"X-Workbench-Token": str(tok)})
                add("auth-api-200", api_resp.status_code == 200, f"status={api_resp.status_code}")
                # 上一个 client 已经带上了 wb_session Cookie：另起无 Cookie 的客户端才测得出 401。
                with httpx.Client(timeout=10.0) as clean:
                    unauth = clean.get(f"{url}/api/v1/sessions")
                add("auth-unauth-401", unauth.status_code == 401, f"status={unauth.status_code}")
            else:
                add("auth-api-200", False, "没有令牌")
        except Exception as exc:  # noqa: BLE001
            add("auth", False, f"{type(exc).__name__}: {exc}")
        # 最小模型探测（#437 retro）：起跑前就暴露 429 周限额/鉴权/端点错，
        # 而不是等阶段 1 跑了半小时才炸（2026-12-19 fl2v 首个 run 的 429 现场）。
        target = _llm_probe_target(target_config, Path(state["config"]["env_path"]))
        if target is None:
            add("llm-probe", False, "配置缺 base_url/model/api_key_env 或 key 未设置")
        else:
            probe_ok, probe_detail = run_llm_probe(target)
            add("llm-probe", probe_ok, f"model={target['model']} {probe_detail}")
    finally:
        client.close()
    _write_json(_evidence_dir(args.run_id) / "doctor.json", {
        "at": _now_iso(), "url": url, "checks": [
            {"name": n, "ok": ok, "detail": d} for n, ok, d in checks],
        "health": health,
    })
    failed = [n for n, ok, _ in checks if not ok]
    for name, ok, detail in checks:
        print(f"[doctor] {'PASS' if ok else 'FAIL'} {name} {detail}".rstrip())
    if failed:
        print(f"[doctor] FAIL（{len(failed)} 项）：{'、'.join(failed)}")
        return 1
    print(f"[doctor] PASS（{len(checks)} 项）url={url} version={health.get('version')}")
    return 0


def cmd_cleanup(args: argparse.Namespace) -> int:
    state = _load_state(args.run_id)
    port = int(state["port"])
    pid = int(state["pid"])
    evidence_dir = Path(state["evidence_dir"])
    data_root = Path(state["data_root"])
    # 只杀我们记录的 PID（启动器与它派生的监听子进程），并且监听者仅在端口确实
    # 归它时才动；绝不按进程名扫。
    listener_pid = int(state.get("listener_pid") or pid)
    owner = _port_owner(port)
    killed = False
    for target in sorted({pid, listener_pid}):
        if not _pid_alive(target):
            continue
        if target == pid or (target == listener_pid and owner == target):
            _kill_pid(target)
            killed = True
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if (not _pid_alive(pid) and not _pid_alive(listener_pid)
                and _port_owner(port) is None):
            break
        time.sleep(0.3)
    still_port = _port_owner(port)
    still_alive = _pid_alive(pid) or _pid_alive(listener_pid)
    log_src = Path(state["service_log"])
    if log_src.is_file() and evidence_dir.exists():
        try:
            shutil.copy2(log_src, evidence_dir / "service.log")
        except OSError:
            pass
    if data_root.exists() and str(data_root.resolve()).startswith(str(SCRATCH_ROOT.resolve())):
        try:
            shutil.rmtree(data_root)
            # 数据根删掉后把空的 <run-id> 残壳也收掉，不留无用目录。
            try:
                data_root.parent.rmdir()
            except OSError:
                pass
        except OSError as exc:
            print(f"[cleanup] 警告：隔离数据根没删掉（如实报告）：{data_root}：{exc}")
            return 1
    state["cleaned"] = True
    state["cleaned_at"] = _now_iso()
    state["cleanup"] = {"killed": killed, "pid_alive": still_alive, "port_owner": still_port}
    _save_state(args.run_id, state)
    files = sorted(p for p in evidence_dir.rglob("*") if p.is_file()) if evidence_dir.exists() else []
    if not files:
        print(f"[cleanup] FAIL：证据目录不存在或为空：{evidence_dir}")
        return 1
    if still_alive or still_port is not None:
        print(f"[cleanup] FAIL：没清干净 pid_alive={still_alive} port_owner={still_port}")
        return 1
    print(f"[cleanup] PASS 证据仍在：{evidence_dir}（{len(files)} 个文件）")
    return 0


def cmd_create(args: argparse.Namespace) -> int:
    from playwright.sync_api import sync_playwright

    state = _load_state(args.run_id)
    url = state["url"]
    evidence_dir = Path(state["evidence_dir"])
    route = args.route
    variant = args.variant if route == "base" else "T2VA"
    plot = args.plot or DEFAULT_PLOT
    if route == "director" and not args.director_mode:
        print("[create] FAIL：director 路线必须给 --director-mode t2v|i2v|fl2v|r2v")
        return 1
    if route != "director" and args.director_mode:
        print("[create] FAIL：只有 director 路线才带 --director-mode")
        return 1

    with sync_playwright() as pw:
        browser, context, page = _open_page(pw, url, args.headed)
        try:
            page.get_by_role("button", name="新建会话").click()
            page.locator("textarea[name='plot']").fill(plot)
            page.locator(f"input[name='mode'][value='{route}']").check()
            if route == "base":
                page.locator("select[name='variant']").select_option(variant)
            if route == "director":
                page.locator("select[name='director_mode']").select_option(args.director_mode)
                page.locator("input[name='director_node_id']").fill(
                    args.director_node_id or f"verify-{args.run_id}")
                if args.director_cache_name:
                    page.locator("input[name='director_cache_name']").fill(args.director_cache_name)
                page.locator("select[name='director_continuity_mode']").select_option(
                    args.director_continuity or "guide")
            page.locator("input[name='duration']").fill(str(args.duration))
            if args.style:
                page.locator("input[name='style']").fill(args.style)
            if args.language:
                page.locator("input[name='language']").fill(args.language)
            if route in ("ref", "director") and (
                    args.canvas_ratio or args.canvas_size or args.canvas_width):
                if args.canvas_ratio:
                    page.locator("select[name='canvas_ratio']").select_option(args.canvas_ratio)
                if args.canvas_size:
                    page.locator("select[name='canvas_size']").select_option(args.canvas_size)
                if args.canvas_width:
                    page.locator("input[name='canvas_width']").fill(str(args.canvas_width))
                if args.canvas_height:
                    page.locator("input[name='canvas_height']").fill(str(args.canvas_height))

            submit = page.get_by_role("button", name="创建并开始")
            submit.click()
            # 起步澄清：真实 LLM 会先拉问题；面板出现后按用户路径点「跳过」。
            # 若拉取失败面板不出现，主按钮重新可用时再点一次走「直接创建」出口。
            deadline = time.monotonic() + args.clarify_timeout
            skip_clicked = False
            retried_submit = False
            clicked_at = time.monotonic()
            while time.monotonic() < deadline:
                if "/sessions/" in page.url:
                    break
                skip = page.locator("[data-action='clarification-skip']")
                if skip.count() and skip.is_visible():
                    if not skip_clicked:
                        _capture(page, evidence_dir, "create-clarification")
                        skip.click()
                        skip_clicked = True
                    page.wait_for_timeout(300)
                    continue
                if (not skip_clicked and not retried_submit
                        and time.monotonic() - clicked_at > 60):
                    try:
                        can_click = submit.is_visible() and submit.is_enabled()
                    except Exception:  # noqa: BLE001
                        can_click = False
                    if can_click:
                        retried_submit = True
                        submit.click()
                page.wait_for_timeout(400)
            else:
                _capture(page, evidence_dir, "create-timeout")
                print(f"[create] FAIL：{args.clarify_timeout}s 内没进入会话页（当前 {page.url}）")
                return 1
            raw = page.url.split("/sessions/", 1)[1].split("?", 1)[0].rstrip("/")
            session_id = urllib.parse.unquote(raw)
            try:
                page.get_by_role("tab", name="概览与进度").wait_for(timeout=30_000)
            except Exception:  # noqa: BLE001
                pass
            page.wait_for_timeout(500)
            art = _capture(page, evidence_dir, f"create-{_short(session_id)}")
            _write_json(evidence_dir / f"create-{_short(session_id)}.json", {
                "at": _now_iso(), "route": route, "variant": variant,
                "director_mode": args.director_mode,
                "plot": plot, "duration": args.duration,
                "session_id": session_id, "url": page.url,
                "captures": art,
            })
            print(f"[create] PASS session_id={session_id}")
            print(f"[create] 截图：{art['screenshot']}")
            return 0
        finally:
            context.close()
            browser.close()


def cmd_wait(args: argparse.Namespace) -> int:
    state = _load_state(args.run_id)
    url = state["url"]
    evidence_dir = Path(state["evidence_dir"])
    client = httpx.Client(timeout=10.0)
    try:
        tok = _token(client, url)
        started = time.monotonic()
        last_line = ""
        detail: dict[str, Any] = {}
        reached = False
        while time.monotonic() - started < args.timeout:
            detail = _detail(client, url, tok, args.session)
            status = str(detail.get("status") or "")
            if args.kind:
                reached = bool(_pending_items(detail, args.kind))
            elif args.status:
                reached = status == args.status
            else:
                reached = bool(_pending_items(detail)) or status in (
                    "completed", "failed", "interrupted", "cancelled")
            if reached or status in ("failed", "interrupted", "cancelled"):
                break
            line = (f"[wait] status={status} pending="
                    f"{[(i.get('kind'), i.get('segment_index'), i.get('asset_index')) for i in _pending_items(detail)]}")
            if line != last_line:
                print(line, flush=True)
                last_line = line
            time.sleep(args.poll)
        status = str(detail.get("status") or "")
        pending = _pending_items(detail)
        wait_stem = _free_stem(
            evidence_dir, f"wait-{_short(args.session)}", (".json",))
        _write_json(evidence_dir / f"{wait_stem}.json", {
            "at": _now_iso(), "timed_out": not reached, "status": status,
            "pending": [i.get("kind") for i in pending], "detail": detail,
        })
        if not reached:
            print(f"[wait] FAIL 未达到条件：status={status} "
                  f"pending={[i.get('kind') for i in pending]}"
                  f"{wait_timeout_hint(status)}")
            return 1
        print(f"[wait] PASS status={status} pending={[i.get('kind') for i in pending]}")
        return 0
    finally:
        client.close()


def cmd_pending(args: argparse.Namespace) -> int:
    state = _load_state(args.run_id)
    client = httpx.Client(timeout=10.0)
    try:
        tok = _token(client, state["url"])
        detail = _detail(client, state["url"], tok, args.session)
    finally:
        client.close()
    pending = _pending_items(detail)
    print(f"[pending] status={detail.get('status')} count={len(pending)}")
    for item in pending:
        reason = str(item.get("reason") or "").replace("\n", " ")[:240]
        print(f"- kind={item.get('kind')} item_id={item.get('item_id')} "
              f"segment={item.get('segment_index')} asset={item.get('asset_index')} "
              f"reason={reason!r}")
    return 0


_REVIEW_SELECTORS: dict[str, dict[str, str]] = {
    "mainstream_shot_review": {
        "section": "section[data-mainstream-shot-review]",
        "approve_button": "通过，开始逐镜写词",
        "textarea": "#mainstream-shot-revision-text",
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
    # fl2v 段尾帧词审批卡（#452 / #430）：与段首帧词卡同形，卡面与按钮文案由
    # ``DirectorTailframeReviewCard.vue`` 一处给出；helper 只做点击与截图。
    "director_tailframe_review": {
        "section": "section[data-director-tailframe-review]",
        "approve_button": "通过",
        "textarea": "#tailframe-revision-text",
        "revise_submit": "提交意见并重出本段",
    },
}


def _open_review_section(page: Any, base_url: str, session_id: str, kind: str):
    selectors = _REVIEW_SELECTORS.get(kind)
    if selectors is None:
        raise SystemExit(
            f"[review] FAIL：kind={kind} 当前 UI 没有对应卡片（可选："
            f"{', '.join(_REVIEW_SELECTORS)}）；其余待办请用 resolve 走生产 API。")
    page.goto(_session_url(base_url, session_id), wait_until="load", timeout=60_000)
    page.get_by_role("tab", name="审查与待办").wait_for(timeout=30_000)
    page.get_by_role("tab", name="审查与待办").click()
    section = page.locator(selectors["section"]).first
    section.wait_for(state="visible", timeout=30_000)
    return selectors, section


def _wait_resolved(
    base_url: str, session_id: str, item_id: str, timeout: float = 60.0,
) -> tuple[dict[str, Any], bool]:
    client = httpx.Client(timeout=10.0)
    try:
        tok = _token(client, base_url)
        deadline = time.monotonic() + timeout
        detail: dict[str, Any] = {}
        while time.monotonic() < deadline:
            detail = _detail(client, base_url, tok, session_id)
            for item in detail.get("action_items") or []:
                if item.get("item_id") == item_id and item.get("status") != "pending":
                    return detail, True
            time.sleep(0.5)
        return detail, False
    finally:
        client.close()


def cmd_review(args: argparse.Namespace) -> int:
    from playwright.sync_api import sync_playwright

    state = _load_state(args.run_id)
    url = state["url"]
    evidence_dir = Path(state["evidence_dir"])
    client = httpx.Client(timeout=10.0)
    try:
        tok = _token(client, url)
        detail = _detail(client, url, tok, args.session)
        target = _pending_items(detail, args.kind)
        if not target:
            print(f"[review] FAIL：会话当前没有 pending 的 {args.kind}")
            return 1
        item_id = str(target[0].get("item_id"))
    finally:
        client.close()

    if args.action == "revise" and not (args.text or "").strip():
        print("[review] FAIL：revise 需要 --text")
        return 1
    name_base = _free_stem(
        evidence_dir,
        f"review-{args.kind}-{args.action}-{_short(args.session)}",
        ("-before.png", "-before.aria.txt", "-after.png", "-after.aria.txt", ".json"),
    )
    with sync_playwright() as pw:
        browser, context, page = _open_page(pw, url, args.headed)
        try:
            selectors, section = _open_review_section(page, url, args.session, args.kind)
            before = _capture(page, evidence_dir, name_base + "-before")
            if args.action == "approve":
                section.get_by_role(
                    "button", name=selectors["approve_button"], exact=True).click()
            elif args.action == "revise":
                if args.kind == "stage1_review":
                    page.locator("select[name='revision-layer']").select_option(
                        args.layer or "剧情分镜")
                page.locator(selectors["textarea"]).fill((args.text or "").strip())
                section.get_by_role(
                    "button", name=selectors["revise_submit"], exact=True).click()
            else:
                print(f"[review] FAIL：未知 action={args.action}")
                return 1
            page.wait_for_timeout(800)
            detail_after, resolved = _wait_resolved(
                url, args.session, item_id, timeout=args.timeout)
            after = _capture(page, evidence_dir, name_base + "-after")
            _write_json(evidence_dir / f"{name_base}.json", {
                "at": _now_iso(), "session_id": args.session,
                "kind": args.kind, "action": args.action, "item_id": item_id,
                "text": args.text or "", "layer": args.layer or "",
                "before": before, "after": after, "resolved": resolved,
                "status_after": detail_after.get("status"),
                "pending_after": [i.get("kind") for i in _pending_items(detail_after)],
            })
            if not resolved:
                print(f"[review] FAIL：{args.timeout}s 内待办 {item_id} 仍为 pending；"
                      f"页面见 {after['screenshot']}")
                return 1
            print(f"[review] PASS kind={args.kind} action={args.action}")
            print(f"[review] 截图：{after['screenshot']}")
            return 0
        finally:
            context.close()
            browser.close()


def cmd_upload_asset(args: argparse.Namespace) -> int:
    state = _load_state(args.run_id)
    path = Path(args.file)
    if not path.is_file():
        print(f"[upload-asset] FAIL：文件不存在 {path}")
        return 1
    client = httpx.Client(timeout=180.0)
    try:
        tok = _token(client, state["url"])
        endpoint = (f"{state['url'].rstrip('/')}/api/v1/sessions/"
                    f"{_enc_path(args.session)}/assets")
        data = {"name": args.name} if args.name else None
        with path.open("rb") as handle:
            files = {"file": (path.name, handle, "application/octet-stream")}
            response = client.post(
                endpoint, headers={"X-Workbench-Token": tok},
                files=files, data=data)
        if response.status_code not in (200, 201):
            print(f"[upload-asset] FAIL：HTTP {response.status_code} {response.text[:500]}")
            return 1
        receipt = response.json()
        name = f"{evidence_stem(Path(state['evidence_dir']), f'upload-{_short(args.session)}')}.json"
        _write_json(Path(state["evidence_dir"]) / name, {
            "at": _now_iso(), "session_id": args.session, "file": str(path),
            "bytes": path.stat().st_size, "sha256": _sha256(path),
            "semantic_name": args.name or "", "response": receipt,
        })
        print(f"[upload-asset] PASS asset_id={receipt.get('asset_id')} "
              f"kind={receipt.get('kind')} name={receipt.get('name')!r}")
        return 0
    finally:
        client.close()


def cmd_resolve(args: argparse.Namespace) -> int:
    state = _load_state(args.run_id)
    url = state["url"]
    client = httpx.Client(timeout=60.0)
    try:
        tok = _token(client, url)
        detail = _detail(client, url, tok, args.session)
        item_id = args.item
        kind = ""
        if not item_id:
            pending = _pending_items(detail, args.kind)
            if not pending:
                print(f"[resolve] FAIL：没有 pending 的 {args.kind or '任何'} 待办")
                return 1
            item_id = str(pending[0].get("item_id"))
            kind = str(pending[0].get("kind") or "")
        else:
            kind = next((str(i.get("kind") or "") for i in detail.get("action_items") or []
                         if i.get("item_id") == item_id), "")
        body: dict[str, Any] = {}
        if args.decision:
            body["decision"] = args.decision
        if args.text is not None:
            body["revisions"] = [{"layer": args.layer or "剧情分镜", "text": args.text.strip()}]
        for field, value in (
            ("asset_id", args.asset_id), ("start_asset_id", args.start_asset_id),
            ("end_asset_id", args.end_asset_id), ("video_asset_id", args.video_asset_id),
            ("pack_asset_id", args.pack_asset_id),
        ):
            if value is not None:
                body[field] = value
        if args.frames_first is not None or args.frames_last is not None:
            body["frames"] = {
                key: value for key, value in
                (("first", args.frames_first), ("last", args.frames_last))
                if value is not None
            }
        if args.confirm_aspect_mismatch:
            body["confirm_aspect_mismatch"] = True
        if not body:
            print("[resolve] FAIL：请求体为空（至少给 --decision / --asset-id / --video-asset-id 等）")
            return 1
        response = _api_post(
            client, url, tok,
            f"/api/v1/sessions/{_enc_path(args.session)}/action-items/{item_id}/resolve",
            body=body)
        payload: Any
        try:
            payload = response.json()
        except Exception:  # noqa: BLE001
            payload = response.text[:2000]
        receipt_prefix = f"resolve-{kind or 'item'}"
        receipt_name = f"{evidence_stem(Path(state['evidence_dir']), receipt_prefix)}.json"
        _write_json(Path(state["evidence_dir"]) / receipt_name, {
            "at": _now_iso(), "session_id": args.session, "kind": kind,
            "item_id": item_id, "request": body, "status": response.status_code,
            "response": payload,
        })
        if response.status_code not in (200, 202):
            print(f"[resolve] FAIL：HTTP {response.status_code} {str(payload)[:800]}")
            return 1
        print(f"[resolve] PASS kind={kind} item_id={item_id} status={response.status_code} "
              f"request={body}")
        if isinstance(payload, dict) and payload.get("job_id"):
            print(f"[resolve] job_id={payload.get('job_id')}")
        return 0
    finally:
        client.close()


def cmd_start(args: argparse.Namespace) -> int:
    state = _load_state(args.run_id)
    url = state["url"]
    client = httpx.Client(timeout=60.0)
    try:
        tok = _token(client, url)
        body = {"retry_from": args.retry_from} if args.retry_from else {}
        response = _api_post(
            client, url, tok,
            f"/api/v1/sessions/{_enc_path(args.session)}/jobs", body=body)
        payload: Any
        try:
            payload = response.json()
        except Exception:  # noqa: BLE001
            payload = response.text[:2000]
        _write_json(Path(state["evidence_dir"]) / f"start-{_stamp()}.json", {
            "at": _now_iso(), "session_id": args.session, "request": body,
            "status": response.status_code, "response": payload,
        })
        if response.status_code != 202:
            print(f"[start] FAIL：HTTP {response.status_code} {str(payload)[:800]}")
            return 1
        print(f"[start] PASS job_id={payload.get('job_id')} status={payload.get('status')}")
        return 0
    finally:
        client.close()


def cmd_reopen(args: argparse.Namespace) -> int:
    state = _load_state(args.run_id)
    url = state["url"]
    client = httpx.Client(timeout=60.0)
    try:
        tok = _token(client, url)
        body = {"feedback": args.feedback} if args.feedback else {}
        response = _api_post(
            client, url, tok,
            f"/api/v1/sessions/{_enc_path(args.session)}/segments/{args.segment}/reopen",
            body=body)
        payload: Any
        try:
            payload = response.json()
        except Exception:  # noqa: BLE001
            payload = response.text[:2000]
        _write_json(Path(state["evidence_dir"]) / f"reopen-{_stamp()}.json", {
            "at": _now_iso(), "session_id": args.session, "segment": args.segment,
            "request": body, "status": response.status_code, "response": payload,
        })
        if response.status_code != 200:
            print(f"[reopen] FAIL：HTTP {response.status_code} {str(payload)[:800]}")
            return 1
        print(f"[reopen] PASS segment={args.segment}")
        return 0
    finally:
        client.close()


def cmd_artifact(args: argparse.Namespace) -> int:
    state = _load_state(args.run_id)
    url = state["url"]
    client = httpx.Client(timeout=60.0)
    try:
        tok = _token(client, url)
        detail = _detail(client, url, tok, args.session)
        artifacts = [a for a in (detail.get("artifacts") or []) if isinstance(a, dict)]
        chosen = None
        for item in artifacts:
            if args.artifact_id and item.get("artifact_id") == args.artifact_id:
                chosen = item
                break
            if args.name and item.get("name") == args.name:
                chosen = item
                break
        if chosen is None:
            names = [a.get("name") for a in artifacts]
            print(f"[artifact] FAIL：产物里找不到 {args.name or args.artifact_id}；现有：{names}")
            return 1
        artifact_id = str(chosen.get("artifact_id"))
        response = client.get(
            f"{url.rstrip('/')}/api/v1/artifacts/{_enc_path(artifact_id)}/content",
            headers={"X-Workbench-Token": tok}, timeout=120.0)
        if response.status_code != 200:
            print(f"[artifact] FAIL：HTTP {response.status_code}")
            return 1
        content = response.content
        evidence_dir = Path(state["evidence_dir"])
        if args.out:
            out = Path(args.out)
            if not out.is_absolute():
                out = evidence_dir / out
        else:
            safe = (args.name or artifact_id).replace("/", "__")
            stem = _free_stem(
                evidence_dir, f"artifact-{safe}", (".txt", ".txt.meta.json"))
            out = evidence_dir / f"{stem}.txt"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(content)
        digest = hashlib.sha256(content).hexdigest()
        _write_json(out.with_name(out.name + ".meta.json"), {
            "at": _now_iso(), "session_id": args.session, "name": chosen.get("name"),
            "artifact_id": artifact_id, "kind": chosen.get("kind"),
            "bytes": len(content), "sha256": digest, "saved_to": str(out),
        })
        print(f"[artifact] PASS name={chosen.get('name')} bytes={len(content)} sha256={digest}")
        print(f"[artifact] 落盘：{out}")
        return 0
    finally:
        client.close()


def cmd_evidence(args: argparse.Namespace) -> int:
    state = _load_state(args.run_id)
    url = state["url"]
    evidence_dir = Path(state["evidence_dir"])
    short = _short(args.session)
    client = httpx.Client(timeout=30.0)
    try:
        tok = _token(client, url)
        detail = _detail(client, url, tok, args.session)
    finally:
        client.close()
    _write_json(evidence_dir / f"session-{short}-detail.json", detail)
    _write_json(evidence_dir / f"session-{short}-action-items.json", detail.get("action_items") or [])
    _write_json(evidence_dir / f"session-{short}-artifacts.json", detail.get("artifacts") or [])
    # 盘面快照：stage_state 不出 API（INV-1），验收判据在 session-state.json 里。
    data_root = Path(state["data_root"])
    session_dir = data_root / "output" / "sessions"
    for part in args.session.split("/"):
        session_dir = session_dir / part
    copied: list[str] = []
    for filename in ("session-state.json", "events.jsonl"):
        src = session_dir / filename
        if src.is_file():
            dst = evidence_dir / f"session-{short}-{filename}"
            shutil.copy2(src, dst)
            copied.append(str(dst))
    manifest: list[dict[str, Any]] = []
    if session_dir.is_dir():
        for path in sorted(p for p in session_dir.rglob("*") if p.is_file()):
            rel = path.relative_to(session_dir).as_posix()
            size = path.stat().st_size
            entry: dict[str, Any] = {"path": rel, "bytes": size}
            if size <= 64 * 1024 * 1024:
                entry["sha256"] = _sha256(path)
            else:
                entry["sha256"] = None
                entry["note"] = "大于 64MB，未做哈希"
            manifest.append(entry)
    _write_json(evidence_dir / f"session-{short}-manifest.json", {
        "at": _now_iso(), "session_id": args.session, "session_dir": str(session_dir),
        "detail_status": detail.get("status"), "files": manifest,
    })
    pending_kinds = []
    for item in detail.get("action_items") or []:
        if isinstance(item, dict) and item.get("status") == "pending":
            pending_kinds.append(item.get("kind"))
    artifact_names = []
    for art in detail.get("artifacts") or []:
        if isinstance(art, dict):
            artifact_names.append(art.get("name"))
    _write_json(evidence_dir / f"session-{short}-evidence.json", {
        "at": _now_iso(), "session_id": args.session,
        "session_dir": str(session_dir),
        "status": detail.get("status"), "copied_files": copied,
        "pending": pending_kinds, "artifact_names": artifact_names,
    })
    print(f"[evidence] PASS session={args.session} files={len(manifest)} dir={evidence_dir}")
    return 0


def cmd_shot(args: argparse.Namespace) -> int:
    from playwright.sync_api import sync_playwright

    state = _load_state(args.run_id)
    url = state["url"]
    evidence_dir = Path(state["evidence_dir"])
    target_url = args.url if args.url and args.url.startswith("http") else None
    if target_url is None:
        path = args.url or ""
        if path == "/":
            path = ""
        if path and not path.startswith("/"):
            path = "/" + path
        if args.session:
            target_url = _session_url(url, args.session) + path
        else:
            target_url = url.rstrip("/") + (path or "/")
    with sync_playwright() as pw:
        browser, context, page = _open_page(pw, target_url, args.headed)
        try:
            page.wait_for_timeout(args.wait_ms)
            if args.tab:
                page.get_by_role("tab", name=args.tab).wait_for(timeout=30_000)
                page.get_by_role("tab", name=args.tab).click()
                page.wait_for_timeout(600)
            shot = _capture(page, evidence_dir, f"shot-{args.name}")
            _write_json(evidence_dir / f"shot-{args.name}.json", {
                "at": _now_iso(), "url": page.url, "name": args.name,
                "target_url": target_url, "tab": args.tab or "",
                "session_id": args.session or "", "captures": shot,
            })
            print(f"[shot] PASS {shot['screenshot']}")
            return 0
        finally:
            context.close()
            browser.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wb_verify.py", description="工作台真实验收驱动器（verify-workbench skill）")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("launch", help="隔离数据根起真实服务")
    p.add_argument("--run-id", required=True)
    p.add_argument("--port", type=int, default=DEFAULT_PORT)
    p.set_defaults(func=cmd_launch)

    p = sub.add_parser("doctor", help="只读体检")
    p.add_argument("--run-id", required=True)
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("cleanup", help="杀自己 PID 并删隔离数据根，保留证据")
    p.add_argument("--run-id", required=True)
    p.set_defaults(func=cmd_cleanup)

    p = sub.add_parser("create", help="真实浏览器新建会话")
    p.add_argument("--run-id", required=True)
    p.add_argument("--route", choices=["base", "ref", "director"], required=True)
    p.add_argument("--variant", choices=["T2VA", "I2VA", "FL2VA"], default="T2VA")
    p.add_argument("--director-mode", choices=["t2v", "i2v", "fl2v", "r2v"], default="")
    p.add_argument("--director-node-id", default="")
    p.add_argument("--director-cache-name", default="")
    p.add_argument("--director-continuity", choices=["guide", "continue"], default="guide")
    p.add_argument("--plot", default="")
    p.add_argument("--duration", default="5")
    p.add_argument("--style", default="")
    p.add_argument("--language", default="")
    p.add_argument("--canvas-ratio", default="")
    p.add_argument("--canvas-size", default="")
    p.add_argument("--canvas-width", type=int, default=None)
    p.add_argument("--canvas-height", type=int, default=None)
    p.add_argument("--clarify-timeout", type=int, default=CLARIFY_TIMEOUT_S)
    p.add_argument("--headed", action="store_true")
    p.set_defaults(func=cmd_create)

    p = sub.add_parser("wait", help="等某个待办/状态出现")
    p.add_argument("--run-id", required=True)
    p.add_argument("--session", required=True)
    p.add_argument("--kind", default="")
    p.add_argument("--status", default="")
    p.add_argument("--timeout", type=float, default=1800.0)
    p.add_argument("--poll", type=float, default=5.0)
    p.set_defaults(func=cmd_wait)

    p = sub.add_parser("pending", help="打印当前 pending 待办")
    p.add_argument("--run-id", required=True)
    p.add_argument("--session", required=True)
    p.set_defaults(func=cmd_pending)

    p = sub.add_parser("review", help="在审查卡上通过或提修订意见")
    p.add_argument("--run-id", required=True)
    p.add_argument("--session", required=True)
    p.add_argument("--kind", choices=list(_REVIEW_SELECTORS), required=True)
    p.add_argument("--action", choices=["approve", "revise"], required=True)
    p.add_argument("--text", default="")
    p.add_argument("--layer", default="剧情分镜")
    p.add_argument("--timeout", type=float, default=REVIEW_TIMEOUT_S)
    p.add_argument("--headed", action="store_true")
    p.set_defaults(func=cmd_review)

    p = sub.add_parser("upload-asset", help="向会话素材端点传真实文件")
    p.add_argument("--run-id", required=True)
    p.add_argument("--session", required=True)
    p.add_argument("--file", required=True)
    p.add_argument("--name", default="")
    p.set_defaults(func=cmd_upload_asset)

    p = sub.add_parser("resolve", help="向人工待办提交决定")
    p.add_argument("--run-id", required=True)
    p.add_argument("--session", required=True)
    p.add_argument("--item", default="")
    p.add_argument("--kind", default="")
    p.add_argument("--decision", default=None)
    p.add_argument("--text", default=None)
    p.add_argument("--layer", default="剧情分镜")
    p.add_argument("--asset-id", default=None)
    p.add_argument("--start-asset-id", default=None)
    p.add_argument("--end-asset-id", default=None)
    p.add_argument("--video-asset-id", default=None)
    p.add_argument("--pack-asset-id", default=None)
    p.add_argument("--frames-first", default=None)
    p.add_argument("--frames-last", default=None)
    p.add_argument("--confirm-aspect-mismatch", action="store_true")
    p.set_defaults(func=cmd_resolve)

    p = sub.add_parser("start", help="对 created 会话起跑或从节点重试")
    p.add_argument("--run-id", required=True)
    p.add_argument("--session", required=True)
    p.add_argument("--retry-from", default="")
    p.set_defaults(func=cmd_start)

    p = sub.add_parser("reopen", help="换一段")
    p.add_argument("--run-id", required=True)
    p.add_argument("--session", required=True)
    p.add_argument("--segment", type=int, required=True)
    p.add_argument("--feedback", default="")
    p.set_defaults(func=cmd_reopen)

    p = sub.add_parser("artifact", help="抓产物正文到证据目录")
    p.add_argument("--run-id", required=True)
    p.add_argument("--session", required=True)
    p.add_argument("--name", default="")
    p.add_argument("--artifact-id", default="")
    p.add_argument("--out", default="")
    p.set_defaults(func=cmd_artifact)

    p = sub.add_parser("evidence", help="抓会话快照、events 与盘面清单")
    p.add_argument("--run-id", required=True)
    p.add_argument("--session", required=True)
    p.set_defaults(func=cmd_evidence)

    p = sub.add_parser("shot", help="保存任意页面截图与 ARIA 快照")
    p.add_argument("--run-id", required=True)
    p.add_argument("--url", default="/")
    p.add_argument("--session", default="")
    p.add_argument("--tab", default="")
    p.add_argument("--name", default="shot")
    p.add_argument("--wait-ms", type=int, default=1200)
    p.add_argument("--headed", action="store_true")
    p.set_defaults(func=cmd_shot)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())

