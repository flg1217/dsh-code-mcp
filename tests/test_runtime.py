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
import time
import urllib.error
import urllib.request
import urllib.parse
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "runtime"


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


def main() -> int:
    temp = Path(tempfile.mkdtemp(prefix="dsh-code-mcp-test-"))
    state = temp / "state"
    root_a = temp / "project-a"
    root_b = temp / "project-b"
    root_c = temp / "project-c"
    root_a_wt = temp / "project-a_wt"
    for directory in (state, root_a, root_b, root_c, root_a_wt, root_a_wt / ".git"):
        directory.mkdir(parents=True)
    (state / "shots").mkdir(parents=True)
    (state / "shots" / "demo.png").write_bytes(b"PNGDATA")
    (root_a / "hello.txt").write_text("hello-a", encoding="utf-8")
    (root_b / "secret.txt").write_text("secret-b", encoding="utf-8")
    (root_c / "other.txt").write_text("other-c", encoding="utf-8")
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
    config = {
        "host": "127.0.0.1",
        "port": port,
        "callbackPort": free_port(),
        "stateDir": str(state),
        "commandConfigPath": str(commands_path),
        "baseRoot": str(root_a),
        "keys": [
            {"id": "k1", "name": "only-a", "token": "key-a-token", "paths": [str(root_a)]},
            {"id": "k2", "name": "a-and-b", "token": "key-ab-token", "paths": [str(root_a), str(root_b)], "allowWorktrees": False},
            {"id": "k3", "name": "empty-paths", "token": "key-empty-token", "paths": [str(root_c.parent / "missing")]},
        ],
    }
    config_path = state / "code-mcp-config.json"
    config_path.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")

    env = dict(os.environ)
    env["CODE_MCP_CONFIG"] = str(config_path)
    env["PYTHONIOENCODING"] = "utf-8"
    runner = subprocess.Popen(
        [sys.executable, str(RUNTIME / "host_runner.py"), "--config", str(config_path), "--serve"],
        cwd=str(RUNTIME), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    server = subprocess.Popen(
        [sys.executable, str(RUNTIME / "server.py"), "--config", str(config_path)],
        cwd=str(RUNTIME), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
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
            for name, process in (("server", server), ("runner", runner)):
                if process.poll() is not None:
                    details.append(f"{name} exit={process.returncode}: {process.stdout.read().decode('utf-8', 'replace')[-2000:]}")
                else:
                    details.append(f"{name} still running")
            raise AssertionError("runtime did not become healthy: " + " | ".join(details))

        assert health["auth"] == "keys" and health["keys"] == 2, health

        init = mcp(base, "key-a-token", "initialize")
        assert init["result"]["serverInfo"]["name"] == "code-mcp"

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

        print("runtime authorization checks passed")
        return 0
    finally:
        for process in (server, runner):
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
        shutil.rmtree(temp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
