"""Shared plugin-mode configuration for the dsh-code-mcp runtime.

The dsh plugin writes one JSON document (path passed with --config or
CODE_MCP_CONFIG) containing its listen address, state directory and the
key -> accessible folders policy. Both server.py and host_runner.py read the
same file so root aliases and workspaces stay identical.

When no config file is supplied the legacy standalone behavior (single
--root, sibling worktree discovery) is preserved unchanged.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def _arg(argv: list[str], name: str) -> str | None:
    for index, item in enumerate(argv):
        if item == f"--{name}" and index + 1 < len(argv):
            return argv[index + 1]
        if item.startswith(f"--{name}="):
            return item.split("=", 1)[1]
    return None


def config_path() -> Path | None:
    raw = _arg(sys.argv[1:], "config") or os.environ.get("CODE_MCP_CONFIG")
    if not raw or not str(raw).strip():
        return None
    return Path(raw).expanduser().resolve()


def load_config(path: Path | None = None) -> dict | None:
    target = path or config_path()
    if target is None:
        return None
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _resolve_dir(raw: object) -> Path | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        candidate = Path(raw.strip()).expanduser()
        if not candidate.is_absolute():
            candidate = Path.cwd() / candidate
        return candidate.resolve()
    except OSError:
        return None


def _norm_key(path: Path) -> str:
    return os.path.normcase(str(path))


def _discover_worktrees(path: Path) -> list[Path]:
    """Same-parent `<boundDirName>_*` Git worktrees (legacy code-mcp convention)."""
    if not path.is_dir():
        return []
    prefix = path.name + "_"
    try:
        items = sorted(path.parent.iterdir(), key=lambda item: item.name)
    except OSError:
        return []
    found: list[Path] = []
    for item in items:
        if not item.name.startswith(prefix):
            continue
        if not item.is_dir():
            continue
        if not (item / ".git").exists():
            continue
        found.append(item.resolve())
    return found


def _ordered_paths(config: dict) -> list[str]:
    ordered: list[str] = []
    base = config.get("baseRoot")
    if isinstance(base, str) and base.strip():
        ordered.append(base.strip())
    keys = config.get("keys")
    if not isinstance(keys, list):
        return ordered
    key_entries: list[tuple[dict, list[str]]] = []
    for item in keys:
        if not isinstance(item, dict):
            continue
        paths = item.get("paths")
        if not isinstance(paths, list):
            continue
        raw_paths = [raw.strip() for raw in paths if isinstance(raw, str) and raw.strip()]
        if not raw_paths:
            continue
        key_entries.append((item, raw_paths))
        ordered.extend(raw_paths)
    for item, raw_paths in key_entries:
        if item.get("allowWorktrees", True) is False:
            continue
        for raw in raw_paths:
            resolved = _resolve_dir(raw)
            if resolved is None:
                continue
            ordered.extend(str(worktree) for worktree in _discover_worktrees(resolved))
    return ordered


def build_roots(config: dict, legacy_base: Path | None = None) -> tuple[Path, dict[str, Path]]:
    """Build the deterministic root alias table shared by both processes."""
    roots: dict[str, Path] = {}
    by_norm: dict[str, str] = {}
    used_names: set[str] = set()

    for raw in _ordered_paths(config):
        resolved = _resolve_dir(raw)
        if resolved is None or not resolved.is_dir():
            continue
        norm = _norm_key(resolved)
        if norm in by_norm:
            continue
        base_name = resolved.name or resolved.drive.replace(":", "") or "root"
        name = base_name
        suffix = 2
        while name in used_names:
            name = f"{base_name}-{suffix}"
            suffix += 1
        used_names.add(name)
        by_norm[norm] = name
        roots[name] = resolved

    if not roots:
        # Plugin mode with no valid bound folders must not expose the runtime
        # working directory. Point the fallback at a harmless missing sentinel;
        # per-key authorization already denies every call in this state.
        state_dir = _resolve_dir(config.get("stateDir")) or Path.cwd()
        fallback = (state_dir / ".no-accessible-roots").resolve()
        roots[fallback.name] = fallback
        by_norm[_norm_key(fallback)] = next(iter(roots))

    requested_base = _resolve_dir(config.get("baseRoot"))
    base_root = None
    if requested_base is not None and _norm_key(requested_base) in by_norm:
        base_root = roots[by_norm[_norm_key(requested_base)]]
    if base_root is None:
        base_root = roots[next(iter(roots))]
    return base_root, roots


def build_key_policy(config: dict, roots: dict[str, Path]) -> dict[str, dict]:
    """Return token -> {id, name, roots:[alias], paths:[absolute]} for valid keys."""
    name_by_norm: dict[str, str] = {_norm_key(path): name for name, path in roots.items()}
    policy: dict[str, dict] = {}
    keys = config.get("keys")
    if not isinstance(keys, list):
        return policy
    for index, item in enumerate(keys):
        if not isinstance(item, dict):
            continue
        token = item.get("token")
        if not isinstance(token, str) or not token.strip():
            continue
        token = token.strip()
        aliases: list[str] = []
        absolute_paths: list[str] = []
        paths = item.get("paths")
        raw_paths = paths if isinstance(paths, list) else []
        for raw in raw_paths:
            resolved = _resolve_dir(raw)
            if resolved is None:
                continue
            alias = name_by_norm.get(_norm_key(resolved))
            if alias is None:
                continue
            if alias not in aliases:
                aliases.append(alias)
                absolute_paths.append(str(roots[alias]))
        if item.get("allowWorktrees", True) is not False:
            for raw in raw_paths:
                resolved = _resolve_dir(raw)
                if resolved is None:
                    continue
                for worktree in _discover_worktrees(resolved):
                    alias = name_by_norm.get(_norm_key(worktree))
                    if alias is None or alias in aliases:
                        continue
                    aliases.append(alias)
                    absolute_paths.append(str(roots[alias]))
        if not aliases:
            # A key with no existing bound folder is unusable and must not
            # authenticate MCP calls (neither file tools nor agent metadata).
            continue
        policy[token] = {
            "id": str(item.get("id") or f"key-{index + 1}"),
            "name": str(item.get("name") or f"Key {index + 1}"),
            "roots": aliases,
            "paths": absolute_paths,
        }
    return policy
