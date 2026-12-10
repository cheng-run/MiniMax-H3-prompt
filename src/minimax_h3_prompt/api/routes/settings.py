"""设置读写端点：``GET /api/v1/settings`` 与 ``PUT /api/v1/settings/{name}``（#390 / ADR 0044）。

为什么是原文文本而不是结构化表单：四份配置的注释承载许可红线与事故记录
（``config/image.yaml`` 的商用注释、``config/workflow.yaml`` 的槽位教训），
字典整份转储会把它们吃掉；逐字段表单又要为几十个键各造控件、且新加配置键必然
漏控件（ADR 0044 决定 1）。故本端点只做「原文读写 + 版本保护 + 先校验后落盘」：

- **白名单闭合四份**：``agent`` / ``image`` / ``workflow`` / ``library``，落点一律
  经 ``paths`` 现算口取（每次调用现取，测试靠数据根覆盖指到临时目录）；密钥文件
  永不进本入口，白名单外名字回 404。
- **版本保护**：读回的 SHA-256 内容版本在写入时必须与现盘哈希一致，不一致回 409
  且原文件一字未动（防页面与外部编辑器静默互覆）。进程内同文件并发保存由一把
  模块级锁串行化，只认第一个成功者——锁放在路由层是因为本端点没有存储层单例；
  进程内锁够用的边界是**单进程**部署（本地工作台形态），跨进程并发归 OS 文件
  锁/版本比对兜底，不在本票范围。
- **检查顺序**：白名单 404 → 大小 413 → 版本 409 → 校验 422。413 先于一切内容
  判据：超大文本不该先被解析；版本在校验之前：冲突时先告知用户重载，不要拿过期
  草稿的校验结果误导。备份在校验通过后、原子写之前；备份失败回 507 中止保存，
  绝不无备份落盘（ADR 0044 决定 5）。
- **排除字段回滚**（仅主模型配置）：``defaults.sessions_root`` /
  ``pipeline.output_path`` / ``pipeline.stages_path`` 三个落点字段页面改不动，
  保存时按原值强制回滚并逐项点名（见 ``_rollback_excluded_fields``）。回滚走行级
  文本手术而非字典转储——除回滚处外，提交原文的注释与格式逐字保留。
- **校验复用既有判据**：主模型配置走 ``config.validate_agent_semantics``（含
  retention 类型与导演台画布口径，与 ``Config.__init__`` 同一份逻辑）；其余三份
  走各自读取口的同一函数（在临时落点上）——不许在路由层重写一遍键校验。
  报错要点名字段/行，但**绝不回显值**：问题详情里出现被提交文本的密钥样
  字符串就是信息泄露（#390 安全面）。
"""
from __future__ import annotations

import hashlib
import re
import threading
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import yaml
from fastapi import APIRouter
from pydantic import BaseModel, Field

from ... import image_config, library_config, paths, workflow_config
from ...config import EXCLUDED_FIELDS, validate_agent_semantics
from ...errors import ConfigError
from ...session_store import atomic_write_text
from ..problems import (
    AUTH_ERROR_RESPONSES, COMMON_ERROR_RESPONSES, ProblemDetail, ProblemError)

router = APIRouter(prefix="/api/v1", tags=["settings"],
                   responses=AUTH_ERROR_RESPONSES)

# 白名单与路径解析只写一份（#388 复审）：短键 → ``paths`` 现算口的名字。
# 列表顺序即 ``GET /api/v1/settings`` 的固定顺序，也是白名单本身——``SETTINGS_NAMES``
# 与 ``_paths_for`` 都从这张表派生，别再各写一份四元组（改一处漏一处就是两套白名单）。
# 存函数名而不是函数对象：``paths`` 的属性在调用时现取，测试里替换路径口不会被绕过。
_SETTINGS_SOURCES: tuple[tuple[str, str], ...] = (
    ("agent", "config_path"),
    ("image", "image_config_path"),
    ("workflow", "workflow_config_path"),
    ("library", "library_config_path"),
)
SETTINGS_NAMES: tuple[str, ...] = tuple(name for name, _ in _SETTINGS_SOURCES)
_SETTINGS_SOURCE_BY_NAME: dict[str, str] = dict(_SETTINGS_SOURCES)

# 64 KiB 上限（spec #388 设置端点）：超大粘贴直接 413，不进去解析。
MAX_CONTENT_BYTES = 64 * 1024

