#!/usr/bin/env python
"""code-mcp 宿主机执行器：替容器里的 MCP 服务跑 npm 和浏览器截图。

为什么需要它：MCP 服务常常跑在 Docker 里（Linux、没有 node/Playwright），而 `npm` 与
`playwright-cli` 往往只装在宿主机。两者通过**同一个状态目录**里的文件队列沟通：

    写 host-request.json  →  本执行器（常驻，0.2 秒轮询）执行  →  写 host-result.json

它不开端口、不依赖网络。Windows 上用命名互斥量保证单实例，Linux 上用文件锁。

    python host_runner.py --root D:\\work\\proj --state ~/.code-mcp --serve
    python host_runner.py --root . --state ./.code-mcp --ensure      # 没在跑就拉起来
    python host_runner.py --root . --state ./.code-mcp --once        # 只处理一条（调试）
    python host_runner.py --root . --state ./.code-mcp --install-task   # Windows 计划任务看门狗
    python host_runner.py --selftest

任务类型：
- `npm`：`install=<包名>` 或 `script=<package.json 脚本名>`，可带 `cwd`（相对项目根）
- `screenshot`：本机 URL + 点击/填表动作 + 截图，返回页面结构/布局/console 文本
- `agent`：并发 Codex 子代理的启动、续聊、排队和取消（原生会话显示在 Codex 客户端；无执行超时）
"""

from __future__ import annotations

import json
import hashlib
import hmac
import os
import secrets
import http.server
from urllib.parse import urlsplit
import queue
import re
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import uuid
from copy import deepcopy
from pathlib import Path
from urllib.parse import urlparse
import plugin_config

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _arg(name: str, default: str) -> str:
    argv = sys.argv[1:]
    for i, item in enumerate(argv):
        if item == f"--{name}" and i + 1 < len(argv):
            return argv[i + 1]
        if item.startswith(f"--{name}="):
            return item.split("=", 1)[1]
    return default


HERE = Path(__file__).resolve().parent
PLUGIN_CONFIG = plugin_config.load_config()
_LEGACY_ROOT = Path(_arg("root", os.environ.get("CODE_MCP_ROOT") or os.getcwd())).resolve()
ROOT = _LEGACY_ROOT


def _discover_roots(base: Path) -> dict[str, Path]:
    roots = {base.name: base}
    parent = base.parent
    for item in plugin_config.discover_worktrees(base):
        if item.name not in roots:
            roots[item.name] = item
    for raw in re.split(r"[,;]", os.environ.get("CODE_MCP_ROOTS", "")):
        name = raw.strip()
        if not name:
            continue
        candidate = Path(name)
        path = candidate.resolve() if candidate.is_absolute() else (parent / name).resolve()
        try:
            path.relative_to(parent)
        except ValueError:
            continue
        if path.is_dir():
            roots[path.name] = path
    return roots


def _current_root_state() -> tuple[Path, dict[str, Path]]:
    """Build fresh roots from current disk state; never cache across requests."""
    if PLUGIN_CONFIG is not None:
        return plugin_config.build_roots(PLUGIN_CONFIG, _LEGACY_ROOT)
    return _LEGACY_ROOT, _discover_roots(_LEGACY_ROOT)


ROOT, ROOTS = _current_root_state()


COMMAND_SPECS, COMMAND_ERRORS, COMMAND_CONFIG_PATH = (
    plugin_config.load_command_catalog(PLUGIN_CONFIG) if PLUGIN_CONFIG is not None
    else ({}, [], None)
)
_COMMAND_SEMAPHORES: dict[str, threading.Semaphore] = {}
_COMMAND_SEM_LOCK = threading.Lock()


def _root_path(value: str | None) -> Path:
    base_root, roots = _current_root_state()
    if value is None or not str(value).strip():
        return base_root
    raw = str(value).strip()
    if raw in roots:
        return roots[raw]
    candidate = Path(raw).resolve()
    for root in roots.values():
        if candidate == root:
            return root
    raise ValueError(f"未知 root：{raw}；可用：{', '.join(sorted(roots))}")


def _root_name(path: Path | str) -> str:
    _, roots = _current_root_state()
    target = Path(path).resolve()
    for name, root in roots.items():
        if root == target:
            return name
    return target.name
STATE = Path(_arg("state", os.environ.get("CODE_MCP_STATE_DIR")
                  or (PLUGIN_CONFIG or {}).get("stateDir")
                  or str(Path.home() / ".code-mcp"))).resolve()
REQUEST = STATE / "host-request.json"
RESULT = STATE / "host-result.json"
NORMAL_REQUEST_DIR = STATE / "host-requests"
NORMAL_RESULT_DIR = STATE / "host-results"
AGENT_REQUEST = STATE / "agent-request.json"
AGENT_RESULT = STATE / "agent-result.json"
SHOTS = STATE / "shots"
LOG = STATE / "runner.log"
HEARTBEAT = STATE / "runner-heartbeat.json"
AGENTS_SNAPSHOT = STATE / "agents-snapshot.json"
LOCK_FILE = STATE / "runner.lock"
TASK_NAME = "CodeMcpHostRunner"
STALE_SECONDS = 900
POLL_SECONDS = 0.2
NORMAL_MAX_CONCURRENCY = max(
    1, int(_arg("normal-concurrency", os.environ.get("CODE_MCP_NORMAL_MAX_CONCURRENCY") or "8")))
NORMAL_RESULT_TTL_SECONDS = max(
    60.0, float(_arg("normal-result-ttl", os.environ.get("CODE_MCP_NORMAL_RESULT_TTL_SECONDS") or "3600")))
NORMAL_CLAIM_LOCK = threading.Lock()
# Docker 运维白名单：固定 compose 文件 + 服务名；服务列表为空 = docker_ops 不可用
COMPOSE_FILE = Path(os.environ.get("CODE_MCP_COMPOSE_FILE") or "docker-compose.yml")
COMPOSE_ENV = os.environ.get("CODE_MCP_COMPOSE_ENV") or ".env"
COMPOSE_SERVICES = {s.strip() for s in (os.environ.get("CODE_MCP_COMPOSE_SERVICES") or "").split(",")
                    if s.strip()}
PROTECTED_CONTAINERS = {s.strip() for s in (os.environ.get("CODE_MCP_DOCKER_PROTECTED")
                                            or "code-mcp,code-mcp-tunnel").split(",") if s.strip()}
_LOCK_HANDLE = None
_SERVING = False
_AGENT_MANAGER = None

# 并发 Codex 子代理（宿主机本地配置，MCP 入参不暴露模型/推理强度/并发等开关）
AGENT_MAX_CONCURRENCY = max(
    1, int(_arg("agent-concurrency", os.environ.get("CODE_MCP_AGENT_MAX_CONCURRENCY")
                  or (PLUGIN_CONFIG or {}).get("agentConcurrency") or "10")))
AGENT_RESULT_TTL_SECONDS = max(
    1.0, float(_arg("agent-result-ttl", os.environ.get("CODE_MCP_AGENT_RESULT_TTL_SECONDS") or "604800")))
AGENT_DEDUP_TTL_SECONDS = max(
    AGENT_RESULT_TTL_SECONDS,
    float(os.environ.get("CODE_MCP_AGENT_DEDUP_TTL_SECONDS") or str(max(86400.0, AGENT_RESULT_TTL_SECONDS))))
AGENT_CANCEL_WAIT_SECONDS = 20.0
AGENT_NATIVE_SYNC_SECONDS = max(
    0.5, float(_arg("agent-native-sync", os.environ.get("CODE_MCP_AGENT_NATIVE_SYNC_SECONDS") or "1.0")))
AGENT_RETRY_MAX_ATTEMPTS = max(
    1, int(_arg("agent-retry-attempts", os.environ.get("CODE_MCP_AGENT_RETRY_ATTEMPTS") or "4")))
AGENT_RETRY_BACKOFF_SECONDS = max(
    0.0, float(_arg("agent-retry-backoff",
                     os.environ.get("CODE_MCP_AGENT_RETRY_BACKOFF_SECONDS") or "2")))
AGENT_RETRY_MAX_BACKOFF_SECONDS = max(
    AGENT_RETRY_BACKOFF_SECONDS,
    float(_arg("agent-retry-max-backoff",
              os.environ.get("CODE_MCP_AGENT_RETRY_MAX_BACKOFF_SECONDS") or "15")))
AGENT_CALLBACK_BIND = _arg("callback-bind", os.environ.get("CODE_MCP_AGENT_CALLBACK_BIND") or "127.0.0.1")
AGENT_CALLBACK_PORT = int(_arg("callback-port", os.environ.get("CODE_MCP_AGENT_CALLBACK_PORT")
                               or (PLUGIN_CONFIG or {}).get("callbackPort") or "0"))
AGENT_CALLBACK_PUBLIC_BASE = (
    _arg("callback-public-base", os.environ.get("CODE_MCP_AGENT_CALLBACK_PUBLIC_BASE") or "") or ""
).rstrip("/")
AGENT_CALLBACK_HOST_HEADER = _arg(
    "callback-host", os.environ.get("CODE_MCP_AGENT_CALLBACK_HOST") or "")
AGENT_CALLBACK_BIND = AGENT_CALLBACK_BIND or "127.0.0.1"
if AGENT_CALLBACK_PORT == 0:
    AGENT_CALLBACK_PORT = 18932
TERMINAL_RUN_STATES = frozenset({"completed", "failed", "cancelled"})
ACTIVE_RUN_STATES = frozenset({"queued", "running"})

# Codex 自己会先做若干次流式重试。只有它最终仍因明确的临时上游错误结束时，桥才用
# 同一原生会话再发起有限次恢复尝试；参数、校验或补丁验证错误不会被重复执行。
_TRANSIENT_UPSTREAM_RE = re.compile(
    r"high demand|temporar(?:y|ily)|temporary error|rate[ _-]?limit|too many requests|"
    r"internal[ _-]?server[ _-]?error|internalservererror|(?<!\d)429(?!\d)|"
    r"overloaded|service unavailable|bad gateway|gateway timeout|(?<!\d)(?:502|503|504)(?!\d)|"
    r"reconnect(?:ing|ion)?|stream (?:error|failed|failure|disconnected|closed)|"
    r"connection (?:reset|refused|closed)|retry your request|try again later|"
    r"provider (?:temporar|transient)|upstream (?:timeout|error|failure)",
    re.IGNORECASE,
)
_PERMANENT_UPSTREAM_RE = re.compile(
    r"invalid[_ ]?request|invalid[_ ]?parameter|bad[_ ]?request|validation failed|"
    r"patch verification|apply_patch|verification failed|schema validation|"
    r"context[_ ]?length[_ ]?exceeded|context window|maximum context|"
    r"prompt is too long|token limit|maximum tokens|content policy|"
    r"unauthorized|forbidden|authentication|permission denied|unsupported",
    re.IGNORECASE,
)


def _extract_error_message(value, *, depth: int = 0) -> str | None:
    """从 app-server/native 错误对象或嵌套 JSON 字符串中提取可读信息。"""
    if value is None or depth > 6:
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if text[:1] in "[{":
            try:
                parsed = json.loads(text)
            except (json.JSONDecodeError, TypeError):
                return text
            nested = _extract_error_message(parsed, depth=depth + 1)
            if nested:
                return nested
        return text
    if isinstance(value, dict):
        for key in ("message", "detail", "reason", "description"):
            if key in value:
                text = _extract_error_message(value[key], depth=depth + 1)
                if text:
                    return text
        for key in ("error", "last_error", "cause", "data", "response", "codexErrorInfo"):
            if key in value:
                text = _extract_error_message(value[key], depth=depth + 1)
                if text:
                    return text
        for key in ("code", "type", "status"):
            if key in value:
                text = _extract_error_message(value[key], depth=depth + 1)
                if text:
                    return text
        try:
            return json.dumps(value, ensure_ascii=False)
        except (TypeError, ValueError):
            return None
    if isinstance(value, (list, tuple)):
        parts: list[str] = []
        for item in value:
            text = _extract_error_message(item, depth=depth + 1)
            if text and text not in parts:
                parts.append(text)
        return "；".join(parts) or None
    if isinstance(value, bool):
        return str(value).lower()
    text = str(value).strip()
    return text or None


def _log(line: str) -> None:
    STATE.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    with LOG.open("a", encoding="utf-8") as fh:
        fh.write(f"{stamp} {line}\n")


def _callback_mcp_response(request_id, result=None, error=None) -> dict:
    payload = {"jsonrpc": "2.0", "id": request_id}
    if error is not None:
        payload["error"] = error
    else:
        payload["result"] = result
    return payload


def _callback_mcp_dispatch(manager: "AgentManager", token: str, req: dict) -> dict | None:
    method = req.get("method") if isinstance(req, dict) else None
    rid = req.get("id") if isinstance(req, dict) else None
    params = req.get("params") if isinstance(req, dict) and isinstance(req.get("params"), dict) else {}
    with manager.cv:
        caller = next((a["caller_id"] for a in manager.agents.values()
                       if a.get("callback_token") and hmac.compare_digest(
                           str(a.get("callback_token")), token)), None)
    if not caller:
        return _callback_mcp_response(rid, error={"code": -32001, "message": "invalid agent callback token"})
    if method == "initialize":
        version = params.get("protocolVersion") or "2025-03-26"
        return _callback_mcp_response(rid, {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "code-mcp-parent-callback", "version": "1.0.0"},
            "instructions": "你是桥托管的子代理。用 notify_parent 向父对话即时回报；返回成功只表示已写入父对话邮箱。",
        })
    if method == "ping":
        return _callback_mcp_response(rid, {})
    tool = {
        "name": "notify_parent",
        "description": "向派发并等待你的父对话发送进度或结果。message 要包含消息 ID/父对话信息，不要依赖其他工具状态。",
        "inputSchema": {
            "type": "object", "additionalProperties": False,
            "properties": {"message": {"type": "string"}},
            "required": ["message"],
        },
    }
    if method == "tools/list":
        return _callback_mcp_response(rid, {"tools": [tool]})
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        if name != "notify_parent":
            return _callback_mcp_response(rid, error={"code": -32601, "message": f"未知工具：{name}"})
        message = args.get("message")
        if not isinstance(message, str) or not message.strip():
            return _callback_mcp_response(rid, {"content": [{"type": "text", "text": "message 必须是非空字符串"}], "isError": True})
        with manager.cv:
            agent = next((a for a in manager.agents.values()
                          if a.get("callback_token") and hmac.compare_digest(
                              str(a.get("callback_token")), token)), None)
            if not agent:
                return _callback_mcp_response(rid, error={"code": -32001, "message": "invalid agent callback token"})
            current = next((manager.runs[rid_] for rid_ in reversed(agent["run_ids"])
                            if manager.runs.get(rid_, {}).get("state") == "running"), None)
            if current is None:
                return _callback_mcp_response(rid, {"content": [{"type": "text", "text": "当前没有运行中的子代理轮次"}], "isError": True})
            try:
                receipt = manager._deliver_parent_messages_locked(
                    agent["caller_id"], agent["agent_id"], current["run_id"],
                    message.strip(), f"callback:{current['run_id']}:{uuid.uuid4().hex[:12]}")
                manager._persist_locked()
                manager.cv.notify_all()
            except Exception as exc:
                return _callback_mcp_response(rid, {"content": [{"type": "text", "text": str(exc)}], "isError": True})
        return _callback_mcp_response(rid, {"content": [{"type": "text", "text": json.dumps(receipt, ensure_ascii=False)}], "isError": False, "structuredContent": receipt})
    if str(method or "").startswith("notifications/"):
        return None
    return _callback_mcp_response(rid, error={"code": -32601, "message": f"未实现的方法：{method}"})


class _AgentCallbackServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, address, manager: "AgentManager"):
        super().__init__(address, _AgentCallbackHandler)
        self.manager = manager


