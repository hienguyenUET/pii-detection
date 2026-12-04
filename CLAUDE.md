# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A demo of a company-side reverse proxy that sits between MDM-managed laptops (HR/IT/Sale departments) and both the Anthropic and OpenAI APIs. Laptops hold only an MDM-issued device token; the proxy authenticates the device, masks sensitive customer data (Vietnamese + Japanese) per department policy, swaps in the org API key for the target provider, forwards, and writes an audit log. All data is fake.

## Layout

- `backend/`: all Python code and data (the uv project: `pyproject.toml`, `uv.lock`, `.venv`, `.env`). **Paths in the rest of this file are relative to `backend/`, and `uv` commands run from there.**
- `frontend/`: React + Material UI Core web UI. See `frontend/README.md` for run commands and supported models.
- `docker-compose.yml` (repo root): isolated test environment, see "Docker" below.

README.md, code comments, user-facing messages and audit `reason` strings are in Vietnamese; keep new ones in Vietnamese to match. `flow.mmd` is the architecture diagram (solid edges = implemented, dashed = recommended/not implemented); update it when the flow changes.

## Commands

No build, lint or test suite. Run from `backend/`. The environment is managed with uv (`pyproject.toml` + `uv.lock`, Python >= 3.10); do not add a requirements.txt or use pip. Add dependencies with `uv add`. Proxy, detector, seed and enroll use only the stdlib; the `anthropic`/`openai` SDKs are only for `client/chat.py` (it imports just the one for the chosen `--provider`).

```sh
uv sync                             # create .venv from uv.lock
uv run data/seed.py                 # (re)create data/company.db (+ users table) + customers.csv + contracts.csv
uv run mdm/enroll.py                # create devices.json + tokens.local.json + tokens/<device>.token
                                    # (if devices.json exists: only rewrites tokens/ from tokens.local.json)
uv run mdm/enroll.py --force        # reissue every device token (invalidates old ones)

uv run backend                      # a provider without its ORG_*_API_KEY runs DRY-RUN: nothing leaves the
                                    # machine, responds with the masked prompt that would have been sent
cp .env.example .env                # org keys go in .env (gitignored); shell env vars override it

uv run client/chat.py --device LT-SALE-02                      # one terminal per simulated laptop (OpenAI)
uv run client/chat.py --device LT-SALE-02 --provider anthropic # default provider is openai (Chat Completions); --model to override
```

Fastest way to check a detector change, no proxy needed (with no args it runs built-in VN/JP samples):
```sh
uv run proxy/detector.py "Gọi anh Nguyen Van An số 0912 345 678"
```

The proxy loads `backend/.env` at startup (`load_env_file`, stdlib, `os.environ.setdefault` so the shell wins). Never commit `.env` or print its values. Proxy env vars: `PROXY_HOST` (127.0.0.1), `PROXY_PORT` (8080), `ORG_ANTHROPIC_API_KEY`, `ORG_OPENAI_API_KEY`, `PROXY_UPSTREAM` (Anthropic), `PROXY_OPENAI_UPSTREAM`, `PROXY_DRY_RUN=1` (forces dry-run for both).

To test live forwarding without real keys, point `PROXY_UPSTREAM` / `PROXY_OPENAI_UPSTREAM` at a local HTTP server that records what it receives.

## Docker

`docker-compose.yml` at the repo root builds one image from `backend/Dockerfile` (uv + `uv.lock`) for every service. Flow: `docker compose run --rm init` (profile `setup`, no network: seed if `company.db` is missing, then enroll) → `docker compose up -d proxy` → `docker compose run --rm <username> [--provider anthropic]` (profile `clients`; default provider is OpenAI).
- All department clients share one `internal` network `office` with no internet; `proxy` is the only service also on `egress`. Department comes from the device token, not the network. `client/check_isolation.py` verifies the isolation from inside a client.
- Clients get only their own token, bind-mounted from `mdm/tokens/<device>.token` and read via `DEVICE_TOKEN_FILE`; they never see `mdm/`, `.env` or any org key. The proxy gets `devices.json` (hashes only), `policy.json`, `data/` read-only, `logs/` and `.env` via `env_file`.
- Generated-file mounts use `create_host_path: false`, so skipping `init` fails loudly instead of Docker creating empty directories. `.dockerignore` keeps `.env`, tokens and `devices.json` out of the image; keep it that way when adding files.
- One client service per person/laptop, named after the `users` account (`hr1`..`hr2`, `it1`..`it5`, `sales1`..`sales4`), each with a fixed `--device` and only that device's token. A new employee needs a `STAFF` entry in `mdm/enroll.py`, a re-run of init (`enroll.py` + re-seed for the `users` row) and a matching service in `docker-compose.yml`.

