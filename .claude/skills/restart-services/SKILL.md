---
name: restart-services
description: Restart the locally running dept-system services (ner, vision, inspector, proxy) whose code or startup config changed since they started — only the processes that need it, through the launcher's control API or in their Herdr panes. Use when the user asks to restart the needed services, e.g. "restart các service cần thiết", "ở tab 3, hãy restart các service cần thiết", "khởi động lại service", "chạy lại proxy/vision cho code mới".
---

# Restart the services that need it

The services run in Herdr panes, started by hand with `uv run ...`. Usually `uv run proxy` (the launcher, `network/proxy/stack.py`) runs in the `network/` pane and starts ner / vision, the inspector (`proxy/inspector.py`, :8092, masking core) and the mitmproxy proxy (`proxy/interceptor.py`, :8080) as child processes. The launcher also serves a control API on `127.0.0.1:8093` (`CONTROL_PORT`) that restarts **one** child while the others keep running — the same API as the Restart button in Admin UI › Monitoring › Service. The Admin UI (`admin/server.py`, :8070) is a separate service started with `uv run admin` in its own pane; it restarts itself and reloads the open page when its code changes, so never restart anything for an Admin UI change. ner / vision / inspector can also run in their own panes; the launcher then reuses them and cannot restart them.

Restart only the processes that run stale code. Restarting the whole launcher pane restarts every child (ner / vision reload their models), so do it only when the plan says `launcher`.

While one service restarts the others keep running, but requests that need it are blocked (fail closed): inspector down → proxy answers 503; NER down → text requests blocked; vision down → image requests blocked.

## 1. Find what needs a restart

```bash
python3 -I .claude/skills/restart-services/scripts/plan.py          # table
python3 -I .claude/skills/restart-services/scripts/plan.py --json   # action, cwd, command, ready text per service
```

For each process it follows the real imports from its entry file (`server.py`, `inspector.py`, `interceptor.py`, `stack.py`) to the repo's `.py` files, adds its startup config (`pyproject.toml` / `uv.lock`, `network/.env`, `network/secrets/database.url`), and compares their mtime with the process start time. Tests do not count. Hot-reloaded files do not need a restart: `models.json`, `network/data/*`. The versioned policy lives in Postgres, provisioned by `uv run network/db/setup.py`: activate a version using the policy CLI; editing source JSON alone has no effect. Only network services are active; backend/frontend in `legacy/` are not managed here.

Each service gets an `action`:

| action | table text | meaning | how |
|---|---|---|---|
| `api` | `RESTART riêng (API điều khiển)` | child of the launcher (`trong launcher`, `in_launcher: true`) with stale code | `scripts/restart.py <name>` (step 2) |
| `launcher` | `RESTART cả nhóm (pane launcher)` | the launcher's own code changed (`stack.py`, `envfile.py`, `control/*.py`), or `network/.env` / `network/pyproject.toml` / `uv.lock` (children inherit the launcher's env and `.venv`) | restart the launcher pane (step 3); every child restarts with it |
| `pane` | `RESTART pane riêng` | runs in its own pane, the launcher only reuses it | restart that pane (step 3) |
| `none` | `không cần` | up to date | nothing |

Restart only the services whose action is not `none`, plus any the user names explicitly (a launcher child named by the user → `restart.py`, unless the user asks for the whole group). A service that is `không chạy` (not running) is reported, not started, unless the user asks. If nothing needs a restart, say so and stop. Never start ner / vision / inspector / proxy in a separate pane while the launcher owns them.

## 2. Restart launcher children through the API (action `api`)

No pane needed:

```bash
python3 -I .claude/skills/restart-services/scripts/restart.py <name> [<name> ...]   # ner vision inspector proxy
```

It reads the token from `network/secrets/control/control.token` itself (never print, cat or pass the token on a command line), restarts the given services one after another (ner, vision, inspector, proxy), and waits until the launcher reports each one ready (up to 15 min for ner / vision, 3 min otherwise). Each service may restart at most once a minute; when refused for that it waits and retries once. Exit code 0 = all restarted. If it reports `launcher không quản lý`, the API is off (`CONTROL_PORT` empty) or cannot be reached, fall back to step 3 only after telling the user it means restarting that pane (or the whole launcher pane). If a restart fails, read the launcher pane (step 3, `--lines 60`) and report the error instead of retrying blindly.

## 3. Restart panes (actions `launcher` and `pane`)

Check `test "${HERDR_ENV:-}" = 1`; if not inside Herdr, give the user the commands from the plan and stop.

```bash
herdr tab list --workspace "$HERDR_WORKSPACE_ID"
herdr pane list --workspace "$HERDR_WORKSPACE_ID"
```

"Tab N" means the Nth tab in the `tab list` order (its position, not the `number` field). Without a tab, use the tab whose panes have the service directories as `cwd`. Match a pane to a service by `cwd` equal to the plan's `cwd`; the launcher runs in `network/`; if several panes share that cwd, read them (`herdr pane read <pane> --source recent-unwrapped --lines 200`) and pick the one whose last command is `uv run proxy` (re-run it with the same flags, e.g. `--no-services`). If a pane cannot be identified, or it runs something other than the service (an editor, an agent), do not touch it: tell the user and give the command.

Order: `ner`, `vision` panes that run on their own (model loading takes a while), then a standalone `inspector`, then the launcher. For each pane:

```bash
herdr pane send-keys <pane> ctrl+c
herdr pane wait-output <pane> --regex '<last dir of cwd> %\s*$' --timeout 20000   # zsh prompt is back
herdr pane run <pane> "<command>"
herdr pane wait-output <pane> --match "<ready>" --timeout <300000 for ner/vision or the launcher, 30000 otherwise>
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

Report in Vietnamese which services restarted, how (API or pane) and why, which were left alone, and anything not running.
