# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A demo of a company-side reverse proxy that sits between MDM-managed laptops (HR/IT/Sale departments) and both the Anthropic and OpenAI APIs. Laptops hold only an MDM-issued device token; the proxy authenticates the device, masks sensitive customer data (Vietnamese + Japanese) per department policy, swaps in the org API key for the target provider, forwards, and writes an audit log. All data is fake.

## Layout

Three parts, started separately:
- `network/`: the reverse proxy (`proxy/reverse_proxy.py`, `proxy/detector.py`, `proxy/policy.json`, `proxy/models.json`) and the firewall (`firewall/forward_proxy.py`, `firewall/rules.json`), stdlib only, own uv project and one Dockerfile for both (compose overrides the command for the firewall). Holds the org keys (`network/.env`) and the logs (`network/logs/audit.jsonl`, `network/logs/firewall.jsonl`). It only reads backend's `data/` and `mdm/devices.json` (`PROXY_DATA_DIR` / `PROXY_DEVICES_FILE`, defaults `../backend/...`).
- `backend/`: web API (`web/app.py`, port 8000), mock data (`data/`), MDM simulation (`mdm/`), simulated laptops (`client/`); uv project with the SDKs for `client/chat.py`. Holds no provider key.
- `frontend/`: React + Material UI Core UI (another party builds it). `npm run dev` proxies `/api` to the backend; its Dockerfile builds `dist/` and serves it with nginx (`nginx.conf` proxies `/api` to `backend:8000`). See `frontend/README.md`.

Paths below are relative to the folder that owns them (`proxy/...` is in `network/`; `data/`, `mdm/`, `web/`, `client/` are in `backend/`). Run `uv` commands from that folder.
- `docker-compose.yml` (repo root): isolated test environment, see "Docker" below.

README.md, code comments, user-facing messages and audit `reason` strings are in Vietnamese; keep new ones in Vietnamese to match. `flow.mmd` is the architecture diagram (solid edges = implemented, dashed = recommended/not implemented); update it when the flow changes.

## Commands

No build or lint. The environment is managed with uv (`pyproject.toml` + `uv.lock` in `network/` and in `backend/`, Python >= 3.10); do not add a requirements.txt or use pip. Add dependencies with `uv add`. Proxy, detector, web API, seed and enroll use only the stdlib; the `anthropic`/`openai` SDKs are only for `client/chat.py` (it imports just the one for the chosen `--provider`).

```sh
# backend/
uv run data/seed.py                 # (re)create data/company.db (+ users table) + customers.csv + contracts.csv
uv run mdm/enroll.py                # create devices.json + tokens.local.json + tokens/<device>.token + tokens/web.token
                                    # (if devices.json exists: rewrites tokens/ from tokens.local.json, issues web.token if missing)
uv run mdm/enroll.py --force        # reissue every device and service token (invalidates old ones)
uv run backend                      # web API on 127.0.0.1:8000, calls the proxy at PROXY_URL (http://127.0.0.1:8080)
uv run python -m unittest web.test_app   # runs a real proxy + web API on loopback against a fake upstream
uv run client/chat.py --device LT-SALE-02                      # one terminal per simulated laptop (OpenAI)
uv run client/chat.py --device LT-SALE-02 --provider anthropic # default provider is openai (Chat Completions); --model to override

# network/
cp .env.example .env                # org keys go in .env (gitignored); shell env vars override it
uv run proxy                        # a provider without its ORG_*_API_KEY runs DRY-RUN: nothing leaves the
                                    # machine, responds with the masked prompt that would have been sent
uv run proxy/detector.py "Gọi anh Nguyen Van An số 0912 345 678"   # check a detector change, no proxy needed
uv run firewall                     # egress firewall on 127.0.0.1:3128 (FIREWALL_HOST/PORT/RULES/LOG)
uv run python -m unittest firewall.test_firewall   # real firewall on loopback, no internet needed
```

The proxy loads `network/.env` at startup (`load_env_file`, stdlib, `os.environ.setdefault` so the shell wins). Never commit `.env` or print its values. Proxy env vars: `PROXY_HOST` (127.0.0.1), `PROXY_PORT` (8080), `PROXY_DATA_DIR`, `PROXY_DEVICES_FILE`, `PROXY_AUDIT_LOG`, `ORG_ANTHROPIC_API_KEY`, `ORG_OPENAI_API_KEY`, `PROXY_UPSTREAM` (Anthropic), `PROXY_OPENAI_UPSTREAM`, `PROXY_DRY_RUN=1` (forces dry-run for both).

To test live forwarding without real keys, point `PROXY_UPSTREAM` / `PROXY_OPENAI_UPSTREAM` at a local HTTP server that records what it receives.

## Docker