# 覆盖备份每份只保留最近 5 份（ADR 0044 决定 5）。
BACKUP_LIMIT = 5

# 同文件进程内锁：键是绝对路径字符串。为什么放这里而不是存储层：设置端点没有
# 单例存储，本路由模块就是它的入口；进程内串行够（本地单进程部署，见模块 docstring）。
_FILE_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


def _file_lock(path: Path) -> threading.Lock:
    with _LOCKS_GUARD:
        return _FILE_LOCKS.setdefault(str(path), threading.Lock())


def _paths_for(name: str) -> Path:
    """短键 → 生效文件：每次调用经 ``paths`` 现算口取，不许 import 期缓存。

    缓存会让测试里 ``set_data_root`` 的覆盖失效（``paths.py`` 第 85 行的时点说明）。
    """
    return getattr(paths, _SETTINGS_SOURCE_BY_NAME[name])()


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _read_current(path: Path) -> tuple[bool, str, str]:
    """(存在, 全文, 版本)；缺失回空内容空版本（单份缺失不影响其余三份）。"""
    if not path.exists():
        return False, "", ""
    text = path.read_text(encoding="utf-8")
    return True, text, _sha256(text)


def _write_backup(target: Path, current_text: str) -> None:
    """覆盖前同目录时间戳备份（同名追加序号），每份只留最近 5 份。

    抽成模块级小函数是为让测试能 monkeypatch 注入失败验证「备份失败中止保存」
    （#390 AC）。失败抛 ``OSError`` 给调用方转 507——不吞：无备份落盘违反
    ADR 0044 决定 5 的兜底承诺。淘汰旧备份也在本函数内、备份写成之后才做，
    淘汰失败不中止已写好的新备份（删不掉旧备份不该回滚已成功的备份副本）。

    同一秒内多次保存的排序靠微秒时间戳（``%f``），否则文件名相同只能靠序号
    后缀，而 ``....bak`` 与 ``....1.bak`` 的字典序与生成序不一致，淘汰逻辑
    会把最新的留成旧的。用微秒保证名字序 = 生成序。
    """
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    backup = target.with_name(f"{target.name}.{stamp}.bak")
    suffix = 1
    while backup.exists():
        backup = target.with_name(f"{target.name}.{stamp}.{suffix}.bak")
        suffix += 1
    backup.write_text(current_text, encoding="utf-8", newline="\n")
    existing = sorted(target.parent.glob(f"{target.name}.*.bak"))
    for stale in existing[:-BACKUP_LIMIT] if len(existing) > BACKUP_LIMIT else []:
        try:
            stale.unlink()
        except OSError:
            pass


class SettingsFile(BaseModel):
    """一份设置文件的读回形态：名字、绝对路径、存在状态、全文、SHA-256 版本。"""

    name: str
    path: str
    exists: bool
    content: str
    version: str


class SettingsList(BaseModel):
    """``GET /api/v1/settings`` 响应：固定顺序四份。"""

    files: list[SettingsFile]


class SettingsPutRequest(BaseModel):
    """``PUT`` 请求：正文与读回时的版本（缺失文件新建时版本为 ``""``）。"""

    content: str
    version: str = ""


class RollbackItem(BaseModel):
    """排除字段回滚点名：字段 ``section.key`` 与动作（restored/inserted/removed）。

    ``restored`` = 原行被改值后改回原值；``inserted`` = 行/节被删后按原值补回；
    ``removed`` = 原文件无此字段而提交新增时移除。逐项点名的口径在 #390 AC。
    """

    field: str
    action: Literal["restored", "inserted", "removed"]


class SettingsPutResponse(BaseModel):
    """``PUT`` 成功响应：最终落盘路径、新版本、最终内容与回滚清单。"""

    name: str
    path: str
    content: str
    version: str
    rollbacks: list[RollbackItem] = Field(default_factory=list)


# 写入面独有的失败码（#388 复审）：``GET /api/v1/settings`` 只读，它不可能回
# 409/413/507，挂上去等于让契约声明永不发生的分支。GET 只用通用错误组，PUT 才叠加
# 这份写入面清单。
_SETTINGS_WRITE_RESPONSES: dict[int | str, dict[str, Any]] = {
    404: {"model": ProblemDetail, "description": "白名单外文件名（problem+json）"},
    409: {"model": ProblemDetail,
          "description": "版本冲突：现盘哈希与请求版本不一致（problem+json）"},
    413: {"model": ProblemDetail,
          "description": "正文超过 64 KiB（problem+json）"},
    422: {"model": ProblemDetail,
          "description": "内容校验不过（problem+json）"},
    507: {"model": ProblemDetail,
          "description": "备份写失败，已中止保存（problem+json）"},
}
_SETTINGS_GET_RESPONSES: dict[int | str, dict[str, Any]] = dict(COMMON_ERROR_RESPONSES)
_SETTINGS_PUT_RESPONSES: dict[int | str, dict[str, Any]] = {
    **COMMON_ERROR_RESPONSES, **_SETTINGS_WRITE_RESPONSES}


