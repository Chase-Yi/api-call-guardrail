<!-- api-call-guardrail:begin -->
# Billable API calls and LLM tool calling — project standard

This standard applies to every change, script, test, job, and demo in this repository that can
reach a **billable service**: REST/GraphQL/gRPC/WebSocket/SDK calls to a vendor, an LLM
endpoint billed per token, and every tool (function) that an AI agent can call. It applies in
development, testing, CI, notebooks, and production tooling alike. A test key is billable too.

It is enforced by review and by the checks below. Deviations require the project owner's written
approval recorded in the pull request.

## 1. Definitions

- **Attempt** — one outbound request the process actually sends, including retries, redirects,
  pagination pages, streaming calls, and each item of a parallel fan-out.
- **API type** — a stable name for one billable operation, written `provider::operation`
  (for example `vendor::order_detail`, `payments::charge_create`, `llm::chat_completion`).
- **Token call** — a billable LLM request priced by input/output tokens rather than per request.
- **Tool call** — one execution of a tool/function chosen by a model.
- **Tool loop** — the cycle: send tools → model returns `tool_calls` / `tool_use` /
  `function_call` → application executes them → results are appended → model is asked again.
- **Tool-call risk point** — one place where a model request receives its tool list
  (`tools=`, `bind_tools(...)`, an equivalent framework argument) in a loop without an explicit
  max steps/turns/tool-calls bound, where at least one of those tools can reach a billable API.
  The inner `for call in ...tool_calls` dispatch loop and the bare dispatcher call belong to the
  same risk point; they are never counted separately.
- **Execution** — one process run (one CLI invocation, one test run, one job).

## 2. Hard ceilings (non-negotiable)

1. **At most 100 API attempts per execution.** The guarded runner must terminate the process
   with exit code **101** before attempt 101 is sent.
2. **At most 100 tool calls per execution.** The guarded runner must terminate the process
   with exit code **102** before tool call 101 executes.
3. Both ceilings count **every** attempt, including failures, retries, pages, and parallel
   branches.
4. Neither ceiling may be raised by configuration, environment variable, CLI flag, test
   fixture, agent instruction, or user approval. Work that needs more calls is split into
   separately reviewed executions.
5. A run stopped at a ceiling is **truncated**. It must be reported as truncated and must not
   be described as complete.
6. A run that hits either ceiling must not be retried automatically; it needs a new estimate
   and a new approval.

## 3. Before any execution

1. **Estimate from the real invocation parameters**, not from the code alone: CLI arguments,
   configuration, environment-driven sizes, and input dimensions. Show the formula, for
   example `--rows 250 × 1 request per row × 2 retries = 500 attempts`.
2. Show a table of API types with the estimated attempts, the expected model turns and tool
   calls, the ceiling, and how many attempts would run before the ceiling is hit.
3. **Obtain explicit approval of that estimate.** No approval, no run. Silence, an earlier
   approval for different parameters, or "looks fine" is not approval. The approval gate is
   the call count; a missing price never blocks a run.
4. Re-read the current code before every run: bounds, retry counts, pagination, fan-out, and
   caching. Risk recorded earlier is not valid after the code changes.
5. If a required parameter is unknown, do not guess and do not run; ask for it.

## 4. Development and testing workflow

Use this order for every change, test, and demo that can reach a billable call. Each step is a
gate; passing it once does not carry over to the next change or the next invocation.

1. **Name what is billable.** List every API type (`provider::operation`) and every tool-loop
   risk point the change can reach, with the `file:line` of each call site. An unresolved or
   uninspected candidate is treated as billable.
2. **Bound it in code.** Add the loop, pagination, retry, recursion, concurrency, and tool-loop
   bounds from sections 5 and 6 at the call site, visible to a reader.
3. **Classify every key** as test or production (section 9); an unclassified key is production.
4. **Resolve the price once** from the project owner and record it; `Unknown` is a valid,
   visible answer (section 10). A price is never searched, browsed, or inferred.
5. **Answer every tool's billing question** — paid, free, or unknown — before the first
   execution of a tool loop; unknown is treated as paid (section 6).
6. **Estimate from the real invocation parameters and approve it** (section 3). The call count
   is the approval gate; the price is optional and never blocks.
7. **Execute under the ceilings** — 100 API attempts (exit code 101) and 100 tool calls (exit
   code 102) per execution, including retries, failures, pages, and parallel branches. A capped
   run is reported as truncated and partial, never as complete. When the runtime guard is not
   installed, the ceilings remain project rules enforced by review.
8. **Count and report per day and per API type**: attempts per type, tool calls by name, and
   whether a ceiling fired (section 11).
9. **Keep tests hermetic.** Unit tests and CI use fakes and assert the attempt count;
   production verification is at most one call per integration, followed by sanitized replay
   (section 8).
10. **Leave evidence.** The pull request states the API types, their bounds, the key
    classification, the price record (or `Unknown`), the estimate formula, and the test result.

### Deviations

A deviation is knowingly violating this standard for one run — for example, running an existing
demo that still has `while True:` around a billable call. A deviation:

