#!/usr/bin/env python3
"""Codex CLI notify adapter for Bark notifications.

Codex passes a JSON notification payload as argv[1] (or stdin fallback), e.g.:
{"type": "agent-turn-complete", "cwd": "/path/to/repo", "last-assistant-message": "..."}

Never blocks Codex (always exits 0).
"""

import json
import os
import pathlib
import subprocess
import sys


def resolve_paths():
    home = pathlib.Path(os.environ.get("HOME") or str(pathlib.Path.home()))
    cfg_path = pathlib.Path(os.environ.get("BARK_NOTIFY_CONFIG") or (home / ".config" / "bark-notify" / "config.json"))
    script_same_dir = pathlib.Path(__file__).resolve().parent / "bark_notify.py"
    local_bin = home / ".local" / "bin" / "bark_notify.py"
    bark_py = script_same_dir if script_same_dir.is_file() else local_bin
    return cfg_path, bark_py


def main() -> int:
    raw = ""
    if len(sys.argv) >= 2 and sys.argv[1].strip().startswith("{"):
        raw = sys.argv[1]
    elif not sys.stdin.isatty():
        try:
            raw = sys.stdin.read()
        except Exception:
            raw = ""

    try:
        data = json.loads(raw) if raw.strip() else {}
    except Exception:
        data = {}

    cfg_path, bark_py = resolve_paths()
    if not bark_py.is_file() or not cfg_path.is_file():
        return 0

    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception:
        return 0

    if not cfg.get("codex_enabled", True):
        return 0

    ev_type = str(data.get("type") or "agent-turn-complete")
    cwd = str(data.get("cwd") or os.getcwd())
    project = pathlib.Path(cwd).name or cwd
    msg = str(data.get("last-assistant-message") or data.get("message") or "Codex 本轮任务已完成。")

    if "error" in ev_type.lower() or "fail" in ev_type.lower():
        stage, subtitle = "error", "Codex 执行失败"
    elif "approval" in ev_type.lower() or "input" in ev_type.lower():
        stage, subtitle = "approval", "Codex 等待你的确认"
    else:
        stage, subtitle = "done", "Codex 本轮已完成"

    cmd = [
        sys.executable, str(bark_py),
        "--stage", stage,
        "--job", f"Codex · {project}",
        "--subtitle", subtitle,
        "--body", msg[:600],
    ]
    dry = os.environ.get("BARK_HOOK_DRY_RUN") == "1"
    if dry:
        cmd.append("--dry-run")

    try:
        subprocess.run(
            cmd,
            stdout=None if dry else subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=12,
            check=False,
        )
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