class _AgentCallbackHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "code-mcp-agent-callback/1.0"

    def log_message(self, fmt: str, *args) -> None:
        return

    def _send(self, status: int, content, ctype: str = "application/json") -> None:
        raw = content if isinstance(content, bytes) else str(content).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:  # noqa: N802
        self._send(404, "not found", "text/plain; charset=utf-8")

    def do_POST(self) -> None:  # noqa: N802
        if urlsplit(self.path).path != "/agent-callback":
            self._send(404, "not found", "text/plain; charset=utf-8")
            return
        if AGENT_CALLBACK_HOST_HEADER and self.headers.get("Host") != AGENT_CALLBACK_HOST_HEADER:
            self._send(403, "forbidden host", "text/plain; charset=utf-8")
            return
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        token = self.headers.get("X-Agent-Callback", "")
        try:
            payload = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            self._send(400, _callback_mcp_response(None, error={"code": -32700, "message": "JSON 解析失败"}))
            return
        if payload == {} and self.headers.get("Mcp-Session-Id"):
            self._send(401, _callback_mcp_response(None, error={"code": -32001, "message": "invalid agent callback token"}))
            return
        if isinstance(payload, list):
            replies = [r for r in (_callback_mcp_dispatch(self.server.manager, token, item)
                                   for item in payload) if r is not None]
            self._send(200, json.dumps(replies, ensure_ascii=False))
            return
        reply = _callback_mcp_dispatch(self.server.manager, token, payload)
        if reply is None:
            self._send(202, "")
            return
        self._send(200, json.dumps(reply, ensure_ascii=False))


ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def _run(cmd: list[str], cwd: Path, timeout: int, env: dict | None = None,
         tail_limit: int = 6000) -> dict:
    started = time.time()
    proc: subprocess.Popen | None = None
    output = tempfile.TemporaryFile(mode="w+b")
    kwargs: dict = {
        "cwd": str(cwd), "stdin": subprocess.DEVNULL, "stdout": output,
        "stderr": subprocess.STDOUT, "env": {**os.environ, **(env or {})},
        "creationflags": CREATE_NO_WINDOW,
    }
    if os.name == "nt":
        kwargs["creationflags"] |= getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        kwargs["start_new_session"] = True
    try:
        try:
            proc = subprocess.Popen(cmd, **kwargs)
        except FileNotFoundError as exc:
            return {"cmd": " ".join(cmd), "exit": 127, "seconds": round(time.time() - started, 1),
                    "tail": f"找不到命令：{exc}"}
        except OSError as exc:
            return {"cmd": " ".join(cmd), "exit": 126, "seconds": round(time.time() - started, 1),
                    "tail": f"无法启动命令：{exc}"}
        timed_out = False
        try:
            # 不要用 PIPE + communicate()：npm 脚本的孙进程可能继承管道句柄，
            # 子进程退出后 reader 线程仍等不到 EOF，worker 会永久卡住。
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            _terminate_process_tree(proc)
            try:
                proc.wait(timeout=3)
            except (OSError, subprocess.TimeoutExpired):
                pass
        output.flush()
        output.seek(0)
        combined = output.read().decode("utf-8", "replace")
        if timed_out:
            return {"cmd": " ".join(cmd), "exit": -1, "seconds": round(time.time() - started, 1),
                    "tail": f"超时（>{timeout}s）"}
        return {"cmd": " ".join(cmd), "exit": proc.returncode,
                "seconds": round(time.time() - started, 1),
                "tail": ANSI.sub("", combined)[-tail_limit:]}
    finally:
        output.close()


def _terminate_process_tree(proc: subprocess.Popen) -> None:
    if proc is None or proc.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=3,
                           creationflags=CREATE_NO_WINDOW)
        except (OSError, subprocess.TimeoutExpired):
            pass
    else:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except (OSError, ProcessLookupError):
            pass
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except (OSError, ProcessLookupError):
                pass
    try:
        proc.kill()
        proc.wait(timeout=3)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass


# --------------------------------------------------------------------------- #
# 并发 Codex 子代理
# --------------------------------------------------------------------------- #

class AgentError(ValueError):
    """参数错误、句柄失效或状态不允许。"""


class AgentConflict(AgentError):
    """相同调用方/工作区/request_id 被用于不同内容。"""