- must be stated **before** the run, naming the rule, the `file:line`, the risk, and the scope
  (expected calls or tool calls per run);
- needs the project owner's explicit approval, recorded in the pull request or the run record;
  silence, "ok", or an approval for different parameters is not an approval;
- **is not a fix**: the original code must receive the missing bound before production, and the
  original `file:line` risk is reported after the run;
- is never silent and is reported as a deviation, not as compliance;
- cannot raise, bypass, or disable the 100 API-attempt / 100 tool-call ceilings.

Running the original through a temporary, bounded working copy protects that run only. It does
not change the repository; the risk stays until the source is fixed.

## 5. Bounds and loop discipline

Every path that reaches a billable call must be bounded **in code**:

- **Loops** — a fixed `for`, or a `while` with an explicit counter and a terminal condition.
  An unbounded `while True` around a billable call is prohibited.
- **Pagination** — an explicit maximum page count and a maximum total request count, not
  "stop when the vendor returns an empty page".
- **Retries** — a stated maximum attempt count, exponential backoff with jitter, and a cap on
  total attempts across the retry cycle. Each retry is counted as an attempt.
- **Timeouts** — a timeout is not a call limit. It stops a hung request; it does not bound the
  number of calls.
- **Concurrency** — every fan-out (threads, async tasks, batch APIs, map over ids) needs an
  explicit concurrency limit and counts as `items × attempts per item`.
- **Recursion** — recursive retry or self-calling loops must carry a depth limit.
- **Framework defaults are not bounds.** A default `max_iterations`, default `recursion_limit`,
  or an agent loop with no `maxSteps` / `max_turns` / `max_iterations` / `stepCountIs(N)`
  equivalent is an unbounded loop for review purposes.

Bound names must be visible at the call site: a reader must be able to see the limit without
running the program.

## 6. LLM tool calling

A model-driven loop can run forever; each turn is usually a billable request, and each tool may
hit a paid API again.

Count **one risk point per place that passes a tool list**. Do not count the inner dispatch
loop, a retry loop around one tool call, or a bare `run_tool(...)` call as extra risk points;
they are evidence inside the same place. A tool counts as billable when its handler makes an
HTTP/SDK call or tracks charges, cost, price, credit, or billing (a local mock vendor counts
too); an unresolved handler that looks API-like is treated as billable until inspected.

1. **Explicit loop bound.** Every agent loop has an explicit maximum number of steps/turns, and
   the tool dispatcher enforces an explicit maximum number of tool calls (section 2). A retry
   limit is not a step limit.
2. **Allow-list of tools.** The dispatcher rejects any tool name that is not declared, and
   rejects arguments that fail schema validation.
3. **Per-call caps.** Tool arguments supplied by the model are treated as untrusted input:
   list sizes, id counts, page sizes, and date ranges must be clamped to fixed maxima.
4. **Per-tool budgets.** Each paid tool gets its own maximum calls per execution, independent
   of the global 100-tool-call ceiling.
5. **No silent paid retries.** If a paid tool fails, return the error to the model (or fail);
   do not retry the paid call automatically beyond the stated retry policy.
6. **Bounded context.** Never append unbounded history or full tool payloads to the prompt.
   Cap the number of retained turns, truncate or summarize large results, and strip binary or
   verbose fields before appending. Context growth is a token cost, even when the tool itself
   is free.
7. **Bounded tool output.** Tool results returned to the model are size-capped and sanitized.
8. **Parallel tool calls** are capped and counted individually.
9. **Streaming and partial responses** are still one attempt and are counted as such.
10. **Billing answer per tool.** Every tool reachable from the model's tool list must have a
    recorded answer to “is the API behind this tool paid?” — `paid`, `free` (pure local
    computation), or `unknown` (treated as paid). For `paid`/`unknown`, record the API type
    and whether its price is known. The first execution is blocked until no tool is
    unanswered; a recorded `unknown` does not block, but a missing answer does. Do not infer
    billing from a handler name.

## 7. Waste prevention

1. **Deduplicate within an execution.** The same request (method + host + path + normalized
   parameters) must not be issued twice when the first response is reusable.
2. **Cache** stable lookups for the lifetime of the execution, with an explicit key.
3. **Do not re-fetch unchanged data.** Use conditional requests, cursors, or change feeds
   instead of full re-reads.
4. **Batch where the vendor supports it** and avoid N+1 request patterns.
5. **Do not poll a paid endpoint** for state that a webhook, event, or cache already provides.
6. **Dry-run and health-check paths must not call paid endpoints.**
7. **Nothing in tests, CI, or local demos calls a production endpoint.**

## 8. Testing and development traffic

1. **Default to fakes.** Every paid API type has a mock, recorded fixture, or local stub used
   by unit tests and local development.
2. **Assert call counts.** Tests must fail when a retry, loop, or pagination bug multiplies
   calls: assert an exact or maximum number of attempts against a fake transport.
3. **Production verification is limited to one call per integration**: one real call to capture
   a response, then sanitized replay for everything else. Repeating production calls requires an
   explicit, recorded decision from the project owner.
