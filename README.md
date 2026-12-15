# kimi-vendor-harness v1

Test a model release against its vendor's requirements and compare the
results across inference engines, builds and gateway routes. **v1** is the
framework release. Its Python distribution is `kimi-agentic-harness` **1.0.0**
and its command is `kimi-harness`.

## What v1 covers

| Part | Responsibility |
|---|---|
| [Model contract](docs/model-contracts.md) | Select a vendor, model release, requirements, cases, component vectors and official suites. |
| [Wire protocol](src/novita_self_test/protocols.py) | Compile requests and apply the checks for Kimi or the supported Chat Completions subset. |
| [Serving target](cases/service-access.example.json) | Bind the same contract to a particular endpoint, model alias, engine build and gateway. |
| [Endpoint behavior and developer handoff](docs/end-to-end.md) | Review selected HTTP assertions, correlate existing request IDs and export redacted reproductions. |
| [Gateway evidence](docs/gateway-evidence.md) | Join redacted attempts to saved receipts and report routing, retry and error rewrite evidence offline. |
| [Engine evidence](docs/engine-evidence.md) | Replay client JSON through a local frontend or link independent measurements to final Fusion attempts. |
| [Acceptance review](docs/acceptance-review.md) | Recompute report totals, check deployment and platform evidence, then plan a scoped retest. |
| [Evidence and verdicts](docs/agent-use.md#read-a-wire-report) | Retain redacted request receipts, assess each requirement and compare compatible runs. |

**Kimi K3.1-Pro** (`kimi-k31-pro`) is the only reviewed model contract in v1.
Multi-vendor and multi-release isolation is tested with synthetic fixtures.
Accuracy and stress suites retain their own scoring.

The K3.1 catalog has **145 endpoint cases**. Default `smoke` is **9 cases
/ 13 HTTP requests**. `--select all` plans **184 requests**. 54 cases are `opt_in`
and additionally need `--allow-opt-in`. The engineering selection budgets
1,110,696 output tokens, including two estimated server defaults. External
vendor suites have separate costs.

Use `kimi-harness plan --select group:thinking --format summary` to preview the
reviewed ten-row selection. The [contract groups](docs/model-contracts.md#test-groups)
also cover engineering, sampling, streaming, tools, structured output, usage,
multimodal inputs, regression and smoke checks.

The [thinking checks](knowledge/reasoning/README.md) cover the official
`thinking` object, the `reasoning_effort` fallback, disabled-mode accounting
and preservation of historical reasoning. Wire responses can show whether
reasoning was delivered. Check the effective tier and normalized `keep` field
with an independent component adapter. The optional [K3.1 Rust example](docs/engine-evidence.md)
uses a pinned checkout in an isolated build. A source replay cannot stand
in for same-request model observations. Other checks cover sampling, response
headers, multimodal transport and `internal_content` token prefixes.

## Install

Use a user-owned environment outside the checkout. Run from the repository:

```bash
UV_PROJECT_ENVIRONMENT="$HOME/.cache/kimi-agentic-harness/venv" uv sync --locked --python 3.12
export PATH="$HOME/.cache/kimi-agentic-harness/venv/bin:$PATH"
export NVST_HARNESS_PYTHON="$HOME/.cache/kimi-agentic-harness/venv/bin/python"
export NVST_RESULTS_ROOT="$HOME/.cache/kimi-agentic-harness/runs"
kimi-harness --version   # kimi-harness 1.0.0
kimi-harness contracts   # local contract inventory
```

All [versioned file formats](docs/agent-use.md#machine-output) start at
**v1** and use the integer `schema_version: 1`. The frozen plan records the
package version in `producer.version`. The model release and vendor contract
revision keep their own identifiers. Regenerate plans after upgrading.

Repeat `uv sync --locked` with the same external environment to update. No KVV
checkout, benchmark pack or shared build host is required. Framework component
adapters/checkpoint artifacts are supplied separately by the developer.

Copy [`cases/service-access.example.json`](cases/service-access.example.json)
to an ignored access file and set its `api_key_env` variable in your shell. The
runner does not auto-load `.env` or a private registry. Never put credentials in
access metadata or argv; see [credentials](docs/credentials.md).

## Working item by item

Official acceptance rows are first class. `sources/requirements/<model>/` holds
one registry per document revision, each row carrying the document's own wording,
a locator, whether it is mandatory, and the endpoint cases that can fail it.

```bash
kimi-harness items validate                          # registries vs the case catalog
kimi-harness plan --format items                     # the row menu, with coverage
kimi-harness plan --select item:工程验收24 --format summary
kimi-harness items entry --item 精度验收-toolcall_thinking_effort-max --service-access "$ACCESS"   # prints, never runs
```

`plan --filter` also accepts `item:` and `group:` so rows compose with tags and components.
A row is `wired` (a case can fail it), `partial` (some of it is exercised), or
`gap` (no wire case exercises it). Read `items validate` for all mandatory
gaps and partial rows. The wire gate in `gate_summary.items` covers all mandatory
wire rows with witnesses and lists external results separately.
Read `summary.requested`, `summary.touched` and `summary.registry` to distinguish
requested rows, rows sharing the selected cases and the full wire catalog.
`summary.problems` maps each failure code to its units and affected rows.

For developer feedback, run `kimi-harness report --run-dir "$RUN" --gate e2e`
with an optional `--failure-dir "$WORK/findings"`. This [offline decision](docs/end-to-end.md)
covers the selected HTTP assertions. Use [engineering and acceptance
review](docs/acceptance-review.md) for mandatory coverage and vendor evidence.

For the ten [K3.1 thinking rows](docs/thinking-verification.md), replay a
saved run with `kimi-harness items verify-thinking --run-dir "$RUN"`.
Supply `--observations "$OBSERVATIONS"` to check independently measured
model inputs from those same requests. This offline command reports its own
verdict and preserves the wire report.

When a report comes back, `report.items[].verdict` answers the row directly —
`passed`, `observed`, `failed`, `partial`, `blocked`, `not_run`, or `external`. Anything
other than `passed` means the row is not met.

To understand *why* a row failed, `knowledge/pipeline/` explains each stage of
Kimi's request path; `knowledge/failures.yaml` maps every emitted code to its
stage. Neither names an engine source file: locating code in the engine under
adaptation is the adapting agent's job.

Updating a registry is a procedure — see
[requirements update](docs/requirements-update.md).

## Offline component loop

Deterministic boundaries can be checked without a deployment:

```bash
kimi-harness component list
kimi-harness component validate --boundary thinking
kimi-harness component run --boundary thinking --adapter "$THINKING_ADAPTER"
kimi-harness component run --boundary constrain --adapter 'python /approved/adapter.py'
```

The bundled boundaries are `normalize`, `thinking`, `constrain`, `assemble`
and `usage`. The `parser` and `renderer` commands have separate formats.
Validation checks vector structure. A component result requires an adapter.

## Official suites: run theirs, don't rewrite it

The four sheet rows and the supplemental malformed-tool rejection suite run
in the external Moonshot checkout. The K3.1 contract pins two populations.

| `--baseline` | Commit | K3 features | Prompt tokens | Params | JSON Schema | Tool rejection |
|---|---|---:|---:|---:|---:|---:|
| `regression` (default) | `2839935` | 122 | 220 | 19 | 548 | 3 |
| `certification` (candidate) | `cbea4c2` | 120 | 75 | 19 | 490 | 3 |

The certification candidate reproduces the four published counts. The
vendor has not confirmed its revision. Use a clean clone with materialized
LFS files. The commands below are offline. `--collect-only` loads the trusted
checkout and compares the full pytest node list against its digest.

```bash
kimi-harness suite list --baseline regression
kimi-harness suite run --suite params --baseline certification \
  --checkout "$KVV_CANDIDATE" --service-access "$ACCESS" \
  --python "$KVV_PYTHON" --collect-only
kimi-harness suite run --suite k3-features --focus thinking \
  --checkout "$KVV_CHECKOUT" --service-access "$ACCESS" \
  --python "$KVV_PYTHON" --collect-only
```

`suite run` without `--collect-only` or `--execute` prints a preview.
Execution requires its own approved traffic budget. The suites own their
retries, concurrency and costs. `endpoint_requests` stays null. Compare
`pytest_status`, `counts`, `baseline_match`, `http` and the sheet's
`comparable` / `match` independently. The [official suite guide](docs/accuracy.md)
explains the 31 parameter probes, native thinking slice and benchmark plans.

Engineering row 8 selects all P0 and P1 cases. P2 diagnostics stay visible
in raw evidence. A shared response can fail ID format alone without failing
its other checks. `summary.source_conflicts` names disputed requirements
and the affected request numbers. The raw document verdict stays intact.

### Relaying a suite result into the report

A suite owns its verdict, so this repository never derives one — it relays what
the suite reported. Write the suite report, then hand it to `run`:

```bash
kimi-harness suite run --suite prompt-tokens ... --execute --out suite-prompt-tokens.json
kimi-harness run --plan "$PLAN" --service-access "$ACCESS" --execute \
  --suite-report suite-prompt-tokens.json > report.json
```

The report carries `official_suites` and the matching accuracy row. Only a
verified full run on a confirmed certification baseline with a comparable,
matching tally can yield `passed` on a sheet row.
See the [agent protocol](docs/agent-use.md#official-suite-results) for failure,
diagnostic and incomplete runs. The loader checks `official-suite.schema.json`.
Verify the origin and target of the file separately.

### Endpoint-only counts

Some suites ship offline tests that assert a Mock client and never open a
socket. Those tests belong to the official tally, but taking `passed` as endpoint
coverage would be wrong: `prompt-tokens` collects 220 of which 148 are offline,
so its `passed` describes the suite as much as the deployment. Collection exposes the node digest and a breakdown by test type.
`--endpoint-only` deselects declared offline tests. Its diagnostic count
can include skips or retries. Inspect `http` for observed response codes.

## CLI

`kimi-harness` is the only installed test command; use `--help` for options.

| Command | Purpose | Endpoint traffic |
|---|---|---|
| `--version` | Print the installed harness version | None |
| `contracts` | List model keys, releases, contract digests, protocols and bindings | None |
| `gateway import` | Normalize a redacted Fusion export against archived v1 receipts | None |
| `engine replay/import` | Inspect local source behavior or bind actual runtime controls to a run | None with a local adapter |
| `report` | Review a saved run with optional gateway, engine, deployment and platform evidence in JSON or Markdown | None |
| `plan` | Select cases, inspect requirements and budgets, freeze a target | None |
| `lint` | Validate all cases or exact files/ids with source locations | None |
| `doctor` | Verify local configuration, credential env and saved plan | None |
| `run` | Execute bounded endpoint cases | Requires `--execute` |
| `items validate/entry` | Check the registries or print an external entry point | None |
| `items verify-thinking` | Replay a saved run and check matching model-input measurements | None |
| `component list/validate/run` | Inspect boundaries, check vectors or run a local adapter | None |
| `parser validate/run` | Validate vectors / run an approved local parser adapter | None |
| `renderer validate/run` | Validate goldens / compare renderer token ids | None |
| `suite list` | List the vendor's own suites and their official counts | None |
| `suite run` | Invoke one suite from its checkout and compare its counts | Suite-owned; requires `--execute` |
| `compare` | Compare existing baseline/candidate reports | None |

### Inspect, freeze, authorize, run

```bash
kimi-harness plan --model kimi-k31-pro --select all --format summary
kimi-harness plan --model kimi-k31-pro \
  --select 共享-constrain-01 \
  --service-access "$ACCESS" --max-requests 2 --timeout 60 \
  --out "$PLAN"
kimi-harness doctor --plan "$PLAN" --service-access "$ACCESS"
# Only after the caller approves target, scope, time window and aggregate budget:
kimi-harness run --plan "$PLAN" --service-access "$ACCESS" --execute > "$REPORT"
```

`$ACCESS`, `$PLAN` and `$REPORT` are caller-chosen paths. Use JSON plans for
execution; unbound plans are discovery-only. `run --plan` forbids model/select/
repeat/timeout overrides. Request and output ceilings can only be tightened.
`--max-output-tokens` bounds the aggregate planned cost across candidates
and repetitions. See `output_budget.default_cases` for probes that depend
on the server's default. Their planned costs are estimates. Add
`--require-hard-output-budget` to `plan`, `doctor` or `run` to reject any
step relying on those estimates. This leaves the original request unchanged.
A frozen strict policy applies at execution even if the flag is omitted.
Changed code,
fixtures, profiles, wire configuration or public target identity need a new plan.
Plan hashes detect drift, not authorization or live-backend identity.

Selectors accept ids, capability paths, globs, `item:`, `group:`, `tag:`, `component:`, `role:` and
`stage:`. Multiple `--select` values form a **union**; plan's `--filter` values
are AND refinements, and `--exclude` subtracts matches. Unknown selectors return
suggestions, never auto-select. Endpoint commands default to `smoke`; `all` is
explicit. Inspect directory selections because they include negative tests.
Roles distinguish gates, diagnostics, observations and platform policy;
`gate_summary` covers selected required gates only.

```bash
# Focus on gate cases involving the tool parser; no endpoint traffic.
kimi-harness plan --select role:gate --filter component:tool_parser --format catalog
# Edit a case at the file:line shown by catalog/summary, then validate locally.
kimi-harness lint --file eval/constrain/cases.jsonl --id 共享-constrain-01
kimi-harness lint  # full catalog before sharing changes
```

`--format catalog` is a compact JSON discovery view with locators, requirements,
source and knowledge links, not a saved execution plan. Only default JSON plans
can execute. Start new cases from [the template](examples/case-template.json);
see [case authoring](docs/capability-taxonomy.md).

Safety limits remain: concurrency 1, no implicit retry, request/output ceilings,
per-request wall-clock timeout, 16 MiB response cap, and stop on service/transport
failures. Long-history/platform cases tagged `opt_in` also need
`--allow-opt-in`. Negative probes require a target where they are safe.
Credentials, doctor success and `--execute` are not permission to send traffic.

Each run writes public plan/access metadata, `report.json`, `report.md`, and
redacted per-request evidence under `NVST_RESULTS_ROOT` (default ignored `runs/`).
Default stdout is one versioned JSON document, including errors. `--help`,
`--version`, `report --format markdown` and `plan --format summary` are human views. Exit 0 means ready/passed, 1 failed,
2 blocked/invalid/incomplete/observed. Interpret `kind`, `status` and stable
problem codes, not prose. Full schemas, stop rules and evidence semantics are in
the [agent protocol](docs/agent-use.md).

## Offline components and repair

```bash
kimi-harness parser validate
kimi-harness parser run --adapter 'python /approved/parser_adapter.py' --timeout 30
kimi-harness renderer run --vectors /pinned/goldens.jsonl \
  --adapter 'python /approved/renderer_adapter.py' --timeout 30
kimi-harness plan --model kimi-k31-pro --failed-from /baseline/report.json --repeat 1 \
  --service-access "$NEW_ACCESS" --max-requests 4 --out "$RETEST_PLAN"
kimi-harness compare --baseline /baseline/report.json --candidate /candidate/report.json \
  --scope candidate
```

Adapters run approved local code, not sandboxed code. The seven parser vectors /
21 chunk trials are reference-derived; no certified engine adapter or K3.1 Pro
checkpoint golden is bundled. File validation is not component conformance.
Replanning selects whole scenarios but never executes/retries them. Retests
require an explicit `--repeat`; the new plan records the baseline and any repeat
change for review. Compare checks each mode/step/repeat, so a fix cannot conceal
a new regression. Default scope is all cases; explicit `--scope candidate`
compares retested cases and lists the rest as `not_retested`, not passed.
Changed specifications or unit coverage remain incomparable. Read
`candidate_status` alongside the regression result. An unchanged failure
is still a failure. Missing unit evidence prevents a fix claim. A verified
suite regression counts even when the endpoint checks did not change.
A service stop blocks `--failed-from` until a fresh scope is chosen.

For model-input failures, use
[`plan --retest-from-review`](docs/acceptance-review.md#plan-a-retest-without-traffic)
with the same run directory and evidence. Missing evidence alone requires
collection before another test is considered.

### Inspect a run without sending requests

```bash
kimi-harness report --run-dir "$RUN" --format markdown
kimi-harness gateway import --run-dir "$RUN" --fusion "$EXTRACT" --out "$GATEWAY"
kimi-harness report --run-dir "$RUN" --gateway-evidence "$GATEWAY"
```

Use [`report --gate engineering`](docs/acceptance-review.md) to include
all mandatory engineering rows. `--gate acceptance` also includes external
obligations. The default `review` gate retains the recorded run scope.
The current engineering registry has 47 wired rows, 11 partial rows and
3 gaps. The 14 external entries remain separate. No service traffic is
needed to inspect the evidence.

See [gateway evidence](docs/gateway-evidence.md) for the redacted extract
format, attempt numbering and optional cluster checks.

## Documentation and development

- [Framework bring-up](docs/framework-bringup.md): authority, target obligations,
  component goldens, bounded multi-turn scenarios and repair/retest.
- [Accuracy suite](docs/accuracy.md): launched from here, scored by its own
  environment; no accuracy number enters a case oracle.
- [Agent protocol](docs/agent-use.md): authorization, frozen plans, JSON and stops.
- [Taxonomy](docs/capability-taxonomy.md): case organization and authoring.
- [Knowledge](knowledge/README.md): implementation boundaries and evidence hierarchy.
- [Source scope](docs/migration.md) and [provenance](sources/provenance.yaml):
  retained/extracted material, not complete KVV/Walle/official coverage.

Harness self-tests use synthetic adapters and loopback HTTP, **not real-engine
acceptance**. A separate two-request example intentionally detects a faulty tool:

```bash
"$NVST_HARNESS_PYTHON" -m pytest -q -p no:cacheprovider tests
"$NVST_HARNESS_PYTHON" examples/agent-loopback.py --out /path/to/new/demo-output
```

For regressions, add a minimized case, source/knowledge links and a negative
oracle test. Never weaken expectations just to make an implementation green.
