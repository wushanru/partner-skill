#!/usr/bin/env python3
"""Zero-dependency Bark notification sender for AI coding agents (Claude Code / Codex / CLI).

Features:
- Pure Python 3 standard library (no pip packages required)
- POST JSON to Bark (/push), verifies HTTP 200 and Bark JSON code == 200
- Supports official Bark (https://api.day.app) and self-hosted Bark servers
- Secret redaction before sending (never leaks API keys, Bearer tokens, or Bark keys)
- Per-(machine, job, stage) rate limiter to prevent crash-loop notification storms
- Quiet hours support (routine notifications become passive; errors/approvals stay timeSensitive)
- 3x retry with backoff + dead-letter queue auto-replay
"""

import argparse
import datetime
import json
import os
import pathlib
import re
import socket
import sys
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple


def get_paths() -> Tuple[pathlib.Path, pathlib.Path, pathlib.Path, pathlib.Path, pathlib.Path]:
    home = pathlib.Path(os.environ.get("HOME") or str(pathlib.Path.home()))
    cfg = pathlib.Path(os.environ.get("BARK_NOTIFY_CONFIG") or (home / ".config" / "bark-notify" / "config.json"))
    state_dir = pathlib.Path(os.environ.get("BARK_NOTIFY_STATE_DIR") or (home / ".local" / "state" / "bark-notify"))
    return (
        cfg,
        state_dir,
        state_dir / "delivery.jsonl",
        state_dir / "dead-letter.jsonl",
        state_dir / "ratelimit.json",
    )


STAGE_META = {
    "start": ("🚀", "开始", "AI-任务", "active"),
    "done": ("✅", "完成", "AI-完成", "active"),
    "partial": ("⚠️", "提醒", "AI-完成", "active"),
    "error": ("🚨", "失败", "AI-告警", "timeSensitive"),
    "blocked": ("⛔", "阻塞", "AI-告警", "timeSensitive"),
    "approval": ("✋", "需审批", "AI-审批", "timeSensitive"),
    "question": ("❓", "需确认", "AI-审批", "timeSensitive"),
    "info": ("🔔", "通知", "AI-系统", "active"),
}

SECRET_PATTERNS = [
    (re.compile(r"(https?://[^/\s]+/)([A-Za-z0-9_-]{18,})(?=/|\b)"), r"\1<REDACTED>"),
    (re.compile(r"(#k=)([A-Za-z0-9_-]{12,})"), r"\1<REDACTED>"),
    (re.compile(r"\b(sk-[A-Za-z0-9_-]{16,})\b"), "<REDACTED_KEY>"),
    (re.compile(r"\b(gh[pousr]_[A-Za-z0-9_]{16,})\b"), "<REDACTED_TOKEN>"),
    (re.compile(r"\b(xox[baprs]-[A-Za-z0-9-]{12,})\b"), "<REDACTED_TOKEN>"),
    (re.compile(r"(Bearer\s+)([A-Za-z0-9._-]{16,})", re.I), r"\1<REDACTED>"),
    (
        re.compile(r"((?:API_KEY|SECRET|TOKEN|PASSWORD|DEVICE_KEY)\s*[:=]\s*['\"]?)([^\s'\"]{8,})", re.I),
        r"\1<REDACTED>",
    ),
]


def redact_secrets(text: str) -> str:
    if not text:
        return ""
    out = text
    for pat, repl in SECRET_PATTERNS:
        out = pat.sub(repl, out)
    return out


def clean_summary(text: str, max_chars: int = 800) -> str:
    """Make raw text scannable on a phone lock screen."""
    if not text:
        return ""
    lines: List[str] = []
    in_code = False
    for raw in text.splitlines():
        s = raw.strip()
        if s.startswith("```"):
            in_code = not in_code
            continue
        if in_code or not s or re.fullmatch(r"[-=*_#]{3,}", s):
            continue
        s = re.sub(r"^#{1,6}\s+", "【", s)
        if s.startswith("【") and "】" not in s:
            s += "】"
        s = re.sub(r"\*\*([^*]+)\*\*", r"\1", s)
        s = re.sub(r"`([^`]+)`", r"\1", s)
        s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)
        lines.append(s)
        if sum(len(x) + 1 for x in lines) >= max_chars + 160:
            break
    joined = redact_secrets("\n".join(lines).strip())
    if len(joined) > max_chars:
        joined = joined[: max_chars - 1].rstrip() + "…"
    return joined


