---
name: restart-services
description: Restart the locally running dept-system services (ner, vision, inspector, proxy) whose code or startup config changed since they started, inside their Herdr panes. Use when the user asks to restart the needed services, e.g. "restart các service cần thiết", "ở tab 3, hãy restart các service cần thiết", "khởi động lại service", "chạy lại proxy/vision cho code mới".
---

# Restart the services that need it

The services run in Herdr panes, started by hand with `uv run ...`. Usually `uv run proxy` (launcher `network/proxy/stack.py`) runs in the `network/` pane and starts ner / vision and the inspector (`proxy/inspector.py`, :8092, masking core) as child processes, then the mitmproxy proxy (`proxy/interceptor.py`, :8080). The Admin UI (`admin/server.py`, :8070) is a separate service started with `uv run admin` in its own pane; it restarts itself and reloads the open page when its code changes, so never restart the proxy for an Admin UI change; ner / vision / inspector can also run in their own panes, and the launcher then reuses them. The proxy cannot work without the inspector: if a standalone inspector is restarted, the running proxy blocks requests (503) until it is back. Restart only what runs stale code, in its own pane, with the same command.

## 1. Find what needs a restart

```bash
python3 -I .claude/skills/restart-services/scripts/plan.py          # table
python3 -I .claude/skills/restart-services/scripts/plan.py --json   # cwd, command, ready text per service
```

It compares each running process's start time with the mtime of startup code/config (`*.py` except tests,
`network/.env`, `pyproject.toml` / `uv.lock`, `network/secrets/database.url`). Hot-reloaded files do not need a
restart: `models.json`, `network/data/*`. The versioned policy lives in Postgres, provisioned
by `uv run network/db/setup.py`: activate a version using the policy CLI; editing source JSON alone has no effect.
Only network services are active; backend/frontend in `legacy/` are not managed here.

A service shown `(trong proxy)` (`in_proxy: true` in JSON) is a child of the launcher: it has no pane of its own, and if it needs a restart the plan also marks `proxy` RESTART. Restarting the proxy pane restarts the launcher and every child it started (model loading takes a while). Never start ner / vision / inspector in a separate pane while the launcher owns them.

Restart only the services marked `RESTART`, plus any the user names explicitly. A service that is `không chạy` (not running) is reported, not started, unless the user asks. If nothing needs a restart, say so and stop.

## 2. Find the panes

Check `test "${HERDR_ENV:-}" = 1`; if not inside Herdr, give the user the commands from the plan and stop.

```bash
herdr tab list --workspace "$HERDR_WORKSPACE_ID"
herdr pane list --workspace "$HERDR_WORKSPACE_ID"
```

"Tab N" means the Nth tab in the `tab list` order (its position, not the `number` field). Without a tab, use the tab whose panes have the service directories as `cwd`. Match a pane to a service by `cwd` equal to the plan's `cwd`; `proxy` runs in `network/`; if several panes share that cwd, read them (`herdr pane read <pane> --source recent-unwrapped --lines 200`) and pick the one whose last command is `uv run proxy`. If a pane cannot be identified, or it runs something other than the service (an editor, an agent), do not touch it: tell the user and give the command.

## 3. Restart, slow ones first

Order: `ner`, `vision` panes that run on their own (model loading takes a while), then a standalone `inspector`, then `proxy`. For each pane:

```bash
herdr pane send-keys <pane> ctrl+c
herdr pane wait-output <pane> --regex '<last dir of cwd> %\s*$' --timeout 20000   # zsh prompt is back
herdr pane run <pane> "<command>"
herdr pane wait-output <pane> --match "<ready>" --timeout <300000 for ner/vision or a launcher that owns them, 30000 otherwise>
```

`wait-output` can match the ready text still in the pane's scrollback from the previous run, so confirm with the
health check instead: `curl -s --retry 60 --retry-delay 5 --retry-connrefused --retry-all-errors --max-time 5 <url>`
(`:8090/healthz`, `:8091/healthz`, inspector `:8092/healthz`, admin `:8070/healthz`; for the proxy go through it: `-x http://127.0.0.1:8080 http://127.0.0.1:8070/healthz`).

If the prompt does not come back or the ready text never appears, read the pane (`--lines 60`) and report the error instead of retrying blindly. Never close panes, tabs or the Herdr server.

## 4. Verify and report

Re-run `plan.py`: every running service must show `không cần`. Health checks: vision `:8091/healthz` and
NER `:8090/healthz`, inspector `:8092/healthz` and admin `:8070/healthz` must return `"ready": true`; for the proxy use
`curl -s -x http://127.0.0.1:8080 http://127.0.0.1:8070/healthz` (goes through mitmproxy to the admin, no provider call;
a direct request to :8080 answers 502 by design). The proxy needs no API key or token.

Report in Vietnamese which services restarted and why, which were left alone, and anything not running.