4. **Sanitize fixtures** before storing them: remove credentials, cookies, auth headers,
   personal data, and internal identifiers. Keep only the response shape and, for token-priced
   calls, the token counts. Never store a raw production payload containing secrets.
5. **A failed fixture save is not permission to call production again.** Retry the save from
   the captured payload.
6. **Mock traffic is not billable traffic**: it is recorded separately or not at all, and never
   mixed into the real daily totals.

## 9. Secrets

1. Keys and tokens are read from the environment or a secret manager at runtime. They are
   never hard-coded, committed, printed, logged, echoed in shell commands, or pasted into a
   chat, an issue, or an AI agent prompt.
2. Discovering which keys exist means reading **names only**. Do not open, print, diff, or copy
   `.env` files or secret stores; do not run environment dumps.
3. Every key is classified **test** or **production**. An unclassified key is treated as
   production.
4. If a value is exposed anywhere, treat it as compromised: stop, report, and rotate it.

## 10. Price and cost

1. **Prices come from the project owner** (or the owner's invoice). They are never searched
   for, browsed, guessed, or inferred from another project.
2. Record each API type's price once, in the project's price record, as either a per-call
   amount with a currency or input/output token rates with a currency per million tokens.
3. **Ask once.** Read the stored price before each run instead of asking again. Ask again only
   when a new API type appears, the owner says the price changed, or an earlier answer was
   unknown and is now known.
4. **`Unknown` is a valid answer.** Show it as `Unknown`, never as `0` or "free", and never let
   a missing price block work.
5. On the first `Unknown`, tell the owner to obtain the real price from the project manager or
   vendor contract.
6. LLM cost is computed from tokens × rates. Never price a token call as a flat per-call fee.

## 11. Counting and reporting

1. Every attempt is counted once, with a timestamp and the API type. No payloads, headers,
   query strings, or secrets are stored in the count record.
2. Token-priced LLM calls record prompt and completion tokens when the response provides them,
   attached to the counted attempt; they are not counted a second time.
3. Tool calls are counted separately from API calls and are never added to API totals.
4. Totals are reported **per day and per API type**, not per run.
5. A report states: attempts per type, total attempts, tool calls by name, whether a ceiling was
   hit (and which exit code), and whether the run was truncated.

## 12. Review checklist

Every pull request that touches a billable call or an agent loop must satisfy all of these:

- [ ] Every billable API type the change can reach is identified, named `provider::operation`.
- [ ] Every loop, pagination, retry, recursion, and fan-out over a billable call has an
      explicit bound in code.
- [ ] Retries are capped, counted, and use backoff; a timeout is not treated as the bound.
- [ ] Concurrency is capped and counted as `items × attempts per item`.
- [ ] Agent loops have an explicit max steps/turns and a max tool-call count.
- [ ] LLM tool-call risk points are counted once per place that passes a tool list (inner dispatch loops are not separate).
- [ ] Every tool in every tool loop has a recorded billing answer (paid/free/unknown); paid or unknown tools name their API type and whether the price is known; no tool is unanswered.
- [ ] The tool dispatcher enforces an allow-list, argument validation, and clamped list sizes.
- [ ] Prompt context growth is bounded; tool results appended to the prompt are size-capped.
- [ ] Identical calls are deduplicated or cached within an execution.
- [ ] Tests use fakes and assert an exact or maximum number of attempts.
- [ ] No test, CI job, or demo calls production.
- [ ] Stored fixtures are sanitized; the one production verification call is recorded.
- [ ] No secret value is read, printed, logged, or committed; only key names are used.
- [ ] Prices are owner-supplied, stored once, and unknown prices show as `Unknown`.
- [ ] The guarded runner enforces 100 API attempts (exit code 101) and 100 tool calls
      (exit code 102) per execution, and the ceilings are not configurable.

## 13. Prohibited patterns

| Prohibited | Required instead |
|---|---|
| `while True:` around a billable call | `for step in range(MAX_STEPS):` or a counter with a terminal condition |
| Pagination that stops only on an empty page | explicit `MAX_PAGES` / `MAX_REQUESTS` plus an empty-page stop |
| Retry until success | fixed `max_attempts`, backoff with jitter, counted attempts |
| A timeout used as the only protection | timeout **and** an attempt/page/step bound |
| Agent loop bounded only by the model's choice to stop | `max_steps` / `max_turns` / `max_iterations` / `stepCountIs(N)` plus a tool-call cap |
| Tool arguments taken as-is from the model | schema validation, allow-list, clamped sizes and counts |
| Full conversation and tool payloads re-sent every turn | capped history, summarized or truncated tool results |
| Real production calls in tests or CI | fake transport, recorded fixture, local stub |
| Repeating a production verification call after a save failure | retry the save from the captured payload |
| Printing a key, token, or connection string for debugging | log the key name only |
| Searching the web or guessing for an API price | ask the project owner; store `Unknown` until answered |
| Raising or disabling the call/tool ceiling for one run | split the work into separately approved executions |
<!-- api-call-guardrail:end -->
