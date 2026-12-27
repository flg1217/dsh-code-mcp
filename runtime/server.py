#!/usr/bin/env python
"""code-mcp — 通用项目代码 MCP 服务器（给 Gemini 等远程模型读写代码、跑命令、提交 git）。

一个进程同时干三件事：
  1. MCP Streamable HTTP 端点 `/mcp`（JSON-RPC：initialize / tools/list / tools/call）；
  2. OAuth 2.1 授权服务器（DCR + PKCE + 人工口令同意），Gemini Apps dev mode 需要；
  3. 代码工具本体：列文件 / 读 / 写 / 改 / 搜 / 跑命令 / git 提交，全部钉在 `--root` 指定的项目目录内。

零第三方依赖，只用 Python 标准库（3.10+）。

启动：

    python server.py --root /path/to/project              # 本机 127.0.0.1:8931
    python server.py --root . --port 9000 --state ~/.code-mcp

环境变量（没有命令行参数时生效）：

- `CODE_MCP_ROOT`：项目根目录（默认当前目录）
- `CODE_MCP_STATE_DIR`：状态目录（口令/client/token/截图/队列；默认 `~/.code-mcp`）
- `CODE_MCP_HOST` / `CODE_MCP_PORT` / `CODE_MCP_PUBLIC_BASE`：监听与公网地址
- `CODE_MCP_PASSPHRASE`：同意口令（不给就自动生成到状态目录 `passphrase.txt`）
- `CODE_MCP_TOKEN_TTL`：token 有效期秒数（默认 10 年）

宿主机扩展工具（`run_npm` / `screenshot_page`）需要另起 `host_runner.py`，见 README。
"""

from __future__ import annotations

import base64
import contextvars
import fnmatch
import hashlib
import html
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

from apply_patch import AddFile, DeleteFile, UpdateFile, apply_update, parse_patch
import plugin_config

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _arg(name: str, default: str) -> str:
    """极简 --name value / --name=value 解析（要在模块加载时就知道 root/state）。"""
    argv = sys.argv[1:]
    for i, item in enumerate(argv):
        if item == f"--{name}" and i + 1 < len(argv):
            return argv[i + 1]
        if item.startswith(f"--{name}="):
            return item.split("=", 1)[1]
    return default


# 默认项目根；工具调用可用 root 参数切换到其它受控根目录。
PLUGIN_CONFIG = plugin_config.load_config()
_LEGACY_BASE_ROOT = Path(_arg("root", os.environ.get("CODE_MCP_ROOT") or os.getcwd())).resolve()
BASE_ROOT = _LEGACY_BASE_ROOT
ROOT = BASE_ROOT


def _discover_roots(base: Path) -> dict[str, Path]:
    roots = {base.name: base}
    parent = base.parent
    # 只认规范命名的同级 linked Git worktree（`.git` 文件指向 worktrees 管理目录）。
    for item in plugin_config.discover_worktrees(base):
        if item.name not in roots:
            roots[item.name] = item
    extra = os.environ.get("CODE_MCP_ROOTS", "")
    for raw in re.split(r"[,;]", extra):
        name = raw.strip()
        if not name:
            continue
        candidate = Path(name)
        if candidate.is_absolute():
            path = candidate.resolve()
        else:
            path = (parent / name).resolve()
        try:
            path.relative_to(parent)
        except ValueError:
            continue
        if path.is_dir():
            roots[path.name] = path
    return roots


def _current_root_snapshot() -> tuple[Path, dict[str, Path], dict[str, dict]]:
    """Build fresh roots and key policy from current disk state; never cache across requests."""
    if PLUGIN_CONFIG is not None:
        return plugin_config.build_runtime_state(PLUGIN_CONFIG, _LEGACY_BASE_ROOT)
    base_root = _LEGACY_BASE_ROOT
    return base_root, _discover_roots(base_root), {}


BASE_ROOT, ROOTS, KEY_POLICY = _current_root_snapshot()
ROOT = BASE_ROOT
SUBAGENT_ENABLED = (PLUGIN_CONFIG or {}).get("subagentEnabled", True) is not False
COMMAND_SPECS, COMMAND_ERRORS, COMMAND_CONFIG_PATH = (
    plugin_config.load_command_catalog(PLUGIN_CONFIG) if PLUGIN_CONFIG is not None
    else ({}, [], None)
)
_ACTIVE_ROOT = contextvars.ContextVar("code_mcp_active_root", default=BASE_ROOT)
_ACTIVE_ROOT_NAME = contextvars.ContextVar("code_mcp_active_root_name", default=BASE_ROOT.name)
_ACTIVE_KEY_POLICY: contextvars.ContextVar[dict | None] = contextvars.ContextVar(
    "code_mcp_active_key_policy", default=None)


def _allowed_root_names(allowed: list[str] | set[str] | None, roots: dict[str, Path]) -> list[str]:
    if allowed is None:
        return list(roots.keys())
    wanted = set(allowed)
    return [name for name in roots if name in wanted]


def _default_root_name(allowed: list[str] | set[str] | None, base_root: Path, roots: dict[str, Path]) -> str:
    names = _allowed_root_names(allowed, roots)
    if not names:
        raise ValueError("当前密钥未绑定可访问的文件夹路径")
    if allowed is None and base_root.name in names:
        return base_root.name
    return names[0]


def _root_name_for(value: str | None, allowed: list[str] | set[str] | None,
                   base_root: Path, roots: dict[str, Path]) -> str:
    names = _allowed_root_names(allowed, roots)
    if not names:
        raise ValueError("当前密钥未绑定可访问的文件夹路径")
    if value is None or not str(value).strip():
        return _default_root_name(allowed, base_root, roots)
    raw = str(value).strip()
    if raw in names:
        return raw
    path = Path(raw).resolve()
    for name in names:
        if path == roots[name]:
            return name
    if raw in roots:
        raise ValueError(f"当前密钥无权访问 root：{raw}；可用：{', '.join(sorted(names))}")
    raise ValueError(f"未知 root：{raw}；可用：{', '.join(sorted(names))}")


def tool_list_roots(allowed: list[str] | set[str] | None = None) -> str:
    base_root, roots, _ = _current_root_snapshot()
    names = _allowed_root_names(allowed, roots)
    if not names:
        raise ValueError("当前密钥未绑定可访问的文件夹路径")
    default_name = _default_root_name(allowed, base_root, roots)
    items = []
    for name in sorted(names):
        path = roots[name]
        items.append({"name": name, "path": str(path), "default": name == default_name,
                      "worktree": (path / ".git").is_file(), "git": (path / ".git").exists()})
    return json.dumps({"default": default_name, "roots": items}, ensure_ascii=False, indent=2)


def tool_list_commands(allowed: list[str] | set[str] | None = None) -> str:
    """Return the admin-configured extension commands and their parameter schemas."""
    commands = [plugin_config.public_command_spec(spec)
                for spec in sorted(COMMAND_SPECS.values(), key=lambda item: item["id"])
                if not spec.get("root") or allowed is None or spec["root"] in set(allowed)]
    return json.dumps({"commands": commands, "errors": COMMAND_ERRORS},
                      ensure_ascii=False, indent=2)
# 状态目录：口令 / client.json / token / 截图 / 宿主机任务队列。默认放用户目录，不污染项目
STATE_DIR = Path(_arg("state", os.environ.get("CODE_MCP_STATE_DIR")
                      or (PLUGIN_CONFIG or {}).get("stateDir")
                      or str(Path.home() / ".code-mcp"))).resolve()
MANUAL_CLIENT_FILE = STATE_DIR / "client.json"
STATE_FILE = STATE_DIR / "state.json"
GEMINI_REDIRECTS = ("https://gemini.google.com/", "https://oauth-redirect.googleusercontent.com/r/")
HOST = _arg("host", os.environ.get("CODE_MCP_HOST") or (PLUGIN_CONFIG or {}).get("host") or "127.0.0.1")
PORT = int(_arg("port", os.environ.get("CODE_MCP_PORT") or (PLUGIN_CONFIG or {}).get("port") or "8931"))
PUBLIC_BASE = _arg("public-base", os.environ.get("CODE_MCP_PUBLIC_BASE") or (PLUGIN_CONFIG or {}).get("publicBase") or "").rstrip("/")
PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
MAX_OUT = 30_000
TOKEN_TTL = int(os.environ.get("CODE_MCP_TOKEN_TTL", 10 * 365 * 86400))
LOCK = threading.RLock()

CLIENTS: dict[str, dict] = {}
CODES: dict[str, dict] = {}
TOKENS: dict[str, dict] = {}
PENDING: dict[str, dict] = {}


# --------------------------------------------------------------------------- #
# 安全边界：路径 / 命令
# --------------------------------------------------------------------------- #

# 读都不给读：密钥、登录态、版本库内部
DENY_READ = (".git/", ".ssh/", ".gnupg/", ".aws/", ".dsh-llm-agy/", ".npmrc", ".netrc",
             "id_rsa", "id_ed25519", "id_ecdsa")
DENY_READ_SUFFIX = (".pem", ".key", ".pfx", ".p12", ".kdbx", ".jks")
ENV_EXAMPLES = {".env.example", ".env.sample", ".env.template"}
SKIP_WALK = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build",
             ".pytest_cache", ".codegraph", ".playwright", ".playwright-cli", ".worktree",
             ".idea", ".gradle", ".next", "target"}

DENY_SHELL = (
    r"\bgit\s+stash\b",
    r"\bgit\s+reset\s+--hard\b",
    r"\bgit\s+clean\b",
    r"\bgit\s+checkout\s+\.(\s|$)",
    r"\bgit\s+push\b.*--force",
    r"\bgit\s+branch\b.*\s-D\b",
    r"\brm\s+(-[a-zA-Z]+\s+)*-[a-zA-Z]*r[a-zA-Z]*f?\s+/\s*($|[;&|])",
    r"\bmkfs(\.|\s)",
    r"\bdd\s+if=",
    r"\bRemove-Item\b.*-Recurse",
)


def _resolve(rel: str) -> Path:
    root = _ACTIVE_ROOT.get()
    raw = Path(rel)
    path = (raw if raw.is_absolute() else root / raw).resolve()
    try:
        path.relative_to(root)
    except ValueError:
        raise ValueError(f"路径越界（只允许当前 root={_ACTIVE_ROOT_NAME.get()} 内）：{rel}")
    return path


def _relative(path: Path) -> str:
    return path.relative_to(_ACTIVE_ROOT.get()).as_posix()


def _is_denied_read(path: Path) -> bool:
    try:
        root = _ACTIVE_ROOT.get()
        rel = _relative(path)
        parts = path.relative_to(root).parts
    except ValueError:
        return True
    if any(part == ".env" or (part.startswith(".env.") and part not in ENV_EXAMPLES)
           for part in parts):
        return True
    if any(rel == d or rel.startswith(d) for d in DENY_READ):
        return True
    try:
        state_rel = STATE_DIR.relative_to(root).as_posix()
        if rel == state_rel or rel.startswith(state_rel + "/"):
            return True
    except ValueError:
        pass
    return path.suffix.lower() in DENY_READ_SUFFIX


def _check_read(rel: str) -> Path:
    path = _resolve(rel)
    if _is_denied_read(path):
        raise PermissionError(f"该路径涉及密钥/登录态，禁止读取：{rel}")
    if not path.exists():
        raise FileNotFoundError(f"不存在：{rel}")
    return path


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


# --------------------------------------------------------------------------- #
# 工具实现
# --------------------------------------------------------------------------- #

def _walk_files(base: Path):
    """边遍历边剪枝：rglob 会把 node_modules/.git 全走一遍再过滤，大仓库能卡几分钟。"""
    for root, dirs, files in os.walk(base):
        dirs[:] = [d for d in dirs if d not in SKIP_WALK]
        for name in files:
            yield Path(root) / name