def _write_json_atomic(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    # Readers on Windows can briefly hold a handle without delete sharing.
    for attempt in range(8):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if os.name != "nt" or attempt == 7:
                tmp.unlink(missing_ok=True)
                raise
            time.sleep(0.025)


def _resolve_codex_cmd() -> list[str]:
    """解析宿主机 Codex CLI，不经过 MCP 入参；Windows 上绕开批处理壳层。"""
    found = shutil.which("codex")
    if os.name == "nt" and found and Path(found).suffix.lower() in {".cmd", ".bat"}:
        node = shutil.which("node")
        js = Path(found).resolve().parent / "node_modules" / "@openai" / "codex" / "bin" / "codex.js"
        if node and js.is_file():
            return [node, str(js)]
    if found:
        return [found]
    if os.name == "nt":
        exe = shutil.which("codex.exe")
        if exe:
            return [exe]
    raise FileNotFoundError("宿主机找不到 codex CLI")


class AgentManager:
    """宿主机调度器：SQLite 保存桥元数据，Codex 原生会话保存完整对话。

    主循环只处理短控制命令；每个 Codex 轮次由独立工作线程运行。MCP 侧通过短
    查询读取当前状态。SQLite 只保存 agent/run/result/会话映射，便于主代理停止
    或执行器重启后继续查询；不会生成每轮 JSON、事件或生命周期文件。
    """

    ALLOWED_FIELDS = {
        "spawn_agent": {"task_name", "message", "request_id", "mode", "write_paths", "root"},
        "send_message": {"agent_id", "message", "request_id"},
        "followup_task": {"agent_id", "message", "request_id"},
        "interrupt_agent": {"agent_id", "run_id"},
        "list_agents": set(),
        "get_runs": {"run_ids"},
        "ack_parent_messages": {"message_ids"},
        "parent_message": {"agent_id", "run_id", "message", "request_id"},
        "list_parent_messages": {"after_id", "limit"},
    }
    MODES = {"read-only", "workspace-write"}

    def __init__(self, root: Path, state: Path, *, codex_cmd: list[str] | None = None,
                 roots: dict[str, Path] | None = None,
                 roots_provider=None,
                 max_concurrency: int = AGENT_MAX_CONCURRENCY,
                 result_ttl: float = AGENT_RESULT_TTL_SECONDS,
                 dedup_ttl: float = AGENT_DEDUP_TTL_SECONDS,
                 retry_max_attempts: int = AGENT_RETRY_MAX_ATTEMPTS,
                 retry_backoff_seconds: float = AGENT_RETRY_BACKOFF_SECONDS,
                 retry_max_backoff_seconds: float = AGENT_RETRY_MAX_BACKOFF_SECONDS):
        self.root = Path(root).resolve()
        self.roots = {str(k): Path(v).resolve() for k, v in (roots or {self.root.name: self.root}).items()}
        if self.root.name not in self.roots:
            self.roots[self.root.name] = self.root
        self._roots_provider = roots_provider
        self.state = Path(state).resolve()
        self.log_path = self.state / "runner.log"
        self.db_path = self.state / "agents.sqlite3"
        codex_home = Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex"))
        self.native_db_path = codex_home / "thread_history_1.sqlite"
        self._db_ready = False
        self._native_sync_error_logged = False
        self.codex_cmd = list(codex_cmd) if codex_cmd else None
        self.max_concurrency = max(1, int(max_concurrency))
        self.result_ttl = max(1.0, float(result_ttl))
        self.dedup_ttl = max(self.result_ttl, float(dedup_ttl))
        self.retry_max_attempts = max(1, int(retry_max_attempts))
        self.retry_backoff_seconds = max(0.0, float(retry_backoff_seconds))
        self.retry_max_backoff_seconds = max(
            self.retry_backoff_seconds, float(retry_max_backoff_seconds))
        self.instance = uuid.uuid4().hex
        self.workspace = str(self.root)
        self.agents: dict[str, dict] = {}
        self.runs: dict[str, dict] = {}
        self.queue: list[str] = []
        self.running: set[str] = set()
        self.dedup: dict[tuple[str, str, str], dict] = {}
        self.parent_messages: list[dict] = []
        self.parent_message_seq = 0
        self.parent_message_dedup: dict[str, dict] = {}
        self.dedup_by_key: dict[tuple[str, str, str], str] = {}
        self.callback_url = ""
        self.callback_server = None
        self._callback_runtime_port = int(AGENT_CALLBACK_PORT)
        self.worker_threads: set[threading.Thread] = set()
        self.cv = threading.Condition(threading.RLock())
        self.shutting_down = False

    def _log(self, line: str) -> None:
        try:
            self.state.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%Y-%m-%d %H:%M:%S")
            with self.log_path.open("a", encoding="utf-8") as fh:
                fh.write(f"{stamp} {line}\n")
        except OSError:
            pass

    def start(self) -> "AgentManager":
        self.state.mkdir(parents=True, exist_ok=True)
        with self.cv:
            self._init_db()
            self._load_persisted_locked()
            self._prune_locked()
            self._reconcile_restart_locked()
            self._persist_locked()
            launch_ids = self._reserve_runs_locked()
        self._launch_reserved(launch_ids)
        return self

    def _init_db(self) -> None:
        conn = sqlite3.connect(self.db_path, timeout=20)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS agents (
                    agent_id TEXT PRIMARY KEY,
                    caller_id TEXT NOT NULL,
                    workspace TEXT NOT NULL,
                    task_name TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    session_id TEXT,
                    root_alias TEXT,
                    callback_token TEXT,
                    last_message TEXT,
                    last_message_run_id TEXT,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS runs (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL UNIQUE,
                    agent_id TEXT NOT NULL,
                    caller_id TEXT NOT NULL,
                    workspace TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    message TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    state TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    started_at REAL,
                    finished_at REAL,
                    result TEXT,
                    error TEXT,
                    elapsed_ms INTEGER,
                    diagnostics_json TEXT,
                    native_turn_id TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_runs_agent_created
                    ON runs(agent_id, created_at);
                CREATE TABLE IF NOT EXISTS dedup (
                    caller_id TEXT NOT NULL,
                    workspace TEXT NOT NULL,
                    request_id TEXT NOT NULL,
                    fingerprint TEXT NOT NULL,
                    response_json TEXT NOT NULL,
                    expires_at REAL NOT NULL,
                    PRIMARY KEY (caller_id, workspace, request_id)
                );
                CREATE TABLE IF NOT EXISTS parent_messages (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    message_id TEXT NOT NULL UNIQUE,
                    caller_id TEXT NOT NULL,
                    workspace TEXT NOT NULL,
                    agent_id TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    message TEXT NOT NULL,
                    request_id TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    UNIQUE(caller_id, agent_id, request_id)
                );
            """)
            columns = {row[1] for row in conn.execute("PRAGMA table_info(runs)")}
            if "native_turn_id" not in columns:
                conn.execute("ALTER TABLE runs ADD COLUMN native_turn_id TEXT")
            agent_columns = {row[1] for row in conn.execute("PRAGMA table_info(agents)")}
            if "root_alias" not in agent_columns:
                conn.execute("ALTER TABLE agents ADD COLUMN root_alias TEXT")
            if "callback_token" not in agent_columns:
                conn.execute("ALTER TABLE agents ADD COLUMN callback_token TEXT")
            conn.commit()
            self._db_ready = True
        finally:
            conn.close()

    def _load_persisted_locked(self) -> None:
        self.agents = {}
        self.runs = {}
        self.queue = []
        self.running.clear()
        self.dedup = {}
        if not self.db_path.exists():
            return
        conn = sqlite3.connect(self.db_path, timeout=20)
        conn.row_factory = sqlite3.Row
        try:
            for row in conn.execute("SELECT * FROM agents ORDER BY created_at, agent_id"):
                agent_id = str(row["agent_id"])
                workspace = str(row["workspace"])
                self.agents[agent_id] = {
                    "agent_id": agent_id,
                    "caller_id": str(row["caller_id"]),
                    "workspace": workspace,
                    "root_alias": (str(row["root_alias"]) if row["root_alias"]
                                   else self._root_alias_for_workspace(workspace)),
                    "task_name": str(row["task_name"]),
                    "mode": str(row["mode"]),
                    "session_id": row["session_id"],
                    "callback_token": row["callback_token"] if "callback_token" in row.keys() else None,
                    "last_message": row["last_message"],
                    "last_message_run_id": row["last_message_run_id"],
                    "run_ids": [],
                    "created_at": float(row["created_at"]),
                    "updated_at": float(row["updated_at"]),
                }
            for row in conn.execute("SELECT * FROM runs ORDER BY seq"):
                run_id = str(row["run_id"])
                agent_id = str(row["agent_id"])
                if agent_id not in self.agents:
                    continue
                diagnostics = None
                if row["diagnostics_json"]:
                    try:
                        diagnostics = json.loads(row["diagnostics_json"])
                    except json.JSONDecodeError:
                        diagnostics = None
                run = {
                    "run_id": run_id,
                    "agent_id": agent_id,
                    "caller_id": str(row["caller_id"]),
                    "workspace": str(row["workspace"]),
                    "kind": str(row["kind"]),
                    "message": str(row["message"] or ""),
                    "mode": str(row["mode"]),
                    "state": str(row["state"]),
                    "created_at": float(row["created_at"]),
                    "started_at": row["started_at"],
                    "finished_at": row["finished_at"],
                    "started_monotonic": None,
                    "result": row["result"],
                    "error": row["error"],
                    "elapsed_ms": row["elapsed_ms"],
                    "diagnostics": diagnostics,
                    "native_turn_id": row["native_turn_id"],
                    "agent_id": agent_id,
                    "process": None,
                    "stop_reason": None,
                }
                self.runs[run_id] = run
                self.agents[agent_id]["run_ids"].append(run_id)
            for row in conn.execute("SELECT * FROM dedup"):
                key = (str(row["caller_id"]), str(row["workspace"]), str(row["request_id"]))
                try:
                    response = json.loads(row["response_json"])
                except json.JSONDecodeError:
                    response = {}
                self.dedup[key] = {
                    "fingerprint": str(row["fingerprint"]),
                    "response": response,
                    "expires_at": float(row["expires_at"]),
                }
                if isinstance(response, dict) and isinstance(response.get("run_id"), str):
                    self.dedup_by_key[key] = response["run_id"]
            existing_parent = {m["message_id"] for m in self.parent_messages}
            for row in conn.execute("SELECT * FROM parent_messages ORDER BY seq"):
                message_id = str(row["message_id"])
                if message_id in existing_parent:
                    continue
                message = {
                    "message_id": message_id,
                    "caller_id": str(row["caller_id"]),
                    "workspace": str(row["workspace"]),
                    "agent_id": str(row["agent_id"]),
                    "run_id": str(row["run_id"]),
                    "message": str(row["message"]),
                    "request_id": str(row["request_id"]),
                    "created_at": float(row["created_at"]),
                    "delivered": False,
                }
                self.parent_messages.append(message)
                self.parent_message_seq = max(self.parent_message_seq, int(row["seq"]))
                self.parent_message_dedup[f"{message['caller_id']}\0{message['agent_id']}\0{message['request_id']}"] = message
        finally:
            conn.close()

    def _persist_locked(self) -> None:
        if not self._db_ready:
            return
        try:
            conn = sqlite3.connect(self.db_path, timeout=20)
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("DELETE FROM runs")
                conn.execute("DELETE FROM agents")
                conn.execute("DELETE FROM dedup")
                for agent in self.agents.values():
                    conn.execute(
                        "INSERT INTO agents(agent_id, caller_id, workspace, task_name, mode, "
                        "session_id, root_alias, callback_token, last_message, last_message_run_id, "
                        "created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                        (agent["agent_id"], agent["caller_id"], agent["workspace"],
                         agent["task_name"], agent["mode"], agent.get("session_id"),
                         agent.get("root_alias"), agent.get("callback_token"),
                         agent.get("last_message"), agent.get("last_message_run_id"),
                         agent["created_at"], agent["updated_at"]),
                    )
                for run in self.runs.values():
                    diagnostics = run.get("diagnostics")
                    conn.execute(
                        "INSERT INTO runs(run_id, agent_id, caller_id, workspace, kind, message, "
                        "mode, state, created_at, started_at, finished_at, result, error, "
                        "elapsed_ms, diagnostics_json, native_turn_id) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (run["run_id"], run["agent_id"], run["caller_id"], run["workspace"],
                         run["kind"], run["message"], run["mode"], run["state"],
                         run["created_at"], run.get("started_at"), run.get("finished_at"),
                         run.get("result"), run.get("error"), run.get("elapsed_ms"),
                         json.dumps(diagnostics, ensure_ascii=False) if diagnostics else None,
                         run.get("native_turn_id")),
                    )
                for key, item in self.dedup.items():
                    conn.execute(
                        "INSERT INTO dedup(caller_id, workspace, request_id, fingerprint, "
                        "response_json, expires_at) VALUES(?,?,?,?,?,?)",
                        (key[0], key[1], key[2], item["fingerprint"],
                         json.dumps(item["response"], ensure_ascii=False), item["expires_at"]),
                    )
                for message in self.parent_messages:
                    conn.execute(
                        "INSERT INTO parent_messages(message_id, caller_id, workspace, agent_id, "
                        "run_id, message, request_id, created_at) VALUES(?,?,?,?,?,?,?,?)",
                        (message["message_id"], message["caller_id"], message["workspace"],
                         message["agent_id"], message["run_id"], message["message"],
                         message["request_id"], message["created_at"]),
                    )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()
        except (OSError, sqlite3.Error, TypeError, ValueError) as exc:
            self._log(f"写 agents.sqlite3 失败：{type(exc).__name__}: {exc}")

    def _reconcile_restart_locked(self) -> None:
        now = time.time()
        invalidated = 0
        self.queue = []
        for run in self.runs.values():
            previous = run["state"]
            if previous == "queued":
                self.queue.append(run["run_id"])
                continue
            if previous != "running":
                continue
            run["state"] = "failed"
            run["error"] = "宿主机执行器重启，运行轮次中断；未自动重跑"
            run["finished_at"] = now
            run["elapsed_ms"] = (max(0, int((now - float(run["started_at"])) * 1000))
                                 if run.get("started_at") else 0)
            run["diagnostics"] = {"restart_invalidated": True, "previous_state": previous}
            invalidated += 1
        self.running.clear()
        if invalidated:
            self._log(f"执行器重启：{invalidated} 个运行轮次转为失败，未自动重跑；"
                      f"{len(self.queue)} 个排队轮次保留并继续调度")

    @staticmethod
    def _native_item_text(item_json: str) -> str | None:
        try:
            item = json.loads(item_json)
        except (json.JSONDecodeError, TypeError):
            return None
        if not isinstance(item, dict):
            return None
        if isinstance(item.get("text"), str):
            return item["text"]
        parts = item.get("content")
        if isinstance(parts, list):
            texts = [str(part.get("text") or "") for part in parts if isinstance(part, dict)]
            return "".join(texts)
        return None

    @staticmethod
    def _native_state(status: str) -> str:
        if status == "inProgress":
            return "running"
        if status == "completed":
            return "completed"
        if status in ("interrupted", "cancelled"):
            return "cancelled"
        return "failed"

    @staticmethod
    def _native_run_error(turn: dict, status: str,
                          state: str) -> tuple[str | None, dict]:
        if state == "failed":
            raw = turn.get("error_json")
            readable = _extract_error_message(raw)
            message = readable or status or "未知上游错误"
            details = {"native_error": message[:2000]}
            if raw is not None:
                details["native_error_raw"] = str(raw)[:4000]
            return f"用户在 Codex 客户端手动接管的轮次失败：{message[:2000]}", details
        if state == "cancelled":
            return "用户已在 Codex 客户端结束本轮", {}
        return None, {}

    def _external_run_id(self, turn_id: str) -> str:
        base = "run_ui_" + re.sub(r"[^0-9a-f]", "", turn_id.lower())[-16:]
        existing = self.runs.get(base)
        if existing is None or existing.get("native_turn_id") == turn_id:
            return base
        return "run_ui_" + hashlib.sha1(turn_id.encode("utf-8")).hexdigest()[:16]

    def sync_native_turns_once(self) -> int:
        """同步 Codex 客户端手动接管的轮次，使其也出现在桥状态与 wait_agent 中。"""
        db_path = self.native_db_path
        if not db_path.exists():
            return 0
        with self.cv:
            targets = [
                {"agent_id": a["agent_id"], "session_id": a.get("session_id"),
                 "task_name": a["task_name"], "run_ids": set(a["run_ids"])}
                for a in self.agents.values() if a.get("session_id")
            ]
        if not targets:
            return 0
        observations = []
        try:
            conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=2)
            conn.row_factory = sqlite3.Row
            try:
                for target in targets:
                    sid = target["session_id"]
                    turns = [dict(row) for row in conn.execute(
                        "SELECT turn_id,status,started_at,completed_at,duration_ms,error_json,"
                        "rollout_ordinal FROM thread_turns WHERE thread_id=? ORDER BY rollout_ordinal",
                        (sid,))]
                    if not turns:
                        continue
                    users: dict[str, dict] = {}
                    messages: dict[str, str] = {}
                    for row in conn.execute(
                            "SELECT turn_id,item_type,item_json FROM thread_items "
                            "WHERE thread_id=? AND item_type IN ('userMessage','agentMessage') "
                            "ORDER BY rollout_ordinal", (sid,)):
                        turn_id = str(row["turn_id"])
                        if row["item_type"] == "userMessage":
                            try:
                                item = json.loads(row["item_json"])
                            except (json.JSONDecodeError, TypeError):
                                item = {}
                            users[turn_id] = item if isinstance(item, dict) else {}
                        else:
                            text = self._native_item_text(row["item_json"])
                            if text is not None:
                                messages[turn_id] = text
                    observations.append((target, turns, users, messages))
            finally:
                conn.close()
            self._native_sync_error_logged = False
        except (OSError, sqlite3.Error) as exc:
            if not self._native_sync_error_logged:
                self._log(f"同步 Codex 原生轮次失败：{type(exc).__name__}: {exc}")
                self._native_sync_error_logged = True
            return 0

        changed = 0
        now = time.time()
        with self.cv:
            for target, turns, users, messages in observations:
                agent = self.agents.get(target["agent_id"])
                if not agent or agent.get("session_id") != target["session_id"]:
                    continue
                run_ids = agent["run_ids"]
                by_native_turn: dict[str, dict] = {}
                for rid in run_ids:
                    run = self.runs.get(rid)
                    if run and run.get("native_turn_id"):
                        by_native_turn[run["native_turn_id"]] = run
                client_map: dict[str, str] = {}
                for turn_id, item in users.items():
                    client_id = item.get("clientId")
                    if client_id in target["run_ids"]:
                        client_map[str(client_id)] = turn_id
                for rid, turn_id in client_map.items():
                    run = self.runs.get(rid)
                    if run and not run.get("native_turn_id"):
                        run["native_turn_id"] = turn_id
                        by_native_turn[turn_id] = run
                        changed += 1

                for turn in turns:
                    turn_id = str(turn["turn_id"])
                    status = str(turn["status"] or "")
                    state = self._native_state(status)
                    native_error, error_details = self._native_run_error(turn, status, state)
                    run = by_native_turn.get(turn_id)
                    if run is None:
                        run_id = self._external_run_id(turn_id)
                        prompt = self._native_item_text(json.dumps(users.get(turn_id) or {})) or ""
                        prefix = f"任务：{agent['task_name']}\n\n"
                        if prompt.startswith(prefix):
                            prompt = prompt[len(prefix):]
                        run = {
                            "run_id": run_id,
                            "agent_id": agent["agent_id"],
                            "caller_id": agent["caller_id"],
                            "workspace": agent["workspace"],
                            "kind": "manual",
                            "message": prompt,
                            "mode": agent["mode"],
                            "state": state,
                            "created_at": float(turn["started_at"] or now),
                            "started_at": turn["started_at"],
                            "finished_at": turn["completed_at"],
                            "started_monotonic": None,
                            "result": messages.get(turn_id) if state == "completed" else None,
                            "error": native_error,
                            "elapsed_ms": turn["duration_ms"],
                            "diagnostics": {"external": True, "source": "codex_client",
                                            "occupied_by": "user" if state == "running" else None,
                                            **error_details},
                            "native_turn_id": turn_id,
                            "process": None,
                            "stop_reason": None,
                        }
                        self.runs[run_id] = run
                        run_ids.append(run_id)
                        by_native_turn[turn_id] = run
                        changed += 1
                    elif run.get("kind") != "manual":
                        continue
                    else:
                        if run["state"] != state:
                            run["state"] = state
                            changed += 1
                        if run.get("started_at") != turn["started_at"]:
                            run["started_at"] = turn["started_at"]
                            changed += 1
                        if run.get("finished_at") != turn["completed_at"]:
                            run["finished_at"] = turn["completed_at"]
                            changed += 1
                        if run.get("elapsed_ms") != turn["duration_ms"]:
                            run["elapsed_ms"] = turn["duration_ms"]
                            changed += 1
                        result = messages.get(turn_id) if state == "completed" else None
                        if run.get("result") != result:
                            run["result"] = result
                            changed += 1
                        if run.get("error") != native_error:
                            run["error"] = native_error
                            changed += 1
                        diagnostics = {"external": True, "source": "codex_client",
                                       "occupied_by": "user" if state == "running" else None,
                                       **error_details}
                        if run.get("diagnostics") != diagnostics:
                            run["diagnostics"] = diagnostics
                            changed += 1
                    message = messages.get(turn_id)
                    if message is not None:
                        if (agent.get("last_message") != message
                                or agent.get("last_message_run_id") != run["run_id"]):
                            agent["last_message"] = message
                            agent["last_message_run_id"] = run["run_id"]
                            agent["updated_at"] = max(agent["updated_at"],
                                                      float(turn["completed_at"] or turn["started_at"] or now))
                            changed += 1
            if changed:
                self._persist_locked()
        return changed

    # ------------------------------------------------------------------ #
    # 校验 / 状态读取
    # ------------------------------------------------------------------ #

    @staticmethod
    def _check_fields(args, action: str) -> None:
        if not isinstance(args, dict):
            raise AgentError("args 必须是对象")
        unknown = sorted(set(args) - AgentManager.ALLOWED_FIELDS[action])
        if unknown:
            raise AgentError(f"未知字段：{', '.join(unknown)}")

    @staticmethod
    def _text(value, field: str, *, max_len: int = 200) -> str:
        if not isinstance(value, str) or not value.strip():
            raise AgentError(f"{field} 必须是非空字符串")
        text = value.strip()
        if len(text) > max_len:
            raise AgentError(f"{field} 过长（最多 {max_len} 字符）")
        return text

    @staticmethod
    def _message(value) -> str:
        if not isinstance(value, str) or not value.strip():
            raise AgentError("message 必须是非空字符串")
        return value.strip()

    @staticmethod
    def _fingerprint(payload: dict) -> str:
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def _current_root_state(self) -> tuple[Path, dict[str, Path]]:
        if self._roots_provider is None:
            return self.root, self.roots
        base_root, roots = self._roots_provider()
        resolved = {str(name): Path(path).resolve() for name, path in roots.items()}
        return Path(base_root).resolve(), resolved or self.roots

    def _root_alias_for_workspace(self, workspace: str | Path) -> str:
        target = Path(workspace).resolve()
        _, roots = self._current_root_state()
        for name, root in roots.items():
            if root == target:
                return name
        return target.name

    def _resolve_root_arg(self, raw) -> tuple[str, Path]:
        base_root, roots = self._current_root_state()
        if raw is None or not str(raw).strip():
            return base_root.name, base_root
        text = str(raw).strip()
        if text in roots:
            return text, roots[text]
        candidate = Path(text).resolve()
        for name, root in roots.items():
            if candidate == root:
                return name, root
        raise AgentError(f"未知 root：{text}；可用：{', '.join(sorted(roots))}")

    def _current_run_id_locked(self, agent: dict) -> str | None:
        run_ids = agent["run_ids"]
        for rid in run_ids:
            if self.runs.get(rid, {}).get("state") == "running":
                return rid
        for rid in run_ids:
            if self.runs.get(rid, {}).get("state") == "queued":
                return rid
        return run_ids[-1] if run_ids else None

    def _queue_reason_locked(self, run: dict | None) -> str | None:
        if not run or run.get("state") != "queued":
            return None
        if any(self.runs.get(rid, {}).get("agent_id") == run["agent_id"]
               and self.runs.get(rid, {}).get("state") == "running" for rid in self.running):
            return "agent_busy"
        running_same_root = sum(
            1 for rid in self.running
            if rid in self.runs and self.runs[rid].get("workspace") == run.get("workspace"))
        if running_same_root >= self.max_concurrency:
            return "capacity"
        return None

    def _agent_view_locked(self, agent: dict) -> dict:
        run_states = [(rid, self.runs.get(rid, {}).get("state")) for rid in agent["run_ids"]]
        running = [rid for rid, state in run_states if state == "running"]
        queued = [rid for rid, state in run_states if state == "queued"]
        if running:
            state = "running"
            current = running[0]
            pending = len(queued)
        elif queued:
            state = "queued"
            current = queued[0]
            pending = max(0, len(queued) - 1)
        elif run_states:
            current, state = run_states[-1]
            pending = 0
        else:
            current, state, pending = None, "idle", 0
        current_run = self.runs.get(current) if current else None
        current_kind = current_run.get("kind") if current_run else None
        is_manual_running = bool(current_run and current_kind == "manual" and state == "running")
        return {
            "agent_id": agent["agent_id"],
            "caller_id": agent["caller_id"],
            "workspace": agent["workspace"],
            "task_name": agent["task_name"],
            "mode": agent["mode"],
            "root": agent.get("root_alias") or self._root_alias_for_workspace(agent["workspace"]),
            "current_run_id": current,
            "current_run_kind": current_kind,
            "state": state,
            "occupied_by": "user" if is_manual_running else None,
            "external": bool(((current_run or {}).get("diagnostics") or {}).get("external")),
            "pending_messages": pending,
            "queue_reason": self._queue_reason_locked(self.runs.get(current) if current else None),
            "latest_message": agent.get("last_message"),
            "latest_message_run_id": agent.get("last_message_run_id"),
            "unread_parent_messages": sum(
                1 for m in self.parent_messages
                if m.get("agent_id") == agent["agent_id"] and not m.get("delivered")),
            "created_at": agent["created_at"],
            "updated_at": agent["updated_at"],
        }

    def _run_view_locked(self, run: dict, *, include_owner: bool = False) -> dict:
        out = {
            "agent_id": run["agent_id"],
            "run_id": run["run_id"],
            "run_kind": run["kind"],
            "state": run["state"],
            "result": deepcopy(run.get("result")),
            "error": run.get("error"),
            "elapsed_ms": run.get("elapsed_ms"),
            "started_at": run.get("started_at"),
            "finished_at": run.get("finished_at"),
            "queue_reason": self._queue_reason_locked(run),
        }
        pending = [m for m in self.parent_messages
                   if m.get("run_id") == run["run_id"] and not m.get("delivered")]
        if pending:
            out["parent_messages"] = [deepcopy(m) for m in pending]
        if include_owner:
            out["caller_id"] = run["caller_id"]
            out["workspace"] = run["workspace"]
        if run.get("diagnostics"):
            out["diagnostics"] = deepcopy(run["diagnostics"])
        return out

    def _build_snapshot_locked(self) -> dict:
        agents = [self._agent_view_locked(a) for a in sorted(
            self.agents.values(), key=lambda item: (item["created_at"], item["agent_id"]))]
        runs = {rid: self._run_view_locked(run, include_owner=True)
                for rid, run in self.runs.items()}
        return {
            "version": 2,
            "instance": self.instance,
            "pid": os.getpid(),
            "generated_at": time.time(),
            "workspace": self.workspace,
            "max_concurrency": self.max_concurrency,
            "agents": agents,
            "runs": runs,
        }

    def snapshot(self) -> dict:
        with self.cv:
            return deepcopy(self._build_snapshot_locked())

    def plugin_snapshot(self) -> dict:
        """Compact state snapshot consumed by the dsh plugin's session mirror."""
        with self.cv:
            agents = []
            for agent in sorted(self.agents.values(),
                                key=lambda item: (item["created_at"], item["agent_id"])):
                view = self._agent_view_locked(agent)
                view["session_id"] = agent.get("session_id")
                agents.append(view)
            runs: dict[str, dict] = {}
            for run_id, run in self.runs.items():
                item = {
                    "agent_id": run["agent_id"],
                    "run_id": run_id,
                    "kind": run["kind"],
                    "state": run["state"],
                    "created_at": run.get("created_at"),
                    "started_at": run.get("started_at"),
                    "finished_at": run.get("finished_at"),
                    "error": (str(run.get("error"))[:2000] if run.get("error") else None),
                }
                result = run.get("result")
                if result is not None:
                    text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
                    item["result"] = text[:4000]
                runs[run_id] = item
            return {
                "version": 1,
                "instance": self.instance,
                "pid": os.getpid(),
                "generated_at": time.time(),
                "agents": agents,
                "runs": runs,
            }

    def _prune_locked(self) -> bool:
        now = time.time()
        removed = False
        for agent_id, agent in list(self.agents.items()):
            states = [self.runs.get(rid, {}).get("state") for rid in agent["run_ids"]]
            if any(state in ACTIVE_RUN_STATES for state in states):
                continue
            finished = [float(self.runs[rid].get("finished_at") or 0)
                        for rid in agent["run_ids"] if rid in self.runs]
            if finished and now - max(finished) >= self.result_ttl:
                for rid in agent["run_ids"]:
                    self.runs.pop(rid, None)
                self.agents.pop(agent_id, None)
                removed = True
        self.queue = [rid for rid in self.queue
                      if rid in self.runs and self.runs[rid].get("state") == "queued"]
        for key, item in list(self.dedup.items()):
            if float(item.get("expires_at") or 0) < now:
                self.dedup.pop(key, None)
                removed = True
        for message in list(self.parent_messages):
            if message.get("delivered") and now - float(message.get("created_at") or 0) >= self.result_ttl:
                self.parent_messages.remove(message)
                removed = True
        return removed

    # ------------------------------------------------------------------ #
    # 去重与建任务
    # ------------------------------------------------------------------ #

    def _replay_dedup_locked(self, key: tuple[str, str, str], fp: str) -> dict | None:
        entry = self.dedup.get(key)
        if not entry:
            return None
        if entry["fingerprint"] != fp:
            raise AgentConflict("request_id 冲突：相同 request_id 已用于不同内容")
        response = deepcopy(entry["response"])
        run_id = response.get("run_id")
        if run_id and run_id in self.runs:
            response["state"] = self.runs[run_id]["state"]
            if "queued" in response:
                response["queued"] = response["state"] == "queued"
        response["deduplicated"] = True
        return response

    def _remember_dedup_locked(self, key: tuple[str, str, str], fp: str, response: dict) -> None:
        self.dedup[key] = {"fingerprint": fp, "response": deepcopy(response),
                           "expires_at": time.time() + self.dedup_ttl}
        if isinstance(response.get("run_id"), str):
            self.dedup_by_key[key] = response["run_id"]

    def _callback_messages_for_agent_locked(self, agent_id: str) -> list[dict]:
        return [m for m in self.parent_messages if m.get("agent_id") == agent_id
                and not m.get("delivered")]

    def _deliver_parent_messages_locked(self, caller: str, agent_id: str,
                                        run_id: str, message: str,
                                        request_id: str) -> dict:
        """子代理回调：只写入已绑定的父对话与 agent，不创建新的子代理轮次。"""
        agent_id = self._text(agent_id, "agent_id", max_len=100)
        run_id = self._text(run_id, "run_id", max_len=100)
        message = self._message(message)
        request_id = self._text(request_id, "request_id", max_len=200)
        agent = self._get_agent_locked(caller, agent_id)
        if not any(rid == run_id and self.runs.get(rid, {}).get("state") in ACTIVE_RUN_STATES
                   for rid in agent["run_ids"]):
            raise AgentError("回调 run_id 不存在或该子代理现在没有活动轮次")
        dedup_key = f"{caller}\0{agent_id}\0{request_id}"
        if dedup_key in self.parent_message_dedup:
            existing = self.parent_message_dedup[dedup_key]
            if existing["run_id"] != run_id or existing["message"] != message:
                raise AgentConflict("request_id 冲突：相同回调 request_id 已用于不同内容")
            return {"message_id": existing["message_id"], "queued": False,
                    "deduplicated": True, "to_conversation": caller}
        self.parent_message_seq += 1
        record = {
            "message_id": f"msg_{uuid.uuid4().hex[:16]}",
            "seq": self.parent_message_seq,
            "caller_id": caller,
            "workspace": agent["workspace"],
            "agent_id": agent_id,
            "task_name": agent["task_name"],
            "run_id": run_id,
            "message": message,
            "request_id": request_id,
            "created_at": time.time(),
            "delivered": False,
        }
        self.parent_messages.append(record)
        self.parent_message_dedup[dedup_key] = record
        return {"message_id": record["message_id"], "queued": True, "deduplicated": False,
                "to_conversation": caller}

    def _list_parent_messages_locked(self, caller: str, args: dict) -> dict:
        after_id = args.get("after_id")
        try:
            after_seq = int(after_id) if after_id not in (None, "") else 0
        except (TypeError, ValueError):
            raise AgentError("after_id 必须是消息序号")
        try:
            limit = max(1, min(int(args.get("limit") or 50), 200))
        except (TypeError, ValueError):
            raise AgentError("limit 必须是整数")
        candidates = [m for m in self.parent_messages
                      if m.get("caller_id") == caller and int(m.get("seq") or 0) > after_seq]
        rows = []
        changed = False
        for message in candidates[:limit]:
            rows.append(deepcopy(message))
            if not message.get("delivered"):
                message["delivered"] = True
                changed = True
        if changed:
            self._persist_locked()
        return {"messages": rows, "total_matching": len(rows), "has_more": len(candidates) > limit}

    def _ack_parent_messages_locked(self, caller: str, message_ids: list[str]) -> None:
        wanted = set(message_ids)
        for message in self.parent_messages:
            if message.get("caller_id") == caller and message.get("message_id") in wanted:
                message["delivered"] = True

    def _get_agent_locked(self, caller_id: str, agent_id: str) -> dict:
        agent = self.agents.get(agent_id)
        if not agent or agent["caller_id"] != caller_id:
            raise AgentError("agent_id 不存在、已过期或不属于当前调用方")
        return agent

    def _new_run_locked(self, agent: dict, kind: str, message: str) -> dict:
        now = time.time()
        run_id = "run_" + uuid.uuid4().hex[:16]
        run = {
            "run_id": run_id,
            "agent_id": agent["agent_id"],
            "caller_id": agent["caller_id"],
            "workspace": agent["workspace"],
            "kind": kind,
            "message": message,
            "mode": agent["mode"],
            "state": "queued",
            "created_at": now,
            "started_at": None,
            "finished_at": None,
            "started_monotonic": None,
            "result": None,
            "error": None,
            "elapsed_ms": None,
            "diagnostics": None,
            "native_turn_id": None,
            "process": None,
            "stop_reason": None,
        }
        self.runs[run_id] = run
        self.queue.append(run_id)
        agent["run_ids"].append(run_id)
        agent["updated_at"] = now
        return run

    def _finish_unstarted_locked(self, run: dict, state: str, error: str) -> None:
        run["state"] = state
        run["result"] = None
        run["error"] = error
        run["finished_at"] = time.time()
        run["elapsed_ms"] = 0
        run["process"] = None

    def _reserve_runs_locked(self) -> list[str]:
        """短临界区：只改状态和占槽，Codex 进程由锁外的线程启动。"""
        if self.shutting_down:
            return []
        running_agents = {self.runs[rid]["agent_id"] for rid in self.running if rid in self.runs}
        reserved: list[str] = []
        running_by_root: dict[str, int] = {}
        for rid in self.running:
            run = self.runs.get(rid)
            if run:
                workspace = str(run["workspace"])
                running_by_root[workspace] = running_by_root.get(workspace, 0) + 1
        while True:
            chosen_index = None
            chosen_run = None
            removed_invalid = False
            for index, rid in enumerate(self.queue):
                candidate = self.runs.get(rid)
                if not candidate or candidate["state"] != "queued":
                    continue
                if candidate["agent_id"] in running_agents:
                    continue
                workspace = str(candidate["workspace"])
                if running_by_root.get(workspace, 0) >= self.max_concurrency:
                    continue
                agent = self.agents.get(candidate["agent_id"])
                if candidate["kind"] != "spawn" and not (agent and agent.get("session_id")):
                    self._finish_unstarted_locked(
                        candidate, "failed", "没有可恢复的 Codex 会话，拒绝自动新建会话")
                    self.queue.pop(index)
                    removed_invalid = True
                    break
                chosen_index, chosen_run = index, candidate
                break
            if chosen_index is None:
                if removed_invalid:
                    continue
                break
            assert chosen_run is not None
            self.queue.pop(chosen_index)
            chosen_run["state"] = "running"
            chosen_run["started_at"] = time.time()
            chosen_run["started_monotonic"] = time.monotonic()
            self.running.add(chosen_run["run_id"])
            running_agents.add(chosen_run["agent_id"])
            workspace = str(chosen_run["workspace"])
            running_by_root[workspace] = running_by_root.get(workspace, 0) + 1
            reserved.append(chosen_run["run_id"])
        return reserved

    def _launch_reserved(self, run_ids: list[str]) -> None:
        for run_id in run_ids:
            thread = threading.Thread(target=self._worker_main, args=(run_id,),
                                      name=f"codex-agent-{run_id[-6:]}", daemon=True)
            with self.cv:
                self.worker_threads.add(thread)
            thread.start()

    # ------------------------------------------------------------------ #
    # 对外控制动作
    # ------------------------------------------------------------------ #

    def handle_action(self, action: str, caller_id: str, args: dict) -> dict:
        if not isinstance(caller_id, str) or not caller_id.strip():
            raise AgentError("缺少调用方身份")
        caller = caller_id.strip()
        if action not in self.ALLOWED_FIELDS:
            raise AgentError(f"未知 agent 动作：{action}")
        self._check_fields(args, action)
        if action in {"list_agents", "get_runs", "send_message", "followup_task", "interrupt_agent",
                      "parent_message", "list_parent_messages", "ack_parent_messages"}:
            self.sync_native_turns_once()
        if action == "spawn_agent":
            return self._spawn(caller, args)
        if action == "send_message":
            return self._enqueue_message(caller, args, followup=False)
        if action == "followup_task":
            return self._enqueue_message(caller, args, followup=True)
        if action == "interrupt_agent":
            return self._interrupt(caller, args)
        if action == "list_agents":
            with self.cv:
                if self._prune_locked():
                    self._persist_locked()
                return {"agents": [self._agent_view_locked(a) for a in self.agents.values()
                                   if a["caller_id"] == caller]}
        if action == "get_runs":
            return self._get_runs(caller, args)
        if action == "parent_message":
            with self.cv:
                result = self._deliver_parent_messages_locked(
                    caller, args.get("agent_id"), args.get("run_id"),
                    args.get("message"), args.get("request_id"))
                self._persist_locked()
                self.cv.notify_all()
            return result
        if action == "list_parent_messages":
            with self.cv:
                return self._list_parent_messages_locked(caller, args)
        if action == "ack_parent_messages":
            ids = args.get("message_ids")
            if not isinstance(ids, list) or not all(isinstance(item, str) and item for item in ids):
                raise AgentError("message_ids 必须是字符串数组")
            with self.cv:
                self._ack_parent_messages_locked(caller, ids)
                self._persist_locked()
            return {"acknowledged": len(ids)}
        raise AgentError(f"未知 agent 动作：{action}")

    def _get_runs(self, caller: str, args: dict) -> dict:
        run_ids = args.get("run_ids")
        if not isinstance(run_ids, list) or not all(isinstance(rid, str) and rid for rid in run_ids):
            raise AgentError("run_ids 必须是字符串数组")
        with self.cv:
            if self._prune_locked():
                self._persist_locked()
            runs: dict[str, dict] = {}
            invalid: list[str] = []
            for run_id in run_ids:
                run = self.runs.get(run_id)
                if not run or run["caller_id"] != caller:
                    invalid.append(run_id)
                else:
                    runs[run_id] = self._run_view_locked(run, include_owner=True)
            return {"runs": runs, "invalid": invalid}

    def _spawn(self, caller: str, args: dict) -> dict:
        task_name = self._text(args.get("task_name"), "task_name", max_len=100)
        message = self._message(args.get("message"))
        request_id = self._text(args.get("request_id"), "request_id", max_len=200)
        raw_mode = args.get("mode") if "mode" in args and args.get("mode") is not None else "read-only"
        if not isinstance(raw_mode, str) or raw_mode not in self.MODES:
            raise AgentError("mode 只支持 read-only / workspace-write")
        mode = raw_mode
        root_name, root_path = self._resolve_root_arg(args.get("root"))
        # write_paths 仅为旧客户端兼容输入，接收后丢弃。
        fp = self._fingerprint({"action": "spawn_agent", "task_name": task_name,
                                "message": message, "mode": mode})
        key = (caller, str(root_path), request_id)
        launch_ids: list[str] = []
        with self.cv:
            self._prune_locked()
            replay = self._replay_dedup_locked(key, fp)
            if replay is not None:
                return replay
            now = time.time()
            agent_id = "ag_" + uuid.uuid4().hex[:16]
            agent = {
                "agent_id": agent_id,
                "caller_id": caller,
                "workspace": str(root_path),
                "root_alias": root_name,
                "task_name": task_name,
                "mode": mode,
                "session_id": None,
                "callback_token": secrets.token_urlsafe(24),
                "last_message": None,
                "last_message_run_id": None,
                "run_ids": [],
                "created_at": now,
                "updated_at": now,
            }
            self.agents[agent_id] = agent
            run = self._new_run_locked(agent, "spawn", message)
            launch_ids = self._reserve_runs_locked()
            response = {"agent_id": agent_id, "run_id": run["run_id"], "state": run["state"]}
            self._remember_dedup_locked(key, fp, response)
            self._persist_locked()
        self._launch_reserved(launch_ids)
        self._log(f"agent spawn {response['agent_id']} {response['run_id']} {mode} {task_name}")
        return response

    def _enqueue_message(self, caller: str, args: dict, *, followup: bool) -> dict:
        agent_id = self._text(args.get("agent_id"), "agent_id", max_len=100)
        message = self._message(args.get("message"))
        request_id = self._text(args.get("request_id"), "request_id", max_len=200)
        action = "followup_task" if followup else "send_message"
        fp = self._fingerprint({"action": action, "agent_id": agent_id, "message": message})
        key = (caller, self.workspace, request_id)
        launch_ids: list[str] = []
        with self.cv:
            self._prune_locked()
            replay = self._replay_dedup_locked(key, fp)
            if replay is not None:
                return replay
            agent = self._get_agent_locked(caller, agent_id)
            manual = next((self.runs[rid] for rid in agent["run_ids"]
                           if self.runs.get(rid, {}).get("kind") == "manual"
                           and self.runs.get(rid, {}).get("state") == "running"), None)
            if manual:
                raise AgentError(
                    f"用户已在 Codex 客户端手动接管该子代理，当前处于手动占用状态"
                    f"（run_id={manual['run_id']}）。本次消息未发送；请等待该手动轮次完成后再 "
                    f"followup_task，或先在客户端结束该轮后再发送。")
            active = any(self.runs.get(rid, {}).get("state") in ACTIVE_RUN_STATES
                         for rid in agent["run_ids"])
            if not followup:
                if not active:
                    if not agent.get("session_id"):
                        raise AgentError("该代理没有可恢复会话，不能 send_message；请用 spawn_agent 新建任务")
                    raise AgentError("该代理当前空闲，请用 followup_task 继续追问")
            elif not active and not agent.get("session_id"):
                raise AgentError("该代理没有可恢复会话，不能 followup_task；请用 spawn_agent 新建任务")
            run = self._new_run_locked(agent, "followup" if followup else "message", message)
            launch_ids = self._reserve_runs_locked()
            view = self._agent_view_locked(agent)
            response = {
                "agent_id": agent_id,
                "run_id": run["run_id"],
                "state": run["state"],
                "queued": run["state"] == "queued",
                "pending_messages": view["pending_messages"],
            }
            self._remember_dedup_locked(key, fp, response)
            self._persist_locked()
        self._launch_reserved(launch_ids)
        self._log(f"agent {action} {agent_id} {response['run_id']} {response['state']}")
        return response

    def _interrupt(self, caller: str, args: dict) -> dict:
        agent_id = self._text(args.get("agent_id"), "agent_id", max_len=100)
        run_id = self._text(args.get("run_id"), "run_id", max_len=100)
        launch_ids: list[str] = []
        response: dict | None = None
        with self.cv:
            agent = self._get_agent_locked(caller, agent_id)
            run = self.runs.get(run_id)
            if not run or run["agent_id"] != agent_id or run["caller_id"] != caller:
                raise AgentError("run_id 不存在、已过期或不属于该 agent")
            if run.get("kind") == "manual" and run.get("state") == "running":
                raise AgentError(
                    f"该轮由用户在 Codex 客户端手动接管（run_id={run_id}），桥不能强制中断；"
                    f"请在客户端结束该轮后再操作。")
            old_state = run["state"]
            affected: list[str] = []
            if old_state in TERMINAL_RUN_STATES:
                view = self._agent_view_locked(agent)
                response = {
                    "agent_id": agent_id,
                    "run_id": run_id,
                    "old_state": old_state,
                    "latest_state": old_state,
                    "latest_run_id": view["current_run_id"],
                    "latest_agent_state": view["state"],
                    "affected_run_ids": [],
                }
            else:
                run_ids = agent["run_ids"]
                target_index = run_ids.index(run_id)
                if old_state == "queued":
                    to_cancel = [rid for rid in run_ids[target_index:]
                                 if self.runs.get(rid, {}).get("state") == "queued"]
                    self._cancel_queued_locked(to_cancel, "已由 interrupt_agent 取消")
                    affected.extend(to_cancel)
                    launch_ids = self._reserve_runs_locked()
                else:
                    affected.append(run_id)
                    pending = [rid for rid in run_ids
                               if self.runs.get(rid, {}).get("state") == "queued"]
                    self._cancel_queued_locked(pending, "已由 interrupt_agent 撤销的待发送跟进")
                    affected.extend(pending)
                    if run.get("stop_reason") is None:
                        run["stop_reason"] = "cancelled"
                    self.cv.notify_all()
                    deadline = time.monotonic() + AGENT_CANCEL_WAIT_SECONDS
                    while run["state"] == "running":
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise AgentError("取消已请求，但 Codex 进程尚未确认退出；名额未释放")
                        self.cv.wait(timeout=min(0.25, remaining))
                view = self._agent_view_locked(agent)
                response = {
                    "agent_id": agent_id,
                    "run_id": run_id,
                    "old_state": old_state,
                    "latest_state": run["state"],
                    "latest_run_id": view["current_run_id"],
                    "latest_agent_state": view["state"],
                    "affected_run_ids": affected,
                }
            self._persist_locked()
        self._launch_reserved(launch_ids)
        assert response is not None
        self._log(f"agent interrupt {agent_id} {run_id} -> {response['latest_state']}")
        return response

    def _cancel_queued_locked(self, run_ids: list[str], error: str) -> None:
        if not run_ids:
            return
        cancel_set = set(run_ids)
        for rid in run_ids:
            run = self.runs.get(rid)
            if run and run["state"] == "queued":
                self._finish_unstarted_locked(run, "cancelled", error)
                agent = self.agents.get(run["agent_id"])
                if agent:
                    agent["updated_at"] = time.time()
        self.queue = [rid for rid in self.queue if rid not in cancel_set]

    # ------------------------------------------------------------------ #
    # Codex 原生 app-server 执行
    # ------------------------------------------------------------------ #

    def _codex_server_command(self, agent: dict | None = None,
                              callback_url: str = "") -> list[str]:
        prefix = list(self.codex_cmd) if self.codex_cmd else _resolve_codex_cmd()
        command = [*prefix, "app-server", "-c", "agents.enabled=false"]
        # 子代理只执行获派任务：不递归派发，也不启动与任务无关的用户 MCP。
        config_home = Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex"))
        try:
            config = tomllib.loads((config_home / "config.toml").read_text(encoding="utf-8"))
            servers = config.get("mcp_servers") or {}
            for name in ("context7", "playwright"):
                if name in servers:
                    command.extend(["-c", f"mcp_servers.{name}.enabled=false"])
        except (OSError, tomllib.TOMLDecodeError, AttributeError):
            pass
        active_url = (callback_url or self.callback_url or
                      (f"http://127.0.0.1:{AGENT_CALLBACK_PORT}/agent-callback"
                       if AGENT_CALLBACK_PORT else ""))
        if agent and active_url:
            # 子代理只拿到绑定自身 run 的父子消息通道，不能看到其他子代理队列。
            command.extend([
                "-c", f'mcp_servers.code_mcp_callback.url="{active_url}"',
                "-c", "mcp_servers.code_mcp_callback.required=true",
                "-c", f"mcp_servers.code_mcp_callback.env_http_headers={{X-Agent-Callback=\"CODE_MCP_AGENT_CALLBACK_TOKEN\"}}",
            ])
        command.append("--stdio")
        return command

    def start_callback_server(self) -> None:
        if not AGENT_CALLBACK_PORT and not AGENT_CALLBACK_PUBLIC_BASE:
            return
        server = None
        if AGENT_CALLBACK_PORT:
            server = _AgentCallbackServer((AGENT_CALLBACK_BIND, AGENT_CALLBACK_PORT), self)
            port = int(server.server_address[1])
        else:
            port = 0
        base = AGENT_CALLBACK_PUBLIC_BASE or f"http://127.0.0.1:{port}"
        self.callback_url = base + "/agent-callback"
        if server is not None:
            self.callback_server = server
            threading.Thread(target=server.serve_forever,
                             name="agent-callback-http", daemon=True).start()

    @staticmethod
    def _prompt_with_callback_instructions(agent: dict) -> str:
        return (f"任务：{agent['task_name']}\n\n"
                "桥已为你的会话注入 MCP 工具 notify_parent(message)。收到任务后先调用一次 "
                "notify_parent 回报开始状态；运行中遇到关键节点即时调用；结束前用同一次调用 "
                "回报最终结果。返回成功只表示已写入父对话邮箱。不要等待父代理回复。\n\n")

    @staticmethod
    def _codex_env() -> dict[str, str]:
        """独立 Codex 进程不继承桌面客户端的 Windows 沙箱身份变量。"""
        env = os.environ.copy()
        for key in list(env):
            if key.startswith("CODEX_") and key != "CODEX_HOME":
                env.pop(key, None)
        return env

    def _codex_env_for_agent(self, agent: dict) -> dict[str, str]:
        env = self._codex_env()
        env["CODE_MCP_AGENT_CALLBACK_TOKEN"] = str(agent.get("callback_token") or "")
        return env

    @staticmethod
    def _kill_process_tree(proc: subprocess.Popen) -> None:
        if proc is None or proc.poll() is not None:
            return
        try:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
        except (OSError, ValueError):
            pass
        if os.name == "nt":
            try:
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=3,
                               creationflags=CREATE_NO_WINDOW)
            except (OSError, subprocess.TimeoutExpired):
                pass
            try:
                proc.kill()
                proc.wait(timeout=3)
            except (OSError, subprocess.TimeoutExpired):
                pass
        else:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            except (OSError, ProcessLookupError):
                pass
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                except (OSError, ProcessLookupError):
                    pass

    def _wait_process_exit(self, proc: subprocess.Popen) -> None:
        if proc.poll() is not None:
            return
        self._kill_process_tree(proc)
        try:
            proc.wait(timeout=5)
            return
        except subprocess.TimeoutExpired:
            pass
        proc.wait()

    @staticmethod
    def _new_capture() -> dict:
        return {
            "session_id": None,
            "thread_id": None,
            "turn_id": None,
            "turn_status": None,
            "turn_error": None,
            "final_text": None,
            "turn_completed": False,
            "parse_errors": [],
            "fatal_events": [],
            "item_errors": [],
            "stderr_tail": "",
        }

    @staticmethod
    def _close_process_streams(proc: subprocess.Popen | None) -> None:
        if proc is None:
            return
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            try:
                if stream is not None and not stream.closed:
                    stream.close()
            except (OSError, ValueError):
                pass

    @staticmethod
    def _capture_outcome(run: dict, agent: dict,
                         capture: dict) -> tuple[str, str | None, str | None]:
        sid = capture.get("session_id")
        session_error = None
        if sid and agent.get("session_id") and agent.get("session_id") != sid:
            session_error = "Codex 原生会话 ID 不一致"
        reason = run.get("stop_reason")
        parse_errors = capture.get("parse_errors") or []
        fatal_events = capture.get("fatal_events") or []
        turn_status = capture.get("turn_status")
        state, result, error = "completed", capture.get("final_text"), None
        if reason == "cancelled":
            state, result, error = "cancelled", None, "已由 interrupt_agent 取消"
        elif reason == "shutdown":
            state, result, error = "cancelled", None, "宿主机执行器退出，任务已中止"
        elif parse_errors:
            state, result, error = "failed", None, f"Codex app-server JSON 解析失败：{parse_errors[0]}"
        elif session_error:
            state, result, error = "failed", None, session_error
        elif turn_status == "failed" or (fatal_events and turn_status != "completed"):
            message = _extract_error_message(capture.get("turn_error"))
            if not message and fatal_events:
                message = str(fatal_events[-1])
            state, result, error = "failed", None, f"Codex 执行失败：{(message or 'Codex turn failed')[:1000]}"
        elif turn_status == "interrupted":
            state, result, error = "failed", None, "Codex turn 被意外中断"
        elif not sid:
            state, result, error = "failed", None, "Codex 未返回原生会话 ID"
        elif not capture.get("turn_completed"):
            state, result, error = "failed", None, "Codex 未返回 turn/completed"
        elif result is None:
            state, result, error = "failed", None, "Codex 未返回最终 agentMessage"
        return state, result, error

    @staticmethod
    def _is_retryable_capture(capture: dict, error: str | None) -> bool:
        if capture.get("parse_errors") or capture.get("turn_status") == "interrupted":
            return False
        parts = [error or ""]
        if capture.get("turn_error") is not None:
            try:
                parts.append(json.dumps(capture["turn_error"], ensure_ascii=False, default=str))
            except (TypeError, ValueError):
                parts.append(str(capture["turn_error"]))
        parts.extend(str(item) for item in (capture.get("fatal_events") or []))
        parts.extend(str(item) for item in (capture.get("item_errors") or []))
        parts.append(str(capture.get("stderr_tail") or ""))
        raw = "\n".join(parts)
        if _PERMANENT_UPSTREAM_RE.search(raw):
            return False
        return bool(_TRANSIENT_UPSTREAM_RE.search(raw))

    def _retry_delay_seconds(self, failed_attempt: int) -> float:
        if self.retry_backoff_seconds <= 0:
            return 0.0
        exponent = max(0, failed_attempt - 1)
        return min(self.retry_max_backoff_seconds,
                   self.retry_backoff_seconds * (2 ** exponent))

    def _run_app_server_attempt(self, agent: dict, run: dict,
                                attempt: int) -> tuple[dict, int | None]:
        capture = self._new_capture()
        port = getattr(self, "_callback_runtime_port", 0)
        callback_url = (getattr(self, "callback_url", "") or
                        (f"http://127.0.0.1:{port}/agent-callback" if port else ""))
        cmd = self._codex_server_command(agent, callback_url)
        kwargs = {"cwd": str(Path(run["workspace"])), "stdin": subprocess.PIPE,
                  "stdout": subprocess.PIPE, "stderr": subprocess.PIPE, "text": True,
                  "encoding": "utf-8", "errors": "replace", "bufsize": 1,
                  "env": self._codex_env_for_agent(agent)}
        if os.name == "nt":
            kwargs["creationflags"] = CREATE_NO_WINDOW | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            kwargs["start_new_session"] = True
        proc = subprocess.Popen(cmd, **kwargs)
        with self.cv:
            run["process"] = proc
            if run.get("stop_reason") is None and self.shutting_down:
                run["stop_reason"] = "shutdown"
        try:
            self._drive_app_server(proc, agent, run, capture, attempt)
        except Exception as exc:
            capture["fatal_events"].append(f"{type(exc).__name__}: {exc}")
            capture["fatal_events"] = capture["fatal_events"][-3:]
        finally:
            if proc.poll() is None:
                self._kill_process_tree(proc)
            self._wait_process_exit(proc)
            rc = proc.poll()
            with self.cv:
                run["process"] = None
            self._close_process_streams(proc)
        return capture, rc

    def _worker_main(self, run_id: str) -> None:
        launch_ids: list[str] = []
        run = None
        agent = None
        capture = self._new_capture()
        try:
            with self.cv:
                run = self.runs.get(run_id)
                if not run or run["state"] != "running":
                    run = None
                else:
                    agent = self.agents[run["agent_id"]]
                    if run.get("stop_reason") is not None or self.shutting_down:
                        if run.get("stop_reason") is None:
                            run["stop_reason"] = "shutdown"
                        launch_ids = self._finalize_running_locked(
                            run, agent, None, capture)
                        run = None
            if run is not None:
                attempt = 1
                while True:
                    with self.cv:
                        if run["state"] != "running":
                            break
                        if run.get("stop_reason") is None and self.shutting_down:
                            run["stop_reason"] = "shutdown"
                        if run.get("stop_reason") is not None:
                            launch_ids = self._finalize_running_locked(
                                run, agent, None, capture)
                            break
                        if attempt == 1:
                            callback_events: queue.Queue = queue.Queue()
                            run["callback_events"] = callback_events
                        if attempt > 1:
                            diagnostics = run.get("diagnostics")
                            if isinstance(diagnostics, dict) and isinstance(
                                    diagnostics.get("retry"), dict):
                                diagnostics["retry"].update({
                                    "attempt": attempt,
                                    "waiting": False,
                                    "next_delay_ms": None,
                                    "next_retry_at": None,
                                })
                                run["diagnostics"] = diagnostics
                                self._persist_locked()
                    capture, rc = self._run_app_server_attempt(agent, run, attempt)
                    retry_delay: float | None = None
                    retry_error: str | None = None
                    with self.cv:
                        if run["state"] != "running":
                            break
                        if run.get("stop_reason") is None and self.shutting_down:
                            run["stop_reason"] = "shutdown"
                        if run.get("stop_reason") is not None:
                            launch_ids = self._finalize_running_locked(
                                run, agent, rc, capture)
                            break
                        state, _result, error = self._capture_outcome(run, agent, capture)
                        can_retry = (
                            state == "failed"
                            and attempt < self.retry_max_attempts
                            and self._is_retryable_capture(capture, error)
                        )
                        diagnostics = run.get("diagnostics")
                        diagnostics = dict(diagnostics) if isinstance(diagnostics, dict) else {}
                        if can_retry:
                            now = time.time()
                            delay = self._retry_delay_seconds(attempt)
                            retry = dict(diagnostics.get("retry") or {})
                            retry.update({
                                "attempt": attempt,
                                "max_attempts": self.retry_max_attempts,
                                "retry_count": attempt,
                                "last_error": (error or "未知上游错误")[:2000],
                                "waiting": True,
                                "recovered": False,
                                "next_delay_ms": int(delay * 1000),
                                "next_retry_at": now + delay,
                            })
                            history = list(diagnostics.get("retry_history") or [])
                            history.append({"attempt": attempt,
                                            "error": (error or "")[:1000], "at": now})
                            diagnostics["retry"] = retry
                            diagnostics["retry_history"] = history[-max(1, self.retry_max_attempts):]
                            run["diagnostics"] = diagnostics
                            run["error"] = None
                            agent["updated_at"] = now
                            retry_delay, retry_error = delay, error
                            self._persist_locked()
                            self.cv.notify_all()
                        else:
                            if isinstance(diagnostics.get("retry"), dict):
                                retry = dict(diagnostics["retry"])
                                retry.update({
                                    "attempt": attempt,
                                    "max_attempts": self.retry_max_attempts,
                                    "waiting": False,
                                    "recovered": state == "completed",
                                    "last_error": (retry.get("last_error") if state == "completed" else error),
                                    "next_delay_ms": None,
                                    "next_retry_at": None,
                                })
                                diagnostics["retry"] = retry
                                run["diagnostics"] = diagnostics
                            launch_ids = self._finalize_running_locked(
                                run, agent, rc, capture)
                            break
                    if retry_delay is None:
                        break
                    self._log(
                        f"agent run {run_id} transient failure attempt={attempt}/{self.retry_max_attempts}; "
                        f"retry in {retry_delay:.2f}s: {retry_error}")
                    deadline = time.monotonic() + retry_delay
                    stopped = False
                    with self.cv:
                        while True:
                            if run["state"] != "running":
                                stopped = True
                                break
                            if run.get("stop_reason") is None and self.shutting_down:
                                run["stop_reason"] = "shutdown"
                            if run.get("stop_reason") is not None:
                                launch_ids = self._finalize_running_locked(
                                    run, agent, None, capture)
                                stopped = True
                                break
                            remaining = deadline - time.monotonic()
                            if remaining <= 0:
                                break
                            self.cv.wait(timeout=min(0.25, remaining))
                    if stopped:
                        break
                    attempt += 1
        except Exception as exc:
            with self.cv:
                pending_run = self.runs.get(run_id)
                proc = pending_run.get("process") if pending_run else None
            if proc is not None and proc.poll() is None:
                self._kill_process_tree(proc)
            if proc is not None:
                self._wait_process_exit(proc)
                self._close_process_streams(proc)
            with self.cv:
                run = self.runs.get(run_id)
                if run and run["state"] == "running":
                    run["process"] = None
                    agent = self.agents[run["agent_id"]]
                    capture["fatal_events"].append(f"{type(exc).__name__}: {exc}")
                    launch_ids = self._finalize_running_locked(
                        run, agent, proc.poll() if proc else None, capture)
        finally:
            with self.cv:
                if run is not None:
                    run.pop("callback_events", None)
                self.worker_threads.discard(threading.current_thread())
            self._launch_reserved(launch_ids)

    def _drive_app_server(self, proc: subprocess.Popen, agent: dict, run: dict,
                          capture: dict, attempt: int = 1) -> None:
        assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
        messages: queue.Queue = queue.Queue()
        stderr_lines: list[str] = []
        stderr_tail = ""

        def pump_stdout() -> None:
            try:
                for raw in proc.stdout:
                    line = raw.strip()
                    if not line:
                        continue
                    try:
                        messages.put(json.loads(line))
                    except (json.JSONDecodeError, TypeError) as exc:
                        if len(capture["parse_errors"]) < 5:
                            capture["parse_errors"].append(f"{type(exc).__name__}: {line[:160]}")
            finally:
                messages.put({"__eof__": True})

        def pump_stderr() -> None:
            nonlocal stderr_tail
            for raw in proc.stderr:
                stderr_lines.append(raw.rstrip())
                if len(stderr_lines) > 160:
                    del stderr_lines[:-160]
                stderr_tail = "\n".join(stderr_lines)[-8000:]
                capture["stderr_tail"] = stderr_tail
            stderr_tail = "\n".join(stderr_lines)[-8000:]
            capture["stderr_tail"] = stderr_tail

        out_thread = threading.Thread(target=pump_stdout, name=f"codex-out-{run['run_id'][-6:]}", daemon=True)
        err_thread = threading.Thread(target=pump_stderr, name=f"codex-err-{run['run_id'][-6:]}", daemon=True)
        out_thread.start()
        err_thread.start()

        request_seq = 0

        def send(payload: dict) -> None:
            assert proc.stdin is not None
            proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            proc.stdin.flush()

        def reject_request(message: dict) -> None:
            send({
                "id": message.get("id"),
                "error": {"code": -32001,
                          "message": "code-mcp 子代理不接受交互式确认；请在原权限边界内完成任务"},
            })
            capture["item_errors"].append(f"客户端无法处理的交互请求：{message.get('method')}")
            capture["item_errors"] = capture["item_errors"][-5:]

        def consume(message: dict) -> dict | None:
            if "__eof__" in message:
                return message
            if "method" in message and "id" in message:
                reject_request(message)
            method = message.get("method")
            params = message.get("params") or {}
            if method == "item/completed" and isinstance(params, dict):
                item = params.get("item") or {}
                if isinstance(item, dict):
                    if item.get("type") == "agentMessage":
                        text = str(item.get("text") or "")
                        capture["final_text"] = text
                        with self.cv:
                            current = self.agents.get(agent["agent_id"])
                            if current:
                                current["last_message"] = text
                                current["last_message_run_id"] = run["run_id"]
                                current["updated_at"] = time.time()
                                self._persist_locked()
                    elif item.get("type") == "error":
                        item_error = _extract_error_message(item) or str(item.get("message") or "")
                        capture["item_errors"].append(item_error[:800])
                        capture["item_errors"] = capture["item_errors"][-5:]
            elif method == "error":
                err = params.get("error") if isinstance(params, dict) else None
                msg = _extract_error_message(err if err is not None else params)
                capture["fatal_events"].append(str(msg)[:1000])
                capture["fatal_events"] = capture["fatal_events"][-3:]
            elif method == "turn/completed" and isinstance(params, dict):
                turn = params.get("turn") or {}
                capture["turn_completed"] = True
                if isinstance(turn, dict):
                    capture["turn_id"] = turn.get("id") or capture["turn_id"]
                    turn_status = str(turn.get("status") or "")
                    capture["turn_status"] = turn_status
                    for item in turn.get("items") or []:
                        if isinstance(item, dict) and item.get("type") == "agentMessage":
                            capture["final_text"] = str(item.get("text") or "")
                    if turn_status == "failed":
                        err = (turn.get("error") or turn.get("errorMessage")
                               or turn.get("message"))
                        capture["turn_error"] = err
                        msg = _extract_error_message(err)
                        if msg:
                            capture["fatal_events"].append(msg[:1000])
                            capture["fatal_events"] = capture["fatal_events"][-3:]
                        elif not capture["fatal_events"]:
                            fallback = ((capture["item_errors"] or [None])[-1]
                                        or "Codex turn failed")
                            capture["fatal_events"].append(str(fallback)[:1000])
                    elif turn_status == "interrupted":
                        if run.get("stop_reason") is None:
                            capture["fatal_events"].append("Codex turn 被意外中断")
            return message if "id" in message else None

        def next_message(predicate) -> dict | None:
            while True:
                with self.cv:
                    reason = run.get("stop_reason")
                if reason:
                    return None
                try:
                    message = messages.get(timeout=0.1)
                except queue.Empty:
                    if proc.poll() is not None:
                        raise RuntimeError(f"Codex app-server 异常退出，退出码 {proc.poll()}")
                    continue
                if message.get("__eof__"):
                    if proc.poll() is not None:
                        capture["stderr_tail"] = "\n".join(stderr_lines)[-8000:]
                        raise RuntimeError(f"Codex app-server 异常退出，退出码 {proc.poll()}")
                    continue
                consume(message)
                if predicate(message):
                    return message

        def request(method: str, params: dict) -> dict:
            nonlocal request_seq
            request_seq += 1
            request_id = request_seq
            send({"id": request_id, "method": method, "params": params})
            message = next_message(lambda item: item.get("id") == request_id and "method" not in item)
            if message is None:
                raise AgentError("Codex 请求因中断未完成")
            if message.get("error"):
                raise RuntimeError(f"{method} 失败：{message['error']}")
            result = message.get("result")
            return result if isinstance(result, dict) else {}

        request("initialize", {
            "clientInfo": {"name": "code-mcp", "title": "code-mcp", "version": "2.0"},
        })
        send({"method": "initialized"})

        common = {
            "cwd": str(Path(agent["workspace"])),
            "sandbox": run["mode"],
            "approvalPolicy": "never",
        }
        if run["kind"] == "spawn" and not agent.get("session_id"):
            started = request("thread/start", {
                **common,
                "threadSource": "vscode",
                "serviceName": "vscode",
            })
        else:
            if not agent.get("session_id"):
                raise AgentError("没有可恢复的 Codex 会话")
            started = request("thread/resume", {
                **common,
                "threadId": agent["session_id"],
            })
        thread = started.get("thread") or {}
        thread_id = thread.get("id") or thread.get("sessionId")
        if not isinstance(thread_id, str) or not thread_id:
            raise RuntimeError("Codex app-server 未返回原生线程 ID")
        capture["thread_id"] = thread_id
        capture["session_id"] = thread_id
        with self.cv:
            if run["kind"] == "spawn":
                if agent.get("session_id") is None:
                    agent["session_id"] = thread_id
                elif agent.get("session_id") != thread_id:
                    raise AgentError("首轮返回了不一致的 Codex 会话 ID")
            elif agent.get("session_id") != thread_id:
                raise AgentError("resume 返回的 Codex 会话 ID 与原会话不一致")
            self._persist_locked()

        prompt = self._prompt_with_callback_instructions(agent) + run["message"]
        turn_result = request("turn/start", {
            "threadId": thread_id,
            "input": [{"type": "text", "text": prompt, "text_elements": []}],
            "clientUserMessageId": (run["run_id"] if attempt == 1
                                    else f"{run['run_id']}-retry-{attempt}"),
        })
        turn = turn_result.get("turn") or {}
        if isinstance(turn, dict):
            capture["turn_id"] = turn.get("id") or capture["turn_id"]
        if capture.get("turn_id"):
            with self.cv:
                run["native_turn_id"] = capture["turn_id"]
                self._persist_locked()
        def turn_terminal(item: dict) -> bool:
            return (item.get("method") == "turn/completed"
                    and (item.get("params") or {}).get("threadId") == thread_id)

        def injected_note(event: dict) -> dict | None:
            params = event.get("params") if isinstance(event, dict) else None
            if not isinstance(params, dict) or params.get("threadId") != thread_id:
                return None
            message = params.get("message")
            if isinstance(message, str) and message.strip():
                return {"type": "text", "text": message.strip(), "text_elements": []}
            return None

        def handle_steer_event(event: dict) -> None:
            method = event.get("method")
            ident = event.get("id")
            if method == "turn/steer" and isinstance(ident, str):
                params = event.get("params") or {}
                expected = str(params.get("expectedTurnId") or "")
                active_turn = str(capture.get("turn_id") or "")
                if not expected or expected != active_turn:
                    send({"id": ident, "error": {
                        "code": -32602,
                        "message": f"expected active turn id {expected!r} but found {active_turn!r}",
                    }})
                    return
                send({"id": ident, "result": {
                    "turnId": active_turn,
                }})
                return
            if method == "turn/completed" and turn_terminal(event):
                return
            if "id" in event and "method" in event:
                reject_request(event)

        pending_events: list[dict] = []
        completed = None
        steer_events = []
        while completed is None:
            with self.cv:
                reason = run.get("stop_reason")
            if reason:
                break
            try:
                message = messages.get(timeout=0.05)
            except queue.Empty:
                if proc.poll() is not None:
                    raise RuntimeError(f"Codex app-server 异常退出，退出码 {proc.poll()}")
                continue
            if message.get("__eof__"):
                if proc.poll() is not None:
                    capture["stderr_tail"] = "\n".join(stderr_lines)[-8000:]
                    raise RuntimeError(f"Codex app-server 异常退出，退出码 {proc.poll()}")
                continue
            if (message.get("method") == "turn/steer"
                    and str(message.get("id") or "").startswith("steer_")) or (
                    message.get("method") == "turn/completed" and turn_terminal(message)):
                handle_steer_event(message)
                if turn_terminal(message):
                    consume(message)
            else:
                consume(message)
            if message.get("method") == "turn/completed" and not turn_terminal(message):
                consume(message)
            if turn_terminal(message):
                completed = message
                break
            while True:
                steer_queue = None
                with self.cv:
                    steer_queue = run.get("callback_events")
                if steer_queue is not None:
                    try:
                        steer_event = steer_queue.get_nowait()
                    except queue.Empty:
                        steer_event = None
                    if steer_event is not None:
                        handle_steer_event(steer_event)
                        continue
                break
        if completed is None and proc.poll() is None:
            # 中断：让 Codex 把自己的原生线程标记为 interrupted。
            if capture.get("turn_id"):
                try:
                    send({"id": 999999, "method": "turn/interrupt",
                          "params": {"threadId": thread_id, "turnId": capture["turn_id"]}})
                except (OSError, ValueError):
                    pass
            self._kill_process_tree(proc)
            self._wait_process_exit(proc)
        try:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
        except (OSError, ValueError):
            pass
        out_thread.join(timeout=5)
        err_thread.join(timeout=5)
        for stream in (proc.stdout, proc.stderr):
            try:
                if stream is not None:
                    stream.close()
            except (OSError, ValueError):
                pass

    def _finalize_running_locked(self, run: dict, agent: dict, rc: int | None,
                                 capture: dict) -> list[str]:
        if run["state"] != "running":
            return []
        sid = capture.get("session_id")
        if sid:
            if agent.get("session_id") is None:
                agent["session_id"] = sid
        state, result, error = self._capture_outcome(run, agent, capture)
        parse_errors = capture.get("parse_errors") or []
        fatal_events = capture.get("fatal_events") or []
        item_errors = capture.get("item_errors") or []
        now = time.time()
        stderr_tail = str(capture.get("stderr_tail") or "")
        started_mono = run.get("started_monotonic")
        elapsed = max(0, int((time.monotonic() - started_mono) * 1000)) if started_mono else 0
        run["state"] = state
        run["result"] = result if state == "completed" else None
        run["error"] = error
        run["finished_at"] = now
        run["elapsed_ms"] = elapsed
        run["process"] = None
        if capture.get("turn_id"):
            run["native_turn_id"] = capture["turn_id"]
        previous = run.get("diagnostics")
        details: dict = dict(previous) if isinstance(previous, dict) else {}
        if isinstance(details.get("retry"), dict):
            retry = dict(details["retry"])
            retry.update({
                "waiting": False,
                "recovered": state == "completed",
                "next_delay_ms": None,
                "next_retry_at": None,
            })
            details["retry"] = retry
        if state != "completed":
            if rc is not None:
                details["returncode"] = rc
            if stderr_tail:
                details["stderr_tail"] = stderr_tail[-2500:]
            if parse_errors:
                details["parse_errors"] = parse_errors[:3]
            if fatal_events:
                details["events"] = fatal_events[-3:]
            if item_errors:
                details["codex_messages"] = item_errors[-3:]
        run["diagnostics"] = details or None
        self.running.discard(run["run_id"])
        agent["updated_at"] = now
        if state == "completed" and result is not None:
            agent["last_message"] = result
            agent["last_message_run_id"] = run["run_id"]
        launch_ids = self._reserve_runs_locked()
        self._persist_locked()
        self.cv.notify_all()
        self._log(f"agent run {run['run_id']} {state} elapsed={elapsed}ms agent={run['agent_id']}")
        return launch_ids

    def shutdown(self) -> None:
        with self.cv:
            if self.shutting_down:
                return
            self.shutting_down = True
            for rid in list(self.running):
                run = self.runs.get(rid)
                if run and run["state"] == "running" and run.get("stop_reason") is None:
                    run["stop_reason"] = "shutdown"
                proc = run.get("process") if run else None
                if proc is not None and proc.poll() is None:
                    self._kill_process_tree(proc)
            self.cv.notify_all()
            workers = list(self.worker_threads)
        for thread in workers:
            thread.join(timeout=5)
        with self.cv:
            for rid in list(self.running):
                run = self.runs.get(rid)
                proc = run.get("process") if run else None
                if proc is not None and proc.poll() is None:
                    self._kill_process_tree(proc)
            self.cv.notify_all()
            self._persist_locked()



# --------------------------------------------------------------------------- #
# npm
# --------------------------------------------------------------------------- #

def _npm_args(payload: dict) -> tuple[list[str], dict[str, str], Path]:
    """install 或 script 二选一；cwd 必须在项目根内，脚本必须在 package.json 里。"""
    install = str(payload.get("install") or "").strip()
    script = str(payload.get("script") or "").strip()
    if bool(install) == bool(script):
        raise ValueError("install 与 script 必须二选一")
    base = _root_path(payload.get("root"))
    cwd = (base / str(payload.get("cwd") or ".")).resolve()
    try:
        cwd.relative_to(base)
    except ValueError:
        raise ValueError(f"cwd 越界：{payload.get('cwd')}")
    if not (cwd / "package.json").is_file():
        raise FileNotFoundError(f"{cwd} 下没有 package.json")
    if install:
        if not re.fullmatch(r"(?:@[\w.-]+/)?[A-Za-z0-9][\w.-]*(?:@[\w.^~<>=*-]+)?", install):
            raise ValueError(f"包名不合法：{install}")
        return ["install", install], {}, cwd
    scripts = json.loads((cwd / "package.json").read_text(encoding="utf-8"))["scripts"]
    if script not in scripts:
        raise ValueError(f"package.json 里没有脚本 {script}（可选 {sorted(scripts)}）")
    return ["run", script], {}, cwd


def _npm_cmd(args: list[str]) -> list[str]:
    return ["cmd", "/c", "npm", *args] if os.name == "nt" else ["npm", *args]


def run_npm(request_id: str, payload: dict) -> dict:
    args, env, cwd = _npm_args(payload)
    script = str(payload.get("script") or "")
    if script in {"dev", "serve", "preview", "watch", "start"}:
        log_dir = STATE / "npm-logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / f"{request_id}.log"
        cmd = _npm_cmd(args)
        kwargs = {"cwd": str(cwd), "stdin": subprocess.DEVNULL,
                  "stderr": subprocess.STDOUT, "env": {**os.environ, **env}}
        if os.name == "nt":
            kwargs["creationflags"] = CREATE_NO_WINDOW | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            kwargs["start_new_session"] = True
        with log_path.open("wb") as log_fh:
            proc = subprocess.Popen(cmd, stdout=log_fh, **kwargs)
        return {"id": request_id, "ok": True, "background": True, "pid": proc.pid,
                "log": str(log_path), "steps": [{"cmd": " ".join(cmd), "exit": 0,
                                                   "seconds": 0, "tail": f"后台已启动 pid={proc.pid}，日志：{log_path}"}]}
    step = _run(_npm_cmd(args), cwd, timeout=3600, env=env)
    return {"id": request_id, "ok": step["exit"] == 0, "steps": [step]}


# --------------------------------------------------------------------------- #
# 浏览器截图
# --------------------------------------------------------------------------- #

def _playwright_cmd() -> list[str]:
    """返回可直接执行的 playwright-cli 命令；Windows 上直接起 node 绕开 .cmd 引号解析。"""
    found = shutil.which("playwright-cli")
    if not found:
        raise FileNotFoundError("找不到 playwright-cli（npm i -g @playwright/cli）")
    if os.name != "nt":
        return [found]
    node = shutil.which("node")
    if not node:
        raise FileNotFoundError("找不到 node（playwright-cli 依赖它）")
    candidates = [
        Path(found).resolve().parent / "node_modules" / "@playwright" / "cli" / "playwright-cli.js",
        Path(found).resolve().parent.parent / "lib" / "node_modules" / "@playwright" / "cli" / "playwright-cli.js",
    ]
    for js in candidates:
        if js.exists():
            return [node, str(js)]
    raise FileNotFoundError("找不到 playwright-cli.js（试试重装 @playwright/cli）")


def _url_ok(url: str) -> bool:
    parsed = urlparse(url)
    return parsed.scheme in ("http", "https") and parsed.hostname in ("127.0.0.1", "localhost")


def _port_open(url: str) -> bool:
    parsed = urlparse(url)
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    with socket.socket() as probe:
        probe.settimeout(1.5)
        return probe.connect_ex(("127.0.0.1", port)) == 0


META_JS = ("JSON.stringify({title:document.title, url:location.href, "
           "viewport:[innerWidth,innerHeight], "
           "scroll:[document.documentElement.scrollWidth,document.documentElement.scrollHeight], "
           "overflow:document.documentElement.scrollWidth>innerWidth?"
           "[...document.querySelectorAll('body *')].filter(el=>{"
           "const r=el.getBoundingClientRect();return r.width>1&&r.height>1&&(r.right>innerWidth+1||r.left<-1)"
           "}).slice(0,8).map(el=>el.tagName.toLowerCase()+'.'+String(el.className||'').split(' ')[0]):[]})")


def run_screenshot(request_id: str, payload: dict) -> dict:
    """开本机页面 → 按 actions 操作 → 截图，并把页面结构/布局/console 转成文本。"""
    url = str(payload.get("url") or "").strip()
    if not _url_ok(url):
        raise ValueError("只允许本机页面：http://127.0.0.1:... 或 http://localhost:...")
    if not _port_open(url):
        raise ConnectionRefusedError(f"{url} 连不上：先启动项目的本地 dev/preview 服务")

    steps: list[dict] = []
    build_script = str(payload.get("build_script") or "").strip()
    if build_script:
        build = run_npm(request_id, {"script": build_script, "cwd": payload.get("cwd") or ".",
                                    "root": payload.get("root")})
        steps.extend(build["steps"])
        if not build["ok"]:
            return {"id": request_id, "ok": False, "steps": steps, "console": ""}

    cli = _playwright_cmd()
    session = "codemcp"
    SHOTS.mkdir(parents=True, exist_ok=True)
    png = SHOTS / f"{request_id}.png"

    def pw(*args: str, timeout: int = 120, tail_limit: int = 6000) -> dict:
        return _run([*cli, f"-s={session}", *args], STATE, timeout, tail_limit=tail_limit)

    pw("close")
    steps.append(pw("open", url, *(["--mobile"] if payload.get("mobile", True) else [])))
    width, height = int(payload.get("width") or 0), int(payload.get("height") or 0)
    if width > 0 and height > 0:
        steps.append(pw("resize", str(width), str(height)))
    for act in payload.get("actions") or []:
        if not isinstance(act, dict):
            continue
        if act.get("click"):
            steps.append(pw("click", str(act["click"])))
        elif act.get("press"):
            steps.append(pw("press", str(act["press"])))
        elif act.get("fill"):
            fill = act["fill"] if isinstance(act["fill"], dict) else {}
            steps.append(pw("fill", str(fill.get("target") or ""), str(fill.get("text") or "")))
        elif act.get("wait"):
            time.sleep(min(max(int(act["wait"]), 0), 15000) / 1000)
    time.sleep(min(max(int(payload.get("wait_ms", 1500)), 0), 15000) / 1000)
    js_result = pw("--raw", "eval", str(payload["js"])) if payload.get("js") else None
    meta = pw("--raw", "eval", META_JS)
    snapshot = pw("--raw", "snapshot", tail_limit=12000) if payload.get("snapshot", True) else None
    shot = pw("screenshot", f"--filename={png}")
    console = pw("console")
    pw("close")
    errors = [line for line in console["tail"].splitlines()
              if line.startswith("[ERROR]") or line.startswith("[WARNING]")]
    for old in sorted(SHOTS.glob("*.png"), key=lambda p: p.stat().st_mtime, reverse=True)[20:]:
        old.unlink(missing_ok=True)
    ok = shot["exit"] == 0 and png.exists() and all(s["exit"] == 0 for s in steps)
    return {"id": request_id, "ok": ok, "image": f"shots/{png.name}",
            "console": "\n".join(errors)[-4000:], "meta": meta["tail"].strip(),
            "snapshot": (snapshot or {}).get("tail", "").strip(),
            "js": (js_result or {}).get("tail", "").strip(), "steps": steps}


# --------------------------------------------------------------------------- #
# Docker（固定 compose + 服务白名单，不接任意 docker 参数）
# --------------------------------------------------------------------------- #

def _compose_args(base: Path | None = None) -> list[str]:
    if base is None:
        base = _root_path(None)
    path = (base / COMPOSE_FILE).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"compose 文件不存在：{path}")
    args = ["docker", "compose", "-f", str(path)]
    env_path = (base / COMPOSE_ENV).resolve()
    if env_path.is_file():
        args += ["--env-file", str(env_path)]
    return args


CONTAINER_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,62}$")
IMAGE_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_./:-]*(?:@sha256:[0-9a-f]{12,64})?$")