class SettingsFileNotFound(ProblemError):
    """白名单外文件名（#390）：密钥文件与任意路径参数都不进本入口。"""

    status_code = 404
    code = "settings_file_not_found"


class SettingsContentTooLarge(ProblemError):
    """正文超过 64 KiB 上限（spec #388）：先于一切内容判据拒绝。"""

    status_code = 413
    code = "settings_content_too_large"


class SettingsVersionConflict(ProblemError):
    """版本与现盘哈希不一致（#390）：原文件一字未动，前端据此重新加载。"""

    status_code = 409
    code = "settings_version_conflict"


class SettingsInvalid(ProblemError):
    """内容校验不过（#390）：问题详情点名字段/行，不回任何值。"""

    status_code = 422
    code = "settings_invalid"


class SettingsBackupFailed(ProblemError):
    """覆盖备份写失败（ADR 0044 决定 5）：中止保存，不无备份落盘。"""

    status_code = 507
    code = "settings_backup_failed"


def _validation_problem(detail: str) -> SettingsInvalid:
    """校验失败落成 422 ``settings_invalid``（ProblemError 子类，与 sessions 同口径）。

    ``detail`` 只许点名字段/行与失败类型，**绝不回显被提交的值**——把大段用户
    文本原样塞进问题详情等于把配置里的密钥样字符串送进浏览器与日志（#390 安全面）。
    既有 ``ConfigError`` 文案带 ``{value!r}``，故路由层不直接透传原文，
    见 ``_validate_candidate`` 的脱敏。
    """
    return SettingsInvalid(detail)


def _desensitize(message: str, submitted: str) -> str:
    """把既有校验文案里回显的被提交**值**替换掉，保留字段名与可用的键清单（#390 安全面）。

    既有读取口的报错常带 ``{value!r}``（``image_config`` / ``workflow_config`` /
    ``library_config`` 的 ``ConfigError``），直接透传会把用户粘进来的密钥样
    字符串写进问题详情。脱敏只碰「值」不动「定位信息」，规则就三条：

    - 含 ``api_key`` / ``apikey`` / ``secret`` / ``token`` / ``password`` 的整行
      原样抹掉（键与值一起，键名本身就是「这里是敏感项」的线索）；
    - 其余 ``key: value`` 行只抹长度 **≥ 6** 的值片段，键名保留（未知键报错要点名
      那个键，``provder_duration`` 是键不是值）；**短值保留**——``qwen``、``7``
      这类同时是合法取值与「哪一行出错」的定位线索，抹掉只会让问题详情不可读；
    - 不在键值行里的标量片段同样只抹 ≥ 6 字符的（兜底既有报错把值原样拼进去的形态）。

    已知键名清单（``可用键：...``）是 schema 元信息不是用户数据，不脱敏——抹掉它
    用户就不知道该写什么了。
    """
    out = message
    for raw_line in submitted.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        lowered = line.lower()
        if any(word in lowered for word in (
                "api_key", "apikey", "secret", "token", "password")):
            if line in out:
                out = out.replace(line, "<已隐藏>")
            continue
        if ":" in line:
            _, _, value_part = line.partition(":")
            value = value_part.strip().split("#")[0].strip().strip("'\"")
            # 只抹值；键名是定位信息，必须在脱敏后仍可读。
            if value and len(value) >= 6 and value in out:
                out = out.replace(value, "<已隐藏>")
        else:
            token = line.strip("'\"")
            if len(token) >= 6 and token in out:
                out = out.replace(token, "<已隐藏>")
    return out


def _yaml_problem_line(exc: yaml.YAMLError) -> int | None:
    problem_mark = getattr(exc, "problem_mark", None)
    if problem_mark is not None:
        return int(problem_mark.line) + 1
    return None