def tool_list_files(path: str = ".", pattern: str = "*", limit: int = 400) -> str:
    base = _resolve(path)
    if not base.exists():
        raise FileNotFoundError(f"不存在：{path}")
    if base.is_file():
        return _relative(base)
    out = []
    for p in _walk_files(base):
        if not fnmatch.fnmatch(p.name, pattern) or _is_denied_read(p):
            continue
        out.append(_relative(p))
        if len(out) >= limit:
            out.append(f"...（已截断，超过 {limit} 条）")
            break
    return "\n".join(out) or "（空目录）"


def tool_read_file(path: str, offset: int = 1, limit: int = 2000) -> str:
    target = _check_read(path)
    lines = _text(target).splitlines()
    start = max(0, int(offset) - 1)
    chunk = lines[start:start + int(limit)]
    return "\n".join(f"{start + i + 1}\t{line}" for i, line in enumerate(chunk)) or "（空文件）"


def tool_write_file(path: str, content: str) -> str:
    target = _resolve(path)
    if _is_denied_read(target):
        raise PermissionError(f"该路径禁止写入：{path}")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8", newline="\n")
    return f"已写入 {_relative(target)}（{len(content.splitlines())} 行）"


def tool_edit_file(path: str, old_string: str, new_string: str, replace_all: bool = False) -> str:
    target = _check_read(path)
    if _is_denied_read(target):
        raise PermissionError(f"该路径禁止改写：{path}")
    body = _text(target)
    hits = body.count(old_string)
    if hits == 0:
        raise ValueError("old_string 在文件里找不到，未改动")
    if hits > 1 and not replace_all:
        raise ValueError(f"old_string 命中 {hits} 处，请给更长的唯一片段，或 replace_all=true")
    target.write_text(body.replace(old_string, new_string, -1 if replace_all else 1),
                      encoding="utf-8", newline="\n")
    return f"已改 {_relative(target)}（替换 {hits if replace_all else 1} 处）"


def tool_apply_patch(patch: str) -> str:
    """按 Codex 的 `*** Begin Patch` 格式改文件（逐 hunk 落地，和 Codex 一致）。"""
    hunks = parse_patch(patch)
    if not hunks:
        raise ValueError("补丁没有修改任何文件")

    for hunk in hunks:
        target = _resolve(hunk.path)
        if _is_denied_read(target):
            raise PermissionError(f"该路径禁止改写：{hunk.path}")
        if isinstance(hunk, UpdateFile) and hunk.move_path:
            if _is_denied_read(_resolve(hunk.move_path)):
                raise PermissionError(f"该路径禁止写入：{hunk.move_path}")

    added: list[str] = []
    modified: list[str] = []
    deleted: list[str] = []
    for hunk in hunks:
        target = _resolve(hunk.path)
        if isinstance(hunk, AddFile):
            if target.is_dir():
                raise IsADirectoryError(f"目标是目录：{hunk.path}")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(hunk.contents, encoding="utf-8", newline="")
            added.append(_relative(target))
        elif isinstance(hunk, DeleteFile):
            if not target.is_file():
                raise FileNotFoundError(f"要删的文件不存在：{hunk.path}")
            target.unlink()
            deleted.append(_relative(target))
        else:
            if not target.is_file():
                raise FileNotFoundError(f"要改的文件不存在：{hunk.path}")
            new_contents = apply_update(_text(target), hunk.chunks)
            if hunk.move_path:
                dest = _resolve(hunk.move_path)
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(new_contents, encoding="utf-8", newline="")
                target.unlink()
                modified.append(_relative(dest))
            else:
                target.write_text(new_contents, encoding="utf-8", newline="")
                modified.append(_relative(target))

    lines = ["Success. Updated the following files:"]
    lines += [f"A {p}" for p in added]
    lines += [f"M {p}" for p in modified]
    lines += [f"D {p}" for p in deleted]
    return "\n".join(lines)


def tool_grep(pattern: str, include: str = "*", path: str = ".", limit: int = 200,
              budget_seconds: int = 20) -> str:
    base = _resolve(path)
    rx = re.compile(pattern)
    hits: list[str] = []
    files = [base] if base.is_file() else _walk_files(base)
    deadline = time.monotonic() + max(1, min(int(budget_seconds), 120))
    scanned = 0
    for p in files:
        scanned += 1
        if time.monotonic() > deadline:
            hits.append(f"...（已扫 {scanned} 个文件、超过 {budget_seconds}s，结果不完整；"
                        "用 include / path 收窄，或调大 budget_seconds）")
            return "\n".join(hits)
        if not p.is_file() or not fnmatch.fnmatch(p.name, include):
            continue
        if _is_denied_read(p) or p.stat().st_size > 2_000_000:
            continue
        try:
            for i, line in enumerate(_text(p).splitlines(), 1):
                if rx.search(line):
                    hits.append(f"{_relative(p)}:{i}: {line.strip()[:300]}")
                    if len(hits) >= limit:
                        hits.append(f"...（已截断，超过 {limit} 条）")
                        return "\n".join(hits)
        except (UnicodeDecodeError, OSError):
            continue
    return "\n".join(hits) or "（无匹配）"


def _shell_command(command: str) -> list[str]:
    if os.name == "nt":
        # WindowsApps 里的是打包版（MSIX / AppExecutionAlias，例如别的应用自带的 pwsh）：从隐藏父进程
        # 启动会走应用激活，可能自己带出一个可见控制台窗口，而且会随宿主应用更新消失。只用本地安装。
        for name in ("pwsh", "powershell"):
            shell = shutil.which(name)
            if shell and "windowsapps" not in shell.lower():
                return [shell, "-NoProfile", "-Command", command]
        return ["cmd", "/c", command]
    return ["bash", "-c", command]


def _git_runtime_env(root: Path | None = None) -> dict[str, str]:
    """把 worktree 的宿主机绝对 gitdir 映射到容器内路径；主仓库 .git 目录无需处理。"""
    root = root or _ACTIVE_ROOT.get()
    dot = root / ".git"
    if not dot.is_file():
        return {}
    try:
        first = dot.read_text(encoding="utf-8", errors="replace").splitlines()[0].strip()
    except (OSError, IndexError):
        return {}
    if not first.startswith("gitdir:"):
        return {}
    raw = Path(first.split(":", 1)[1].strip())
    if raw.exists():
        return {"GIT_DIR": str(raw), "GIT_WORK_TREE": str(root)}
    parts = raw.parts
    _, roots, _ = _current_root_snapshot()
    for name, candidate_root in roots.items():
        if name not in parts:
            continue
        index = len(parts) - 1 - list(reversed(parts)).index(name)
        translated = candidate_root.parent.joinpath(*parts[index:])
        if translated.exists():
            return {"GIT_DIR": str(translated), "GIT_WORK_TREE": str(root)}
    return {}


def tool_run_shell(command: str, timeout: int = 300) -> str:
    for pat in DENY_SHELL:
        if re.search(pat, command, re.IGNORECASE):
            raise PermissionError(f"命令命中禁区（项目规范禁止）：{command}")
    started = time.time()
    try:
        env = {**os.environ, **_git_runtime_env()}
        proc = subprocess.run(_shell_command(command), cwd=str(_ACTIVE_ROOT.get()), capture_output=True,
                              env=env,
                              timeout=int(timeout), creationflags=CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired:
        return f"超时（>{timeout}s）：{command}"
    body = (proc.stdout or b"").decode("utf-8", "replace") + \
           (proc.stderr or b"").decode("utf-8", "replace")
    return f"$ {command}\n[exit {proc.returncode}] {time.time() - started:.1f}s\n{body[-MAX_OUT:]}".strip()


def _git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=str(_ACTIVE_ROOT.get()),
                          env={**os.environ, **_git_runtime_env()}, capture_output=True, timeout=120,
                          creationflags=CREATE_NO_WINDOW)


def tool_git_status() -> str:
    proc = _git("status", "--short", "--untracked-files=normal")
    return (proc.stdout or b"").decode("utf-8", "replace") or "（工作区干净）"


def tool_git_commit(message: str, paths: list[str]) -> str:
    if not str(message).strip():
        raise ValueError("message 不能为空")
    if not paths:
        raise ValueError("paths 不能为空：只提交本次改动涉及的路径")
    for p in paths:
        if _resolve(p) == _ACTIVE_ROOT.get():
            raise ValueError("不允许整仓 add，请给出具体路径")
    add = _git("add", "--", *paths)
    if add.returncode != 0:
        return f"git add 失败：{add.stderr.decode('utf-8', 'replace')}"
    commit = _git("commit", "-m", message)
    out = (commit.stdout or b"").decode("utf-8", "replace") + \
          (commit.stderr or b"").decode("utf-8", "replace")
    return f"[exit {commit.returncode}]\n{out.strip()[:MAX_OUT]}"


# --------------------------------------------------------------------------- #
# 宿主机任务队列（run_npm / screenshot_page 由 host_runner.py 执行）
# --------------------------------------------------------------------------- #

HOST_REQUEST = STATE_DIR / "host-request.json"
HOST_RESULT = STATE_DIR / "host-result.json"
HOST_REQUEST_DIR = STATE_DIR / "host-requests"
HOST_RESULT_DIR = STATE_DIR / "host-results"
AGENT_HOST_REQUEST = STATE_DIR / "agent-request.json"
AGENT_HOST_RESULT = STATE_DIR / "agent-result.json"
RUNNER_HEARTBEAT = STATE_DIR / "runner-heartbeat.json"
AGENT_HEARTBEAT_MAX_AGE = 15.0
TERMINAL_RUN_STATES = frozenset({"completed", "failed", "cancelled"})
AGENT_TOOL_NAMES = frozenset({
    "spawn_agent", "list_agents", "wait_agent",
    "send_message", "followup_task", "interrupt_agent",
    "get_current_session_info", "notify_parent", "list_agent_messages", "ack_agent_messages",
    "tool_call_feedback",
})
SUBAGENT_TOOL_NAMES = frozenset({
    "spawn_agent", "list_agents", "wait_agent",
    "send_message", "followup_task", "interrupt_agent",
    "notify_parent", "list_agent_messages", "ack_agent_messages",
})
TASK_LOCK = threading.Lock()
AGENT_TASK_LOCK = threading.Lock()
HOST_TASK_TIMEOUT_DEFAULT = 20
HOST_TASK_TIMEOUT_MAX = 3600
HOST_TOOL_NAMES = frozenset({"run_npm", "docker_ops", "screenshot_page", "get_host_task",
                             "run_command"})


def _read_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _queued_task(lock: threading.Lock, request_file: Path, result_file: Path,
                 kind: str, payload: dict, wait_seconds: int) -> dict:
    wait_seconds = max(1, min(int(wait_seconds), HOST_TASK_TIMEOUT_MAX))
    with lock:
        request_id = f"{int(time.time())}-{secrets.token_hex(4)}"
        request_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = request_file.with_suffix(".tmp")
        tmp.write_text(json.dumps({"id": request_id, "at": time.time(), "source": "mcp",
                                   "expires_at": time.time() + wait_seconds,
                                   "kind": kind, "payload": payload}, ensure_ascii=False),
                       encoding="utf-8")
        tmp.replace(request_file)
        deadline = time.time() + wait_seconds
        while time.time() < deadline:
            result = _read_json(result_file)
            if result and result.get("id") == request_id and not result.get("running"):
                return result
            time.sleep(0.15 if kind == "agent" else 0.3)
    return {"id": request_id, "timeout": True}


