# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A demo of a company-side reverse proxy that sits between MDM-managed laptops (HR/IT/Sale departments) and the Anthropic API. Laptops hold only an MDM-issued device token; the proxy authenticates the device, masks sensitive customer data (Vietnamese + Japanese) per department policy, swaps in the org API key, forwards to Anthropic, and writes an audit log. All data is fake.

README.md, code comments, user-facing messages and audit `reason` strings are in Vietnamese; keep new ones in Vietnamese to match. `flow.mmd` is the architecture diagram (solid edges = implemented, dashed = recommended/not implemented); update it when the flow changes.

## Commands

No build, lint or test suite. Proxy, detector, seed and enroll use only the Python stdlib; only `client/chat.py` needs `pip install anthropic`.

```sh
python3 data/seed.py                 # (re)create data/company.db + customers.csv + contracts.csv
python3 mdm/enroll.py                # create devices.json + tokens.local.json (no-op if they exist)
python3 mdm/enroll.py --force        # reissue every device token (invalidates old ones)

python3 proxy/reverse_proxy.py       # no ORG_ANTHROPIC_API_KEY -> DRY-RUN: nothing leaves the machine,
                                     # responds with the masked prompt that would have been sent
ORG_ANTHROPIC_API_KEY=sk-ant-api... python3 proxy/reverse_proxy.py   # live

python3 client/chat.py --device LT-SALE-02   # one terminal per simulated laptop
```

Fastest way to check a detector change, no proxy needed (with no args it runs built-in VN/JP samples):
```sh
python3 proxy/detector.py "Gọi anh Nguyen Van An số 0912 345 678"
```

Proxy env vars: `PROXY_HOST` (127.0.0.1), `PROXY_PORT` (8080), `PROXY_UPSTREAM`, `ORG_ANTHROPIC_API_KEY`, `PROXY_DRY_RUN=1`.

## Architecture

Request flow in `proxy/reverse_proxy.py` `Handler.handle_request`:
1. `identify()`: token from `x-api-key` or `Authorization: Bearer`. `sk-ant-oat*` (personal Pro/Max OAuth) and any other `sk-ant-*` (personal API key) → 403; unknown → 401. Token is matched by sha256 against `mdm/devices.json`; `status != "active"` or `managed: false` → 403.
2. Department policy from `proxy/policy.json` (`departments[dept]`, else `default`); path must match `allowed_paths`.
3. For `/v1/messages*` bodies: `Detector.session(allow_labels).mask_messages_body()`. Labels in `allow_labels` pass through verbatim (counted in `allowed`), everything else detected is masked. If any detected label (masked **or** allowed) is in `block_labels`, the whole request is rejected 403.
4. Strip client credentials/hop headers, set org key, stream upstream response back unchanged (`protocol_version = "HTTP/1.0"` so connection close ends the SSE stream). Dry-run fakes a Messages response, streaming or not.
5. `audit()` appends one JSON line to `logs/audit.jsonl`.

Hot reload, no restart needed: `policy.json` and `devices.json` are re-read on every request; the detector rebuilds its dictionary when the mtime of `data/catalog.json`, `company.db` or any `data/*.csv` changes.

`proxy/detector.py`:
- **Dictionary layer**: `data/catalog.json` maps table → key column + sensitive columns → label. Values are loaded from both the SQLite table and `data/<table>.csv` (they hold different records on purpose). `variants()` expands each value (unaccented Vietnamese, JP names with/without half/full-width spaces, swapped romaji order, `〒`-less addresses, full-width digits, +84/+81 phones, `1.250.000.000`/`1,250,000,000` amounts). All variants compile into one alternation regex sorted longest-first, with word edges only on Latin/Vietnamese letters and digits so run-together Japanese (`山田太郎さん`) still matches.
- **Pattern layer**: `PATTERNS` runs after the dictionary, in list order, each on the already-masked text, so order matters (e.g. keyword-anchored IDs and tax codes before the generic CREDIT_CARD/CCCD/PHONE regexes). A named group `v` means mask only that part and keep the keyword. CREDIT_CARD hits must pass Luhn.
- **Placeholders**: keyed by `(label, record)` where record is `table:<key value>`, so every spelling of the same customer becomes the same `[LABEL_n]`. Numbering is per request in order of appearance; it stays stable across turns because the client resends the full conversation each time.
- `_walk` skips `SKIP_KEYS` (ids, base64 `data`, `signature`, etc.) and leaves `thinking`/`redacted_thinking` blocks untouched (signed; modifying them makes the API reject the request).
- `unaccent()` must never run on Japanese text (NFD turns ダ into タ).

Invariants to preserve:
- **Fail closed**: any exception during masking rejects the request (500); nothing is forwarded unmasked.
- **Audit log never holds raw sensitive values or tokens**: `prompt_preview` is taken from the masked body; block-label rejections log only label counts.
- `mdm/claude-code-managed-settings.json` routes Claude Code through the proxy via `ANTHROPIC_BASE_URL` + `apiKeyHelper`. Do not add `forceLoginMethod` / `forceLoginOrgUUID`; they block `apiKeyHelper` sessions at startup.

`mdm/tokens.local.json` holds the plaintext device tokens (demo only; `client/chat.py` reads it by `--device`). Don't print or copy its contents. `devices.json` stores only hashes.

Known gaps (documented in README, not bugs to "fix" silently): partial names/nicknames, hiragana, amounts like "1,25 tỷ", and PDF/image attachments are not detected; responses keep placeholders (no unmasking); real deployment also needs network-level blocking and HTTPS.