def load_config(config_path: pathlib.Path) -> Dict[str, Any]:
    if not config_path.is_file():
        raise FileNotFoundError(f"Missing Bark config: {config_path}")
    return json.loads(config_path.read_text(encoding="utf-8"))


def is_quiet_hours(cfg: Dict[str, Any], now_override: Optional[datetime.datetime] = None) -> bool:
    qh = cfg.get("quiet_hours") or {}
    if not qh.get("enabled", True):
        return False
    offset = int(qh.get("tz_offset_hours", 8))
    tz = datetime.timezone(datetime.timedelta(hours=offset))
    now = now_override.astimezone(tz) if now_override else datetime.datetime.now(tz)
    cur_m = now.hour * 60 + now.minute

    def parse_hm(s: str, default_m: int) -> int:
        try:
            hh, mm = s.split(":")
            return int(hh) * 60 + int(mm)
        except Exception:
            return default_m

    start_m = parse_hm(str(qh.get("start", "23:00")), 23 * 60)
    end_m = parse_hm(str(qh.get("end", "08:30")), 8 * 60 + 30)
    if start_m > end_m:
        return cur_m >= start_m or cur_m < end_m
    return start_m <= cur_m < end_m


def check_and_record_rate_limit(
    state_dir: pathlib.Path, ratelimit_path: pathlib.Path, machine: str, job: str, stage: str
) -> Tuple[bool, str]:
    state_dir.mkdir(parents=True, exist_ok=True)
    now = time.time()
    key = f"{machine}|{job}|{stage}"

    if stage in ("approval", "question"):
        window_s, max_count = 15, 1
    else:
        window_s, max_count = 600, 3

    data: Dict[str, List[float]] = {}
    if ratelimit_path.is_file():
        try:
            data = json.loads(ratelimit_path.read_text(encoding="utf-8"))
        except Exception:
            data = {}

    cleaned: Dict[str, List[float]] = {}
    for k, ts_list in data.items():
        fresh = [t for t in ts_list if now - t < 3600]
        if fresh:
            cleaned[k] = fresh

    recent = [t for t in cleaned.get(key, []) if now - t < window_s]
    if len(recent) >= max_count:
        return False, f"rate_limited({len(recent)}/{max_count} in {window_s}s)"

    recent.append(now)
    cleaned[key] = recent
    tmp = ratelimit_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(cleaned, ensure_ascii=False), encoding="utf-8")
    tmp.replace(ratelimit_path)
    return True, "ok"


def post_bark(server_url: str, payload: Dict[str, Any], retries: int = 3) -> Tuple[bool, int, Optional[int], str, int]:
    endpoint = server_url.rstrip("/") + "/push"
    body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    last_http = 0
    last_code: Optional[int] = None
    last_msg = ""
    t0 = time.monotonic()

    for attempt in range(retries):
        req = urllib.request.Request(
            endpoint,
            data=body_bytes,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                last_http = resp.status
                raw = resp.read().decode("utf-8", errors="replace")
                try:
                    j = json.loads(raw)
                    last_code = j.get("code")
                    last_msg = str(j.get("message", ""))
                except Exception:
                    last_code = None
                    last_msg = raw[:200]
                if last_http == 200 and last_code == 200:
                    return True, last_http, last_code, last_msg, int((time.monotonic() - t0) * 1000)
        except urllib.error.HTTPError as e:
            last_http = e.code
            last_msg = e.read().decode("utf-8", errors="replace")[:200]
            if 400 <= last_http < 500 and last_http != 429:
                break
        except Exception as e:
            last_http = 0
            last_msg = f"{type(e).__name__}: {e}"[:200]
        if attempt + 1 < retries:
            time.sleep(1.0 * (attempt + 1))

    return False, last_http, last_code, last_msg, int((time.monotonic() - t0) * 1000)


def append_jsonl(path: pathlib.Path, obj: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False) + "\n")


