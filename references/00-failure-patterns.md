# 00 — Failure patterns worth designing against

Abstracted from incidents where automated iteration over a billable API produced costs far
out of proportion to the work done. Nothing here is specific to one vendor, one project, or
one team — these are *shapes* of failure that recur across codebases.

Read this when someone asks why the gate exists, or when an agent is tempted to skip it
"just this once".

---

## Pattern 1 — The iteration loop re-bills everything

**Shape.** An agent or developer edits a line, runs the end-to-end path, reads the output,
edits again, runs again. Each individual run is cheap-looking; the loop is not.

**Mechanism.** The loop's cost is `cost_per_run × number_of_runs`, and the second factor is
the one that grows without bound. Because each run is triggered by a *different* intent
("just check this one thing"), no single step feels like a spending decision.

**Countermeasure.** Cost per run must be a number, and that number must be part of the loop
the agent sees. A second execution is a second billable event: treat it as a new decision,
never as a continuation of the first.

---

## Pattern 2 — "Test" that is actually production

**Shape.** The fastest way to validate a change is the path with real credentials and real
billing. Fixtures exist for unit tests but not for the e2e path.

**Mechanism.** Validation reuses the most expensive available code path. During rapid
iteration that path runs dozens of times in an afternoon.

**Countermeasure.** Estimate the *test* as a production run. Better: build a record/replay
layer (VCR-style, `responses`, `nock`, WireMock, a stub server) so validation stops being
billable. Propose that fix before approving repeated runs.

---

## Pattern 3 — Multiplicative fan-out is invisible

**Shape.** One line of code — one HTTP call — inside four nested constructs:

```
for account in accounts:            # a
  for record in records:            # b
    for dimension in dimensions:    # c
      for attempt in retries:       # d
        client.post(url, payload)
```

**Mechanism.** The reader sees *one* call. The runtime performs `a × b × c × d` calls. Any
one of those factors being larger than assumed multiplies the whole bill.

**Countermeasure.** Never estimate from reading a call site. Build the multiplier chain
explicitly, give every factor a provenance, and multiply. Retries and pagination are
factors, not footnotes.

---

## Pattern 4 — No ceiling existed

**Shape.** The only budget control was the vendor's prepaid balance.

**Mechanism.** Nothing in the system could say "stop". Errors were logged but not surfaced,
so an exhausted balance looked like a slow run producing empty results.

**Countermeasure.** Two independent ceilings: a per-run budget bound to the approved plan,
and a per-endpoint daily allowance that survives across runs. Both must block *before* the
request is sent, and both must latch.

---

## Pattern 5 — Clearing a paid cache "for a clean run"

**Shape.** To get a cold-start comparison, the local cache or snapshot table is emptied
between iterations.

**Mechanism.** A populated cache converts billable fetches into free reads. Clearing it
converts every cached record back into a purchase — so the "cleanest" run is always the
most expensive one.

**Countermeasure.** Treat a paid cache as an asset. Invalidate the minimum set required by
the schema change, record why, and count the invalidated records as calls in the estimate.

---

## Pattern 6 — Retry storms

**Shape.** A transient-failure policy with several attempts, applied to a batch that is
already large, during a period when the vendor is degraded.

**Mechanism.** Expected attempts grow super-linearly as the failure rate rises, and failures
cluster. A "3 attempts" policy can double or triple the bill exactly when you least want it.

**Countermeasure.** Model retries as a dimension with the real attempt count. Cap *attempts*
per run separately from *successes*. Never retry a `402`, `403`, or "insufficient balance"
error — surface it.

---

## Pattern 7 — Probes are purchases too

**Shape.** A short diagnostic script "just to see the rate limit" or "just to check the
schema" that fans out over hundreds of inputs.

**Mechanism.** Diagnostic intent is not a discount. A probe that issues 500 calls costs
500 calls.

**Countermeasure.** Probes go through the same gate with a tiny scope and their own ceiling.

---

## Pattern 8 — Agents optimise for what is measured

**Shape.** An agent asked to "make the test pass" will re-run the test until it passes.

**Mechanism.** If the only signal is pass/fail, cost is invisible to the optimiser. Local
behaviour is rational; the global result is not.

**Countermeasure.** Make cost a first-class signal: show it before the run, enforce it
during the run, and require it in the report afterwards. An agent that must state the cost
behaves differently from one that must only state the outcome.

---

## Cross-cutting lessons

- A billable call is a purchase. Purchases need a price and a yes.
- The dangerous multiplier is usually *structural* (loops, retries, pagination), not the
  literal call count in the diff.
- Anything that can be re-run will be re-run. Bound the day, not just the run.
- Failure modes that produce no error are the expensive ones: empty results, silent 200s,
  and "it still ran" logs.
- Instrumentation that lives outside the code path (dashboards, invoices) is too late.
  The guard has to sit between the loop and the socket.
