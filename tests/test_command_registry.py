"""Unit checks for the declarative extension command registry."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "runtime"))

import plugin_config  # noqa: E402


def expect_error(fn, fragment: str) -> None:
    try:
        fn()
    except ValueError as exc:
        assert fragment in str(exc), (fragment, str(exc))
    else:
        raise AssertionError(f"expected ValueError containing {fragment!r}")


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="dsh-code-mcp-commands-") as raw:
        base = Path(raw)
        commands_path = base / "commands.json"
        commands_path.write_text(json.dumps({
            "commands": [
                {
                    "id": "echo",
                    "title": "Echo",
                    "description": "test",
                    "timeoutSeconds": 30,
                    "parameters": {
                        "text": {"type": "string", "required": True,
                                 "pattern": "^[A-Za-z0-9 _.-]{1,40}$"},
                        "flag": {"type": "boolean", "default": False},
                    },
                    "steps": [{
                        "name": "echo",
                        "program": "${python}",
                        "args": ["-c", "import sys; print(sys.argv[1])", "${text}"],
                        "cwd": ".",
                    }],
                },
                {"id": "9bad", "program": "python", "args": ["x"]},
            ]
        }), encoding="utf-8")
        config = {"stateDir": str(base), "commandConfigPath": str(commands_path)}
        specs, errors, resolved_path = plugin_config.load_command_catalog(config)
        assert resolved_path == commands_path
        assert len(errors) == 1 and "id 不合法" in errors[0]
        assert set(specs) == {"echo"}

        spec = specs["echo"]
        params = plugin_config.validate_command_params(spec, {"text": "hello world"})
        assert params == {"text": "hello world", "flag": False}
        steps = plugin_config.render_command_steps(spec, params, base)
        assert len(steps) == 1
        assert str(steps[0]["program"]).lower() == str(sys.executable).lower()
        proc = subprocess.run([steps[0]["program"], *steps[0]["args"]],
                              cwd=steps[0]["cwd"], capture_output=True, text=True)
        assert proc.returncode == 0
        assert proc.stdout.strip() == "hello world"

        expect_error(lambda: plugin_config.validate_command_params(spec, {}), "缺少必填参数")
        expect_error(lambda: plugin_config.validate_command_params(spec, {"text": "ok", "extra": 1}), "未知参数")
        expect_error(lambda: plugin_config.validate_command_params(spec, {"text": "bad;rm -rf /"}), "pattern")
        expect_error(
            lambda: plugin_config.render_command_steps(
                {**spec, "steps": [{**spec["steps"][0], "cwd": "../outside"}]},
                params, base),
            "cwd 越界",
        )

    print("command registry tests passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
