# 02 — Discovery playbook

Goal: produce a defensible list of *every* place the code can spend money, and the loop
structure around each one. Two scanners produce that list together: the per-line regex pass
(fast, every scanned extension) and the syntax-tree pass (Python `ast`, plus a structural
parser for TypeScript/JavaScript — aliases, multi-line calls, true nesting, env → call-site
provenance). Both write into `inventory.json`, which records `found_by` per call site. Then
your own reading adds the intent — what each loop is a batch of, and which calls buy data
that never changes. No single method is enough. This document covers what the scanners
cannot see and how to close the gap.

recost is *not* a code scanner: it is the runtime interceptor that proves what fired.

## 1. The five questions

For every call site you find, answer:

1. **Is it billable?** A call to your own service is free. A call to a vendor with a
   per-record price is not. A call to an LLM is billable per token, which means *variable*
   cost per request — see §5.
2. **How many times does it fire per run?** This is the whole game. One call site inside
   four nested loops is four multipliers.
3. **Is it retried?** Retries are invisible multipliers: `stop_after_attempt(3)` triples
   the cost of a failing path, and failures cluster.
4. **Is it paginated?** `page_size` and `max_pages` are multipliers that usually hide in
   constants or defaults.
5. **Could the answer be the same as last time?** If the response cannot have changed —
   reference data, one record per row, a payload already on disk — the call is buying
   identical bytes. Report the line and propose record-once-and-replay; see §4d.

## 2. Where call sites hide

| Category | Examples |
|---|---|
| Direct HTTP | `requests.get`, `httpx.post`, `session.request`, `fetch`, `axios`, `curl` |
| SDK clients | `openai.OpenAI().chat.completions.create`, `anthropic.messages.create`, `boto3.client("s3")`, `google.generativeai`, `pinecone.Index().query` |
| Wrappers | an in-house `ApiClient`, `HttpHelper`, `VendorGateway` that everyone calls |
| Config-driven | `BASE_URL = settings.VENDOR_URL` — the *host* is not in code, so the price lookup needs the config value |
| Test suites | `conftest.py` fixtures that hit live endpoints; `pytest -m live`; e2e scripts |
| Scripts | `scripts/refresh_*.py`, `tools/backfill_*.py`, `notebooks/*.ipynb` |
| CI | workflow steps that run the above with real secrets |
| Scheduled | cron / Airflow / Celery tasks |

The scanner skips `node_modules`, `.venv`, `dist`, `build`, `vendor`, `target`, caches,
and anything over 2 MB. It will not descend into generated SDK bundles — which is correct,
because you bill through them, not inside them.

## 3. Finding the multipliers

### Python

Indentation defines scope. Walk *up* from the call line; every line with smaller
indentation that starts with `for` / `while` is an enclosing loop. A call inside
`def process(items):` called once per item from an outer loop is still inside that
multiplier — indentation alone will miss it. Therefore also trace the **caller chain**:

```
main() -> for account in accounts: refresh(account) -> for record in records: enrich(record)
```

`enrich` contains the HTTP call and no loop at all, yet it runs `len(accounts) × len(records)`
times. The scanner reports `in_loop: false` for it and adds a call-graph reason naming the
looping caller; you still have to pin the numeric bound of that caller's loop.

### TypeScript / JavaScript

The structural pass reads braces, not indentation: a `for` / `while` / `do` block, and the
callback of `.forEach` / `.map` / `.filter` / `.reduce` / `.some` / `.every` / `.find`, is real
loop nesting. It also resolves:

- client aliases — `const api = axios.create({ baseURL })`, `const http = require("node:http")`,
  `import ky from "ky"`, `new VendorClient(...)` — so `api.get(...)` is an HTTP call even
  though no pattern spells it out;
- multi-line calls — `client` newline `.get(url)` is one call, not a line without a URL;
- `process.env` provenance — `const BASE = process.env.VENDOR_BASE_URL` then
  `` `${BASE}/v2/orders` `` is attributed to `VENDOR_BASE_URL`;
- helpers called from a loop, one hop — `load(id)` defined elsewhere, called inside
  `ids.map(...)` or `for (const id of ids)`.

Precision guards: `req.get` / `res.get`, `headers.get`, `params.get`, `searchParams.get`,
`map.get`, `payload.get`, `cache.get`, `db.get` and similar accessors are not HTTP; a generic
`client.get(...)` needs a URL or path argument before it counts.

Watch for `Promise.all(items.map(...))` and `p-limit` / `bottleneck` concurrency: they multiply
the same way a loop does.

### Retry wrappers

