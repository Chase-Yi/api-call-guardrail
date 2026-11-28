# 03 — Estimation math

The estimate must be an arithmetic chain a human can audit line by line. This document
defines the model, the failure modes, and four worked examples.

## 1. The model

$$
\text{units} = \prod_{i=1}^{n} d_i
\qquad
\text{calls}_e = \text{units} \times c_e
\qquad
\text{cost} = \sum_{e} \text{calls}_e \times p_e
$$

- $d_i$ — a **dimension**: an independent multiplier with a numeric value and a provenance.
- $c_e$ — calls per unit for endpoint $e$ (usually 1; >1 for pagination or fan-out).
- $p_e$ — USD per call for endpoint $e$, with a source.

Bands:

$$
\text{low} = 0.8 \times \text{cost},
\qquad
\text{expected} = \text{cost},
\qquad
\text{high} = \max(1.5 \times \text{cost},\ (1 + \text{contingency}) \times \text{cost})
$$

The **ceiling** written into the approval should be `high`, not `expected`. A ceiling set
at the expected value trips on a normal day.

## 2. Dimension catalogue

| Dimension | Typical source | Common mistake |
|---|---|---|
| `accounts` / `tenants` | CLI flag, config list | assuming one account in dev |
| `payloads` / `records` | row count of an input file | using the *sample* count, not the full one |
| `retries` | `stop_after_attempt(N)` | treating retries as free because "usually succeed" |
| `pages_per_record` | page size vs total count | forgetting the last partial page costs the same |
| `dimensions` / `facets` | the loop over requested data dimensions | collapsing them because they share a request |
| `models` / `variants` | A/B or multi-model runs | multiplying by models that are not both run |
| `environments` | multi-env promotion | assuming staging is free (often it is not) |
| `reruns` | how many times *you* will execute | the agent's iteration count — usually the biggest factor |

## 3. Retries: expected vs worst case

With a per-attempt failure probability $q$ and up to $k$ attempts:

$$
E[\text{attempts}] = \frac{1 - q^{k}}{1 - q}
\qquad
\text{worst} = k
$$

A 20% failure rate with 3 attempts is $1.24$ attempts on average — but the *observed*
retry rate in real systems is bursty, so budget for worst-case when the ceiling matters
and expected when you only need a plausible number. State which you used.

## 4. Token-priced endpoints

Convert to USD per call before multiplying:

$$
p_e = \frac{t_{\text{in}} \cdot r_{\text{in}} + t_{\text{out}} \cdot r_{\text{out}}}{1{,}000{,}000}
$$

with $t$ = mean tokens and $r$ = USD per 1M tokens for that model, taken from a dated
price sheet. Record the derivation in the plan (`_derivation`), because token prices change
and a bare number ages badly.

Variable-length outputs (summaries, generations) are the dangerous case: a long tail of
10k-token responses can 5× the median. Use p90 tokens, not the mean, for the ceiling.

## 5. Worked example A — the full refresh

```
accounts 3 × payloads 500 × retries 3 × dimensions 1 = 4,500 units
endpoint vendor/order_detail, calls_per_unit 1, $0.12  ->  4,500 calls, $540.00
ceiling = 1.50 × $540.00 = $810.00, 4,950 calls
```

Reduced scope offered to the user: `1 × 5 × 1 × 1 = 5 calls, $0.60`.

## 6. Worked example B — paginated backfill

Backfill 12,480 accounts, 100 per page, average 3.2 retries on failure (5% failure rate),
one endpoint at $0.02/call.

```
pages  = ceil(12,480 / 100)      = 125
retry  = (1 - 0.05^3) / (1 - 0.05) = 1.0526   (expected attempts per page)
calls  = 125 × 1.0526            = 132
cost   = 132 × $0.02             = $2.64
worst  = 125 × 3 × $0.02         = $7.50
```

Small, but note how *pagination* was the multiplier, not the row count.

## 7. Worked example C — LLM batch over documents