def _normal_task_status(request_id: str, caller_id: str) -> dict:
    if not re.fullmatch(r"\d{1,16}-[0-9a-f]{12}", request_id):
        raise ValueError("无效的宿主机任务 ID")
    filename = f"{request_id}.json"
    result_path = HOST_RESULT_DIR / filename
    result = _read_json(result_path)
    request = claim = None
    if result is None:
        request = _read_json(HOST_REQUEST_DIR / filename)
        if request is None:
            claim = next(HOST_REQUEST_DIR.glob(f"{filename}-*.claim"), None)
            if claim is not None:
                request = _read_json(claim)
        result = _read_json(result_path)
    record = result or request
    if (not record or record.get("caller_id") != caller_id
            or record.get("root") != _ACTIVE_ROOT_NAME.get()):
        raise ValueError("找不到该宿主机任务，或记录已过期。请检查任务 ID 和 root")
    if result and not result.get("running"):
        return {**result, "state": result.get("state") or ("completed" if result.get("ok") else "failed")}
    return {"id": request_id, "state": "running" if result or claim else "queued",
            "runner_online": _runner_heartbeat() is not None,
            **({"started_at": result["started_at"]} if result and "started_at" in result else {})}


def _queued_normal_task(kind: str, payload: dict, wait_seconds: int, caller_id: str) -> dict:
    heartbeat = _require_live_runner()
    if not (heartbeat.get("normal_queue") or {}).get("task_status"):
        raise RuntimeError("宿主机执行器版本过旧，需要与 MCP 服务一起更新")
    wait_seconds = max(0, min(int(wait_seconds), HOST_TASK_TIMEOUT_MAX))
    now = time.time()
    request_id = f"{int(now)}-{secrets.token_hex(6)}"
    HOST_REQUEST_DIR.mkdir(parents=True, exist_ok=True)
    tmp = HOST_REQUEST_DIR / f".{request_id}.tmp"
    tmp.write_text(json.dumps({"id": request_id, "at": now, "source": "mcp",
                               "expires_at": now + HOST_TASK_TIMEOUT_MAX,
                               "caller_id": caller_id, "root": _ACTIVE_ROOT_NAME.get(),
                               "kind": kind, "payload": payload}, ensure_ascii=False),
                   encoding="utf-8")
    tmp.replace(HOST_REQUEST_DIR / f"{request_id}.json")
    if not wait_seconds:
        return {"id": request_id, "state": "queued"}
    deadline = time.monotonic() + wait_seconds
    result_path = HOST_RESULT_DIR / f"{request_id}.json"
    while time.monotonic() < deadline:
        result = _read_json(result_path)
        if result and not result.get("running"):
            return result
        time.sleep(min(0.15, max(0, deadline - time.monotonic())))
    return _normal_task_status(request_id, caller_id)


def _runner_agent_v2() -> bool:
    heartbeat = _read_json(RUNNER_HEARTBEAT)
    try:
        return isinstance(heartbeat, dict) and int(heartbeat.get("protocol") or 0) >= 2
    except (TypeError, ValueError):
        return False


def _host_task(kind: str, payload: dict, wait_seconds: int, caller_id: str = "") -> dict:
    """长工具走原队列；新版 agent 控制走独立短通道，旧执行器保持兼容。"""
    if kind == "agent" and _runner_agent_v2():
        return _queued_task(AGENT_TASK_LOCK, AGENT_HOST_REQUEST, AGENT_HOST_RESULT,
                            kind, payload, max(5, int(wait_seconds)))
    if kind == "agent":
        return _queued_task(TASK_LOCK, HOST_REQUEST, HOST_RESULT, kind, payload, wait_seconds)
    return _queued_normal_task(kind, payload, wait_seconds, caller_id)


def _timeout_text(request_id: str, wait_seconds: int,
                  request_file: Path = HOST_REQUEST_DIR) -> str:
    return (f"已把任务 {request_id} 写进 {request_file}，但 {wait_seconds}s 内没有宿主机执行器接单。\n"
            "检查：① 宿主机跑着 `python host_runner.py --serve` 吗（或 `--ensure` / Windows 计划任务）；"
            f"② 宿主机与服务端的 `--state` 是同一个目录吗（当前 {STATE_DIR}）；"
            f"③ 宿主机看 {STATE_DIR / 'runner.log'}。")


def _runner_heartbeat() -> dict | None:
    heartbeat = _read_json(RUNNER_HEARTBEAT)
    if not isinstance(heartbeat, dict):
        return None
    try:
        age = time.time() - float(heartbeat.get("ts") or 0)
    except (TypeError, ValueError):
        return None
    if age < -60 or age > AGENT_HEARTBEAT_MAX_AGE or not heartbeat.get("pid"):
        return None
    return heartbeat


def _require_live_runner() -> dict:
    heartbeat = _runner_heartbeat()
    if heartbeat is None:
        raise RuntimeError(
            "宿主机执行器离线或心跳过期。请确认 host_runner.py --serve 正在运行，"
            f"且与服务端使用同一个状态目录：{STATE_DIR}"
        )
    return heartbeat


def _agent_request(action: str, args: dict, *, caller_id: str,
                   wait_seconds: int = 30) -> dict:
    if PLUGIN_CONFIG is not None:
        # Plugin mode is strictly DSH-backed: never fall back to Codex agents.
        if not DSH_BRIDGE_URL:
            raise RuntimeError("DSH 子代理桥未配置或尚未就绪，请重启插件")
        return _dsh_bridge_request(action, args, caller_id)
    _require_live_runner()
    payload = {"action": action, "caller_id": caller_id, "args": args}
    result = _host_task("agent", payload, wait_seconds)
    if result.get("timeout"):
        raise RuntimeError(_timeout_text(str(result.get("id")), wait_seconds, AGENT_HOST_REQUEST))
    if not result.get("ok"):
        error = str(result.get("error") or "宿主机执行器未返回结果")
        for prefix in ("AgentConflict: ", "AgentError: ", "ValueError: "):
            if error.startswith(prefix):
                error = error[len(prefix):]
                break
        raise ValueError(error)
    data = result.get("data")
    if not isinstance(data, dict):
        raise RuntimeError("宿主机执行器返回了无效的 agent 结果")
    return data


DSH_BRIDGE_URL = str((PLUGIN_CONFIG or {}).get("dshBridgeUrl") or "").rstrip("/")
DSH_BRIDGE_TOKEN = str((PLUGIN_CONFIG or {}).get("dshBridgeToken") or "")


