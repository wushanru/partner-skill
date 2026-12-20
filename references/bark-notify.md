# Mobile Notifications (Free Open-Source Bark)

Partner v2.1.0 includes a zero-dependency, 100% free mobile push setup for **Claude Code** and **Codex CLI** powered by the open-source iOS [Bark](https://github.com/Finb/Bark) app and Python 3's standard library—no paid notch apps, no `pip install`.

## Trigger Phrases

- `搭子，接通知` / `搭子，配置 Bark` / `帮我接上 Bark 通知` / `partner bark setup`

## Safety Rules

1. **Never print, log, or commit the user's Bark device key** in chat output or git commits.
2. **Backup-first**: `scripts/partner-bark-setup.py` automatically creates timestamped backups of `~/.claude/settings.json` and `~/.codex/config.toml` before any edit.
3. **Never clobber an existing custom `notify = [...]` in `~/.codex/config.toml`**: if a custom `notify` is already configured, keep it untouched and report clearly.
4. **Least-privilege config**: `~/.config/bark-notify/config.json` is written atomically with mode `0600`.

## One-Command Setup

Ask the user once for their Bark push URL or device key (e.g. `https://api.day.app/YOUR_KEY`, or self-hosted Bark URL), then run:

```bash
python3 "$PARTNER_DIR/scripts/partner-bark-setup.py" \
  --bark "<USER_BARK_URL_OR_KEY>" \
  --profile standard \
  --quiet-start 23:00 \
  --quiet-end 08:30 \
  --test
```

### Notification Profiles (`--profile`)

| Profile | Claude Code Hooks | Codex `notify` | Best For |
|---|---|---|---|
| `standard` (default) | `Stop` + `StopFailure` + `PermissionRequest` | Enabled | Always-on workstation / unattended multi-model tasks |
| `minimal` | `StopFailure` + `PermissionRequest` only | Enabled (or `--agents claude`) | Backup laptop while you sit in front of the screen |
| `full` | All above + `SessionStart` | Enabled | Headless remote machines |

### Built-in Protections

- **Secret redaction**: strips API keys, Bearer tokens, and Bark keys before sending.
- **Anti-spam rate limiting**: max 3 pushes per 10 min per `(machine, job, stage)`; 15s dedup for approvals.
- **Quiet hours**: routine completions become `passive` during quiet hours (`23:00–08:30` by default); errors and approval prompts remain `timeSensitive`.
- **3x retry + dead-letter replay**: transient network failures are queued and replayed on the next send.

## Manage or Uninstall

```bash
# Check status without printing the raw device key
python3 "$PARTNER_DIR/scripts/partner-bark-setup.py" --status

# Send a test notification (add --dry-run to preview without sending)
python3 "$PARTNER_DIR/scripts/partner-bark-setup.py" --test

# Cleanly remove hooks and scripts (add --remove-config to delete config.json)
python3 "$PARTNER_DIR/scripts/partner-bark-setup.py" --uninstall
```

## Optional Free Open-Source macOS Notch Companion

If the user also wants a free, open-source macOS Dynamic Island dashboard alongside mobile pushes, recommend **CodeIsland** (`https://github.com/wxtsky/CodeIsland`, MIT license), which natively supports Bark, Feishu/Lark, DingTalk, WeCom, Slack, and Telegram with away-only push detection.