def _container_name(name: str) -> str:
    if not CONTAINER_NAME_RE.fullmatch(name):
        raise ValueError(f"容器名不合法：{name}")
    return name


def _volume_arg(host: str, inner: str, mode: str, base: Path | None = None) -> str:
    if base is None:
        base = _root_path(None)
    raw = Path(host)
    src = (raw if raw.is_absolute() else base / raw).resolve()
    contained = False
    _, roots = _current_root_state()
    for root in roots.values():
        try:
            src.relative_to(root)
            contained = True
            break
        except ValueError:
            continue
    if not contained:
        raise ValueError(f"挂载源必须在项目根内：{host}")
    if "docker.sock" in str(src):
        raise ValueError("禁止挂载 docker.sock")
    if not inner.startswith("/"):
        raise ValueError(f"容器内路径必须是绝对路径：{inner}")
    if mode and mode not in {"ro", "rw"}:
        raise ValueError(f"挂载模式只支持 ro / rw：{mode}")
    return f"{src}:{inner}{(':' + mode) if mode else ''}"


def _run_container(payload: dict) -> dict:
    base = _root_path(payload.get("root"))
    name = _container_name(str(payload.get("name") or "").strip())
    image = str(payload.get("image") or "").strip()
    if not IMAGE_RE.fullmatch(image):
        raise ValueError(f"镜像名不合法：{image}")
    command = payload.get("command") or []
    if not isinstance(command, list) or not all(isinstance(x, str) for x in command):
        raise ValueError("command 必须是字符串数组")
    cmd = ["docker", "run", "-d", "--name", name]
    if payload.get("auto_remove"):
        cmd.append("--rm")
    for item in payload.get("env") or []:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", str(item), re.S):
            raise ValueError(f"env 不合法：{item}")
        cmd += ["-e", str(item)]
    for item in payload.get("ports") or []:
        if not re.fullmatch(r"\d{1,5}:\d{1,5}", str(item)):
            raise ValueError(f"ports 不合法：{item}")
        cmd += ["-p", str(item)]
    for vol in payload.get("volumes") or []:
        if not isinstance(vol, dict):
            raise ValueError("volumes 每项要形如 {host, container, mode?}")
        cmd += ["-v", _volume_arg(str(vol.get("host") or ""), str(vol.get("container") or ""),
                                  str(vol.get("mode") or ""), base)]
    network = str(payload.get("network") or "").strip()
    if network:
        if network == "host" or not re.fullmatch(r"[\w.-]+", network):
            raise ValueError(f"network 不允许：{network}")
        cmd += ["--network", network]
    cmd += [image, *command]
    return _run(cmd, base, timeout=300)


