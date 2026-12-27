#!/usr/bin/env python3
"""code-mcp 扩展：远程测试服务反向代理（供 dot 云电脑浏览器经现有隧道访问本地测试实例）。

- 配置文件：<插件 stateDir>/remote-test-services.json（默认与 code-mcp-config.json 同目录），按 mtime 热重载。
  格式：{"services": [{"name": "company", "hostname": "...", "targetUrl": "http://127.0.0.1:5181", "apiTargetUrl": "http://127.0.0.1:10961"}]}
- 鉴权：复用 code-mcp-config.json 中 keys 的静态 MCP 访问密钥（每次热读，不打印密钥）。
  支持 Authorization: Bearer <key>，或浏览器首次以 ?access_key=<key> 访问换取 HttpOnly 会话 Cookie 后 302 到干净 URL。
  Cookie 为 host-only 且不含明文密钥（随机 sid），不同测试子域名互不相同、互不透传。无有效凭据一律 401。
- 监听 127.0.0.1（默认 8935），不在局域网直接暴露；由 Cloudflare Tunnel 的 Public Hostname 指向本端口。
"""
from __future__ import annotations

import argparse
import http.client
import http.cookies
import json
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

HOP_HEADERS = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "transfer-encoding", "upgrade", "content-length", "host",
}
SESSION_COOKIE = "code_mcp_rt_session"
SESSION_TTL = 24 * 3600


class State:
    def __init__(self, mcp_config: Path, services_path: Path):
        self.mcp_config = mcp_config
        self.services_path = services_path
        self.lock = threading.Lock()
        self.cache: dict[str, object] = {}
        self.mtimes: dict[str, float] = {}
        self.sessions: dict[str, float] = {}

    def _cached_json(self, path: Path, key: str) -> dict:
        try:
            mtime = path.stat().st_mtime
        except OSError:
            return self.cache.get(key, {}) if isinstance(self.cache.get(key), dict) else {}
        if self.mtimes.get(key) != mtime:
            try:
                self.cache[key] = json.loads(path.read_text(encoding="utf-8"))
                self.mtimes[key] = mtime
            except Exception:
                pass
        val = self.cache.get(key, {})
        return val if isinstance(val, dict) else {}

    def keys(self) -> set[str]:
        cfg = self._cached_json(self.mcp_config, "mcp")
        raw_keys = cfg.get("keys") if isinstance(cfg.get("keys"), list) else []
        out = set()
        for item in raw_keys:
            if isinstance(item, dict) and isinstance(item.get("token"), str) and item["token"].strip():
                out.add(item["token"].strip())
        return out

    def services(self) -> list[dict]:
        # 优先使用插件面板写入 code-mcp-config.json 的 remoteTestServices（localPort/apiPort 模型，热加载）
        cfg = self._cached_json(self.mcp_config, "mcp")
        raw_panel = cfg.get("remoteTestServices") if isinstance(cfg.get("remoteTestServices"), list) else []
        out: list[dict] = []
        for s in raw_panel:
            if not isinstance(s, dict) or not s.get("hostname"):
                continue
            try:
                lp = int(s.get("localPort"))
                ap = int(s.get("apiPort", 10961))
            except Exception:
                continue
            out.append({
                "name": s.get("name") or s["hostname"],
                "hostname": str(s["hostname"]).lower(),
                "targetUrl": f"http://127.0.0.1:{lp}",
                "apiTargetUrl": f"http://127.0.0.1:{ap}",
            })
        if out:
            return out
        raw = self._cached_json(self.services_path, "services").get("services")
        raw = raw if isinstance(raw, list) else []
        return [s for s in raw if isinstance(s, dict) and s.get("hostname") and (s.get("targetUrl") or s.get("staticDir"))]

    def new_session(self) -> str:
        sid = secrets.token_urlsafe(24)
        with self.lock:
            now = time.time()
            for k in [k for k, exp in self.sessions.items() if exp < now]:
                self.sessions.pop(k, None)
            self.sessions[sid] = now + SESSION_TTL
        return sid

    def valid_session(self, sid: str) -> bool:
        with self.lock:
            exp = self.sessions.get(sid, 0)
        return exp > time.time()


class ProxyHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "code-mcp-remote-test/1.0"
    state: State

    def log_message(self, fmt: str, *args) -> None:
        pass

    def _log(self, status: int, clean_path: str) -> None:
        sys.stderr.write(f"{time.strftime('%H:%M:%S')} {self.command} {clean_path} {status}\n")
        sys.stderr.flush()

    def _json(self, status: int, payload: dict, extra: list[tuple[str, str]] | None = None) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._raw(status, raw, "application/json; charset=utf-8", extra or [])
        self._log(status, urlparse(self.path).path)

    def _raw(self, status: int, raw: bytes, ctype: str, extra: list[tuple[str, str]], cache: str = "no-store") -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", cache)
        for k, v in extra:
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(raw)

    def _authorized(self, query: dict, cookies: http.cookies.SimpleCookie) -> tuple[bool, str | None]:
        auth = self.headers.get("Authorization", "")
        if auth.lower().startswith("bearer ") and auth[7:].strip() in self.state.keys():
            return True, None
        supplied = (query.get("access_key") or [""])[0]
        if supplied and supplied in self.state.keys():
            sid = self.state.new_session()
            return True, sid
        morsel = cookies.get(SESSION_COOKIE)
        if morsel and self.state.valid_session(morsel.value):
            return True, None
        return False, None

    def _handle(self) -> None:
        url = urlparse(self.path)
        path = url.path or "/"
        if path == "/__remote_test_health":
            return self._json(200, {"ok": True, "services": [s.get("name") for s in self.state.services()]})

        host_header = (self.headers.get("Host") or "").split(":")[0].lower()
        svc = None
        for s in self.state.services():
            hosts = [str(s.get("hostname", "")).lower()] + [str(h).lower() for h in (s.get("aliases") or [])]
            if host_header in hosts:
                svc = s
                break
        if svc is None:
            return self._json(404, {"error": "unknown remote test hostname"})

        query = parse_qs(url.query, keep_blank_values=True)
        cookies = http.cookies.SimpleCookie(self.headers.get("Cookie") or "")
        ok, new_sid = self._authorized(query, cookies)
        if not ok:
            return self._json(401, {"error": "invalid_token"}, [("WWW-Authenticate", "Bearer")])
        if new_sid is not None:
            # 302 到去掉 access_key 的干净 URL，并种下 HttpOnly 会话 Cookie
            rest = [f"{k}={v}" for k in query if k != "access_key" for v in query[k]]
            clean_path = path + (("?" + "&".join(rest)) if rest else "")
            cookie_val = f"{SESSION_COOKIE}={new_sid}; Path=/; HttpOnly; SameSite=Lax"
            raw = b""
            self._raw(302, raw, "text/plain; charset=utf-8", [("Location", clean_path), ("Set-Cookie", cookie_val)])
            self._log(302, path)
            return

        is_api = path == "/api" or path.startswith("/api/") or path.startswith("/socket.io")
        if not is_api and svc.get("staticDir"):
            return self._serve_static(Path(str(svc["staticDir"])).resolve(), path)
        target_base = (str(svc.get("apiTargetUrl") or svc.get("targetUrl")).rstrip("/")) if is_api else str(svc.get("targetUrl") or svc.get("apiTargetUrl")).rstrip("/")
        turl = urlparse(target_base)
        t_host = turl.hostname or "127.0.0.1"
        t_port = turl.port or (443 if turl.scheme == "https" else 80)

        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length > 0 else None

        fwd_headers: dict[str, str] = {}
        for k, v in self.headers.items():
            lk = k.lower()
            if lk in HOP_HEADERS or lk in ("cookie", "origin", "referer", "accept-encoding"):
                continue
            fwd_headers[k] = v
        fwd_headers["Host"] = turl.netloc
        fwd_headers["Origin"] = target_base
        ref = self.headers.get("Referer")
        if ref:
            public_origin = f"{self.headers.get('X-Forwarded-Proto', 'http')}://{self.headers.get('Host', '')}"
            fwd_headers["Referer"] = target_base + ref[len(public_origin):] if ref.startswith(public_origin) else target_base + "/"
        fwd_headers["Sec-Fetch-Site"] = "same-origin"
        # 不转发我们自己的会话 Cookie 给后端应用；保留用户应用自己的 Cookie
        cookie_items = [f"{c.key}={c.value}" for c in cookies.values() if c.key != SESSION_COOKIE]
        if cookie_items:
            fwd_headers["Cookie"] = "; ".join(cookie_items)
        if body is not None:
            fwd_headers["Content-Length"] = str(len(body))

        conn = http.client.HTTPConnection(t_host, t_port, timeout=90)
        try:
            conn.request(self.command, self.path, body=body, headers=fwd_headers)
            resp = conn.getresponse()
            raw = resp.read()
            out_extra: list[tuple[str, str]] = []
            public_origin = f"{self.headers.get('X-Forwarded-Proto', 'http')}://{self.headers.get('Host', '')}"
            for k, v in resp.getheaders():
                lk = k.lower()
                if lk in HOP_HEADERS or lk in ("content-type", "cache-control") or lk == "content-encoding":
                    continue
                if lk == "location":
                    v = v.replace(target_base, public_origin)
                out_extra.append((k, v))
            ctype = resp.getheader("Content-Type") or "application/octet-stream"
            self._raw(resp.status, raw, ctype, out_extra)
            self._log(resp.status, path)
        except Exception as exc:
            self._json(502, {"error": "remote test upstream unreachable", "detail": type(exc).__name__})
        finally:
            conn.close()

    def _serve_static(self, root: Path, path: str) -> None:
        import mimetypes
        from urllib.parse import unquote
        clean_rel = unquote(path).lstrip("/")
        target = (root / clean_rel).resolve() if clean_rel else root / "index.html"
        try:
            inside = target.is_relative_to(root)
        except Exception:
            inside = False
        if not inside:
            return self._json(403, {"error": "forbidden"})
        if target.is_dir():
            target = target / "index.html"
        if not target.is_file():
            target = root / "index.html"
        if not target.is_file():
            return self._json(404, {"error": "static snapshot not ready"})
        try:
            raw = target.read_bytes()
        except OSError:
            return self._json(500, {"error": "read failed"})
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if target.suffix == ".js":
            ctype = "application/javascript; charset=utf-8"
        elif target.suffix in (".html", ".svg"):
            ctype = ("text/html; charset=utf-8" if target.suffix == ".html" else "image/svg+xml")
        self._raw(200, raw, ctype, [], cache=("public, max-age=3600" if path.startswith("/assets/") else "no-store"))
        self._log(200, path)

    do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = _handle


class ThreadedServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128
    allow_reuse_address = True


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True, help="code-mcp-config.json 路径")
    parser.add_argument("--services-config", default="", help="remote-test-services.json 路径（默认同目录）")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8935)
    args = parser.parse_args()
    mcp_cfg = Path(args.config).resolve()
    svc_cfg = Path(args.services_config).resolve() if args.services_config else mcp_cfg.parent / "remote-test-services.json"
    ProxyHandler.state = State(mcp_cfg, svc_cfg)
    srv = ThreadedServer((args.host, args.port), ProxyHandler)
    sys.stderr.write(f"remote-test proxy listening on http://{args.host}:{args.port} config={svc_cfg}\n")
    sys.stderr.flush()
    srv.serve_forever()


if __name__ == "__main__":
    main()