def _dsh_bridge_request(action: str, args: dict, caller_id: str) -> dict:
    """Route code-mcp agent tools to the DSH host bridge (DSH agents, not Codex)."""
    import urllib.error
    import urllib.request
    if not DSH_BRIDGE_URL:
        raise RuntimeError("未配置 DSH 子代理桥地址")
    payload = {"action": action, "caller_id": caller_id, "args": args if isinstance(args, dict) else {}}
    request = urllib.request.Request(
        f"{DSH_BRIDGE_URL}/action",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "X-Code-Mcp-Bridge": DSH_BRIDGE_TOKEN,
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            reply = json.loads((response.read() or b"{}").decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read().decode("utf-8", "replace")[:500]
        except Exception:
            detail = ""
        raise RuntimeError(f"DSH 子代理桥拒绝请求（HTTP {exc.code}）：{detail}") from exc
    except Exception as exc:
        raise RuntimeError(f"DSH 子代理桥不可用：{exc}") from exc
    if not isinstance(reply, dict):
        raise RuntimeError("DSH 子代理桥返回了无效响应")
    if not reply.get("ok"):
        raise ValueError(str(reply.get("error") or "DSH 子代理桥返回错误"))
    data = reply.get("data")
    if not isinstance(data, dict):
        raise RuntimeError("DSH 子代理桥返回了无效结果")
    return data


def _json_text(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False)


def _conversation_identity(meta, fallback: str) -> str:
    """ChatGPT 的匿名会话 ID 只隔离桥内状态，不作为认证凭据。"""
    session = None
    if isinstance(meta, dict):
        session = meta.get("openai/session")
    if isinstance(session, str) and session.strip():
        # 保持会话 ID 可追踪但不泄露原始匿名标识：同一 OAuth client + 同一session 稳定。
        session = session.strip()
        digest = hashlib.sha256(f"{fallback}\0{session}".encode("utf-8")).hexdigest()
        return "session_" + digest[:24]
    return fallback


def tool_get_current_session_info(*, caller_id: str,
                                  chatgpt_session_id: str | None = None) -> str:
    return _json_text({
        "caller_id": caller_id,
        "conversation_id": caller_id,
        "chatgpt_session_id": chatgpt_session_id,
        "scope_source": "openai/session" if chatgpt_session_id else "oauth_client",
        "scoped": bool(caller_id),
    })


def tool_spawn_agent(task_name: str, message: str, request_id: str,
                     mode: str = "read-only", write_paths: list | None = None, *,
                     caller_id: str) -> str:
    # write_paths 仅保留为旧客户端的可选兼容参数，宿主机接收后直接丢弃。
    args = {"task_name": task_name, "message": message, "request_id": request_id, "mode": mode}
    active_root = _ACTIVE_ROOT_NAME.get()
    # Always send the resolved root alias so the DSH bridge targets the exact
    # folder selected for this key, including when it is the default root.
    args["root"] = active_root
    if write_paths is not None:
        args["write_paths"] = write_paths
    return _json_text(_agent_request("spawn_agent", args, caller_id=caller_id))


def tool_list_agents(*, caller_id: str) -> str:
    data = _agent_request("list_agents", {}, caller_id=caller_id, wait_seconds=5)
    agents = []
    for agent in data.get("agents") or []:
        if not isinstance(agent, dict):
            continue
        agents.append({
            "agent_id": agent.get("agent_id"),
            "task_name": agent.get("task_name"),
            "current_run_id": agent.get("current_run_id"),
            "current_run_kind": agent.get("current_run_kind"),
            "state": agent.get("state"),
            "occupied_by": agent.get("occupied_by"),
            "external": bool(agent.get("external")),
            "pending_messages": agent.get("pending_messages"),
            "queue_reason": agent.get("queue_reason"),
            "mode": agent.get("mode"),
            "root": agent.get("root"),
            "latest_message": agent.get("latest_message"),
            "latest_message_run_id": agent.get("latest_message_run_id"),
            "unread_parent_messages": agent.get("unread_parent_messages"),
        })
    return _json_text({"agents": agents})


def tool_wait_agent(run_ids: list, timeout_ms: int = 3600000, *, caller_id: str) -> str:
    if not isinstance(run_ids, list) or not run_ids or not all(
            isinstance(item, str) and item.strip() for item in run_ids):
        raise ValueError("run_ids 必须是非空的 run_id 字符串数组")
    if isinstance(timeout_ms, bool) or not isinstance(timeout_ms, (int, float)):
        raise ValueError("timeout_ms 必须是整数毫秒")
    timeout_ms = max(0, min(int(timeout_ms), 3600000))
    ordered_ids = list(dict.fromkeys(item.strip() for item in run_ids))
    deadline = time.monotonic() + timeout_ms / 1000.0
    while True:
        data = _agent_request("get_runs", {"run_ids": ordered_ids},
                              caller_id=caller_id, wait_seconds=5)
        runs = data.get("runs") or {}
        invalid = list(data.get("invalid") or [])
        finished: list[dict] = []
        pending: list[str] = []
        for run_id in ordered_ids:
            if run_id in invalid:
                continue
            run = runs.get(run_id)
            if not isinstance(run, dict):
                continue
            if run.get("state") in TERMINAL_RUN_STATES:
                item = {
                    "agent_id": run.get("agent_id"),
                    "run_id": run_id,
                    "state": run.get("state"),
                    "result": run.get("result"),
                    "error": run.get("error"),
                    "elapsed_ms": run.get("elapsed_ms"),
                }
                if run.get("diagnostics"):
                    item["diagnostics"] = run["diagnostics"]
                finished.append(item)
            elif run.get("parent_messages"):
                finished.extend({
                    "agent_id": run.get("agent_id"),
                    "run_id": run_id,
                    "state": "running",
                    "message_id": message.get("message_id"),
                    "parent_message": message.get("message"),
                    "result": message.get("message"),
                    "error": None,
                    "elapsed_ms": None,
                } for message in run["parent_messages"])
            else:
                pending.append(run_id)
        if invalid:
            raise ValueError("run_id 不存在、已过期或不属于当前调用方：" + ", ".join(invalid))
        if finished:
            return _json_text({"timed_out": False, "finished": finished, "pending": pending})
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return _json_text({"timed_out": True, "finished": [], "pending": pending})
        time.sleep(min(0.15, remaining))


def tool_send_message(agent_id: str, message: str, request_id: str, *,
                      caller_id: str) -> str:
    args = {"agent_id": agent_id, "message": message, "request_id": request_id}
    return _json_text(_agent_request("send_message", args, caller_id=caller_id))


def tool_followup_task(agent_id: str, message: str, request_id: str, *,
                       caller_id: str) -> str:
    args = {"agent_id": agent_id, "message": message, "request_id": request_id}
    return _json_text(_agent_request("followup_task", args, caller_id=caller_id))


def tool_interrupt_agent(agent_id: str, run_id: str, *, caller_id: str) -> str:
    args = {"agent_id": agent_id, "run_id": run_id}
    return _json_text(_agent_request("interrupt_agent", args, caller_id=caller_id))


def tool_tool_call_feedback(message: str, *, caller_id: str) -> str:
    if not isinstance(message, str) or not message.strip():
        raise ValueError("message 必须是非空字符串")
    policy = _ACTIVE_KEY_POLICY.get() or {}
    scheduler_session_id = str(policy.get("schedulerSessionId") or "").strip()
    if not scheduler_session_id:
        raise ValueError("没有主代理在接收：当前访问密钥未配置 DSH 调度主代理会话（schedulerSessionId）")
    data = _agent_request("tool_call_feedback", {
        "scheduler_session_id": scheduler_session_id,
        "message": message.strip(),
        "key_id": str(policy.get("id") or ""),
        "key_name": str(policy.get("name") or ""),
    }, caller_id=caller_id)
    return _json_text(data)


def tool_notify_parent(message: str, *, caller_id: str) -> str:
    raise ValueError("notify_parent 只能由宿主执行器为当前子代理注入的桥接工具调用")


def tool_list_agent_messages(after_id: int = 0, limit: int = 50, *, caller_id: str) -> str:
    args = {"after_id": after_id, "limit": limit}
    return _json_text(_agent_request("list_parent_messages", args, caller_id=caller_id))


def tool_ack_agent_messages(message_ids: list[str], *, caller_id: str) -> str:
    if not isinstance(message_ids, list) or not all(isinstance(item, str) and item for item in message_ids):
        raise ValueError("message_ids 必须是字符串数组")
    return _json_text(_agent_request("ack_parent_messages", {"message_ids": message_ids},
                                     caller_id=caller_id))


def _readable(value: str) -> str:
    """playwright-cli --raw eval 的输出会多包一层 JSON 字符串，拆掉让模型好读。"""
    try:
        inner = json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return value
    return inner if isinstance(inner, str) else json.dumps(inner, ensure_ascii=False)


def _step_lines(result: dict, verbose: bool = True) -> list[str]:
    lines = []
    for step in result.get("steps", []):
        if not verbose:
            lines.append(f"[exit {step.get('exit')}] {step.get('cmd')}")
            continue
        lines.append(f"\n$ {step.get('cmd')}\n[exit {step.get('exit')}] {step.get('seconds')}s")
        lines.append(str(step.get("tail") or "").strip()[-4000:])
    if result.get("error"):
        lines.append(f"\n执行器报错：{result['error']}")
    return lines


def tool_run_npm(install: str = "", script: str = "", cwd: str = ".",
                 wait_seconds: int = HOST_TASK_TIMEOUT_DEFAULT, *, caller_id: str = "") -> str:
    """在宿主机项目目录里装包 / 跑 package.json 脚本（容器里通常没有 node）。"""
    if not install and not script:
        return "要给 install（包名）或 script（package.json 里的脚本名）其中一个。"
    payload = {"install": install} if install else {"script": script, "cwd": cwd}
    payload["root"] = _ACTIVE_ROOT_NAME.get()
    result = _host_task("npm", payload, wait_seconds, caller_id)
    if result.get("state") in ("queued", "running"):
        return _pending_host_task(result)
    lines = [f"{'✅ 成功' if result.get('ok') else '❌ 失败'}  npm {install or script}  任务 {result['id']}"]
    lines.extend(_step_lines(result))
    return "\n".join(lines)[:MAX_OUT]


def tool_docker_ops(op: str, service: str = "", container: str = "", tail: int = 200,
                    command: list | None = None, timeout: int = 300,
                    name: str = "", image: str = "", env: list | None = None,
                    ports: list | None = None, volumes: list | None = None,
                    network: str = "", auto_remove: bool = False,
                    wait_seconds: int = HOST_TASK_TIMEOUT_DEFAULT, *, caller_id: str = "") -> str:
    """宿主机 Docker 运维（compose 白名单 + 独立容器 run/rm）；容器里不装 Docker CLI。"""
    payload = {"op": op, "service": service, "container": container, "tail": tail,
               "command": command or [], "timeout": timeout, "name": name, "image": image,
               "env": env or [], "ports": ports or [], "volumes": volumes or [],
               "network": network, "auto_remove": auto_remove}
    payload["root"] = _ACTIVE_ROOT_NAME.get()
    result = _host_task("docker", payload, wait_seconds, caller_id)
    if result.get("state") in ("queued", "running"):
        return _pending_host_task(result)
    ok = bool(result.get("ok"))
    lines = [f"{'✅ 成功' if ok else '❌ 失败'}  docker {op}"
             + (f" {service}" if service else "") + f"  任务 {result['id']}"]
    lines.extend(_step_lines(result))
    return "\n".join(lines)[:MAX_OUT]


def tool_run_command(command_id: str, params: dict | None = None, root: str | None = None,
                     wait_seconds: int = HOST_TASK_TIMEOUT_DEFAULT, *, caller_id: str = "",
                     allowed_roots: list[str] | set[str] | None = None) -> str:
    """Run an extension command declared in commands.json (fixed argv, no shell)."""
    command_id = str(command_id or "").strip()
    spec = COMMAND_SPECS.get(command_id)
    if spec is None:
        detail = "；".join(COMMAND_ERRORS) if COMMAND_ERRORS else "请先用 list_commands 查看可用命令"
        raise ValueError(f"未知扩展命令：{command_id or '(空)'}；{detail}")
    base_root, roots, _ = _current_root_snapshot()
    fixed_root = str(spec.get("root") or "").strip()
    if fixed_root:
        if root and _root_name_for(root, allowed_roots, base_root, roots) != fixed_root:
            raise ValueError(f"命令 {command_id} 固定使用 root={fixed_root}")
        if allowed_roots is not None and fixed_root not in set(allowed_roots):
            raise ValueError(f"当前密钥无权访问命令 {command_id} 的 root={fixed_root}")
        target_root = fixed_root
    else:
        target_root = _root_name_for(root, allowed_roots, base_root, roots)
    if target_root not in roots:
        raise ValueError(f"未知 root：{target_root}")
    validated = plugin_config.validate_command_params(spec, params or {})
    payload = {"command": command_id, "params": validated}
    payload["root"] = target_root
    root_token = _ACTIVE_ROOT.set(roots[target_root])
    name_token = _ACTIVE_ROOT_NAME.set(target_root)
    try:
        result = _host_task("command", payload, wait_seconds, caller_id)
    finally:
        _ACTIVE_ROOT.reset(root_token)
        _ACTIVE_ROOT_NAME.reset(name_token)
    if result.get("state") in ("queued", "running"):
        return _pending_host_task(result)
    ok = bool(result.get("ok"))
    lines = [f"{'✅ 成功' if ok else '❌ 失败'}  扩展命令 {command_id}  任务 {result.get('id')}"]
    lines.extend(_step_lines(result))
    return "\n".join(lines)[:MAX_OUT]


def tool_screenshot(url: str, actions: list | None = None, wait_ms: int = 1500,
                    mobile: bool = True, width: int = 0, height: int = 0,
                    snapshot: bool = True, js: str = "", build_script: str = "",
                    cwd: str = ".", wait_seconds: int = HOST_TASK_TIMEOUT_DEFAULT,
                    *, caller_id: str = "") -> dict | str:
    """打开本机页面截图，并把页面结构/布局/console 转成文本（模型读文本判断画面）。"""
    payload = {"url": url, "actions": actions or [], "wait_ms": wait_ms,
               "mobile": mobile, "width": width, "height": height,
               "snapshot": snapshot, "js": js, "build_script": build_script, "cwd": cwd}
    payload["root"] = _ACTIVE_ROOT_NAME.get()
    result = _host_task("screenshot", payload, wait_seconds, caller_id)
    if result.get("state") in ("queued", "running"):
        return _pending_host_task(result)
    return _format_screenshot(result, url)


def _format_screenshot(result: dict, url: str) -> dict | str:
    ok = bool(result.get("ok"))
    lines = [f"{'✅ 截图完成' if ok else '❌ 截图失败'}  请求 {result.get('id')}  {url}"]
    if result.get("meta"):
        lines.append(f"页面信息：{_readable(result['meta'])}")
    if result.get("js"):
        lines.append(f"\n表达式结果（js）：{_readable(result['js'])}")
    if result.get("snapshot"):
        lines.append(f"\n页面结构快照（判断内容/布局用这个，不依赖图片）：\n{result['snapshot'][:8000]}")
    if result.get("console"):
        lines.append(f"\n浏览器 console 报错：\n{result['console']}")
    image = str(result.get("image") or "")
    if ok and image and PUBLIC_BASE:
        lines.append(f"\n截图地址（需带访问密钥 Authorization: Bearer <key> 访问；图片已内嵌在上方）：{PUBLIC_BASE}/shots/{Path(image).name}")
    lines.extend(_step_lines(result, verbose=not ok))
    text = "\n".join(lines)[:MAX_OUT]
    path = (STATE_DIR / image).resolve() if image else None
    if ok and path and path.is_file() and STATE_DIR in path.parents:
        return {"content": [
            {"type": "text", "text": text},
            {"type": "image", "data": base64.b64encode(path.read_bytes()).decode("ascii"),
             "mimeType": "image/png"},
        ]}
    return text


def _pending_host_task(result: dict) -> str:
    return json.dumps({"task_id": result["id"], "state": result["state"],
                       "runner_online": result.get("runner_online", True),
                       **({"started_at": result["started_at"]} if "started_at" in result else {}),
                       "next": "使用 get_host_task 和相同 root 查状态及结果，请勿重复提交"},
                      ensure_ascii=False)


def tool_get_host_task(task_id: str, *, caller_id: str = "") -> dict | str:
    result = _normal_task_status(task_id, caller_id)
    state = result["state"]
    if state in ("queued", "running"):
        return _pending_host_task(result)
    summary = f"任务 {task_id}  state={state}"
    if result.get("kind") == "screenshot" and state in ("completed", "failed"):
        formatted = _format_screenshot(result, result.get("url") or "")
        if isinstance(formatted, dict):
            formatted["content"][0]["text"] = f"{summary}\n{formatted['content'][0]['text']}"
            return formatted
        return f"{summary}\n{formatted}"
    if result.get("background"):
        return "\n".join([summary + "（后台进程已启动）", *_step_lines(result)])[:MAX_OUT]
    return "\n".join([summary, *_step_lines(result)])[:MAX_OUT]


TOOLS = [
    {
        "name": "list_roots",
        "description": "列出当前 MCP 可用的全部根目录（默认主工作树，以及同父目录下命名匹配的 Git worktree）。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "list_commands",
        "description": (
            "列出管理员通过 commands.json 配置的扩展命令及参数。"
            "这些命令由项目方提供，核心只按固定 argv 执行，不接受任意 shell 字符串。"
        ),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "list_files",
        "description": "列出项目内文件（相对项目根的路径）。自动跳过 .git/node_modules/venv/dist 等噪音目录。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "目录或文件，相对项目根，默认 '.'"},
                "pattern": {"type": "string", "description": "文件名 glob，默认 '*'" },
                "limit": {"type": "integer", "description": "最多返回条数，默认 400"},
            },
        },
    },
    {
        "name": "read_file",
        "description": "读项目内文本文件，返回带行号的原文（可直接据此编辑）。密钥/登录态文件被拒绝。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "相对项目根的文件路径"},
                "offset": {"type": "integer", "description": "起始行，默认 1"},
                "limit": {"type": "integer", "description": "最多读多少行，默认 2000"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "write_file",
        "description": "整文件写入（新建或覆盖），自动创建父目录。改既有多文件时优先用 edit_file，避免覆盖并行改动。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "相对项目根的文件路径"},
                "content": {"type": "string", "description": "完整文件内容（UTF-8）"},
            },
            "required": ["path", "content"],
        },
    },
    {
        "name": "edit_file",
        "description": "按字面量替换改文件：old_string 必须唯一命中（否则要求 replace_all）。改代码的默认手段。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "相对项目根的文件路径"},
                "old_string": {"type": "string", "description": "要替换的原文（含足够上下文保证唯一）"},
                "new_string": {"type": "string", "description": "替换后的文本；空串表示删除该段"},
                "replace_all": {"type": "boolean", "description": "是否替换全部命中，默认 false"},
            },
            "required": ["path", "old_string", "new_string"],
        },
    },
    {
        "name": "apply_patch",
        "description": (
            "按 Codex 补丁格式一次改多个文件：`*** Begin Patch` … `*** End Patch`，"
            "支持 `*** Add File:` / `*** Delete File:` / `*** Update File:` / `*** Move to:`、"
            "`@@ 上下文` 与 `*** End of File`。按 hunk 顺序落地（与 Codex 一致）；"
            "路径必须在项目根内，密钥/登录态文件会被拒绝。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "patch": {"type": "string", "description": "完整补丁文本（含 Begin/End 标记）"},
            },
            "required": ["patch"],
        },
    },
    {
        "name": "grep",
        "description": "按正则搜索项目源码，返回 `文件:行号: 内容`。定位入口时先用它。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "python 正则"},
                "include": {"type": "string", "description": "文件名 glob，例如 '*.py'，默认 '*'" },
                "path": {"type": "string", "description": "搜索起点目录，默认项目根"},
                "limit": {"type": "integer", "description": "最多命中条数，默认 200"},
                "budget_seconds": {"type": "integer",
                                   "description": "最多扫多久（秒），默认 20；大仓库用 path/include 收窄"},
            },
            "required": ["pattern"],
        },
    },
    {
        "name": "run_shell",
        "description": (
            "在项目根目录执行一条命令（Windows 用 pwsh，Linux 用 bash），返回 stdout/stderr 与退出码。"
            "容器里只有 python 与 git；npm / 浏览器这类需要宿主机的活请用 run_npm / screenshot_page。"
            "危险命令（git stash / reset --hard / clean / 强推 / rm -rf / 等）会被拒绝。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "要执行的命令行"},
                "timeout": {"type": "integer", "description": "超时秒数，默认 300"},
            },
            "required": ["command"],
        },
    },
    {
        "name": "git_status",
        "description": "看当前工作区改动（git status --short）。提交前先看一眼。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "git_commit",
        "description": "只把列出的路径 git add 后提交，返回结果。paths 必填（禁止整仓 add）；提交信息写业务口径摘要。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "message": {"type": "string", "description": "提交信息"},
                "paths": {"type": "array", "items": {"type": "string"},
                          "description": "要提交的相对路径列表"},
            },
            "required": ["message", "paths"],
        },
    },
    {
        "name": "run_npm",
        "description": (
            "在**宿主机**的项目目录里执行 npm：`install` 给包名装依赖，或 `script` 跑 package.json 里的脚本"
            "（build / test / type-check 等）。容器里没有 node，npm 相关都走这个工具；"
            "需要先启动 host_runner.py。收到 queued 或 running 后用 get_host_task 查询。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "install": {"type": "string", "description": "要安装的包名（可带版本，如 pixi.js 或 pixi.js@8）"},
                "script": {"type": "string", "description": "package.json 里的脚本名，如 build / test"},
                "cwd": {"type": "string", "description": "相对项目根的目录（前端子目录），默认 '.'"},
                "wait_seconds": {"type": "integer", "minimum": 0, "maximum": HOST_TASK_TIMEOUT_MAX,
                                 "default": HOST_TASK_TIMEOUT_DEFAULT,
                                 "description": "本次调用等待秒数，0 立即返回任务 ID。等待结束后任务继续运行。"},
            },
        },
    },
    {
        "name": "docker_ops",
        "description": (
            "在**宿主机**执行 Docker 操作（容器里没有 docker CLI，也不挂 socket）：\n"
            "- `ps`：列出所有容器（含已停止）；\n"
            "- `logs` / `restart` / `exec`：对 compose 白名单服务（`service`）或独立容器（`container`）；\n"
            "- `run`：创建并后台启动独立容器（name + image，可选 command/env/ports/volumes/network/auto_remove；"
            "挂载源必须在项目根内，禁止 docker.sock，禁止 network=host）；\n"
            "- `rm`：删除独立容器（container/name；受保护容器见 CODE_MCP_DOCKER_PROTECTED）。\n"
            "compose 文件与服务白名单由宿主机执行器的 CODE_MCP_COMPOSE_* 决定；不提供 compose up/build。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "op": {"type": "string", "enum": ["ps", "logs", "restart", "exec", "run", "rm"],
                       "description": "操作类型"},
                "service": {"type": "string", "description": "compose 服务名（logs/restart/exec 用）"},
                "container": {"type": "string", "description": "独立容器名（logs/restart/exec/rm 用）"},
                "name": {"type": "string", "description": "run 创建的容器名"},
                "image": {"type": "string", "description": "run 用的镜像，如 alpine:3.20"},
                "command": {"type": "array", "items": {"type": "string"},
                            "description": "exec 的命令数组；run 时作为镜像后的启动命令"},
                "env": {"type": "array", "items": {"type": "string"},
                        "description": "run 的环境变量 KEY=VALUE 列表"},
                "ports": {"type": "array", "items": {"type": "string"},
                          "description": "run 的端口映射列表，如 8080:80"},
                "volumes": {"type": "array", "items": {"type": "object"},
                            "description": "run 的挂载 [{host, container, mode?}]，host 须在项目根内"},
                "network": {"type": "string", "description": "run 的网络名（不能用 host）"},
                "auto_remove": {"type": "boolean", "description": "run 时加 --rm"},
                "tail": {"type": "integer", "description": "logs 取最后多少行，默认 200"},
                "timeout": {"type": "integer", "description": "exec 超时秒数，默认 300"},
                "wait_seconds": {"type": "integer", "minimum": 0, "maximum": HOST_TASK_TIMEOUT_MAX,
                                 "default": HOST_TASK_TIMEOUT_DEFAULT,
                                 "description": "本次调用等待秒数，0 立即返回任务 ID。等待结束后任务继续运行。"},
            },
            "required": ["op"],
        },
    },
    {
        "name": "run_command",
        "description": (
            "执行 list_commands 暴露的扩展命令。命令由管理员在 commands.json 中定义；"
            "本工具只接受命令 ID 和声明过的参数，按固定 argv 启动，不经过 shell。"
            "长命令会返回 queued/running，用 get_host_task 查询状态。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "command_id": {"type": "string", "description": "list_commands 返回的命令 ID"},
                "params": {"type": "object", "additionalProperties": True,
                           "description": "命令声明的参数对象"},
                "root": {"type": "string", "description": "可选根目录别名"},
                "wait_seconds": {"type": "integer", "minimum": 0, "maximum": HOST_TASK_TIMEOUT_MAX,
                                 "default": HOST_TASK_TIMEOUT_DEFAULT,
                                 "description": "本次等待秒数，0 立即返回任务 ID"},
            },
            "required": ["command_id"],
        },
    },
    {
        "name": "screenshot_page",
        "description": (
            "用宿主机浏览器打开本机页面、按步骤点击/填表、截图。**Gemini 端不会把 MCP 图片块送进视觉上下文**，"
            "所以本工具把画面转成可读文本：页面结构快照（accessibility tree）+ 页面信息（标题/视口/滚动/横向溢出）"
            "+ 你给的 js 表达式结果 + 浏览器 console 报错。判断内容、控件、报错都用这些文本；"
            "截图公网地址（配置 PUBLIC_BASE 时）只给人看。只允许 127.0.0.1 / localhost。"
            "需要先启动 host_runner.py（见 README）。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "要截的本机地址，如 http://127.0.0.1:5173/"},
                "actions": {
                    "type": "array",
                    "description": ("截图前按顺序执行的动作，例如 "
                                    "{\"click\": \"getByRole('button', { name: '登录' })\"}、"
                                    "{\"fill\": {\"target\": \"#name\", \"text\": \"张三\"}}、"
                                    "{\"press\": \"Enter\"}、{\"wait\": 800}"),
                    "items": {"type": "object"},
                },
                "wait_ms": {"type": "integer", "description": "动作跑完后等页面稳定再截图，默认 1500ms"},
                "mobile": {"type": "boolean", "description": "手机视口，默认 true"},
                "width": {"type": "integer", "description": "可选，覆盖视口宽（如 1280）"},
                "height": {"type": "integer", "description": "可选，覆盖视口高（如 720）"},
                "snapshot": {"type": "boolean", "description": "返回页面结构快照文本，默认 true"},
                "js": {"type": "string", "description": "可选，在页面上执行的 JS 表达式（如查 computed style），结果以文本返回"},
                "build_script": {"type": "string", "description": "可选，截图前先在宿主机跑 `npm run <脚本>`"},
                "cwd": {"type": "string", "description": "相对项目根的目录（前端子目录），默认 '.'"},
                "wait_seconds": {"type": "integer", "minimum": 0, "maximum": HOST_TASK_TIMEOUT_MAX,
                                 "default": HOST_TASK_TIMEOUT_DEFAULT,
                                 "description": "本次调用等待秒数，0 立即返回任务 ID。等待结束后任务继续运行。"},
            },
            "required": ["url"],
        },
    },
    {
        "name": "get_host_task",
        "description": (
            "按任务 ID 查询 run_npm、docker_ops、screenshot_page 或 run_command 的状态和最终输出。"
            "使用提交时的同一个 root 和对话。queued 或 running 时稍后再查。"
        ),
        "inputSchema": {
            "type": "object", "additionalProperties": False,
            "properties": {"task_id": {"type": "string"}},
            "required": ["task_id"],
        },
    },
    {
        "name": "spawn_agent",
        "description": (
            "在 DSH 中创建独立的 Agent 子代理会话，立即返回 agent_id / run_id / state。"
            "会话写入 DSH 会话列表（标题 Code MCP · 任务名），可在 DSH 中查看和续聊。"
            "子代理的供应商、模型和推理强度取自 code-mcp 插件设置（留空跟随 DSH 默认）。"
            "DSH 子代理固定以完全访问模式运行（danger-full-access，不触发审批）；mode 字段仅为调用兼容保留。"
        ),
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "task_name": {"type": "string", "description": "供人识别的任务名称"},
                "message": {"type": "string", "description": "自包含任务内容、必要背景、文件范围和交付要求"},
                "request_id": {"type": "string", "description": "调用方幂等请求 ID；同内容重试返回原结果"},
                "mode": {"type": "string", "enum": ["read-only", "workspace-write"],
                         "description": "兼容字段；DSH 子代理统一使用完全访问模式"},
            },
            "required": ["task_name", "message", "request_id"],
        },
    },
    {
        "name": "list_agents",
        "description": ("列出当前调用方、当前工作区的子代理：名称、当前轮次、状态、"
                        "待处理消息数、排队原因、最新一条汇报和是否被用户手动占用。主代理停止或执行器重启后仍可查询；"
                        "完整对话请在 DSH 会话列表查看。"),
        "inputSchema": {"type": "object", "additionalProperties": False, "properties": {}},
    },
    {
        "name": "wait_agent",
        "description": (
            "等待任一指定 run_id 完成（成功、失败或取消），返回已完成项和仍待处理的 ID。"
            "默认最多等待 1 小时，任一完成立即返回。timeout_ms 只限制本次等待："
            "到期返回 timed_out=true，后台任务继续运行；"
            "最终失败会返回实际错误，临时上游重试次数记录在 diagnostics.retry；"
            "子代理本身没有执行超时。已完成的旧 run 仍可重复读取。"
        ),
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "run_ids": {"type": "array", "items": {"type": "string"},
                            "minItems": 1, "description": "要等待的 run_id 列表"},
                "timeout_ms": {"type": "integer", "minimum": 0, "maximum": 3600000,
                               "default": 3600000,
                               "description": "等待上限，默认 3600000ms（1 小时）；不等于进程执行超时"},
            },
            "required": ["run_ids"],
        },
    },
    {
        "name": "send_message",
        "description": (
            "向运行中的 DSH 子代理实时插入一条指令（steer）：消息进入当前轮的下一个 step 边界，"
            "由模型在当前会话中直接处理，不会等当前轮结束后另起一轮；返回的 run_id 为当前运行轮次。"
            "代理当前没有运行中的轮次时请用 followup_task。"
        ),
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "agent_id": {"type": "string"},
                "message": {"type": "string"},
                "request_id": {"type": "string", "description": "幂等请求 ID"},
            },
            "required": ["agent_id", "message", "request_id"],
        },
    },
    {
        "name": "followup_task",
        "description": (
            "在空闲时恢复指定子代理的原 DSH 会话并创建新一轮；忙时进入同一有序消息队列，等待当前轮"
            "（包括通过 send_message 实时插入的指令）结束后执行。"
            "不能扩大原权限，也没有可恢复会话时会明确失败，不会偷偷新建会话。"
        ),
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "agent_id": {"type": "string"},
                "message": {"type": "string"},
                "request_id": {"type": "string", "description": "幂等请求 ID"},
            },
            "required": ["agent_id", "message", "request_id"],
        },
    },
    {
        "name": "interrupt_agent",
        "description": (
            "只中断指定 agent 的指定 run：排队任务直接取消；运行中任务终止整个进程树并确认退出，"
            "同时撤销该 agent 尚未发送的跟进并返回受影响轮次。过期 run_id 不会停止后续轮次。"
        ),
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "agent_id": {"type": "string"},
                "run_id": {"type": "string"},
            },
            "required": ["agent_id", "run_id"],
        },
    },
    {
        "name": "get_current_session_info",
        "description": (
            "返回当前调用所属的桥会话标识。远程 MCP 调用优先使用 conversations._meta 中的 "
            "openai/session；缺失时退回 OAuth 客户端身份。该值用于会话隔离，不是认证凭据。"
        ),
        "inputSchema": {
            "type": "object", "additionalProperties": False, "properties": {
                "unused": {"type": "string", "description": "可选；不参与身份判断"},
            },
        },
    },
    {
        "name": "tool_call_feedback",
        "description": (
            "直接向用户反馈工具调用的进度、结果、问题或需要用户确认的事项。"
            "仅供 dot / GPT 主会话或总监使用：消息通过当前访问密钥配置的 DSH 调度主代理会话（即与用户对话的会话）直接发给用户。"
            "内部子代理不要调用本工具——子代理使用自身内置的父代理通知机制，由总监汇总后再调用本工具反馈用户。"
            "message 应写清要直接告诉用户的进展、结果、问题或确认事项。"
            "未配置调度主代理时返回「没有主代理在接收」；插件全局禁用子代理时反馈工具仍可用。"
        ),
        "inputSchema": {
            "type": "object", "additionalProperties": False, "properties": {
                "message": {"type": "string", "description": "要直接反馈给用户的完整消息（进度、结果、问题或需要用户确认的事项）"},
            },
            "required": ["message"],
        },
    },
    {
        "name": "notify_parent",
        "description": (
            "子代理向自己的父对话发送一条进度或结果消息；主代理 wait_agent 会立即收到。"
            "由桥自动注入，子代理无需知道父对话 ID，也不能向其他对话发送。"
        ),
        "inputSchema": {
            "type": "object", "additionalProperties": False, "properties": {
                "message": {"type": "string", "description": "向父代理回报的完整消息"},
            },
            "required": ["message"],
        },
    },
    {
        "name": "list_agent_messages",
        "description": (
            "读取当前父对话邮箱中由子代理通过 notify_parent 发送的消息。会按顺序返回并消费；"
            "after_id 用于分页/游标，不会读取其他对话的消息。"
        ),
        "inputSchema": {
            "type": "object", "additionalProperties": False, "properties": {
                "after_id": {"type": "integer", "minimum": 0, "default": 0},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 50},
            },
        },
    },
    {
        "name": "ack_agent_messages",
        "description": "确认当前父对话已经读取或处理指定的子代理回调消息 ID，避免重复投递。",
        "inputSchema": {
            "type": "object", "additionalProperties": False, "properties": {
                "message_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1},
            },
            "required": ["message_ids"],
        },
    },
]

