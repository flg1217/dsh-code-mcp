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
import re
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


def _read_first_line(path: Path) -> str | None:
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            return handle.readline().strip()
    except OSError:
        return None


def _is_git_worktree(path: Path) -> bool:
    """A linked Git worktree has a `.git` file pointing at a worktrees admin dir."""
    marker = path / ".git"
    try:
        if not marker.is_file():
            return False
    except OSError:
        return False
    line = _read_first_line(marker)
    if not line or not line.lower().startswith("gitdir:"):
        return False
    raw = line.split(":", 1)[1].strip()
    if not raw:
        return False
    try:
        gitdir = (Path(raw) if Path(raw).is_absolute() else path / raw).resolve()
        if not gitdir.is_dir():
            return False
        back = _read_first_line(gitdir / "gitdir")
        if not back:
            return False
        back_path = (Path(back) if Path(back).is_absolute() else gitdir / back).resolve()
        return _norm_key(back_path) == _norm_key(marker.resolve())
    except OSError:
        return False


def discover_worktrees(path: Path) -> list[Path]:
    """Normative same-parent `<boundDirName>_<Name>` linked Git worktrees only."""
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
        suffix = item.name[len(prefix):]
        if not suffix or suffix != suffix.strip() or suffix in {".", ".."}:
            continue
        try:
            if not item.is_dir():
                continue
        except OSError:
            continue
        if not _is_git_worktree(item):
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
            ordered.extend(str(worktree) for worktree in discover_worktrees(resolved))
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
                for worktree in discover_worktrees(resolved):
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
            "schedulerSessionId": item.get("schedulerSessionId").strip()
            if isinstance(item.get("schedulerSessionId"), str) else "",
        }
    return policy


def build_runtime_state(config: dict, legacy_base: Path | None = None) -> tuple[Path, dict[str, Path], dict[str, dict]]:
    """Build fresh roots and key policy from the current disk state (no cross-request cache)."""
    base_root, roots = build_roots(config, legacy_base)
    return base_root, roots, build_key_policy(config, roots)


# --------------------------------------------------------------------------- #
# Extension command registry
# --------------------------------------------------------------------------- #

_COMMAND_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$")
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_PLACEHOLDER = re.compile(r"\$\{([A-Za-z][A-Za-z0-9_.-]*)\}")
_PARAM_TYPES = {"string", "integer", "number", "boolean"}


def command_config_path(config: dict | None) -> Path:
    """Absolute commands.json path; defaults to <stateDir>/commands.json."""
    raw = (config or {}).get("commandConfigPath")
    if isinstance(raw, str) and raw.strip():
        return Path(raw.strip()).expanduser().resolve()
    state = (config or {}).get("stateDir")
    base = (Path(state).expanduser() if isinstance(state, str) and state.strip()
            else Path.home() / ".dsh" / "code-mcp")
    return (base / "commands.json").resolve()


def _param_by_type(raw: object) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("参数定义必须是对象")
    ptype = str(raw.get("type") or "string")
    if ptype not in _PARAM_TYPES:
        raise ValueError(f"不支持参数类型 {ptype}")
    out = {
        "type": ptype,
        "required": raw.get("required") is True,
        "description": str(raw.get("description") or ""),
    }
    if "default" in raw:
        default = raw.get("default")
        _check_param_value("default", default, out)
        out["default"] = default
    if "enum" in raw:
        enum = raw.get("enum")
        if not isinstance(enum, list) or not enum:
            raise ValueError("enum 必须是非空数组")
        for value in enum:
            _check_param_value("enum", value, out)
        out["enum"] = enum
    pattern = raw.get("pattern")
    if pattern is not None:
        if not isinstance(pattern, str):
            raise ValueError("pattern 必须是字符串")
        re.compile(pattern)
        out["pattern"] = pattern
    for key in ("min", "max"):
        if key in raw:
            value = raw.get(key)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{key} 必须是数字")
            out[key] = value
    if out.get("min") is not None and out.get("max") is not None and out["min"] > out["max"]:
        raise ValueError("min 不能大于 max")
    return out