Look for: `@retry`, `@backoff.on_exception`, `tenacity.retry`, `Retry(total=…)`,
`max_retries`, `while attempts < N`, `for attempt in range(N)`, `urllib3.Retry`,
`httpx.HTTPTransport(retries=…)`, `axios-retry`, Spring `@Retryable`.

Record the *attempt count*, not just "has retry". `3` is a multiplier; "yes" is not.

### Pagination

Look for: `page`, `offset`, `cursor`, `next_token`, `while has_more`, `page_size`,
`limit=`, `max_pages`, `Link: rel="next"`. Convert to `pages_per_unit`.

## 4. Config-driven hosts

In production code the URL is usually not in the source. It comes from `.env`, a YAML
settings file, or a secret manager, which is why a grep for `requests.post` finds the call
but cannot tell you who is going to be billed.

`guardrail.py scan` builds the map for you: it indexes every URL-ish key and endpoint name
in `.env*`, `*.yaml|yml|toml|ini|cfg|properties` and settings modules, then searches the
source for the code that reads each key.

```
config key        host                      defined at          read at
VENDOR_BASE_URL   api.example-vendor.com    .env:1              src/client.py:5
VENDOR_API_KEY    -                         .env:2              src/client.py:6   (redacted)
billing_url       billing.example-vendor…   settings.yaml:4     -
never read in code: billing_url
```

How to read the result:

| Observation | Meaning |
|---|---|
| key has a host and a `read at` | the call site is confirmed; use the host to resolve the provider |
| key has a host but **no** `read at` | dead config, or a consumer you have not found (another repo, a container env, a frontend) |
| call site reads a key with **no host** (e.g. `..._API_KEY`) | credentials only — the host comes from elsewhere |
| call site has **no config link at all** | host is a literal, or built from several keys |
| several keys for one vendor (`_URL`, `_HOST`, `_REGION`) | the real host may be assembled at runtime — ask |

Secrets are never printed; only the fact that they are read.

When the map is ambiguous, ask the user **which host this environment actually points at**.
A staging host that proxies to the real vendor still bills.

Manual fallback when the scanner cannot resolve it:

```bash
grep -RIn --include='*.yaml' --include='*.env' --include='*.toml' \
     -E 'base_url|BASE_URL|endpoint|API_HOST|VENDOR' . | head -50
```

Record the resolution in the plan's `endpoint` entries so the price lookup and the estimate
agree with the runtime.

## 4b. Classifying dangerous code

The scanner also scores every call site, because "there is an API call in this repo" and
"this line will execute 40,000 times" are different facts.

| Risk | Assigned when |
|---|---|
| `CRITICAL` | ≥2 nested loops, loop + retry wrapper, or a helper called from loop depth ≥2 |
| `HIGH` | inside 1 loop, or under a retry wrapper |
| `MEDIUM` | ≥3 fan-out signals in the same file |
| `LOW` | none of the above |

Call-graph amplification is the highest-value rule. The classic case:

```python
# src/client.py
def fetch_detail(record_id):
    return requests.post(...)          # no loop here -> looks harmless

# src/pipeline.py
for account in ACCOUNTS:
    for record in records:
        for attempt in range(3):
            fetch_detail(record["id"])  # <-- the multiplier lives here
```

A line-level scan reports `fetch_detail` as safe. The scanner follows the one hop and
reports `src/client.py:10` as `CRITICAL`, citing `src/pipeline.py:13` as the caller.

```mermaid
flowchart LR
    P["pipeline.py<br/>3 nested loops"] -->|calls fetch_detail each iteration| H["client.py<br/>fetch_detail"]
    H -->|one POST per call| V["vendor API<br/>billed per request"]
```

Report the list to the user as-is: risk, location, host-or-config-key, and the reason.
Do not paraphrase it into "there are some loops".

## 4c. Credential triage

The config index also records every key-like setting it saw. `scan` prints them under
`CREDENTIALS`, with the file and line where each is declared and read. Values never appear.

For **each** key, ask one question before the first run:

> `VENDOR_API_KEY` — declared at `.env:2`, read at `src/client.py:6`.
> Is this a **test** key or a **production** key?

| Answer | Next step |
|---|---|
| test / sandbox | note it in the plan and continue |
| production | warn, then recommend the four steps below |
| not sure | treat it as production until confirmed |

For a production key:

1. A dev or test loop bills against it, and may touch real customer data.
2. If it was ever committed, pasted into a chat or logged, treat it as leaked — revoke and
   rotate **first**, clean history second.