def _remove_container(name: str, base: Path | None = None) -> dict:
    if base is None:
        base = _root_path(None)
    name = _container_name(name)
    if name in PROTECTED_CONTAINERS:
        raise ValueError(f"受保护的容器不能删：{name}")
    return _run(["docker", "rm", "-f", name], base, timeout=120)


def run_docker(request_id: str, payload: dict) -> dict:
    """Docker 运维：compose 白名单（ps/logs/restart/exec）+ 独立容器 run/rm。"""
    op = str(payload.get("op") or payload.get("action") or "").strip()
    service = str(payload.get("service") or "").strip()
    container = str(payload.get("container") or "").strip()
    if op not in {"ps", "logs", "restart", "exec", "run", "rm"}:
        raise ValueError(f"不支持的操作：{op}（可选 ps/logs/restart/exec/run/rm）")
    base = _root_path(payload.get("root"))
    if service and service not in COMPOSE_SERVICES:
        raise ValueError(f"服务不在白名单：{service}（可选 {sorted(COMPOSE_SERVICES)}）")
    if container and service:
        raise ValueError("service 与 container 只能给一个")
    if op == "run":
        step = _run_container(payload)
    elif op == "rm":
        step = _remove_container(container or str(payload.get("name") or "").strip(), base)
    elif op == "ps":
        step = _run(["docker", "ps", "-a", "--format",
                     "{{.Names}}\t{{.Image}}\t{{.Status}}\t{{.Ports}}"], base, timeout=60)
    elif container:
        name = _container_name(container)
        timeout = 600
        if op == "logs":
            tail = max(1, min(int(payload.get("tail") or 200), 2000))
            cmd = ["docker", "logs", "--tail", str(tail), name]
        elif op == "restart":
            if name in PROTECTED_CONTAINERS:
                raise ValueError(f"受保护的容器不能重启：{name}")
            cmd = ["docker", "restart", name]
        else:
            command = payload.get("command") or []
            if not isinstance(command, list) or not command or not all(isinstance(x, str) for x in command):
                raise ValueError("exec 的 command 必须是非空字符串数组")
            cmd = ["docker", "exec", "-T", name, *command]
            timeout = max(10, min(int(payload.get("timeout") or 300), 1800))
        step = _run(cmd, base, timeout)
    else:
        if not COMPOSE_SERVICES:
            raise ValueError("没有配置 CODE_MCP_COMPOSE_SERVICES，compose 操作不可用")
        args = _compose_args(base)
        timeout = 600
        if op == "logs":
            if not service:
                raise ValueError("logs 需要 service 或 container")
            tail = max(1, min(int(payload.get("tail") or 200), 2000))
            cmd = args + ["logs", "--tail", str(tail), service]
        elif op == "restart":
            if not service:
                raise ValueError("restart 需要 service 或 container")
            cmd = args + ["restart", service]
        else:
            if not service:
                raise ValueError("exec 需要 service 或 container")
            command = payload.get("command") or []
            if not isinstance(command, list) or not command or not all(isinstance(x, str) for x in command):
                raise ValueError("exec 的 command 必须是非空字符串数组")
            cmd = args + ["exec", "-T", service, *command]
            timeout = max(10, min(int(payload.get("timeout") or 300), 1800))
        step = _run(cmd, base, timeout)
    return {"id": request_id, "ok": step["exit"] == 0, "steps": [step]}