## Architecture

Request flow in `proxy/reverse_proxy.py` `Handler.handle_request`:
0. `route()`: `/openai/...` goes to OpenAI with the prefix stripped; other provider paths go to Anthropic. The prefix exists because both APIs have `/v1/models`. `policy.json` `allowed_paths` use the proxy-side path (with `/openai`).
1. `identify()`: token from `x-api-key` or `Authorization: Bearer`. `sk-ant-oat*` (personal Pro/Max OAuth), other `sk-ant-*` and any `sk-*` (personal Anthropic/OpenAI keys) → 403; device tokens start with `mdm-`; unknown → 401. Token is matched by sha256 against `mdm/devices.json`; `status != "active"` or `managed: false` → 403.
2. Department policy from `proxy/policy.json` (`departments[dept]`, else `default`); path must match `allowed_paths`.
3. Any request body is masked with `MaskSession.mask_fields(body, MASK_FIELDS[(provider, upstream_path)])` (Anthropic messages: `system`/`messages`; Chat Completions: `messages`; Responses: `instructions`/`input`/`prompt`). A body sent to a path missing from `MASK_FIELDS` is rejected 403, even if `allowed_paths` permits it; add the path there when supporting a new endpoint. Labels in `allow_labels` pass through verbatim (counted in `allowed`), everything else detected is masked. If any detected label (masked **or** allowed) is in `block_labels`, the whole request is rejected 403.
4. Strip client credentials/hop headers (incl. `OpenAI-Organization`/`OpenAI-Project`), set the org key (`x-api-key` for Anthropic, `Authorization: Bearer` for OpenAI), stream the upstream response back unchanged (`protocol_version = "HTTP/1.0"` so connection close ends the SSE stream). Dry-run fakes a response in each API's own shape (Messages, Chat Completions, Responses; streaming or not), and errors use each API's error shape so the SDKs parse them.
5. `audit()` appends one JSON line to `logs/audit.jsonl`, including `username`: `account_for()` looks up the `users` row whose `device_id` matches the device (clients authenticate by device token, not by login), `None` if there is no match or no table.

Hot reload, no restart needed: `policy.json` and `devices.json` are re-read on every request; the detector rebuilds its dictionary when the mtime of `data/catalog.json`, `company.db` or any `data/*.csv` changes.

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

`uv run backend` enables `web/app.py` on loopback and serves `frontend/dist` if built. `WEB_ENABLED=0` disables web, and `WEB_ENABLED=1` explicitly enables it. The browser authenticates via a server-side session, and chat goes through `Handler.handle_provider` using the current user's department. `department` must match the `policy.json` keys (`HR`, `IT`, `Sale`). Existing device clients keep their MDM authentication. Web user management requires a writable database.

`mdm/tokens.local.json` and `mdm/tokens/*.token` hold the plaintext device tokens (demo only; `client/chat.py` reads `--token-file`/`DEVICE_TOKEN_FILE` first, else `tokens.local.json` by `--device`). Don't print or copy their contents. `devices.json` stores only hashes. All three are gitignored.

Known gaps (documented in README, not bugs to "fix" silently): partial names/nicknames, hiragana, amounts like "1,25 tỷ", and PDF/image attachments are not detected; responses keep placeholders (no unmasking); placeholders are numbered per request, so they are only consistent across turns when the client resends full history (not with OpenAI `previous_response_id`/`conversation`); real deployment also needs network-level blocking and HTTPS.