3. Move it out of the repository: `.env` + `.gitignore`, or a secret manager; commit only
   `.env.example` with placeholders.
4. Use the vendor's sandbox or a **mock API** for development and tests. A mock cannot bill,
   leak, or rate-limit you. Offer to build one (recorded fixture, stub server) — it removes
   the recurring cost for future runs.

Practical checks worth running:

```bash
git ls-files | grep -Ei '\.env$|\.env\.' # a committed .env is a leak
```

Never print a key, never put one in a plan or report, and never "temporarily" hard-code one.

## 4d. The same payload, bought twice

The scanner scores a call site by *how many* requests it can cause. It cannot see *whether
the same request is worth making at all* — that is the reading job, and it is where the
largest, easiest savings are.

A call is a repeat fetch when the response cannot have changed since the last call:

| Shape | Example |
|---|---|
| Loop variable unused | `for account in accounts: client.get("/v2/reference/catalog")` |
| One record per row | `for row in rows: client.get(f"/v2/orders/{row['id']}")` where the table repeats ids |
| Reference data fetched live | country lists, category trees, currency tables, exchange rates, model catalogues |
| Startup call repeated by every command | warm-up, token refresh, "ping", schema probe |
| Re-fetch per page / per retry / per validation | pagination that refetches the first page, a retry that re-buys a success |
| Cache lookup after the request | `data = get(); if data in cache: ...` — the order is wrong |

How to report one:

```
REPEATED FETCH  src/batch.py:138  GET /v2/orders/detail
                inside `for row in rows` (4,400 rows, 12 distinct ids)
                4,400 calls/run = $44.00/run for 12 distinct payloads, identical every run
                -> recommended: record one real response, replay it from a fixture
```

Rules for the recommendation:

- **Point at the line first.** The user decides whether the repetition is worth removing; you
  never edit the call site on your own initiative.
- **One real response on disk beats a cache you invent.** A fixture is reviewable, testable
  and survives a restart; a hidden memo can change results and mask vendor changes.
- **Re-record deliberately**, when the payload is supposed to change (schema, new id, a feed
  with a date). Say when that is.
- **Quantify it**, in calls and money, per run and per day: "4,400 calls and $44 per run
  become one call once".

## 5. Token-priced endpoints

LLM calls are billed per token, so "calls × price" is only correct if `price` is
`mean tokens per call × price per token`. Do this conversion **explicitly** in the plan:

```json
{"provider": "openai", "endpoint": "chat_completions", "calls_per_unit": 1,
 "usd_per_call": 0.043, "_derivation": "3.1k in + 0.9k out at $5/$15 per 1M tokens"}
```

State the model name, the token estimate, and the price sheet date. If you cannot
estimate tokens, estimate from a measured sample (run 1 request with `max_tokens` set
low, read the usage field, multiply). Never use a bare average from memory.

## 6. Test fixtures and "free" paths

Before estimating a test run, ask: **does this test reuse a fixture, or does it call the
vendor?** A `conftest.py` that records and replays HTTP (VCR / responses / nock / WireMock)
is free. A fixture that logs in and fetches live data is not.

If the repository has no replay layer, that is the single highest-value fix available, and
it is worth proposing before any expensive run:

> "This e2e test calls the live vendor. I can add a record/replay layer so future
> iterations cost nothing. That takes ~20 minutes and removes the recurring cost
> entirely. Alternatively, run 5 records now."

## 7. Drift detection

The static inventory and the runtime telemetry must agree. After a run, compare:

```python
# guardrail.py report already prints predicted vs actual;
# for drift specifically, compare hosts:
python - <<'PY'
import json, pathlib, collections
inv = json.loads(pathlib.Path(".api-guardrail/inventory.json").read_text())
static = {h for s in inv["call_sites"] for h in s["hosts"]}
tele = pathlib.Path.home()/".recost"/"local-telemetry"
seen = collections.Counter()
for f in tele.glob("*.jsonl"):
    for line in f.read_text(encoding="utf-8").splitlines():
        for m in json.loads(line).get("metrics", []):
            seen[f"{m['provider']}/{m['endpoint']}"] += m["requestCount"]
print("static hosts   :", sorted(static))
print("runtime seen   :", seen.most_common())
PY
```

A host that appears at runtime but not in the inventory is a call site the scanner missed —
record it before the next estimate.

## 8. Recording results

The inventory is evidence. Keep it in the repository (`/api-guardrail/inventory.json`),
regenerate it after structural changes, and reference specific `API-####` ids in the plan's
`source` fields so a reviewer can trace every multiplier back to a line of code.