`docker-compose.yml` at the repo root builds three images: `network/Dockerfile` (proxy and firewall, stdlib only), `backend/Dockerfile` (uv + `uv.lock`; used by `init`, `backend` and the laptop clients) and `frontend/Dockerfile` (Node build, nginx runtime). Flow: `docker compose run --rm init` (profile `setup`, no network: seed if `company.db` is missing, then enroll) → `docker compose up -d` (proxy + firewall → backend → frontend, each waits for the previous to be healthy; UI on 127.0.0.1:3000) → `docker compose run --rm <username> [--provider anthropic]` (profile `clients`; default provider is OpenAI).
- Networks: `office` (internal: proxy, firewall, backend, laptops), `web` (internal: backend, frontend), `egress` (proxy and firewall), `public` (frontend only, to publish port 3000). Only the proxy (AI providers) and the firewall (web for laptops) can reach the internet; the frontend cannot see the proxy.
- Laptops get `HTTP_PROXY`/`HTTPS_PROXY=http://firewall:3128` and `NO_PROXY=proxy,backend,...` so SDK calls to the reverse proxy go direct (verified: the SDKs honor both). The backend gets no proxy env and has no web access. Department comes from the device token or the `users` row, not the network. `client/check_isolation.py` verifies the isolation from inside a laptop or the backend. (Docker Desktop ignores `enable_ip_masquerade: false`; use `internal: true` to cut egress.)
- Laptops get only their own token, bind-mounted from `mdm/tokens/<device>.token` and read via `DEVICE_TOKEN_FILE`; they never see `mdm/`, `.env` or any org key. The backend gets only `mdm/tokens/web.token`, `data/` read-write (user management) and `policy.json` read-only (department list). The proxy gets `devices.json` (hashes only), `policy.json`, `models.json`, `data/` read-only (at `/srv/data`), `network/logs/` and `network/.env` via `env_file`.
- Generated-file mounts use `create_host_path: false`, so skipping `init` fails loudly instead of Docker creating empty directories. `.dockerignore` keeps `.env`, tokens and `devices.json` out of the image; keep it that way when adding files.
- One client service per person/laptop, named after the `users` account (`hr1`..`hr2`, `it1`..`it5`, `sales1`..`sales4`), each with a fixed `--device` and only that device's token. A new employee needs a `STAFF` entry in `mdm/enroll.py`, a re-run of init (`enroll.py` + re-seed for the `users` row) and a matching service in `docker-compose.yml`.

## Architecture