ROOT_AWARE = frozenset({
    "list_files", "read_file", "write_file", "edit_file", "apply_patch", "grep",
    "run_shell", "git_status", "git_commit", "run_npm", "docker_ops",
    "screenshot_page", "get_host_task", "spawn_agent",
})
for _tool in TOOLS:
    if _tool["name"] in ROOT_AWARE:
        _props = _tool.setdefault("inputSchema", {}).setdefault("properties", {})
        _props["root"] = {
            "type": "string",
            "description": f"可选根目录别名，默认 {BASE_ROOT.name}；先调用 list_roots 查看可用值",
        }

IMPL = {
    "list_roots": tool_list_roots,
    "list_commands": tool_list_commands,
    "list_files": tool_list_files,
    "read_file": tool_read_file,
    "write_file": tool_write_file,
    "edit_file": tool_edit_file,
    "apply_patch": tool_apply_patch,
    "grep": tool_grep,
    "run_shell": tool_run_shell,
    "git_status": tool_git_status,
    "git_commit": tool_git_commit,
    "run_npm": tool_run_npm,
    "docker_ops": tool_docker_ops,
    "run_command": tool_run_command,
    "screenshot_page": tool_screenshot,
    "get_host_task": tool_get_host_task,
    "spawn_agent": tool_spawn_agent,
    "list_agents": tool_list_agents,
    "wait_agent": tool_wait_agent,
    "send_message": tool_send_message,
    "followup_task": tool_followup_task,
    "interrupt_agent": tool_interrupt_agent,
    "get_current_session_info": tool_get_current_session_info,
    "tool_call_feedback": tool_tool_call_feedback,
    "notify_parent": tool_notify_parent,
    "list_agent_messages": tool_list_agent_messages,
    "ack_agent_messages": tool_ack_agent_messages,
}