# --------------------------------------------------------------------------- #
# Declarative extension commands (commands.json)
# --------------------------------------------------------------------------- #

def _command_semaphore(spec: dict) -> threading.Semaphore | None:
    limit = int(spec.get("maxConcurrency") or 0)
    if limit <= 0:
        return None
    with _COMMAND_SEM_LOCK:
        semaphore = _COMMAND_SEMAPHORES.get(spec["id"])
        if semaphore is None:
            semaphore = threading.Semaphore(limit)
            _COMMAND_SEMAPHORES[spec["id"]] = semaphore
        return semaphore


def run_command(request_id: str, payload: dict) -> dict:
    """Run an admin-configured command from commands.json with fixed argv."""
    command_id = str(payload.get("command") or "").strip()
    spec = COMMAND_SPECS.get(command_id)
    if spec is None:
        detail = "; ".join(COMMAND_ERRORS) if COMMAND_ERRORS else "未配置扩展命令"
        raise ValueError(f"未知扩展命令：{command_id or '(空)'}；{detail}")
    params = plugin_config.validate_command_params(spec, payload.get("params") or {})
    base = _root_path(payload.get("root"))
    fixed_root = str(spec.get("root") or "").strip()
    if fixed_root:
        wanted = _root_path(fixed_root)
        if wanted != base:
            raise ValueError(f"命令 {command_id} 固定使用 root={fixed_root}")
        base = wanted
    steps = plugin_config.render_command_steps(spec, params, base)
    deadline = time.monotonic() + int(spec.get("timeoutSeconds") or 3600)
    semaphore = _command_semaphore(spec)
    acquired = False
    results: list[dict] = []
    error: str | None = None
    try:
        if semaphore is not None:
            remaining = max(0.1, deadline - time.monotonic())
            acquired = semaphore.acquire(timeout=remaining)
            if not acquired:
                raise TimeoutError(f"等待命令 {command_id} 的并发槽位超时")
        for step in steps:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"命令 {command_id} 总体超时")
            timeout = max(1, int(min(int(step.get("timeoutSeconds") or 300), remaining)))
            step_result = _run([step["program"], *step["args"]], step["cwd"],
                               timeout=timeout, env=step.get("env") or {})
            step_result["name"] = step.get("name") or "step"
            results.append(step_result)
            if step_result.get("exit") != 0:
                break
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
    finally:
        if acquired and semaphore is not None:
            semaphore.release()
    ok = error is None and len(results) == len(steps) and all(item.get("exit") == 0 for item in results)
    return {"id": request_id, "ok": ok, "command": command_id,
            "steps": results, **({"error": error} if error else {})}


