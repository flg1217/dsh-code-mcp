"""Isolated integration checks for the bundled code-mcp runtime.

Spawns server.py and host_runner.py on a private port/state directory and
verifies per-key folder authorization. Never touches an existing 8931 bridge.
"""

from __future__ import annotations

import json
import os
import base64
import hashlib
import http.client
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "runtime"
BRIDGE_CALLS: list[dict] = []


class _FakeBridgeHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args) -> None:
        return

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        payload = json.loads(self.rfile.read(length) or b"{}")
        BRIDGE_CALLS.append({
            "token": self.headers.get("X-Code-Mcp-Bridge"),
            "payload": payload,
        })
        if payload.get("action") == "tool_call_feedback":
            reply = {"ok": True, "data": {
                "delivered": True,
                "scheduler_session_id": (payload.get("args") or {}).get("scheduler_session_id"),
                "delivery": "steer",
            }}
        else:
            reply = {"ok": False, "error": "unexpected bridge action"}
        raw = json.dumps(reply, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def request(method: str, url: str, body: dict | None = None, token: str | None = None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8") or "{}")


def mcp(base: str, token: str, method: str, params: dict | None = None):
    status, payload = request("POST", f"{base}/mcp", {
        "jsonrpc": "2.0", "id": 1, "method": method, "params": params or {},
    }, token)
    assert status == 200, (status, payload)
    return payload


def call_tool(base: str, token: str, name: str, arguments: dict | None = None):
    payload = mcp(base, token, "tools/call", {"name": name, "arguments": arguments or {}})
    result = payload["result"]
    text = result["content"][0]["text"]
    return result.get("isError", False), text


def raw_http(method: str, url: str, body=None, headers: dict | None = None):
    parsed = urllib.parse.urlparse(url)
    conn = http.client.HTTPConnection(parsed.hostname, parsed.port or 80, timeout=10)
    path = parsed.path + (("?" + parsed.query) if parsed.query else "")
    data = body.encode("utf-8") if isinstance(body, str) else body
    conn.request(method, path, body=data, headers=headers or {})
    response = conn.getresponse()
    payload = response.read()
    result_headers = {key.lower(): value for key, value in response.getheaders()}
    status = response.status
    conn.close()
    return status, result_headers, payload


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)


def main() -> int:
    temp = Path(tempfile.mkdtemp(prefix="dsh-code-mcp-test-"))
    state = temp / "state"
    root_a = temp / "project-a"
    root_b = temp / "project-b"
    root_c = temp / "project-c"
    root_a_wt = temp / "project-a_wt"
    for directory in (state, root_a, root_b, root_c):
        directory.mkdir(parents=True)
    (state / "shots").mkdir(parents=True)
    (state / "shots" / "demo.png").write_bytes(b"PNGDATA")
    (root_a / "hello.txt").write_text("hello-a", encoding="utf-8")
    (root_b / "secret.txt").write_text("secret-b", encoding="utf-8")
    (root_c / "other.txt").write_text("other-c", encoding="utf-8")
    git(root_a, "init", "-q")
    git(root_a, "config", "user.email", "runtime-test@example.invalid")
    git(root_a, "config", "user.name", "Code MCP Runtime Test")
    git(root_a, "add", "hello.txt")
    git(root_a, "commit", "-q", "-m", "initial")
    git(root_a, "worktree", "add", "-b", "runtime-initial", str(root_a_wt))
    (root_a_wt / "hello-wt.txt").write_text("hello-wt", encoding="utf-8")

    commands_path = state / "commands.json"
    commands_path.write_text(json.dumps({
        "commands": [{
            "id": "echo",
            "title": "Echo",
            "description": "test command",
            "timeoutSeconds": 30,
            "parameters": {
                "text": {"type": "string", "required": True, "pattern": "^[A-Za-z0-9 _.-]{1,40}$"},
            },
            "steps": [{
                "name": "echo",
                "program": sys.executable,
                "args": ["-c", "import sys; print(sys.argv[1])", "${text}"],
                "cwd": ".",
            }],
        }],
    }), encoding="utf-8")

    port = free_port()
    bridge_server = ThreadingHTTPServer(("127.0.0.1", free_port()), _FakeBridgeHandler)
    threading.Thread(target=bridge_server.serve_forever, daemon=True).start()
    bridge_port = bridge_server.server_address[1]
    config = {
        "host": "127.0.0.1",
        "port": port,
        "callbackPort": free_port(),
        "stateDir": str(state),
        "commandConfigPath": str(commands_path),
        "baseRoot": str(root_a),
        "subagentEnabled": False,
        "dshBridgeUrl": f"http://127.0.0.1:{bridge_port}",
        "dshBridgeToken": "bridge-test-token",
        "keys": [
            {"id": "k1", "name": "only-a", "token": "key-a-token", "paths": [str(root_a)],
             "schedulerSessionId": "session-scheduler"},
            {"id": "k2", "name": "a-and-b", "token": "key-ab-token", "paths": [str(root_a), str(root_b)], "allowWorktrees": False},
            {"id": "k3", "name": "empty-paths", "token": "key-empty-token", "paths": [str(root_c.parent / "missing")]},
            {"id": "k4", "name": "feedback", "token": "key-feedback-token", "paths": [str(root_a)],
             "schedulerSessionId": " session-scheduler "},
        ],
    }
    config_path = state / "code-mcp-config.json"
    config_path.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")

    env = dict(os.environ)
    env["CODE_MCP_CONFIG"] = str(config_path)
    env["PYTHONIOENCODING"] = "utf-8"
    server_log_path = state / "test-server.log"
    runner_log_path = state / "test-runner.log"
    server_log_file = server_log_path.open("wb")
    runner_log_file = runner_log_path.open("wb")
    runner = subprocess.Popen(
        [sys.executable, str(RUNTIME / "host_runner.py"), "--config", str(config_path), "--serve"],
        cwd=str(RUNTIME), env=env, stdout=runner_log_file, stderr=subprocess.STDOUT,
    )
    server = subprocess.Popen(
        [sys.executable, str(RUNTIME / "server.py"), "--config", str(config_path)],
        cwd=str(RUNTIME), env=env, stdout=server_log_file, stderr=subprocess.STDOUT,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                status, health = request("GET", f"{base}/healthz")
                if status == 200 and health.get("runner_online"):
                    break
            except Exception:
                pass
            time.sleep(0.25)
        else:
            details = []
            for name, process, log_path in (("server", server, server_log_path), ("runner", runner, runner_log_path)):
                if process.poll() is not None:
                    details.append(f"{name} exit={process.returncode}: {log_path.read_bytes().decode('utf-8', 'replace')[-2000:]}")
                else:
                    details.append(f"{name} still running")
            raise AssertionError("runtime did not become healthy: " + " | ".join(details))

        assert health["auth"] == "keys" and health["keys"] == 3, health

        init = mcp(base, "key-a-token", "initialize")
        assert init["result"]["serverInfo"]["name"] == "code-mcp"
        instructions = init["result"].get("instructions", "")
        assert "直接向用户反馈" in instructions and "内部子代理不要调用" in instructions, instructions
        listed_tools = mcp(base, "key-a-token", "tools/list")["result"]["tools"]
        feedback_tool = next(tool for tool in listed_tools if tool["name"] == "tool_call_feedback")
        assert "直接向用户反馈" in feedback_tool["description"], feedback_tool["description"]
        assert "内部子代理不要调用" in feedback_tool["description"], feedback_tool["description"]
        assert "直接反馈给用户的完整消息" in feedback_tool["inputSchema"]["properties"]["message"]["description"]

        err, text = call_tool(base, "key-a-token", "list_roots")
        assert not err, text
        roots_a = json.loads(text)
        assert [r["name"] for r in roots_a["roots"]] == ["project-a", "project-a_wt"], roots_a
        err, text = call_tool(base, "key-a-token", "read_file", {"path": "hello-wt.txt", "root": "project-a_wt"})
        assert not err and "hello-wt" in text, (err, text)

        err, text = call_tool(base, "key-a-token", "list_commands")
        assert not err, text
        listed = json.loads(text)
        assert [item["id"] for item in listed["commands"]] == ["echo"], listed
        err, text = call_tool(base, "key-a-token", "run_command", {
            "command_id": "echo", "params": {"text": "hello extension"},
        })
        assert not err and "hello extension" in text, (err, text)
        err, text = call_tool(base, "key-a-token", "run_command", {
            "command_id": "echo", "params": {"text": "bad;rm"},
        })
        assert err and "pattern" in text, (err, text)

        status, _ = request("POST", f"{base}/mcp", {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}, "bad-token")
        assert status == 401, status

        err, text = call_tool(base, "key-a-token", "read_file", {"path": "hello.txt"})
        assert not err and "hello-a" in text, (err, text)
        err, text = call_tool(base, "key-a-token", "read_file", {"path": str(root_b / "secret.txt")})
        assert err, (err, text)
        err, text = call_tool(base, "key-a-token", "read_file", {"path": "secret.txt", "root": "project-b"})
        assert err, (err, text)

        err, text = call_tool(base, "key-ab-token", "list_roots")
        assert not err, text
        roots_ab = json.loads(text)
        assert [r["name"] for r in roots_ab["roots"]] == ["project-a", "project-b"], roots_ab
        err, text = call_tool(base, "key-ab-token", "read_file", {"path": "hello-wt.txt", "root": "project-a_wt"})
        assert err, (err, text)
        err, text = call_tool(base, "key-ab-token", "read_file", {"path": "secret.txt", "root": "project-b"})
        assert not err and "secret-b" in text, (err, text)

        # ---- Real-time normative worktree discovery (no process reload) ----
        # Non-normative / fake siblings must never appear.
        bad_dir = temp / "project-a_bad"
        (bad_dir / ".git").mkdir(parents=True)
        (bad_dir / "bad.txt").write_text("bad", encoding="utf-8")
        fake_dir = temp / "project-a_fake"
        fake_dir.mkdir(parents=True)
        (fake_dir / ".git").write_text("gitdir: ../missing-admin-dir\n", encoding="utf-8")
        plain_dir = temp / "project-a_plain"
        plain_dir.mkdir(parents=True)
        empty_suffix_dir = temp / "project-a_"
        empty_suffix_dir.mkdir(parents=True)
        # A real linked worktree with a non-normative name must still be ignored.
        non_normative_wt = temp / "project-a-extra"
        git(root_a, "worktree", "add", "-b", "runtime-extra", str(non_normative_wt))
        (non_normative_wt / "extra.txt").write_text("extra", encoding="utf-8")
        err, text = call_tool(base, "key-a-token", "list_roots")
        assert not err, text
        root_names = [r["name"] for r in json.loads(text)["roots"]]
        for ignored in ("project-a_bad", "project-a_fake", "project-a_plain", "project-a_", "project-a-extra"):
            assert ignored not in root_names, (ignored, root_names)
        for ignored in ("project-a_bad", "project-a_fake", "project-a_plain", "project-a_", "project-a-extra"):
            err, text = call_tool(base, "key-a-token", "read_file", {"path": "bad.txt", "root": ignored})
            assert err, (ignored, err, text)

        # Create a normative sibling Git worktree while both Python processes are already running.
        dynamic_wt = temp / "project-a_dynamic"
        git(root_a, "worktree", "add", "-b", "runtime-dynamic", str(dynamic_wt))
        (dynamic_wt / "new-wt.txt").write_text("new-worktree-ok", encoding="utf-8")
        (dynamic_wt / "package.json").write_text(json.dumps({
            "name": "worktree-host-check", "private": True,
            "scripts": {"ping": "node -e \"console.log('wt-host-ping')\""},
        }), encoding="utf-8")

        err, text = call_tool(base, "key-a-token", "list_roots")
        assert not err, text
        roots_a_live = json.loads(text)
        assert [r["name"] for r in roots_a_live["roots"]] == [
            "project-a", "project-a_dynamic", "project-a_wt",
        ], roots_a_live
        assert next(r for r in roots_a_live["roots"] if r["name"] == "project-a_dynamic")["worktree"] is True
        err, text = call_tool(base, "key-a-token", "read_file", {
            "path": "new-wt.txt", "root": "project-a_dynamic",
        })
        assert not err and "new-worktree-ok" in text, (err, text)
        # host_runner must resolve the same live root alias too.
        err, text = call_tool(base, "key-a-token", "run_npm", {
            "script": "ping", "root": "project-a_dynamic", "wait_seconds": 30,
        })
        assert not err and "wt-host-ping" in text, (err, text)

        # allowWorktrees=false key must neither see nor access the new sibling worktree.
        err, text = call_tool(base, "key-ab-token", "list_roots")
        assert not err, text
        roots_ab_live = json.loads(text)
        assert [r["name"] for r in roots_ab_live["roots"]] == ["project-a", "project-b"], roots_ab_live
        err, text = call_tool(base, "key-ab-token", "read_file", {
            "path": "new-wt.txt", "root": "project-a_dynamic",
        })
        assert err, (err, text)
        assert (root_a / "hello.txt").read_text(encoding="utf-8") == "hello-a"

        # Concurrent list checks after creation must all see the fresh worktree.
        with ThreadPoolExecutor(max_workers=8) as pool:
            concurrent = list(pool.map(
                lambda _: call_tool(base, "key-a-token", "list_roots"), range(8)))
        for err, text in concurrent:
            assert not err, text
            assert "project-a_dynamic" in [r["name"] for r in json.loads(text)["roots"]], text

        # Remove the worktree on disk: it must disappear immediately for both list_roots and tool access.
        git(root_a, "worktree", "remove", "--force", str(dynamic_wt))
        err, text = call_tool(base, "key-a-token", "list_roots")
        assert not err, text
        roots_a_after = json.loads(text)
        assert [r["name"] for r in roots_a_after["roots"]] == ["project-a", "project-a_wt"], roots_a_after
        err, text = call_tool(base, "key-a-token", "read_file", {
            "path": "new-wt.txt", "root": "project-a_dynamic",
        })
        assert err, (err, text)
        err, text = call_tool(base, "key-a-token", "run_npm", {
            "script": "ping", "root": "project-a_dynamic", "wait_seconds": 5,
        })
        assert err, (err, text)
        with ThreadPoolExecutor(max_workers=8) as pool:
            concurrent_after = list(pool.map(
                lambda _: call_tool(base, "key-a-token", "list_roots"), range(8)))
        for err, text in concurrent_after:
            assert not err, text
            assert "project-a_dynamic" not in [r["name"] for r in json.loads(text)["roots"]], text

        status, _ = request("POST", f"{base}/mcp", {
            "jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {},
        }, "key-empty-token")
        assert status == 401, status

        # An unauthenticated request is rejected before any tool dispatch.
        status, _ = request("POST", f"{base}/mcp", {
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "read_file", "arguments": {"path": "hello.txt"}},
        })
        assert status == 401, status

        # Globally disabled subagents fail fast for every key, before touching the DSH bridge.
        for tool_name, arguments in (
                ("spawn_agent", {"task_name": "x", "message": "y", "request_id": "disabled-1"}),
                ("list_agents", {}),
                ("wait_agent", {"run_ids": ["run_disabled"]}),
                ("send_message", {"agent_id": "ag_disabled", "message": "x", "request_id": "disabled-2"}),
                ("followup_task", {"agent_id": "ag_disabled", "message": "x", "request_id": "disabled-3"}),
                ("interrupt_agent", {"agent_id": "ag_disabled", "run_id": "run_disabled"}),
                ("notify_parent", {"message": "should not deliver"}),
                ("list_agent_messages", {}),
                ("ack_agent_messages", {"message_ids": ["msg_disabled"]})):
            try:
                err, text = call_tool(base, "key-a-token", tool_name, arguments)
            except Exception as exc:
                raise AssertionError(f"disabled-subagent call failed for {tool_name}: {exc}") from exc
            assert err and "已全局禁用子代理功能" in text and tool_name in text, (tool_name, err, text)
        err, text = call_tool(base, "key-a-token", "get_current_session_info")
        assert not err and "conversation_id" in text, (err, text)
        assert not BRIDGE_CALLS, BRIDGE_CALLS

        # Feedback stays available while subagents are globally disabled; no scheduler still reports nobody receives it.
        err, text = call_tool(base, "key-ab-token", "tool_call_feedback", {"message": "no receiver"})
        assert err and "没有主代理在接收" in text, (err, text)
        assert not BRIDGE_CALLS, BRIDGE_CALLS

        # A key with a scheduler forwards feedback through the DSH bridge even while subagents are globally disabled.
        err, text = call_tool(base, "key-feedback-token", "tool_call_feedback", {"message": "read_file 已完成 hello.txt"})
        assert not err, (err, text)
        delivered = json.loads(text)
        assert delivered["delivered"] is True and delivered["scheduler_session_id"] == "session-scheduler", delivered
        assert len(BRIDGE_CALLS) == 1, BRIDGE_CALLS
        call = BRIDGE_CALLS[0]
        assert call["token"] == "bridge-test-token", call
        assert call["payload"] == {
            "action": "tool_call_feedback",
            "caller_id": "key_k4",
            "args": {
                "scheduler_session_id": "session-scheduler",
                "message": "read_file 已完成 hello.txt",
                "key_id": "k4",
                "key_name": "feedback",
            },
        }, call
        err, text = call_tool(base, "key-a-token", "tool_call_feedback", {"message": "static caller while disabled"})
        assert not err, (err, text)
        assert len(BRIDGE_CALLS) == 2, BRIDGE_CALLS
        assert BRIDGE_CALLS[1]["payload"] == {
            "action": "tool_call_feedback",
            "caller_id": "key_k1",
            "args": {
                "scheduler_session_id": "session-scheduler",
                "message": "static caller while disabled",
                "key_id": "k1",
                "key_name": "only-a",
            },
        }, BRIDGE_CALLS[1]
        err, text = call_tool(base, "key-feedback-token", "tool_call_feedback", {"message": "   "})
        assert err and "message 必须是非空字符串" in text, (err, text)
        assert len(BRIDGE_CALLS) == 2, BRIDGE_CALLS

        # OAuth 2.1 discovery, dynamic registration, PKCE authorization and key-scoped access.
        status, _, raw = raw_http("GET", f"{base}/.well-known/oauth-protected-resource")
        assert status == 200, status
        resource = json.loads(raw)
        assert resource["resource"] == f"{base}/mcp", resource
        assert resource["authorization_servers"] == [base], resource
        status, _, raw = raw_http("GET", f"{base}/.well-known/oauth-authorization-server")
        assert status == 200, status
        server_meta = json.loads(raw)
        assert server_meta["authorization_endpoint"] == f"{base}/authorize", server_meta
        assert server_meta["token_endpoint"] == f"{base}/token", server_meta
        redirect_uri = "http://127.0.0.1:9/callback"
        status, _, raw = raw_http("POST", f"{base}/register", json.dumps({
            "redirect_uris": [redirect_uri], "client_name": "runtime-test", "token_endpoint_auth_method": "none",
        }), {"Content-Type": "application/json"})
        assert status == 201, (status, raw)
        client_id = json.loads(raw)["client_id"]
        verifier = "test-verifier-" + "x" * 32
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        query = urllib.parse.urlencode({
            "response_type": "code", "client_id": client_id, "redirect_uri": redirect_uri,
            "code_challenge": challenge, "code_challenge_method": "S256", "state": "state-1",
            "scope": "code:read code:write",
        })
        status, _, raw = raw_http("GET", f"{base}/authorize?{query}")
        assert status == 200, status
        auth_page = raw.decode("utf-8")
        assert 'name="access_key"' in auth_page and 'name="req"' in auth_page, auth_page[:500]
        request_id = re.search(r'name="req" value="([^"]+)"', auth_page).group(1)
        status, _, _ = raw_http("POST", f"{base}/authorize", urllib.parse.urlencode({
            "req": request_id, "access_key": "wrong-key",
        }), {"Content-Type": "application/x-www-form-urlencoded"})
        assert status == 403, status
        status, headers, _ = raw_http("POST", f"{base}/authorize", urllib.parse.urlencode({
            "req": request_id, "access_key": "key-a-token",
        }), {"Content-Type": "application/x-www-form-urlencoded"})
        assert status == 302, (status, headers)
        location = urllib.parse.urlparse(headers["location"])
        auth_code = urllib.parse.parse_qs(location.query)["code"][0]
        assert urllib.parse.parse_qs(location.query)["state"] == ["state-1"]
        status, _, raw = raw_http("POST", f"{base}/token", urllib.parse.urlencode({
            "grant_type": "authorization_code", "code": auth_code, "client_id": client_id,
            "redirect_uri": redirect_uri, "code_verifier": verifier,
        }), {"Content-Type": "application/x-www-form-urlencoded"})
        assert status == 200, (status, raw)
        tokens = json.loads(raw)
        access_token = tokens["access_token"]
        assert access_token.startswith("cmc_"), access_token
        oauth_init = mcp(base, access_token, "initialize")
        assert oauth_init["result"]["serverInfo"]["name"] == "code-mcp"
        err, text = call_tool(base, access_token, "list_roots")
        assert not err, text
        assert [root["name"] for root in json.loads(text)["roots"]] == ["project-a", "project-a_wt"], text
        err, text = call_tool(base, access_token, "read_file", {"path": "secret.txt", "root": "project-b"})
        assert err, (err, text)
        status, _, _ = raw_http("GET", f"{base}/shots/demo.png")
        assert status == 401, status
        status, _, raw = raw_http("GET", f"{base}/shots/demo.png", headers={"Authorization": f"Bearer {access_token}"})
        assert status == 200 and raw == b"PNGDATA", (status, raw)
        status, _, raw = raw_http("POST", f"{base}/token", urllib.parse.urlencode({
            "grant_type": "refresh_token", "refresh_token": tokens["refresh_token"], "client_id": client_id,
        }), {"Content-Type": "application/x-www-form-urlencoded"})
        assert status == 200, (status, raw)
        refreshed = json.loads(raw)["access_token"]
        mcp(base, refreshed, "initialize")
        err, text = call_tool(base, access_token, "tool_call_feedback", {"message": "oauth caller"})
        assert not err, (err, text)
        assert len(BRIDGE_CALLS) == 3, BRIDGE_CALLS
        assert BRIDGE_CALLS[2]["payload"]["args"]["key_id"] == "k1", BRIDGE_CALLS[2]
        assert BRIDGE_CALLS[2]["payload"]["args"]["message"] == "oauth caller", BRIDGE_CALLS[2]

        print("runtime authorization checks passed")
        return 0
    finally:
        bridge_server.shutdown()
        bridge_server.server_close()
        for process in (server, runner):
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
        server_log_file.close()
        runner_log_file.close()
        shutil.rmtree(temp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