def replay_dead_letters(cfg: Dict[str, Any], dead_letter_log: pathlib.Path, max_replay: int = 5) -> int:
    if not dead_letter_log.is_file():
        return 0
    lines = [l for l in dead_letter_log.read_text(encoding="utf-8").splitlines() if l.strip()]
    if not lines:
        return 0
    server = str(cfg.get("server_url") or "https://api.day.app").rstrip("/")
    remaining: List[str] = []
    sent = 0
    for idx, line in enumerate(lines):
        if idx >= max_replay:
            remaining.append(line)
            continue
        try:
            item = json.loads(line)
            payload = dict(item.get("payload") or {})
            payload["device_key"] = cfg["device_key"]
            ok, *_ = post_bark(server, payload, retries=2)
            if ok:
                sent += 1
            else:
                remaining.append(line)
        except Exception:
            continue
    tmp = dead_letter_log.with_suffix(".tmp")
    tmp.write_text("\n".join(remaining) + ("\n" if remaining else ""), encoding="utf-8")
    tmp.replace(dead_letter_log)
    return sent


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Zero-dependency Bark notifier for AI coding agents")
    parser.add_argument("--stage", choices=sorted(STAGE_META.keys()), default="info")
    parser.add_argument("--job", default="AI Agent")
    parser.add_argument("--title", default="")
    parser.add_argument("--subtitle", default="")
    parser.add_argument("--body", default="")
    parser.add_argument("--body-file", default="")
    parser.add_argument("--url", default="")
    parser.add_argument("--machine", default="")
    parser.add_argument("--group", default="")
    parser.add_argument("--force-level", choices=["", "active", "timeSensitive", "passive", "critical"], default="")
    parser.add_argument("--no-rate-limit", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--replay-dead-letter", action="store_true")
    args = parser.parse_args(argv)

    config_path, state_dir, delivery_log, dead_letter_log, ratelimit_path = get_paths()
    cfg = load_config(config_path)

    if args.replay_dead_letter:
        replayed = replay_dead_letters(cfg, dead_letter_log)
        print(json.dumps({"replayed": replayed}, ensure_ascii=False))
        return 0

    device_key = str(cfg.get("device_key") or "").strip()
    if not device_key:
        raise ValueError("Missing device_key in config.json")
    server_url = str(cfg.get("server_url") or "https://api.day.app").rstrip("/")

    machine = args.machine or str(cfg.get("machine") or socket.gethostname().split(".")[0])
    icon, stage_cn, default_group, default_level = STAGE_META[args.stage]
    title = args.title.strip() if args.title.strip() else f"{icon} [{machine}·{stage_cn}] {args.job}"
    title = redact_secrets(title)[:120]

    body_src = args.body
    if not body_src and args.body_file and os.path.isfile(args.body_file):
        body_src = pathlib.Path(args.body_file).read_text(encoding="utf-8", errors="replace")
    body_text = clean_summary(body_src, max_chars=800) if body_src else f"{machine} · {args.job} · {stage_cn}"

    group = args.group or default_group
    level = args.force_level or default_level
    if not args.force_level and level == "active" and is_quiet_hours(cfg):
        level = "passive"

    payload: Dict[str, Any] = {
        "device_key": device_key,
        "title": title,
        "body": body_text,
        "group": group,
        "level": level,
        "isArchive": 1,
    }
    if args.subtitle.strip():
        payload["subtitle"] = redact_secrets(args.subtitle.strip())[:100]
    if args.url.strip():
        payload["url"] = args.url.strip()

    if args.dry_run:
        redacted = dict(payload)
        redacted["device_key"] = "<REDACTED>"
        print(json.dumps({"dry_run": True, "server_url": server_url, "payload": redacted}, ensure_ascii=False, indent=2))
        return 0

    if not args.no_rate_limit:
        allowed, reason = check_and_record_rate_limit(state_dir, ratelimit_path, machine, args.job, args.stage)
        if not allowed:
            append_jsonl(delivery_log, {
                "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                "machine": machine,
                "job": args.job,
                "stage": args.stage,
                "status": "skipped",
                "reason": reason,
            })
            return 0

    ok, http_status, bark_code, msg, latency_ms = post_bark(server_url, payload, retries=3)
    append_jsonl(delivery_log, {
        "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "machine": machine,
        "job": args.job,
        "stage": args.stage,
        "group": group,
        "level": level,
        "ok": ok,
        "http": http_status,
        "bark_code": bark_code,
        "latency_ms": latency_ms,
        "message": msg[:120],
    })
    if not ok:
        safe_payload = {k: v for k, v in payload.items() if k != "device_key"}
        append_jsonl(dead_letter_log, {
            "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "payload": safe_payload,
            "error": msg[:160],
        })
        return 1

    replay_dead_letters(cfg, dead_letter_log, max_replay=3)
    return 0


if __name__ == "__main__":
    sys.exit(main())