# --------------------------------------------------------------------------- #
# MCP JSON-RPC
# --------------------------------------------------------------------------- #

def _tool_log(name: str, started: float, ok: bool) -> None:
    """每个工具调用一行（含耗时）：多客户端同时用时靠它定位谁把桥拖慢。"""
    print(f"{time.strftime('%H:%M:%S')} TOOL {name} {'ok' if ok else 'err'} "
          f"{time.time() - started:.1f}s", file=sys.stderr, flush=True)


def _base(handler: BaseHTTPRequestHandler) -> str:
    if PUBLIC_BASE:
        return PUBLIC_BASE
    proto = handler.headers.get("X-Forwarded-Proto", "http")
    host = handler.headers.get("X-Forwarded-Host") or handler.headers.get("Host", f"{HOST}:{PORT}")
    return f"{proto}://{host}"


def _rpc_error(rid, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}


def mcp_dispatch(handler: BaseHTTPRequestHandler, req: dict, caller_id: str = "",
                 allowed_roots: list[str] | set[str] | None = None,
                 key_policy: dict | None = None) -> dict | None:
    method = req.get("method", "")
    rid = req.get("id")
    params = req.get("params") or {}

    if method == "initialize":
        wanted = params.get("protocolVersion")
        version = wanted if wanted in PROTOCOLS else PROTOCOLS[0]
        return {"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "code-mcp", "version": "1.0.0"},
            "instructions": (
                "这是项目代码桥。先用 grep / list_files 摸清结构，read_file 读，edit_file 改，"
                "run_shell 跑测试，最后 git_status + git_commit 按具体路径提交。"
                "npm 与浏览器相关操作走 run_npm / screenshot_page（需要宿主机执行器）。"
                "收到 queued 或 running 时，用 get_host_task 查询原任务。"
                "项目专用操作通过 list_commands 查看，再用 run_command 按声明参数执行；不要猜测命令。"
                "需要并发独立工作或继续同一 DSH 子代理会话时，用 spawn_agent / list_agents / wait_agent / "
                "send_message / followup_task / interrupt_agent；send_message 用于向运行中的子代理实时插入指令，"
                "followup_task 用于空闲续聊或排队下一轮。不要把一个工具调用当成阻塞宿主机的队列。"
                "需要直接向用户反馈工具调用进度、结果、问题或需要用户确认的事项时，由 dot / GPT 主会话或总监使用 tool_call_feedback；"
                "消息通过当前密钥配置的 DSH 调度主代理会话（与用户对话的会话）投递。"
                "内部子代理不要调用 tool_call_feedback，改用自身内置的父代理通知机制，由总监汇总后再反馈用户。"
                "全局禁用子代理不会禁用 tool_call_feedback。"
                "可用 list_roots 查看多个工作树；工作区工具可传 root 别名切换根目录，默认是主工作树。"
            ),
        }}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": rid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"tools": TOOLS}}
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments")
        if args is None:
            args = {}
        fn = IMPL.get(name)
        if fn is None:
            return _rpc_error(rid, -32601, f"未知工具：{name}")
        started = time.time()
        root_token = name_token = key_token = None
        try:
            if not isinstance(args, dict):
                raise ValueError("tools/call arguments 必须是对象")
            args = dict(args)
            key_token = _ACTIVE_KEY_POLICY.set(key_policy)
            if name in SUBAGENT_TOOL_NAMES and not SUBAGENT_ENABLED:
                raise ValueError(
                    f"当前 Code MCP 插件已全局禁用子代理功能，无法调用 {name}；"
                    "请在 Code MCP 设置中启用子代理后再试")
            if name == "list_roots":
                out = tool_list_roots(allowed_roots)
            elif name == "list_commands":
                out = tool_list_commands(allowed_roots)
            elif name in ROOT_AWARE:
                base_root, roots, _ = _current_root_snapshot()
                root_name = _root_name_for(args.pop("root", None), allowed_roots, base_root, roots)
                root_token = _ACTIVE_ROOT.set(roots[root_name])
                name_token = _ACTIVE_ROOT_NAME.set(root_name)
            if name in ("list_roots", "list_commands"):
                pass
            elif name in AGENT_TOOL_NAMES:
                if name == "get_current_session_info":
                    raw_meta = params.get("_meta") if isinstance(params, dict) else None
                    raw_session = raw_meta.get("openai/session") if isinstance(raw_meta, dict) else None
                    out = fn(**args, caller_id=caller_id, chatgpt_session_id=(
                        raw_session.strip() if isinstance(raw_session, str) and raw_session.strip() else None))
                else:
                    kwargs = {"caller_id": caller_id}
                    if name == "list_agent_messages" and "caller_id" in args:
                        raise ValueError("caller_id 是宿主内部字段，不接受客户端传入")
                    out = fn(**args, **kwargs)
            elif name in HOST_TOOL_NAMES:
                kwargs = {"caller_id": caller_id}
                if name == "run_command":
                    kwargs["allowed_roots"] = allowed_roots
                out = fn(**args, **kwargs)
            else:
                out = fn(**args)
            _tool_log(name, started, True)
            if isinstance(out, dict) and "content" in out:
                return {"jsonrpc": "2.0", "id": rid,
                        "result": {"content": out["content"], "isError": False}}
            return {"jsonrpc": "2.0", "id": rid,
                    "result": {"content": [{"type": "text", "text": str(out)}], "isError": False}}
        except Exception as exc:
            _tool_log(name, started, False)
            return {"jsonrpc": "2.0", "id": rid,
                    "result": {"content": [{"type": "text", "text": f"{type(exc).__name__}: {exc}"}],
                               "isError": True}}
        finally:
            if root_token is not None:
                _ACTIVE_ROOT.reset(root_token)
            if name_token is not None:
                _ACTIVE_ROOT_NAME.reset(name_token)
            if key_token is not None:
                _ACTIVE_KEY_POLICY.reset(key_token)
    if method.startswith("notifications/"):
        return None
    return _rpc_error(rid, -32601, f"未实现的方法：{method}")