def _check_param_value(name: str, value: object, spec: dict) -> None:
    ptype = spec.get("type") or "string"
    if ptype == "string" and not isinstance(value, str):
        raise ValueError(f"参数 {name} 必须是字符串")
    if ptype == "integer" and (isinstance(value, bool) or not isinstance(value, int)):
        raise ValueError(f"参数 {name} 必须是整数")
    if ptype == "number" and (isinstance(value, bool) or not isinstance(value, (int, float))):
        raise ValueError(f"参数 {name} 必须是数字")
    if ptype == "boolean" and not isinstance(value, bool):
        raise ValueError(f"参数 {name} 必须是布尔值")
    enum = spec.get("enum")
    if isinstance(enum, list) and value not in enum:
        raise ValueError(f"参数 {name} 必须是 {enum!r} 之一")
    pattern = spec.get("pattern")
    if isinstance(pattern, str) and isinstance(value, str) and re.fullmatch(pattern, value) is None:
        raise ValueError(f"参数 {name} 不匹配 pattern {pattern}")
    lower = spec.get("min")
    upper = spec.get("max")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if lower is not None and value < lower:
            raise ValueError(f"参数 {name} 不能小于 {lower}")
        if upper is not None and value > upper:
            raise ValueError(f"参数 {name} 不能大于 {upper}")


def _normalize_step(raw: object, index: int) -> dict:
    if not isinstance(raw, dict):
        raise ValueError(f"steps[{index}] 必须是对象")
    program = raw.get("program")
    if not isinstance(program, str) or not program.strip():
        raise ValueError(f"steps[{index}].program 不能为空")
    args = raw.get("args", [])
    if not isinstance(args, list) or any(not isinstance(item, str) for item in args):
        raise ValueError(f"steps[{index}].args 必须是字符串数组")
    env = raw.get("env", {}) or {}
    if not isinstance(env, dict):
        raise ValueError(f"steps[{index}].env 必须是对象")
    normalized_env: dict[str, str] = {}
    for key, value in env.items():
        if not isinstance(key, str) or _ENV_NAME.fullmatch(key) is None:
            raise ValueError(f"steps[{index}].env 变量名不合法：{key!r}")
        if not isinstance(value, str):
            raise ValueError(f"steps[{index}].env.{key} 必须是字符串")
        normalized_env[key] = value
    timeout = raw.get("timeoutSeconds", 300)
    if isinstance(timeout, bool) or not isinstance(timeout, int) or timeout < 1 or timeout > 86400:
        raise ValueError(f"steps[{index}].timeoutSeconds 必须是 1-86400 的整数")
    return {
        "name": str(raw.get("name") or f"step-{index + 1}"),
        "program": program.strip(),
        "args": list(args),
        "cwd": str(raw.get("cwd") or "."),
        "env": normalized_env,
        "timeoutSeconds": timeout,
    }


def _normalize_command(raw: object, index: int) -> dict:
    if not isinstance(raw, dict):
        raise ValueError(f"commands[{index}] 必须是对象")
    command_id = str(raw.get("id") or "").strip()
    if _COMMAND_ID.fullmatch(command_id) is None:
        raise ValueError(f"commands[{index}].id 不合法（需字母开头，只含字母数字 _ . -）")
    steps_raw = raw.get("steps")
    if steps_raw is None:
        steps_raw = [{"program": raw.get("program"), "args": raw.get("args", []),
                      "cwd": raw.get("cwd", "."), "env": raw.get("env", {}),
                      "timeoutSeconds": raw.get("timeoutSeconds", 300)}]
    if not isinstance(steps_raw, list) or not steps_raw:
        raise ValueError("steps 必须是非空数组")
    steps = [_normalize_step(item, i) for i, item in enumerate(steps_raw)]
    params_raw = raw.get("parameters", {}) or {}
    if not isinstance(params_raw, dict):
        raise ValueError("parameters 必须是对象")
    parameters: dict[str, dict] = {}
    for name, value in params_raw.items():
        if not isinstance(name, str) or _COMMAND_ID.fullmatch(name) is None:
            raise ValueError(f"参数名不合法：{name!r}")
        if name in {"python", "root"}:
            raise ValueError(f"参数名 {name!r} 为内置占位符，不能自定义")
        parameters[name] = _param_by_type(value)
    timeout = raw.get("timeoutSeconds", sum(step["timeoutSeconds"] for step in steps))
    if isinstance(timeout, bool) or not isinstance(timeout, int) or timeout < 1 or timeout > 86400:
        raise ValueError("timeoutSeconds 必须是 1-86400 的整数")
    concurrency = raw.get("maxConcurrency", 0)
    if isinstance(concurrency, bool) or not isinstance(concurrency, int) or concurrency < 0 or concurrency > 64:
        raise ValueError("maxConcurrency 必须是 0-64 的整数（0=不限制）")
    root = raw.get("root")
    if root is not None and (not isinstance(root, str) or not root.strip()):
        raise ValueError("root 必须是非空字符串别名")
    return {
        "id": command_id,
        "title": str(raw.get("title") or command_id),
        "description": str(raw.get("description") or ""),
        "root": root.strip() if isinstance(root, str) else "",
        "timeoutSeconds": timeout,
        "maxConcurrency": concurrency,
        "parameters": parameters,
        "steps": steps,
        "enabled": raw.get("enabled") is not False,
    }