# --------------------------------------------------------------------------- #
# 队列 / 守护
# --------------------------------------------------------------------------- #

def _read_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _request_expired(req: dict) -> bool:
    try:
        expires_at = float(req.get("expires_at"))
    except (TypeError, ValueError):
        return time.time() - float(req.get("at") or 0) > STALE_SECONDS
    return time.time() > expires_at


def _process_request(req: dict, request_path: Path, result_path: Path) -> None:
    if _request_expired(req):
        request_path.unlink(missing_ok=True)
        _log(f"丢弃过期请求 {req.get('id')}")
        return

    request_id = str(req.get("id") or uuid.uuid4().hex)
    kind = str(req.get("kind") or "")
    result_path.write_text(json.dumps({"id": request_id, "running": True,
                                       "started_at": time.strftime("%Y-%m-%dT%H:%M:%S")},
                                      ensure_ascii=False), encoding="utf-8")
    request_path.unlink(missing_ok=True)
    payload = req.get("payload") or {}
    # wait_agent 的高频状态轮询是短查询，不写入运行日志。
    quiet_poll = kind == "agent" and payload.get("action") == "get_runs"
    if not quiet_poll:
        _log(f"开始处理 {request_id}（{kind}，{req.get('source', '?')}）")
    try:
        if kind == "agent":
            if not _SERVING or _AGENT_MANAGER is None:
                raise RuntimeError("agent 任务需要 host_runner.py --serve 常驻运行")
            data = _AGENT_MANAGER.handle_action(
                str(payload.get("action") or ""),
                str(payload.get("caller_id") or ""),
                payload.get("args") or {},
            )
            result = {"id": request_id, "ok": True, "data": data}
        elif kind == "npm":
            result = run_npm(request_id, payload)
        elif kind == "screenshot":
            result = run_screenshot(request_id, payload)
        elif kind == "docker":
            result = run_docker(request_id, payload)
        elif kind == "command":
            result = run_command(request_id, payload)
        else:
            raise ValueError(f"未知任务类型：{kind}")
    except Exception as exc:
        result = {"id": request_id, "ok": False, "steps": [],
                  "error": f"{type(exc).__name__}: {exc}"}
    result["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    result_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    if quiet_poll:
        pass
    elif kind == "agent":
        _log(f"完成 {request_id} ok={result.get('ok')} agent_action={payload.get('action')}")
    else:
        _log(f"完成 {request_id} ok={result.get('ok')} exit={[s['exit'] for s in result.get('steps', [])]}")


def _prune_normal_results() -> None:
    if not NORMAL_RESULT_DIR.exists():
        return
    now = time.time()
    for path in NORMAL_RESULT_DIR.glob("*.json"):
        try:
            if now - path.stat().st_mtime > NORMAL_RESULT_TTL_SECONDS:
                result = _read_json(path)
                if result and not result.get("running") and now - path.stat().st_mtime > NORMAL_RESULT_TTL_SECONDS:
                    path.unlink(missing_ok=True)
        except OSError:
            pass


def _normal_task_metadata(req: dict) -> dict:
    kind = req.get("kind")
    return {"id": req.get("id"), "caller_id": req.get("caller_id"), "root": req.get("root"),
            "kind": kind, **({"url": (req.get("payload") or {}).get("url")} if kind == "screenshot" else {})}


def _recover_normal_claims() -> None:
    for claim in NORMAL_REQUEST_DIR.glob("*.claim"):
        try:
            req = json.loads(claim.read_text(encoding="utf-8"))
            if req:
                filename = claim.name.rsplit("-", 1)[0]
                result_path = NORMAL_RESULT_DIR / filename
                result = _read_json(result_path)
                if not result or result.get("running"):
                    _write_json_atomic(result_path, {
                        **_normal_task_metadata(req), "ok": False, "state": "interrupted",
                        "error": "执行器重启前已领取任务，最终结果未知。请先确认上一次执行的影响。",
                    })
            claim.unlink(missing_ok=True)
        except (OSError, json.JSONDecodeError) as exc:
            _log(f"恢复宿主机领取记录失败 {claim.name}：{exc}")


def _claim_and_process_normal(request_path: Path) -> bool:
    # Serialize the claim on Windows. The command itself runs outside this lock.
    with NORMAL_CLAIM_LOCK:
        req = _read_json(request_path)
        if not isinstance(req, dict):
            return False
        claim_path = request_path.with_name(f"{request_path.name}-{os.getpid()}.claim")
        try:
            os.replace(request_path, claim_path)
        except OSError:
            return False
    request_id = request_path.stem
    result_path = NORMAL_RESULT_DIR / f"{request_id}.json"
    cleanup_claim = False
    try:
        metadata = _normal_task_metadata(req)
        if _request_expired(req):
            _write_json_atomic(result_path, {**metadata, "ok": False, "state": "expired",
                                             "error": "任务在领取前已超过队列保留时间，未执行。"})
            cleanup_claim = True
            _log(f"丢弃过期请求 {req.get('id')}")
            return False
        request_id = str(req.get("id") or request_id)
        kind = str(req.get("kind") or "")
        payload = req.get("payload") or {}
        _write_json_atomic(result_path, {
            **metadata, "id": request_id, "running": True,
            "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        })
        _log(f"开始处理 {request_id}（{kind}，{req.get('source', '?')}）")
        try:
            if kind == "npm":
                result = run_npm(request_id, payload)
            elif kind == "screenshot":
                result = run_screenshot(request_id, payload)
            elif kind == "docker":
                result = run_docker(request_id, payload)
            elif kind == "command":
                result = run_command(request_id, payload)
            else:
                raise ValueError(f"未知普通任务类型：{kind}")
        except Exception as exc:
            result = {"id": request_id, "ok": False, "steps": [],
                      "error": f"{type(exc).__name__}: {exc}"}
        result["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        _write_json_atomic(result_path, {**metadata, **result})
        cleanup_claim = True
        _log(f"完成 {request_id} ok={result.get('ok')} "
             f"exit={[s.get('exit') for s in result.get('steps', [])]}")
        return True
    finally:
        if cleanup_claim:
            try:
                claim_path.unlink(missing_ok=True)
            except OSError:
                pass


def _normal_worker(stop_event: threading.Event) -> None:
    while not stop_event.is_set():
        try:
            # A competing worker can remove a candidate between glob and stat.
            candidates = []
            for path in NORMAL_REQUEST_DIR.glob("*.json"):
                try:
                    candidates.append((path.stat().st_mtime_ns, path))
                except FileNotFoundError:
                    continue
            for _, path in sorted(candidates):
                if stop_event.is_set() or _claim_and_process_normal(path):
                    break
            else:
                stop_event.wait(0.08)
        except OSError as exc:
            _log(f"宿主机任务队列 I/O 错误：{exc}")
            stop_event.wait(0.25)


def _normal_queue_stats() -> dict:
    return {"queued": len(list(NORMAL_REQUEST_DIR.glob("*.json"))),
            "claimed": len(list(NORMAL_REQUEST_DIR.glob("*.claim"))),
            "workers": NORMAL_MAX_CONCURRENCY, "task_status": True}


def once(force: bool = False) -> int:
    STATE.mkdir(parents=True, exist_ok=True)
    if not force:
        NORMAL_REQUEST_DIR.mkdir(parents=True, exist_ok=True)
        NORMAL_RESULT_DIR.mkdir(parents=True, exist_ok=True)
        try:
            paths = sorted(NORMAL_REQUEST_DIR.glob("*.json"), key=lambda path: path.stat().st_mtime)
        except OSError:
            paths = []
        for request_path in paths:
            if _claim_and_process_normal(request_path):
                return 0
        return 0
    req = _read_json(REQUEST)
    request_path = REQUEST
    if force:
        req = {"id": "manual-" + uuid.uuid4().hex[:8], "at": time.time(), "source": "manual",
               "kind": str(_arg("kind", "npm")), "payload": {"script": _arg("script", "build")}}
        request_path = STATE / (".manual-request-" + uuid.uuid4().hex + ".json")
    if not req:
        return 0
    _process_request(req, request_path, RESULT)
    return 0


def agent_once() -> int:
    STATE.mkdir(parents=True, exist_ok=True)
    req = _read_json(AGENT_REQUEST)
    if req:
        _process_request(req, AGENT_REQUEST, AGENT_RESULT)
    return 0


def _already_running() -> bool:
    """Windows 命名互斥量 / Linux 文件锁：保证同时只有一个守护。"""
    global _LOCK_HANDLE
    STATE.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        import ctypes
        if PLUGIN_CONFIG is not None:
            suffix = hashlib.sha1(str(STATE).encode("utf-8")).hexdigest()[:16]
            mutex_name = "Local\\CodeMcpHostRunner-" + suffix
        else:
            mutex_name = "Local\\CodeMcpHostRunner"
        _LOCK_HANDLE = ctypes.windll.kernel32.CreateMutexW(None, False, mutex_name)
        return ctypes.windll.kernel32.GetLastError() == 183  # ERROR_ALREADY_EXISTS
    import fcntl
    _LOCK_HANDLE = LOCK_FILE.open("a+")
    try:
        fcntl.flock(_LOCK_HANDLE.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return True
    return False


def _pid_alive(pid: int) -> bool:
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    import ctypes
    handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
    if handle:
        ctypes.windll.kernel32.CloseHandle(handle)
        return True
    return False


def _running_pid() -> int | None:
    try:
        info = json.loads(HEARTBEAT.read_text(encoding="utf-8"))
        pid = int(info.get("pid") or 0)
        if pid and time.time() - float(info.get("ts") or 0) < 30 and _pid_alive(pid):
            return pid
    except (OSError, ValueError, json.JSONDecodeError):
        pass
    return None


def serve() -> int:
    global _SERVING, _AGENT_MANAGER
    if _already_running():
        _log(f"已有执行器在跑，本实例退出（pid {os.getpid()}）")
        return 0
    _log(f"执行器启动 pid={os.getpid()} root={ROOT} state={STATE}")
    manager = AgentManager(ROOT, STATE, roots=ROOTS, roots_provider=_current_root_state,
                           max_concurrency=AGENT_MAX_CONCURRENCY,
                           result_ttl=AGENT_RESULT_TTL_SECONDS,
                           dedup_ttl=AGENT_DEDUP_TTL_SECONDS)
    if AGENT_CALLBACK_PORT:
        manager.start_callback_server()
    elif AGENT_CALLBACK_PUBLIC_BASE:
        manager.start_callback_server()
    _SERVING = True
    _AGENT_MANAGER = manager
    manager.start()
    stop_event = threading.Event()

    def heartbeat_loop() -> None:
        while not stop_event.is_set():
            try:
                _write_json_atomic(HEARTBEAT, {"pid": os.getpid(), "protocol": 2, "ts": time.time(),
                                               "root": str(ROOT), "instance": manager.instance,
                                               "callback_url": manager.callback_url,
                                               "normal_queue": _normal_queue_stats()})
            except OSError:
                pass
            stop_event.wait(2.0)

    def normal_task_loop() -> None:
        NORMAL_REQUEST_DIR.mkdir(parents=True, exist_ok=True)
        NORMAL_RESULT_DIR.mkdir(parents=True, exist_ok=True)
        _recover_normal_claims()
        _prune_normal_results()
        workers = []
        for index in range(NORMAL_MAX_CONCURRENCY):
            worker = threading.Thread(target=_normal_worker, args=(stop_event,),
                                      name=f"host-normal-{index}", daemon=True)
            worker.start()
            workers.append(worker)
        try:
            while not stop_event.wait(10.0):
                _prune_normal_results()
        finally:
            for worker in workers:
                worker.join(timeout=1)

    def agent_control_loop() -> None:
        # 独立于 npm / 截图 / Docker 主循环，长工具不能阻塞子代理控制。
        while not stop_event.is_set():
            try:
                agent_once()
            except Exception as exc:
                _log(f"agent 控制循环异常：{type(exc).__name__}: {exc}")
                stop_event.wait(1.0)
            stop_event.wait(0.05)

    def native_sync_loop() -> None:
        while not stop_event.is_set():
            try:
                manager.sync_native_turns_once()
            except Exception as exc:
                _log(f"原生会话同步循环异常：{type(exc).__name__}: {exc}")
                stop_event.wait(1.0)
            stop_event.wait(AGENT_NATIVE_SYNC_SECONDS)

    def plugin_snapshot_loop() -> None:
        while not stop_event.is_set():
            try:
                _write_json_atomic(AGENTS_SNAPSHOT, manager.plugin_snapshot())
            except (OSError, TypeError, ValueError):
                pass
            stop_event.wait(1.0)

    heartbeat = threading.Thread(target=heartbeat_loop, name="host-runner-heartbeat", daemon=True)
    heartbeat.start()
    agent_loop = threading.Thread(target=agent_control_loop, name="host-runner-agent-control", daemon=True)
    agent_loop.start()
    normal_loop = threading.Thread(target=normal_task_loop, name="host-normal-task", daemon=True)
    normal_loop.start()
    native_sync = threading.Thread(target=native_sync_loop, name="host-runner-native-sync", daemon=True)
    native_sync.start()
    snapshot_thread = threading.Thread(target=plugin_snapshot_loop,
                                       name="host-runner-plugin-snapshot", daemon=True)
    snapshot_thread.start()
    try:
        while not stop_event.wait(POLL_SECONDS):
            pass
    except KeyboardInterrupt:
        pass
    finally:
        stop_event.set()
        agent_loop.join(timeout=3)
        normal_loop.join(timeout=3)
        native_sync.join(timeout=3)
        snapshot_thread.join(timeout=2)
        heartbeat.join(timeout=2)
        manager.shutdown()
        if manager.callback_server is not None:
            manager.callback_server.shutdown()
            manager.callback_server.server_close()
        _AGENT_MANAGER = None
        _SERVING = False
        _log(f"执行器退出 pid={os.getpid()}")
    return 0


def _spawn_daemon() -> None:
    cmd = [sys.executable, str(HERE / "host_runner.py"),
           "--root", str(ROOT), "--state", str(STATE), "--serve"]
    kwargs = {"cwd": str(HERE), "close_fds": True}
    if os.name == "nt":
        exe = Path(sys.executable).with_name("pythonw.exe")
        if exe.exists():
            cmd[0] = str(exe)
        kwargs["creationflags"] = 0x00000008  # DETACHED_PROCESS
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen(cmd, **kwargs)


def ensure() -> int:
    if _running_pid():
        return 0
    _spawn_daemon()
    time.sleep(1.5)
    return 0


def install_task() -> int:
    if os.name != "nt":
        print("Linux 用 systemd/nohup 常驻：python host_runner.py --serve（或 --ensure 定时拉起）",
              file=sys.stderr)
        return 1
    exe = Path(sys.executable).with_name("pythonw.exe")
    cmd = [str(exe if exe.exists() else sys.executable), str(HERE / "host_runner.py"),
           "--root", str(ROOT), "--state", str(STATE), "--ensure"]
    tr = '"' + '" "'.join(cmd) + '"'
    proc = subprocess.run(["schtasks", "/Create", "/F", "/SC", "MINUTE", "/MO", "1",
                           "/TN", TASK_NAME, "/TR", tr], capture_output=True)
    print((proc.stdout or b"").decode("utf-8", "replace").strip())
    print((proc.stderr or b"").decode("utf-8", "replace").strip())
    if proc.returncode == 0:
        ensure()
    return proc.returncode


def uninstall_task() -> int:
    pid = _running_pid()
    if pid:
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True)
    HEARTBEAT.unlink(missing_ok=True)
    if os.name != "nt":
        return 0
    proc = subprocess.run(["schtasks", "/Delete", "/F", "/TN", TASK_NAME], capture_output=True)
    print((proc.stdout or b"").decode("utf-8", "replace").strip())
    return proc.returncode


def selftest() -> int:
    assert _url_ok("http://127.0.0.1:5173/") and _url_ok("http://localhost:3000/x")
    assert not _url_ok("https://evil.example/") and not _url_ok("file:///etc/passwd")
    for bad in ("-x", "pixi.js --force", "a b", "foo;rm -rf /"):
        try:
            _npm_args({"install": bad})
        except (ValueError, FileNotFoundError):
            continue
        raise AssertionError(f"应拒绝包名：{bad}")
    try:
        _npm_args({"install": "x", "script": "build"})
    except ValueError:
        pass
    else:
        raise AssertionError("install 与 script 必须二选一")
    print("selftest ok")
    return 0


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    args = sys.argv[1:]
    if "--serve" in args:
        return serve()
    if "--ensure" in args:
        return ensure()
    if "--selftest" in args:
        return selftest()
    if "--install-task" in args:
        return install_task()
    if "--uninstall-task" in args:
        return uninstall_task()
    return once(force="--force" in args)


if __name__ == "__main__":
    sys.exit(main())
