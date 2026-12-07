---
name: restart-services
description: Restart the locally running dept-system services (ner, vision, proxy, firewall, backend, frontend) whose code or startup config changed since they started, inside their Herdr panes. Use when the user asks to restart the needed services, e.g. "restart các service cần thiết", "ở tab 3, hãy restart các service cần thiết", "khởi động lại service", "chạy lại proxy/vision cho code mới".
---

# Restart the services that need it

The services run in Herdr panes (usually one tab, one pane per service), started by hand with `uv run ...` / `npm run dev`. Restart only the ones running stale code, in their own pane, with the same command.

## 1. Find what needs a restart

```bash
python3 -I .claude/skills/restart-services/scripts/plan.py          # table
python3 -I .claude/skills/restart-services/scripts/plan.py --json   # cwd, command, ready text per service
```

It compares each running process's start time with the mtime of the files that service reads at startup (`*.py` except tests, `network/.env`, `pyproject.toml` / `uv.lock`, `backend/mdm/tokens/web.token`, the Postgres connection files `backend/secrets/database.url` / `network/secrets/database.url`, the Vite config). Files reloaded per request never need a restart: `models.json`, `devices.json`, `firewall/rules.json`, `backend/data/*`. Accounts, chat history and the versioned masking policy live in Postgres (`dept` database, written by `uv run db/setup.py`), so data changes never need a restart; activating a version with `uv run proxy/policy_store.py import --activate` / `activate N` takes effect without a restart, and editing `proxy/policy.json` or `proxy/rules/*.json` alone changes nothing until it is imported. Vite hot-reloads `frontend/src`.

Restart only the services marked `RESTART`, plus any the user names explicitly. A service that is `không chạy` (not running) is reported, not started, unless the user asks. If nothing needs a restart, say so and stop.

## 2. Find the panes

Check `test "${HERDR_ENV:-}" = 1`; if not inside Herdr, give the user the commands from the plan and stop.

```bash
herdr tab list --workspace "$HERDR_WORKSPACE_ID"
herdr pane list --workspace "$HERDR_WORKSPACE_ID"
```

"Tab N" means the Nth tab in the `tab list` order (its position, not the `number` field). Without a tab, use the tab whose panes have the service directories as `cwd`. Match a pane to a service by `cwd` equal to the plan's `cwd`; `proxy` and `firewall` both run in `network/`, so read the pane (`herdr pane read <pane> --source recent-unwrapped --lines 200`) and pick the one whose last command is `uv run proxy` / `uv run firewall`. If a pane cannot be identified, or it runs something other than the service (an editor, an agent), do not touch it: tell the user and give the command.

## 3. Restart, slow ones first

Order: `ner`, `vision` (model loading takes a while), then `proxy`, `firewall`, `backend`, `frontend`. For each pane:

```bash
herdr pane send-keys <pane> ctrl+c
herdr pane wait-output <pane> --regex '<last dir of cwd> %\s*$' --timeout 20000   # zsh prompt is back
herdr pane run <pane> "<command>"
herdr pane wait-output <pane> --match "<ready>" --timeout <300000 for ner/vision, 30000 otherwise>
```

If the prompt does not come back or the ready text never appears, read the pane (`--lines 60`) and report the error instead of retrying blindly. Never close panes, tabs or the Herdr server.

## 4. Verify and report

Re-run `plan.py`: every running service must show `không cần`. Health checks: `curl -s http://127.0.0.1:8091/healthz` (vision, `"ready": true`), `:8090/healthz` (ner), `:8000/healthz` (backend `{"ok": true}`), `curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8080/v1/models` (proxy answers 401 without a token).

Report to the user, in Vietnamese: which services were restarted and the changed files that required it, which were left alone, anything not running, and side effects. Web sessions are signed tokens, so restarting the backend keeps users logged in.