# 空配置的唯一口径（#388 复审）：空文、纯空白与只有注释的内容在 ``yaml.safe_load``
# 里都是 ``None``，都算「保存为空配置」。主模型配置的回滚入口与其余三份的校验入口
# 共用这一条，别再各写一句同义文案。
_BLANK_DETAIL = "内容为空白，不能保存为空配置。"


def _reject_blank(parsed: Any) -> None:
    if parsed is None:
        raise _validation_problem(_BLANK_DETAIL)


def _validate_candidate(name: str, text: str) -> dict[str, Any]:
    """校验候选文本，返回解析后的 dict；不过抛 422（不落盘）。

    判据不许在路由层重抄：主模型配置走 ``validate_agent_semantics``（与
    ``Config.__init__`` 共用）；其余三份把候选文本写到**临时落点**走各自读取口
    同一函数——读盘函数的判据留在原处，临时文件只是搬运介质，校验口径一份。
    """
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        line = _yaml_problem_line(exc)
        where = f"第 {line} 行" if line else "开头"
        raise _validation_problem(f"{name} 配置的 YAML 无法解析（{where}附近）："
                  "请检查缩进与特殊字符。") from exc
    _reject_blank(raw)
    if not isinstance(raw, dict):
        raise _validation_problem("顶层必须是映射（键: 值）。")

    if name == "agent":
        try:
            validate_agent_semantics(raw)
        except ConfigError as exc:
            raise _validation_problem(_desensitize(str(exc), text)) from exc
        return raw

    loader: Callable[[Path], Any]
    if name == "image":
        loader = image_config.load_image_settings
        extra: Callable[[Path], Any] | None = image_config.load_frame_image_model
    elif name == "workflow":
        loader = workflow_config.load_workflow_settings
        extra = None
    else:
        loader = library_config.load_library_settings
        extra = None

    import tempfile

    with tempfile.TemporaryDirectory(prefix="h3-settings-check-") as tmp:
        tmp_path = Path(tmp) / f"{name}.yaml"
        tmp_path.write_text(text, encoding="utf-8", newline="\n")
        try:
            loader(tmp_path)
            if extra is not None:
                extra(tmp_path)
        except ConfigError as exc:
            raise _validation_problem(_desensitize(str(exc), text)) from exc
        except yaml.YAMLError as exc:
            line = _yaml_problem_line(exc)
            where = f"第 {line} 行" if line else "开头"
            raise _validation_problem(f"{name} 配置无法解析（{where}附近）。") from exc
    return raw


# ---------------------------------------------------------------------------
# 排除字段行级回滚（仅主模型配置，ADR 0044 决定 4）
# ---------------------------------------------------------------------------

_SECTION_RE = re.compile(r"^([A-Za-z_][\w.-]*):[ \t]*(?:#.*)?$")
_KEY_RE = re.compile(r"^([ \t]*)([A-Za-z_][\w.-]*)[ \t]*:")


def _locate(lines: list[str], section: str, key: str) -> list[tuple[int, str, str]]:
    """在行列表里定位 ``section.key`` 的行，返回 [(行号, 原行, 值片段)]。

    段定位只认顶格写法的节标题行；键定位只认该节缩进层内的键行。重复键（同一节
    同名键出现两次）返回两条以上——调用方据此回 422，不猜哪一行算数
    （结构无法唯一确定时回滚必须停）。
    """
    found: list[tuple[int, str, str]] = []
    in_section = False
    section_indent: int | None = None
    for index, line in enumerate(lines):
        header = _SECTION_RE.match(line)
        if header is not None and not line[:1].isspace():
            if in_section:
                break
            if header.group(1) == section:
                in_section = True
                section_indent = len(line) - len(line.lstrip())
            continue
        if not in_section:
            continue
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = _KEY_RE.match(line)
        if match is None:
            continue
        indent = len(match.group(1))
        if section_indent is not None and indent <= section_indent:
            break
        if match.group(2) == key:
            found.append((index, line, line[match.end():].strip()))
    return found


def _section_header_count(lines: list[str], section: str) -> int:
    """顶格节标题出现的次数（缩进的同名行是键值，不是节标题）。"""
    count = 0
    for line in lines:
        header = _SECTION_RE.match(line)
        if header is not None and not line[:1].isspace() \
                and header.group(1) == section:
            count += 1
    return count


