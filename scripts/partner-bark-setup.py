#!/usr/bin/env python3
"""Safe, idempotent installer/uninstaller for bark-agent-notify.

- Installs bark_notify.py, claude_bark_hook.py, codex_bark_notify.py into ~/.local/bin/
- Writes ~/.config/bark-notify/config.json with mode 0600 (supports bare Bark key or full URL)
- Backs up ~/.claude/settings.json before wiring hooks (Stop, StopFailure, PermissionRequest, optional SessionStart)
- Safely wires ~/.codex/config.toml notify ONLY if not already customized (or reports clearly without clobbering)
- Supports --status, --test, --dry-run, and clean --uninstall
"""

import argparse
import datetime
import json
import os
import pathlib
import re
import shutil
import socket
import subprocess
import sys
import urllib.parse
from typing import Dict, List, Tuple


SCRIPTS_DIR = pathlib.Path(__file__).resolve().parent
MANAGED_SCRIPTS = ("bark_notify.py", "claude_bark_hook.py", "codex_bark_notify.py")
CLAUDE_HOOK_CMD = '/usr/bin/python3 "$HOME/.local/bin/claude_bark_hook.py"'
CLAUDE_MANAGED_EVENTS = ("Stop", "StopFailure", "PermissionRequest", "SessionStart")

PROFILES: Dict[str, Dict[str, bool]] = {
    "minimal": {"Stop": False, "StopFailure": True, "PermissionRequest": True, "SessionStart": False},
    "standard": {"Stop": True, "StopFailure": True, "PermissionRequest": True, "SessionStart": False},
    "full": {"Stop": True, "StopFailure": True, "PermissionRequest": True, "SessionStart": True},
}


def parse_bark_input(raw: str) -> Tuple[str, str]:
    """Parse either a bare Bark device key or a full URL like https://api.day.app/KEY/."""
    s = raw.strip()
    if not s:
        raise ValueError("Bark key or URL cannot be empty")
    if s.startswith("http://") or s.startswith("https://"):
        u = urllib.parse.urlparse(s)
        parts = [p for p in u.path.split("/") if p]
        if not parts:
            raise ValueError(f"Could not find device key in URL: {s}")
        device_key = parts[0]
        server_url = f"{u.scheme}://{u.netloc}"
        return server_url, device_key
    return "https://api.day.app", s


def get_home() -> pathlib.Path:
    return pathlib.Path(os.environ.get("HOME") or str(pathlib.Path.home()))


def backup_file(path: pathlib.Path, tag: str) -> pathlib.Path:
    ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    bak = path.with_name(f"{path.name}.bak-{tag}-{ts}")
    shutil.copy2(path, bak)
    return bak


def install_scripts(home: pathlib.Path) -> pathlib.Path:
    bin_dir = home / ".local" / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    for name in MANAGED_SCRIPTS:
        src = SCRIPTS_DIR / name
        dst = bin_dir / name
        shutil.copy2(src, dst)
        os.chmod(dst, 0o755)
    return bin_dir


def write_config(
    home: pathlib.Path,
    server_url: str,
    device_key: str,
    machine: str,
    profile: str,
    quiet_start: str,
    quiet_end: str,
    tz_offset: int,
    codex_enabled: bool,
) -> pathlib.Path:
    cfg_dir = home / ".config" / "bark-notify"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    cfg_path = cfg_dir / "config.json"
    cfg = {
        "server_url": server_url,
        "device_key": device_key,
        "machine": machine,
        "profile": profile,
        "claude_events": dict(PROFILES[profile]),
        "codex_enabled": codex_enabled,
        "quiet_hours": {
            "enabled": bool(quiet_start and quiet_end),
            "start": quiet_start,
            "end": quiet_end,
            "tz_offset_hours": tz_offset,
        },
    }
    tmp = cfg_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(cfg_path)
    return cfg_path