def load_command_catalog(config: dict | None) -> tuple[dict[str, dict], list[str], Path]:
    """Load commands.json. Invalid commands are skipped and reported."""
    path = command_config_path(config)
    if config is None or not path.is_file():
        return {}, [], path
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {}, [f"读取 {path} 失败：{exc}"], path
    raw_commands = payload.get("commands") if isinstance(payload, dict) else payload
    if not isinstance(raw_commands, list):
        return {}, [f"{path} 的顶层必须是命令数组或 {{commands: [...]}}"], path
    commands: dict[str, dict] = {}
    errors: list[str] = []
    for index, raw in enumerate(raw_commands):
        try:
            spec = _normalize_command(raw, index)
            if spec["id"] in commands:
                raise ValueError(f"命令 id 重复：{spec['id']}")
            if spec["enabled"]:
                commands[spec["id"]] = spec
        except ValueError as exc:
            errors.append(f"commands[{index}]: {exc}")
    return commands, errors, path


def validate_command_params(spec: dict, values: object) -> dict:
    """Validate and fill defaults for a run_command call."""
    if values is None:
        values = {}
    if not isinstance(values, dict):
        raise ValueError("params 必须是对象")
    parameters = spec.get("parameters") or {}
    unknown = sorted(set(values) - set(parameters))
    if unknown:
        raise ValueError(f"未知参数：{', '.join(unknown)}；可用：{', '.join(sorted(parameters)) or '无'}")
    result: dict = {}
    for name, param in parameters.items():
        if name in values:
            value = values[name]
        elif "default" in param:
            value = param["default"]
        elif param.get("required"):
            raise ValueError(f"缺少必填参数：{name}")
        else:
            continue
        _check_param_value(name, value, param)
        result[name] = value
    return result


def _param_text(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _render(text: str, values: dict) -> tuple[str, bool]:
    missing = False

    def replace(match: re.Match) -> str:
        nonlocal missing
        name = match.group(1)
        if name not in values:
            missing = True
            return ""
        return _param_text(values[name])

    return _PLACEHOLDER.sub(replace, text), missing


def render_command_steps(spec: dict, params: dict, root: Path) -> list[dict]:
    """Render fixed argv/cwd/env from a validated command invocation."""
    root = root.resolve()
    values = {**params, "python": sys.executable, "root": str(root)}
    rendered: list[dict] = []
    for step in spec.get("steps") or []:
        argv: list[str] = []
        for token in step.get("args") or []:
            value, missing = _render(token, values)
            if missing:
                continue
            if "\x00" in value:
                raise ValueError("参数不能包含 NUL 字符")
            argv.append(value)
        cwd_text, cwd_missing = _render(step.get("cwd") or ".", values)
        if cwd_missing:
            raise ValueError(f"步骤 {step.get('name')} 的 cwd 引用了未提供的参数")
        cwd_path = Path(cwd_text)
        cwd = (cwd_path if cwd_path.is_absolute() else root / cwd_path).resolve()
        try:
            cwd.relative_to(root)
        except ValueError:
            raise ValueError(f"步骤 {step.get('name')} 的 cwd 越界：{cwd_text}")
        program_text, program_missing = _render(step.get("program") or "", values)
        if program_missing or not program_text.strip():
            raise ValueError(f"步骤 {step.get('name')} 的 program 无效")
        program = program_text.strip()
        program_path = Path(program)
        if not program_path.is_absolute() and ("/" in program or "\\" in program):
            resolved = (cwd / program_path).resolve()
            try:
                resolved.relative_to(root)
            except ValueError:
                raise ValueError(f"步骤 {step.get('name')} 的 program 越界：{program}")
            program = str(resolved)
        env: dict[str, str] = {}
        for key, raw in (step.get("env") or {}).items():
            value, missing = _render(raw, values)
            if missing:
                # Optional parameters are commonly mapped to environment
                # variables; omit the variable when the caller did not supply it.
                continue
            env[key] = value
        rendered.append({
            "name": step.get("name") or "step",
            "program": program,
            "args": argv,
            "cwd": cwd,
            "env": env,
            "timeoutSeconds": int(step.get("timeoutSeconds") or 300),
        })
    return rendered


def public_command_spec(spec: dict) -> dict:
    """Command metadata safe to expose through MCP tools/list helpers."""
    return {
        "id": spec["id"],
        "title": spec.get("title") or spec["id"],
        "description": spec.get("description") or "",
        "root": spec.get("root") or "",
        "timeoutSeconds": spec.get("timeoutSeconds"),
        "maxConcurrency": spec.get("maxConcurrency"),
        "parameters": spec.get("parameters") or {},
    }