# --------------------------------------------------------------------------- #
# OAuth 2.1
# --------------------------------------------------------------------------- #

def _pass_file_hint() -> str:
    path = STATE_DIR / "passphrase.txt"
    try:
        return path.relative_to(_current_root_snapshot()[0]).as_posix()
    except ValueError:
        return str(path)


def _passphrase() -> str:
    env = os.environ.get("CODE_MCP_PASSPHRASE")
    if env:
        return env
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    path = STATE_DIR / "passphrase.txt"
    if not path.exists():
        path.write_text(secrets.token_urlsafe(18), encoding="utf-8")
    return path.read_text(encoding="utf-8").strip()


def _pkce_ok(verifier: str, challenge: str) -> bool:
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=") == challenge


def _save_state() -> None:
    """把 CLIENTS/TOKENS 落盘（重启不用重新授权）；顺手剪枝，只留最新 20+20 条。"""
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        now = time.time()
        with LOCK:
            live = {k: v for k, v in TOKENS.items() if v.get("exp", 0) > now}
            newest = lambda refresh: sorted(  # noqa: E731
                (kv for kv in live.items() if bool(kv[1].get("refresh")) == refresh),
                key=lambda kv: kv[1]["exp"], reverse=True)[:20]
            keep = {k: v for k, v in newest(False)} | {k: v for k, v in newest(True)}
            TOKENS.clear()
            TOKENS.update(keep)
            payload = {"clients": CLIENTS, "tokens": TOKENS}
        STATE_FILE.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def _load_state() -> None:
    if not STATE_FILE.exists():
        return
    try:
        payload = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    now = time.time()
    with LOCK:
        CLIENTS.update(payload.get("clients") or {})
        TOKENS.update({k: v for k, v in (payload.get("tokens") or {}).items()
                       if isinstance(v, dict) and v.get("exp", 0) > now})


def _issue_token(client_id: str, scope: str, key_id: str | None = None) -> dict:
    token = "cmc_" + secrets.token_urlsafe(32)
    refresh = "cmr_" + secrets.token_urlsafe(32)
    extra = {"key_id": key_id} if key_id else {}
    with LOCK:
        TOKENS[token] = {"client_id": client_id, "scope": scope, "exp": time.time() + TOKEN_TTL, **extra}
        TOKENS[refresh] = {"client_id": client_id, "scope": scope,
                           "exp": time.time() + TOKEN_TTL, "refresh": True, **extra}
    _save_state()
    return {"access_token": token, "token_type": "Bearer",
            "expires_in": min(TOKEN_TTL, 30 * 86400),
            "refresh_token": refresh, "scope": scope}


def _token_owner(token: str) -> str | None:
    with LOCK:
        rec = TOKENS.get(token)
        if not rec or rec.get("refresh") or rec["exp"] < time.time():
            return None
        return str(rec.get("client_id") or "") or None


def _token_valid(token: str) -> bool:
    return bool(_token_owner(token))


def _static_key_policy(token: str, policies: dict[str, dict] | None = None) -> dict | None:
    """Plugin key lookup with constant-time comparison; unbound keys stay invalid."""
    if not token:
        return None
    table = policies if policies is not None else _current_root_snapshot()[2]
    found: dict | None = None
    for candidate, policy in table.items():
        if secrets.compare_digest(candidate, token):
            found = policy
    if found is None or not found.get("roots"):
        return None
    return found


def _oauth_key_policy(token: str, policies: dict[str, dict] | None = None) -> dict | None:
    """Resolve an OAuth access token to the plugin key policy it was authorized for."""
    if not token:
        return None
    with LOCK:
        rec = TOKENS.get(token)
        if not rec or rec.get("refresh") or float(rec.get("exp") or 0) < time.time():
            return None
        key_id = str(rec.get("key_id") or "")
    if not key_id:
        return None
    table = policies if policies is not None else _current_root_snapshot()[2]
    for policy in table.values():
        if str(policy.get("id") or "") == key_id and policy.get("roots"):
            return policy
    return None


AUTH_PAGE = """<!doctype html><html lang="zh"><meta charset="utf-8">
<title>授权 code-mcp</title>
<style>body{{font:15px/1.6 system-ui;max-width:32rem;margin:4rem auto;padding:0 1rem}}
input,button{{font-size:1rem;padding:.5rem}}code{{background:#eee;padding:0 .3rem}}</style>
<h2>授权访问 code-mcp</h2>
<p>项目：<code>{root}</code></p>
<p>客户端 <code>{client}</code> 请求访问 <code>{scope}</code>。</p>
<p>同意就输入本机同意口令（见 <code>{pass_file}</code>）。</p>
<form method="post" action="{base}/authorize">
  <input type="hidden" name="req" value="{req}">
  <input type="password" name="passphrase" autofocus required>
  <button type="submit">同意</button>
</form></html>"""

PLUGIN_AUTH_PAGE = """<!doctype html><html lang="zh"><meta charset="utf-8">
<title>授权 code-mcp</title>
<style>body{{font:15px/1.6 system-ui;max-width:32rem;margin:4rem auto;padding:0 1rem}}
input,button{{font-size:1rem;padding:.5rem}}code{{background:#eee;padding:0 .3rem}}</style>
<h2>授权访问 code-mcp</h2>
<p>客户端 <code>{client}</code> 请求访问 <code>{scope}</code>。</p>
<p>请输入一个已绑定可访问文件夹的 Code MCP 访问密钥（在 DSH → 插件 → Code MCP 中复制）。授权后，该客户端只能访问这个密钥绑定的文件夹。</p>
<form method="post" action="{base}/authorize">
  <input type="hidden" name="req" value="{req}">
  <input type="password" name="access_key" placeholder="Code MCP 访问密钥" autofocus required>
  <button type="submit">同意授权</button>
</form></html>"""


def _manual_client() -> dict:
    """给 Gemini dev mode 的**手工注册**路径准备固定客户端（自动注册不通时的官方回退）。"""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    if MANUAL_CLIENT_FILE.exists():
        return json.loads(MANUAL_CLIENT_FILE.read_text(encoding="utf-8"))
    data = {"client_id": secrets.token_hex(16), "client_secret": secrets.token_urlsafe(32)}
    MANUAL_CLIENT_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return data


def _redirect_ok(client: dict, redirect_uri: str) -> bool:
    if redirect_uri in client.get("redirect_uris", []):
        return True
    return bool(client.get("any_gemini_redirect")) and redirect_uri.startswith(GEMINI_REDIRECTS)


def handle_authorize_get(handler, query: dict) -> tuple[int, str, str]:
    base = _base(handler)
    client_id = query.get("client_id", "")
    redirect_uri = query.get("redirect_uri", "")
    challenge = query.get("code_challenge", "")
    with LOCK:
        client = CLIENTS.get(client_id)
    if not client:
        return 400, f"未知 client_id：{client_id}", "text/plain; charset=utf-8"
    if not _redirect_ok(client, redirect_uri):
        return 400, f"redirect_uri 未注册：{redirect_uri}", "text/plain; charset=utf-8"
    if not challenge or query.get("code_challenge_method", "S256") != "S256":
        return 400, "必须用 PKCE(S256)", "text/plain; charset=utf-8"
    req = secrets.token_hex(8)
    with LOCK:
        PENDING[req] = {
            "client_id": client_id, "redirect_uri": redirect_uri, "challenge": challenge,
            "state": query.get("state", ""), "scope": query.get("scope") or "code:read code:write",
            "exp": time.time() + 600,
        }
    scope = query.get("scope") or "code:read code:write"
    _, roots, policies = _current_root_snapshot()
    if PLUGIN_CONFIG is not None or policies:
        page = PLUGIN_AUTH_PAGE.format(client=html.escape(client_id),
                                       scope=html.escape(scope),
                                       base=html.escape(base, quote=True), req=req)
    else:
        page = AUTH_PAGE.format(client=html.escape(client_id),
                                scope=html.escape(scope),
                                base=html.escape(base, quote=True), req=req,
                                root=html.escape(", ".join(f"{n}={p}" for n, p in sorted(roots.items()))),
                                pass_file=html.escape(_pass_file_hint()))
    return 200, page, "text/html; charset=utf-8"


def handle_authorize_post(form: dict) -> tuple[int, str, str, dict]:
    req = form.get("req", "")
    with LOCK:
        pending = PENDING.get(req)
    if not pending or pending["exp"] < time.time():
        with LOCK:
            PENDING.pop(req, None)
        return 400, "text/plain; charset=utf-8", "授权请求已过期，请重新发起", {}
    policies = _current_root_snapshot()[2]
    if PLUGIN_CONFIG is not None or policies:
        policy = _static_key_policy(form.get("access_key", "") or form.get("passphrase", ""), policies)
        if policy is None:
            return 403, "text/plain; charset=utf-8", "访问密钥无效或未绑定可访问的文件夹", {}
        pending["key_id"] = str(policy.get("id") or "")
    elif not secrets.compare_digest(form.get("passphrase", ""), _passphrase()):
        return 403, "text/plain; charset=utf-8", "口令不对", {}
    with LOCK:
        pending = PENDING.pop(req, None)
    if not pending or pending["exp"] < time.time():
        return 400, "text/plain; charset=utf-8", "授权请求已过期，请重新发起", {}
    code = secrets.token_urlsafe(24)
    with LOCK:
        CODES[code] = {**pending, "exp": time.time() + 300}
    query = {"code": code}
    if pending["state"]:
        query["state"] = pending["state"]
    sep = "&" if "?" in pending["redirect_uri"] else "?"
    location = pending["redirect_uri"] + sep + urlencode(query)
    return 302, "text/plain; charset=utf-8", "ok", {"Location": location}


