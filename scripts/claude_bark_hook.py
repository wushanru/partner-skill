#!/usr/bin/env python3
"""Claude Code hook adapter for Bark notifications.

Reads Claude Code hook JSON from stdin and dispatches to bark_notify.py according to
enabled event toggles in ~/.config/bark-notify/config.json:
- Stop: task/turn finished (default: enabled)
- StopFailure: session crashed or errored (default: enabled)
- PermissionRequest: waiting for human approval (default: enabled)
- SessionStart: fresh session started (default: disabled to avoid noise)

Never blocks Claude Code (always exits 0).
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


def is_event_enabled(cfg: dict, event: str) -> bool:
    defaults = {
        "Stop": True,
        "StopFailure": True,
        "PermissionRequest": True,
        "SessionStart": False,
    }
    events_cfg = cfg.get("claude_events")
    if isinstance(events_cfg, dict) and event in events_cfg:
        return bool(events_cfg[event])
    return defaults.get(event, False)


def main() -> int:
    try:
        raw = sys.stdin.read()
        data = json.loads(raw) if raw.strip() else {}
    except Exception:
        return 0

    cfg_path, bark_py = resolve_paths()
    if not bark_py.is_file() or not cfg_path.is_file():
        return 0

    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception:
        return 0

    event = str(data.get("hook_event_name") or "")
    if not is_event_enabled(cfg, event):
        return 0

    cwd = str(data.get("cwd") or os.getcwd())
    project = pathlib.Path(cwd).name or cwd

    if event == "SessionStart":
        source = str(data.get("source") or "startup")
        if source != "startup":
            return 0
        cmd = [
            sys.executable, str(bark_py),
            "--stage", "start",
            "--job", f"Claude · {project}",
            "--subtitle", "新会话已启动",
            "--body", f"工作目录：{cwd}",
        ]
    elif event == "Stop":
        # Skip subagent stop noise if present
        if data.get("stop_hook_active") is True:
            return 0
        summary = str(data.get("last_assistant_message") or data.get("summary") or "本轮任务已完成，可回来查看结果。")
        cmd = [
            sys.executable, str(bark_py),
            "--stage", "done",
            "--job", f"Claude · {project}",
            "--subtitle", "任务已完成",
            "--body", summary[:600],
        ]
    elif event == "StopFailure":
        err = str(data.get("error") or data.get("error_message") or data.get("reason") or "会话异常中断")
        cmd = [
            sys.executable, str(bark_py),
            "--stage", "error",
            "--job", f"Claude · {project}",
            "--subtitle", "执行异常中断",
            "--body", f"报错：{err[:400]}\n工作目录：{cwd}",
        ]
    elif event == "PermissionRequest":
        tool = str(data.get("tool_name") or data.get("tool") or "需要权限确认")
        msg = str(data.get("message") or tool)
        cmd = [
            sys.executable, str(bark_py),
            "--stage", "approval",
            "--job", f"Claude · {project}",
            "--subtitle", f"等待审批：{tool[:60]}",
            "--body", f"{msg[:400]}\n工作目录：{cwd}",
        ]
    else:
        return 0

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