Request flow in `proxy/reverse_proxy.py` `Handler.handle_request`:
0. `route()`: `/openai/...` goes to OpenAI with the prefix stripped; other provider paths go to Anthropic. The prefix exists because both APIs have `/v1/models`. `policy.json` `allowed_paths` use the proxy-side path (with `/openai`).
1. `identify()`: token from `x-api-key` or `Authorization: Bearer`. `sk-ant-oat*` (personal Pro/Max OAuth), other `sk-ant-*` and any `sk-*` (personal Anthropic/OpenAI keys) → 403; unknown → 401. Tokens are matched by sha256 against `mdm/devices.json`:
   - `services` (the web backend's `svc-web-*` token): the logged-in account comes in `X-Auth-User`, and `web_identity()` takes department and name from the `users` row (missing header → 401, unknown user → 403). `source` is `web`, `device_id` is `None`. `x-auth-user` is in `CREDS`, so it is never forwarded upstream.
   - `devices` (`mdm-*` laptop tokens): department from the device; `status != "active"` or `managed: false` → 403. `source` is `device`.
   `GET /internal/models` (service token + `X-Auth-User`) returns the web model list from `proxy/models.json` (re-read per request) with `available` decided by the proxy: provider has an org key, the account's department may call that provider's chat path (`WEB_CHAT_PATHS`) per `policy.json`, and the upstream confirms the model (skipped in dry-run). The backend only relays this list to the UI and uses it to validate model/effort in `/api/chat`; it holds no model catalog. Bad `models.json` → 500 → backend 503.
2. Department policy from `proxy/policy.json` (`departments[dept]`, else `default`); path must match `allowed_paths`.
3. Any request body is masked with `MaskSession.mask_fields(body, MASK_FIELDS[(provider, upstream_path)])` (Anthropic messages: `system`/`messages`; Chat Completions: `messages`; Responses: `instructions`/`input`/`prompt`). A body sent to a path missing from `MASK_FIELDS` is rejected 403, even if `allowed_paths` permits it; add the path there when supporting a new endpoint. Labels in `allow_labels` pass through verbatim (counted in `allowed`), everything else detected is masked. If any detected label (masked **or** allowed) is in `block_labels`, the whole request is rejected 403.
4. Strip client credentials/hop headers (incl. `OpenAI-Organization`/`OpenAI-Project`), set the org key (`x-api-key` for Anthropic, `Authorization: Bearer` for OpenAI), stream the upstream response back unchanged (`protocol_version = "HTTP/1.0"` so connection close ends the SSE stream). Dry-run fakes a response in each API's own shape (Messages, Chat Completions, Responses; streaming or not), and errors use each API's error shape so the SDKs parse them.
5. `audit()` appends one JSON line to `network/logs/audit.jsonl`, including `source` and `username`: for laptops `account_for()` looks up the `users` row whose `device_id` matches the device (laptops authenticate by device token, not by login), `None` if there is no match or no table; for web it is the `X-Auth-User` account.

`firewall/forward_proxy.py` (service `firewall`, port 3128): forward proxy for laptops' web traffic. CONNECT (HTTPS, hostname only, no TLS inspection) and absolute-URI HTTP (Host header rewritten from the URL). `decide()` checks `allowed_ports`, IP-literal hosts (`block_ip_literals`, incl. `inet_aton` forms), then domain rules: suffix match on label boundaries, longest match wins, block wins ties, else `default` (`allow`/`deny`). After `decide()`, `resolve()` rejects non-global IPs (`block_private_networks`) and the firewall connects to exactly the checked addresses. `rules.json` reloads on change; missing/invalid rules block everything (fail closed). `logs/firewall.jsonl` holds client IP + reverse-DNS name, method, host, port, action, rule; never path or query. Rules are global (the firewall does not know the department).

Hot reload, no restart needed: `policy.json`, `models.json`, `devices.json` and `firewall/rules.json` are re-read on every request (rules: on mtime change); the detector rebuilds its dictionary when the mtime of `data/catalog.json`, `company.db` or any `data/*.csv` changes.

`proxy/detector.py`:
- **Dictionary layer**: `data/catalog.json` maps table → key column + sensitive columns → label. Values are loaded from both the SQLite table and `data/<table>.csv` (they hold different records on purpose). `variants()` expands each value (unaccented Vietnamese, JP names with/without half/full-width spaces, swapped romaji order, `〒`-less addresses, full-width digits, +84/+81 phones, `1.250.000.000`/`1,250,000,000` amounts). All variants compile into one alternation regex sorted longest-first, with word edges only on Latin/Vietnamese letters and digits so run-together Japanese (`山田太郎さん`) still matches.
- **Pattern layer**: `PATTERNS` runs after the dictionary, in list order, each on the already-masked text, so order matters (e.g. keyword-anchored IDs and tax codes before the generic CREDIT_CARD/CCCD/PHONE regexes). A named group `v` means mask only that part and keep the keyword. CREDIT_CARD hits must pass Luhn.
- **Placeholders**: keyed by `(label, record)` where record is `table:<key value>`, so every spelling of the same customer becomes the same `[LABEL_n]`. Numbering is per request in order of appearance; it stays stable across turns because the client resends the full conversation each time.
- `_walk` skips `SKIP_KEYS` (ids, call ids, base64 `data`/`image_url`/`file_data`, `signature`, etc.; masking inside them corrupts images and files) and leaves `SKIP_TYPES` objects untouched (`thinking`/`redacted_thinking`/OpenAI `reasoning`: signed or encrypted, modifying them makes the API reject the request).
- `unaccent()` must never run on Japanese text (NFD turns ダ into タ).

Invariants to preserve:
- **Fail closed**: any exception during masking rejects the request (500); nothing is forwarded unmasked.
- **Audit log never holds tokens or masked values**: `prompt_preview` is taken from the masked body (so values a department's `allow_labels` lets through do appear); block-label rejections log only label counts.
- `mdm/claude-code-managed-settings.json` routes Claude Code through the proxy via `ANTHROPIC_BASE_URL` + `apiKeyHelper`. Do not add `forceLoginMethod` / `forceLoginOrgUUID`; they block `apiKeyHelper` sessions at startup.

Login accounts live in the `users` table of `data/company.db`, created by `data/seed.py` from `STAFF` / `device_id_for` in `mdm/enroll.py`. The seed gives `it1` the admin role. Schema and PBKDF2 hashing are in `web/auth.py`. Passwords are only ever stored hashed; re-seeding resets accounts to the demo data. `client/chat.py` uses a SQLite authorizer (`PRIVATE_TABLES`) so `/sql` cannot read `users`; keep any new credential table out of `catalog.json` and add it there.

`web/app.py` is a standalone stdlib server (`uv run backend` or `python -m web.app`; `WEB_HOST`, `WEB_PORT` 8000, `PROXY_URL`, `WEB_SERVICE_TOKEN_FILE`, `POLICY_FILE`, `WEB_SECURE_COOKIE`, `WEB_TRUST_FORWARDED`). It serves only `/api/*` and `/healthz`; the frontend serves the UI. The browser authenticates via an in-memory server-side session (lost on backend restart), and `chat` POSTs the built payload to the proxy with the service token + `X-Auth-User`, returning the proxy's status and JSON as is. `department` must match the `policy.json` keys (`HR`, `IT`, `Sale`). Web user management requires a writable database; the proxy reads the same `users` table on every request, so new accounts and department changes take effect immediately.

`mdm/tokens.local.json` and `mdm/tokens/*.token` hold the plaintext device tokens (demo only; `client/chat.py` reads `--token-file`/`DEVICE_TOKEN_FILE` first, else `tokens.local.json` by `--device`). Don't print or copy their contents. `devices.json` stores only hashes. All three are gitignored.

Known gaps (documented in README, not bugs to "fix" silently): partial names/nicknames, hiragana, amounts like "1,25 tỷ", and PDF/image attachments are not detected; responses keep placeholders (no unmasking); placeholders are numbered per request, so they are only consistent across turns when the client resends full history (not with OpenAI `previous_response_id`/`conversation`); real deployment also needs network-level blocking and HTTPS.