def _section_bounds(lines: list[str], section: str) -> tuple[int, int] | None:
    """返回节的 (标题行号, 节末行号不含)；不存在回 None。"""
    start: int | None = None
    for index, line in enumerate(lines):
        header = _SECTION_RE.match(line)
        if header is None or line[:1].isspace():
            continue
        if start is None and header.group(1) == section:
            start = index
            continue
        if start is not None:
            return start, index
        # 还没找到目标节又遇下一个节：继续找
    if start is None:
        return None
    return start, len(lines)


def _section_key_indent(lines: list[str], start: int, end: int) -> str:
    """节内键的缩进（取首个键行的缩进）；无键行时按两空格默认。"""
    for index in range(start + 1, end):
        match = _KEY_RE.match(lines[index])
        if match is not None:
            return match.group(1)
    return "  "


def _semantic_equal(original_value: Any, submitted_value: Any) -> bool:
    """排除字段按语义比原值（#388 设置端点）：值相同（含引号差异）不点名回滚。"""
    return original_value == submitted_value


def _rollback_excluded_fields(
    original_text: str, submitted_text: str,
) -> tuple[str, list[RollbackItem]]:
    """把提交文本里被改的落点字段回滚到原值；返回 (最终文本, 回滚清单)。

    四种改法（#390 AC）：改值→改回原行；删行→按原行重插；删节→重建最小节；
    原文件本无此字段而提交新增→移除该行（逐项点名）。结构坏到无法唯一确定
    回滚位置（重复键、节重复出现、多行值）时抛 422——不猜、不落盘。
    除回滚处外，提交原文的注释与格式逐字保留（行级手术，不做整份字典重写）。
    """
    original_lines = original_text.split("\n") if original_text else []
    lines = submitted_text.split("\n")
    try:
        original_raw = yaml.safe_load(original_text) if original_text.strip() else None
    except yaml.YAMLError as exc:
        line = _yaml_problem_line(exc)
        raise _validation_problem(f"原文件无法解析（第 {line} 行附近），无法确定回滚位置。") from exc
    try:
        submitted_raw = yaml.safe_load(submitted_text)
    except yaml.YAMLError as exc:
        line = _yaml_problem_line(exc)
        raise _validation_problem(f"提交内容无法解析（第 {line} 行附近），无法确定回滚位置。") from exc
    # 空白判据必须先于回滚：把落点字段「补回」一份空文本会让它看起来不再空白，
    # 于是空配置被当作合法内容落盘（#388 复审实测过的形态）。
    _reject_blank(submitted_raw)

    if not isinstance(original_raw, dict):
        original_raw = {}
    if not isinstance(submitted_raw, dict):
        submitted_raw = {}

    # PyYAML 遇同名顶层键取**最后一个**，而 _locate/_section_bounds 只认**第一个**
    # 同名节：文末再追加一个 ``defaults:`` 改掉 sessions_root，回滚只改第一处、响应
    # 仍报 restored，落盘后解析拿到的却是新值（#388 复审实测的绕过形态）。定位前
    # 先数标题次数，>1 一律 422 不落盘——结构不唯一时回滚必须停。
    for section in {section for section, _key in EXCLUDED_FIELDS}:
        for label, scope in (("提交内容", lines), ("原文件", original_lines)):
            if _section_header_count(scope, section) > 1:
                raise _validation_problem(
                    f"{label}的节 {section} 出现多次，无法唯一确定回滚位置。")

    rollbacks: list[RollbackItem] = []
    for section, key in EXCLUDED_FIELDS:
        field_name = f"{section}.{key}"
        original_section = original_raw.get(section)
        original_has = isinstance(original_section, dict) and key in original_section
        original_value = original_section.get(key) if original_has and isinstance(original_section, dict) else None

        submitted_section = submitted_raw.get(section)
        submitted_has = isinstance(submitted_section, dict) and key in submitted_section
        submitted_value = submitted_section.get(key) if submitted_has and isinstance(submitted_section, dict) else None

        original_rows = _locate(original_lines, section, key) if original_has else []
        submitted_rows = _locate(lines, section, key)

        if len(submitted_rows) > 1 or len(original_rows) > 1:
            raise _validation_problem(f"字段 {field_name} 在文件中出现多次，无法唯一确定回滚位置。")
        if _section_bounds(lines, section) is None and submitted_has:
            raise _validation_problem(f"节 {section} 的结构无法唯一确定回滚位置。")

        if original_has and submitted_has:
            if _semantic_equal(original_value, submitted_value):
                continue
            if not submitted_rows or not original_rows:
                raise _validation_problem(f"字段 {field_name} 的行结构无法唯一确定回滚位置。")
            row_index = submitted_rows[0][0]
            lines[row_index] = original_rows[0][1]
            rollbacks.append(RollbackItem(field=field_name, action="restored"))
        elif original_has and not submitted_has:
            if not original_rows:
                raise _validation_problem(f"字段 {field_name} 的原行无法定位，回滚位置不唯一。")
            original_line = original_rows[0][1]
            boundsnar = _section_bounds(lines, section)
            if boundsnar is None:
                # 删节：重建最小节（节标题 + 原行），放在文末；节内其他键已被用户删掉
                # 就不复原（超出回滚范围）——回滚的只是落点字段本身。
                at = len(lines)
                while at > 0 and lines[at - 1] == "":
                    at -= 1
                lines[at:at] = [f"{section}:", original_line]
            else:
                start, end = boundsnar
                indent = _section_key_indent(lines, start, end)
                # 重插在节内第一个键行之后；节内无键行时紧跟节标题（仍在节内）。
                insert_at = start + 1
                for index in range(start + 1, end):
                    if lines[index].strip() and not lines[index].lstrip().startswith("#"):
                        insert_at = index + 1
                        break
                else:
                    insert_at = start + 1
                lines[insert_at:insert_at] = [f"{indent}{key}:{original_line.split(':', 1)[1] if ':' in original_line else ''}"]
            rollbacks.append(RollbackItem(field=field_name, action="inserted"))
        elif submitted_has and not original_has:
            if not submitted_rows:
                raise _validation_problem(f"字段 {field_name} 的新增行无法定位，无法移除。")
            del lines[submitted_rows[0][0]]
            rollbacks.append(RollbackItem(field=field_name, action="removed"))
        # 两边都没有该字段：无事发生，不点名。

    return "\n".join(lines), rollbacks