def wire_claude_hooks(home: pathlib.Path, events: Dict[str, bool]) -> Dict[str, str]:
    claude_dir = home / ".claude"
    settings_path = claude_dir / "settings.json"
    claude_dir.mkdir(parents=True, exist_ok=True)
    if settings_path.is_file():
        backup_file(settings_path, "bark")
        cfg = json.loads(settings_path.read_text(encoding="utf-8"))
    else:
        cfg = {}

    hooks = cfg.setdefault("hooks", {})
    status: Dict[str, str] = {}
    for ev in CLAUDE_MANAGED_EVENTS:
        arr = hooks.get(ev)
        if not isinstance(arr, list):
            arr = []
        # Remove existing bark entries cleanly first (idempotent)
        cleaned = [item for item in arr if "claude_bark_hook.py" not in json.dumps(item)]
        if events.get(ev, False):
            cleaned.append({"hooks": [{"type": "command", "command": CLAUDE_HOOK_CMD, "timeout": 15}]})
            hooks[ev] = cleaned
            status[ev] = "enabled"
        else:
            if cleaned:
                hooks[ev] = cleaned
            elif ev in hooks:
                del hooks[ev]
            status[ev] = "disabled"

    tmp = settings_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(settings_path)
    return status


def wire_codex_notify(home: pathlib.Path, enable: bool) -> str:
    codex_dir = home / ".codex"
    cfg_path = codex_dir / "config.toml"
    if not enable:
        return "skipped(disabled)"
    codex_dir.mkdir(parents=True, exist_ok=True)
    notify_line = f'notify = ["/usr/bin/python3", "{home}/.local/bin/codex_bark_notify.py"]\n'

    if not cfg_path.is_file():
        cfg_path.write_text(notify_line, encoding="utf-8")
        return "installed(new config.toml)"

    txt = cfg_path.read_text(encoding="utf-8")
    if "codex_bark_notify.py" in txt:
        return "already_installed"
    if re.search(r"^\s*notify\s*=", txt, re.M):
        return "kept_existing_notify(manual_chain_needed)"

    backup_file(cfg_path, "bark")
    # Insert top-level notify BEFORE first [section] header
    m = re.search(r"^\s*\[", txt, re.M)
    if m:
        new_txt = txt[: m.start()] + notify_line + "\n" + txt[m.start() :]
    else:
        new_txt = notify_line + "\n" + txt
    cfg_path.write_text(new_txt, encoding="utf-8")
    return "installed"


def uninstall_all(home: pathlib.Path, remove_config: bool = False) -> Dict[str, str]:
    report: Dict[str, str] = {}
    # 1. Remove Claude hooks
    sp = home / ".claude" / "settings.json"
    if sp.is_file():
        backup_file(sp, "bark-uninstall")
        cfg = json.loads(sp.read_text(encoding="utf-8"))
        hooks = cfg.get("hooks") or {}
        for ev in CLAUDE_MANAGED_EVENTS:
            if isinstance(hooks.get(ev), list):
                hooks[ev] = [x for x in hooks[ev] if "claude_bark_hook.py" not in json.dumps(x)]
                if not hooks[ev]:
                    del hooks[ev]
        sp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        report["claude_hooks"] = "removed"

    # 2. Remove Codex notify line if ours
    cp = home / ".codex" / "config.toml"
    if cp.is_file():
        txt = cp.read_text(encoding="utf-8")
        if "codex_bark_notify.py" in txt:
            backup_file(cp, "bark-uninstall")
            lines = [l for l in txt.splitlines(keepends=True) if "codex_bark_notify.py" not in l]
            cp.write_text("".join(lines), encoding="utf-8")
            report["codex_notify"] = "removed"

    # 3. Remove scripts
    for name in MANAGED_SCRIPTS:
        p = home / ".local" / "bin" / name
        if p.is_file():
            p.unlink()
    report["scripts"] = "removed"

    if remove_config:
        cfg_p = home / ".config" / "bark-notify" / "config.json"
        if cfg_p.is_file():
            cfg_p.unlink()
        report["config"] = "removed"
    else:
        report["config"] = "kept(pass --remove-config to delete)"
    return report