4,000 documents, 1 chat call each, 2.4k input tokens and 700 output tokens on average,
model priced at $3 / $15 per 1M tokens, 15% of requests retried once.

```
p_e   = (2,400 × 3 + 700 × 15) / 1e6 = 0.0072 + 0.0105 = $0.0177 per call
calls = 4,000 × 1.15 = 4,600
cost  = 4,600 × $0.0177 = $81.42
ceiling (+20%) = $97.70
```

Sensitivity worth showing the user: if p90 output is 2,000 tokens instead of 700, cost
becomes $143. A 3× tail on the output token count nearly doubles the bill.

## 8. Worked example D — the nested trap

```python
for account in accounts:            # 3
    for record in fetch_records():  # 500
        for dim in DIMENSIONS:      # 5
            for attempt in range(3):# retry wrapper
                client.post("/v2/detail", json=payload)
```

A naive reading of the line inside the loop says "one call". The chain says:

```
3 × 500 × 5 × 3 = 22,500 calls × $0.12 = $2,700.00
```

Twelve times the intuitive answer, because three of the four multipliers were structural
(loops and a retry decorator) rather than syntactic (one `.post(`).

## 9. Failure modes

| Failure | Symptom | Fix |
|---|---|---|
| Counting loops instead of calls | "5 loops = 5 calls" | multiply, never add |
| Treating retries as a boolean | cost underestimated by 1–3× | use the attempt count |
| Using the sample input size | 100× underestimate | count the real input |
| Ignoring pagination | 10–100× underestimate | `ceil(total / page_size)` |
| Double-counting a shared client | overestimate | one call site = one metric |
| Concurrency as a multiplier | "×8 because 8 workers" | concurrency changes *rate*, not count |
| Cache clearing as "cleanliness" | every cached record re-billed | count the invalidated set |
| Stale estimate reused | approval silently exceeds reality | approvals bind the plan hash |
| Price from memory | wildly wrong | require a `source` on every price |
| Currency mix-up | 7× error (CNY vs USD) | one currency per plan, stated explicitly |

## 10. What to show

Always render: the chain with sources, the per-endpoint table, the total, the band, the
ceiling, and the reduced-scope alternative. If the user only reads two lines, they should
be *expected cost* and *ceiling*.

```
accounts 3 × payloads 500 × retries 3 × dimensions 1 = 4,500 units
4,500 calls × $0.12 = $540.00      ceiling $810.00 / 4,950 calls
reduced scope: 1 account × 5 payloads = $0.60
```

## 11. Count-only mode — when there is no price

A missing price must not stop work. It changes what you measure, not whether you run.

**What still works.** The multiplier chain, the per-endpoint call counts, the hard call
ceiling, the daily call allowance, the dashboard, and the run-log line. All of it is
price-independent.

**What does not.** `usd_expected`, the band, and the cost ceiling. They are `null`, and every
renderer prints `-` or `not tracked` rather than `$0.00`.

**The one number you ask the user for.** With no price there is nothing to derive a ceiling
from, so the call ceiling is the user's decision:

```
expected 4,500 calls  ->  "How many calls may this run make?"  ->  user says 5,000
confirm --count-only --budget-calls 5000
```

If the user asks you to propose one, propose `expected × 1.2` and read it back.

**What you may never do in count-only mode**

| Temptation | Why it is wrong |
|---|---|
| Use `recost:builtin` to "estimate anyway" | a rough average presented as money is a lie with decimals |
| Print `$0.00` because the runtime summed zero | zero is a real price; unknown is not zero |
| Skip the ceiling because there is no cost | call count *is* the spend proxy; the cap is the brake |
| Retro-fill the run with a price you found later | that is a guess wearing a timestamp |
| Stay in count-only after the user supplies a price | re-estimate and confirm in cost mode; the run log keeps both |

**What to report afterwards.** `actual calls` vs the ceiling, per-endpoint counts, what is
left of today's allowance, and the sentence *"cost is not tracked for this run — read it off
the vendor's invoice"*. Nothing else.