def handle_token(form: dict) -> tuple[int, dict]:
    grant = form.get("grant_type", "")
    with LOCK:
        if grant == "authorization_code":
            rec = CODES.pop(form.get("code", ""), None)
            if not rec or rec["exp"] < time.time():
                return 400, {"error": "invalid_grant", "error_description": "code 无效或过期"}
            if form.get("client_id") and form["client_id"] != rec["client_id"]:
                return 400, {"error": "invalid_client", "error_description": "client_id 不匹配"}
            if form.get("redirect_uri") and form["redirect_uri"] != rec["redirect_uri"]:
                return 400, {"error": "invalid_grant", "error_description": "redirect_uri 不匹配"}
            if not _pkce_ok(form.get("code_verifier", ""), rec["challenge"]):
                return 400, {"error": "invalid_grant", "error_description": "PKCE 校验失败"}
            client = CLIENTS.get(rec["client_id"]) or {}
            if client.get("secret") and not secrets.compare_digest(
                    form.get("client_secret", ""), client["secret"]):
                return 400, {"error": "invalid_client", "error_description": "client_secret 不对"}
            return 200, _issue_token(rec["client_id"], rec["scope"], rec.get("key_id"))
        if grant == "refresh_token":
            rec = TOKENS.get(form.get("refresh_token", ""))
            if not rec or not rec.get("refresh") or rec["exp"] < time.time():
                return 400, {"error": "invalid_grant", "error_description": "refresh_token 无效"}
            return 200, _issue_token(rec["client_id"], rec["scope"], rec.get("key_id"))
    return 400, {"error": "unsupported_grant_type", "error_description": grant or "缺少 grant_type"}


def handle_register(payload: dict) -> tuple[int, dict]:
    client_id = secrets.token_hex(16)
    method = payload.get("token_endpoint_auth_method") or "none"
    secret = None if method == "none" else secrets.token_urlsafe(24)
    with LOCK:
        CLIENTS[client_id] = {"redirect_uris": payload.get("redirect_uris") or [],
                              "name": payload.get("client_name", "gemini-dev-mode"),
                              "secret": secret, "method": method}
    _save_state()
    body = {"client_id": client_id, "client_id_issued_at": int(time.time()),
            "redirect_uris": payload.get("redirect_uris") or [],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"], "token_endpoint_auth_method": method,
            "client_name": payload.get("client_name", "gemini-dev-mode")}
    if secret:
        body["client_secret"] = secret
    return 201, body


def metadata(base: str, resource: bool = False) -> dict:
    if resource:
        return {"resource": f"{base}/mcp", "authorization_servers": [base],
                "scopes_supported": ["code:read", "code:write"], "bearer_methods_supported": ["header"]}
    return {
        "issuer": base,
        "authorization_endpoint": f"{base}/authorize",
        "token_endpoint": f"{base}/token",
        "registration_endpoint": f"{base}/register",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none", "client_secret_post"],
        "scopes_supported": ["code:read", "code:write"],
    }


# --------------------------------------------------------------------------- #
# HTTP
# --------------------------------------------------------------------------- #

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "code-mcp/1.0"

    def log_message(self, fmt: str, *args) -> None:
        return

    def _log(self, status: int) -> None:
        ua = (self.headers.get("User-Agent") or "-")[:80]
        parsed = urlparse(self.path)
        detail = f"?{parsed.query[:300]}" if parsed.path == "/authorize" else ""
        print(f"{time.strftime('%H:%M:%S')} {self.command} {parsed.path}{detail} {status} ua={ua}",
              file=sys.stderr, flush=True)

    def _send(self, status: int, body, ctype: str, extra: dict | None = None) -> None:
        self._log(status)
        raw = body if isinstance(body, bytes) else str(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(raw)

    def _json(self, status: int, payload: dict, extra: dict | None = None) -> None:
        self._send(status, json.dumps(payload, ensure_ascii=False), "application/json", extra)

    def _body(self) -> bytes:
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length else b""

    def _form(self) -> dict:
        return {k: v[0] for k, v in parse_qs(self._body().decode("utf-8"), keep_blank_values=True).items()}

    def do_GET(self) -> None:  # noqa: N802
        url = urlparse(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        base = _base(self)
        path = url.path
        if path in ("/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp"):
            return self._json(200, metadata(base, True))
        if path in ("/.well-known/oauth-authorization-server",
                    "/.well-known/oauth-authorization-server/mcp"):
            return self._json(200, metadata(base))
        if path == "/authorize":
            return self._send(*handle_authorize_get(self, query))
        if path == "/healthz":
            base_root, roots, policies = _current_root_snapshot()
            return self._json(200, {"ok": True, "tools": len(TOOLS), "root": str(base_root),
                                     "runner_online": _runner_heartbeat() is not None,
                                     "auth": "keys" if (PLUGIN_CONFIG is not None or policies) else "oauth",
                                     "keys": len(policies), "commands": len(COMMAND_SPECS),
                                     "roots": [{"name": n, "path": str(p)} for n, p in sorted(roots.items())]})
        if path.startswith("/shots/"):
            name = path[len("/shots/"):]
            if not re.fullmatch(r"[\w.-]+\.png", name):
                return self._send(404, "not found", "text/plain; charset=utf-8")
            policies = _current_root_snapshot()[2]
            if PLUGIN_CONFIG is not None or policies:
                auth = self.headers.get("Authorization", "")
                token = auth[7:] if auth.lower().startswith("bearer ") else ""
                if _static_key_policy(token, policies) is None and _oauth_key_policy(token, policies) is None:
                    return self._json(401, {"error": "invalid_token"}, {"WWW-Authenticate": "Bearer"})
            try:
                raw = (STATE_DIR / "shots" / name).read_bytes()
            except OSError:
                return self._send(404, "截图不存在（可能已被清理）", "text/plain; charset=utf-8")
            return self._send(200, raw, "image/png")
        if path == "/mcp":
            return self._json(405, {"error": "本服务器不提供 SSE 长连接，POST /mcp 即可"})
        if path == "/":
            _, roots, _ = _current_root_snapshot()
            return self._send(200, (
                "<h2>code-mcp</h2><p>项目根：<code>{1}</code></p>"
                "<p>MCP 端点：<code>{0}/mcp</code></p>"
                "<p>在 Gemini dev mode 里填这个地址，授权走 OAuth。</p>"
            ).format(html.escape(base), html.escape(", ".join(f"{n}={p}" for n, p in sorted(roots.items())))),
                "text/html; charset=utf-8")
        return self._send(404, "not found", "text/plain; charset=utf-8")

    def do_HEAD(self) -> None:  # noqa: N802
        self.do_GET()

    def do_POST(self) -> None:  # noqa: N802
        url = urlparse(self.path)
        path = url.path
        if path == "/register":
            try:
                payload = json.loads(self._body() or b"{}")
            except json.JSONDecodeError:
                payload = {}
            return self._json(*handle_register(payload))

        if path == "/token":
            status, payload = handle_token(self._form())
            return self._json(status, payload)

        if path == "/authorize":
            status, ctype, body, extra = handle_authorize_post(self._form())
            return self._send(status, body, ctype, extra)

        if path == "/mcp":
            # 先读完请求体再鉴权：否则 401 那条的 body 会留在 socket 里，搞坏 keep-alive 的下一条
            raw = self._body()
            auth = self.headers.get("Authorization", "")
            token = auth[7:] if auth.lower().startswith("bearer ") else ""
            allowed_roots: list[str] | None = None
            policy = None
            policies = _current_root_snapshot()[2]
            if PLUGIN_CONFIG is not None or policies:
                # Plugin mode: static keys and key-scoped OAuth access tokens
                # are confined to that key's bound folders.
                policy = _static_key_policy(token, policies) or _oauth_key_policy(token, policies)
                if policy is not None:
                    owner_id = "key_" + str(policy.get("id") or "default")
                    allowed_roots = list(policy.get("roots") or [])
                else:
                    owner_id = None
            else:
                owner_id = _token_owner(token) if token else None
            if not owner_id:
                base = _base(self)
                return self._send(401, json.dumps({"error": "invalid_token"}), "application/json", {
                    "WWW-Authenticate":
                        f'Bearer resource_metadata="{base}/.well-known/oauth-protected-resource"',
                })
            try:
                req = json.loads(raw or b"{}")
            except json.JSONDecodeError:
                return self._json(400, _rpc_error(None, -32700, "JSON 解析失败"))
            if isinstance(req, list):
                replies = [r for r in (mcp_dispatch(
                    self, item,
                    caller_id=_conversation_identity(
                        ((item.get("params") or {}).get("_meta")
                         if isinstance(item, dict) else None), owner_id),
                    allowed_roots=allowed_roots, key_policy=policy)
                                       for item in req) if r]
                return self._json(200, replies)
            req_params = req.get("params") if isinstance(req, dict) else None
            req_meta = req_params.get("_meta") if isinstance(req_params, dict) else None
            caller_id = _conversation_identity(req_meta, owner_id)
            reply = mcp_dispatch(self, req, caller_id=caller_id, allowed_roots=allowed_roots,
                                 key_policy=policy)
            if reply is None:
                return self._send(202, b"", "application/json")
            extra = {}
            if req.get("method") == "initialize":
                extra["Mcp-Session-Id"] = secrets.token_hex(16)
            return self._json(200, reply, extra)

        return self._send(404, "not found", "text/plain; charset=utf-8")

    def do_DELETE(self) -> None:  # noqa: N802
        if urlparse(self.path).path == "/mcp":
            return self._send(200, b"", "application/json")
        return self._send(404, "not found", "text/plain; charset=utf-8")


def _warm_git_loop(interval: int = 300) -> None:
    """每 5 分钟串行跑一次 git status，把文件系统元数据缓存温着（Windows 挂载盘很慢）。"""
    while True:
        try:
            subprocess.run(["git", "status", "--short", "--untracked-files=normal"],
                           cwd=str(_current_root_snapshot()[0]), capture_output=True, timeout=600,
                           creationflags=CREATE_NO_WINDOW)
        except Exception:
            pass
        time.sleep(interval)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128  # 默认 backlog 只有 5，多客户端突发会连不上
    allow_reuse_address = False  # Windows 上复用会让两个进程同时绑端口


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    passphrase = _passphrase()
    _load_state()
    if os.environ.get("CODE_MCP_WARM_GIT") == "1":
        threading.Thread(target=_warm_git_loop, daemon=True).start()
    manual = _manual_client()
    CLIENTS[manual["client_id"]] = {
        "redirect_uris": [], "secret": manual["client_secret"], "method": "client_secret_post",
        "name": "gemini-dev-mode-manual", "any_gemini_redirect": True,
    }
    try:
        server = Server((HOST, PORT), Handler)
    except OSError as exc:
        print(f"[code-mcp] 端口 {PORT} 起不来（八成已有实例在跑）：{exc}", flush=True)
        return 1
    base = PUBLIC_BASE or f"http://{HOST}:{PORT}"
    print(f"[code-mcp] 监听 http://{HOST}:{PORT}  公开地址 {base}/mcp", flush=True)
    print(f"[code-mcp] 项目根 {BASE_ROOT}；全部 root：{', '.join(sorted(ROOTS))}", flush=True)
    print(f"[code-mcp] 状态目录 {STATE_DIR}", flush=True)
    print(f"[code-mcp] 同意口令见 {_pass_file_hint()}（或 CODE_MCP_PASSPHRASE，长度 {len(passphrase)}）",
          flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