def print_status(home: pathlib.Path) -> None:
    cfg_p = home / ".config" / "bark-notify" / "config.json"
    sp = home / ".claude" / "settings.json"
    cp = home / ".codex" / "config.toml"
    out = {
        "config_exists": cfg_p.is_file(),
        "scripts": {n: (home / ".local" / "bin" / n).is_file() for n in MANAGED_SCRIPTS},
        "claude_hooks": {},
        "codex_notify": False,
    }
    if cfg_p.is_file():
        c = json.loads(cfg_p.read_text(encoding="utf-8"))
        out["server_url"] = c.get("server_url")
        out["machine"] = c.get("machine")
        out["profile"] = c.get("profile")
        out["quiet_hours"] = c.get("quiet_hours")
        out["device_key_set"] = bool(c.get("device_key"))
    if sp.is_file():
        sc = json.loads(sp.read_text(encoding="utf-8"))
        for ev in CLAUDE_MANAGED_EVENTS:
            out["claude_hooks"][ev] = "claude_bark_hook.py" in json.dumps((sc.get("hooks") or {}).get(ev, []))
    if cp.is_file():
        out["codex_notify"] = "codex_bark_notify.py" in cp.read_text(encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Install/configure/uninstall bark-agent-notify")
    ap.add_argument("--bark", help="Bark device key OR full Bark URL (e.g. https://api.day.app/YOUR_KEY)")
    ap.add_argument("--machine", default=socket.gethostname().split(".")[0], help="Short machine label shown in push title")
    ap.add_argument("--profile", choices=sorted(PROFILES.keys()), default="standard", help="minimal=error+approval, standard=+done, full=+start")
    ap.add_argument("--quiet-start", default="23:00", help="Quiet hours start HH:MM (empty to disable)")
    ap.add_argument("--quiet-end", default="08:30", help="Quiet hours end HH:MM (empty to disable)")
    ap.add_argument("--tz-offset", type=int, default=8, help="Timezone UTC offset in hours (default 8)")
    ap.add_argument("--agents", choices=["both", "claude", "codex"], default="both")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--test", action="store_true", help="Send one test Bark push after setup (or standalone)")
    ap.add_argument("--dry-run", action="store_true", help="Used with --test to print payload without sending")
    ap.add_argument("--uninstall", action="store_true")
    ap.add_argument("--remove-config", action="store_true")
    args = ap.parse_args(argv)

    home = get_home()

    if args.status:
        print_status(home)
        return 0

    if args.uninstall:
        print(json.dumps({"uninstalled": uninstall_all(home, args.remove_config)}, ensure_ascii=False, indent=2))
        return 0

    if args.bark:
        server_url, device_key = parse_bark_input(args.bark)
        install_scripts(home)
        cfg_path = write_config(
            home,
            server_url=server_url,
            device_key=device_key,
            machine=args.machine,
            profile=args.profile,
            quiet_start=args.quiet_start,
            quiet_end=args.quiet_end,
            tz_offset=args.tz_offset,
            codex_enabled=args.agents in ("both", "codex"),
        )
        res = {
            "installed": True,
            "config_path": str(cfg_path),
            "server_url": server_url,
            "machine": args.machine,
            "profile": args.profile,
        }
        if args.agents in ("both", "claude"):
            res["claude_hooks"] = wire_claude_hooks(home, PROFILES[args.profile])
        if args.agents in ("both", "codex"):
            res["codex_notify"] = wire_codex_notify(home, True)
        print(json.dumps(res, ensure_ascii=False, indent=2))

    if args.test:
        bark_py = home / ".local" / "bin" / "bark_notify.py"
        if not bark_py.is_file():
            bark_py = SCRIPTS_DIR / "bark_notify.py"
        cmd = [
            sys.executable, str(bark_py),
            "--stage", "info",
            "--job", "Bark 安装验收",
            "--subtitle", "连接测试成功",
            "--body", "Claude Code / Codex 的 Bark 推送已接通，后续完成、报错或需要审批会自动通知你。",
            "--no-rate-limit",
        ]
        if args.dry_run:
            cmd.append("--dry-run")
        r = subprocess.run(cmd, check=False)
        return r.returncode

    if not args.bark and not args.test:
        ap.print_help()
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