@router.get(
    "/settings",
    response_model=SettingsList,
    responses=_SETTINGS_GET_RESPONSES,
)
def get_settings() -> SettingsList:
    """四份配置读回原文：固定顺序、单份缺失不影响其余三份（#390 AC）。"""
    files: list[SettingsFile] = []
    for name in SETTINGS_NAMES:
        path = _paths_for(name)
        exists, content, version = _read_current(path)
        files.append(SettingsFile(
            name=name, path=str(path), exists=exists,
            content=content, version=version))
    return SettingsList(files=files)


@router.put(
    "/settings/{name}",
    response_model=SettingsPutResponse,
    responses=_SETTINGS_PUT_RESPONSES,
)
def put_settings(name: str, payload: SettingsPutRequest) -> SettingsPutResponse:
    """白名单四份之一的校验后写入：版本保护、排除字段回滚、覆盖备份、原子写。

    检查顺序（越权假设，见模块 docstring）：404 → 413 → 409 → 422（回滚结构
    问题同样 422）→ 507 备份失败。版本比对、校验、回滚、备份、写入全程在同一把
    同文件进程内锁内串行化——锁外先查后写的窗口正是「同版本双发双成功」的来源。
    """
    if name not in SETTINGS_NAMES:
        raise SettingsFileNotFound("未知设置文件（白名单外）。")

    if len(payload.content.encode("utf-8")) > MAX_CONTENT_BYTES:
        raise SettingsContentTooLarge(
            f"内容超过 {MAX_CONTENT_BYTES // 1024} KiB 上限。")

    path = _paths_for(name)
    with _file_lock(path):
        exists, current_text, current_version = _read_current(path)
        # 缺失文件的内容版本由 ``_read_current`` 统一回空串——前端新建时提交的版本
        # 也是空串，这里不再另写一条 ``exists`` 分支的等价表达式。
        if payload.version != current_version:
            raise SettingsVersionConflict(
                "磁盘内容已变化（版本冲突）：请重新加载后再保存。")

        rollbacks: list[RollbackItem] = []
        final_text = payload.content
        if name == "agent":
            original_for_rollback = current_text if exists else ""
            final_text, rollbacks = _rollback_excluded_fields(
                original_for_rollback, payload.content)

        _validate_candidate(name, final_text)

        if exists:
            try:
                _write_backup(path, current_text)
            except OSError as exc:
                raise SettingsBackupFailed(
                    "覆盖备份写失败，已中止保存（原文件未动）。") from exc

        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(path, final_text)
        return SettingsPutResponse(
            name=name, path=str(path), content=final_text,
            version=_sha256(final_text), rollbacks=rollbacks)
