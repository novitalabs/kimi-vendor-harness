# kimi-agentic-harness

A contract-driven acceptance and regression harness for model serving.
Each [model contract](docs/model-contracts.md) selects the requirements,
cases, wire protocol, component vectors and official suites for one model
release. The same contract can be tested on different serving engines and
gateway routes. Accuracy and stress suites retain their own scoring.

**Kimi K3.1-Pro** is the only reviewed release shipped today. Run
`kimi-harness contracts` to inspect registered contracts without sending
traffic. The existing CLI and default key `kimi-k31-pro` remain in place.
The K3.1 catalog has **144 endpoint cases**. Default `smoke` is **9 cases
/ 13 HTTP requests**. `--select all` plans **183 requests**. 54 cases are `opt_in`
and additionally need `--allow-opt-in`.

The [thinking checks](knowledge/reasoning/README.md) cover the official
`thinking` object, the `reasoning_effort` fallback, disabled-mode accounting
and preservation of historical reasoning. Wire responses can show whether
reasoning was delivered. Check the effective tier and normalized `keep` field
with an independent component adapter. Other checks cover sampling, response
headers, multimodal transport and `internal_content` token prefixes.

## Install

Use a user-owned environment outside the checkout. Run from the repository:

```bash
UV_PROJECT_ENVIRONMENT="$HOME/.cache/kimi-agentic-harness/venv" uv sync --locked --python 3.12
export PATH="$HOME/.cache/kimi-agentic-harness/venv/bin:$PATH"
export NVST_HARNESS_PYTHON="$HOME/.cache/kimi-agentic-harness/venv/bin/python"
export NVST_RESULTS_ROOT="$HOME/.cache/kimi-agentic-harness/runs"
```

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

`plan --filter` accepts `item:` too, so rows compose with tags and components.
A row is `wired` (a case can fail it), `partial` (some of it is exercised), or
`gap` (no wire case exercises it). Read `items validate` for all mandatory
gaps and partial rows. The wire gate in `gate_summary.items` covers mandatory
rows with witnesses and lists external results separately.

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

Four accuracy rows name a suite Moonshot owns, not a wire case this repository
can author. Those suites live in the `Kimi-Vendor-Verifier` checkout on the
build server (`sources/provenance.yaml` records the commit and path). The
harness invokes them and reads pytest's own counts — it never reimplements,
parses or scores a test.

```bash
kimi-harness suite list                       # the four suites and their official counts
kimi-harness suite run --suite params \
  --checkout "$KVV_CHECKOUT" --service-access "$ACCESS" \
  --python "$KVV_CHECKOUT/.venv/bin/python"   # prints the command, runs nothing
kimi-harness suite run --suite params --checkout "$KVV_CHECKOUT" \
  --service-access "$ACCESS" --python "$KVV_CHECKOUT/.venv/bin/python" --execute
```

| Suite | Target | Official result | Official flags |
|---|---|---|---|
| `k3-features` | `tests/k3_features` | 112 passed, 8 skipped | `-ra -v` |
| `prompt-tokens` | `tests/prompt_tokens` | 75 passed | `-ra -v` |
| `params` | `tests/params` | 19 passed | `-v` |
| `tool-call-json-schema` | `tests/tool_call_json_schema` | 490 passed | `-n 4 --thinking --reruns 3 --reruns-delay 2 -ra -v` |

Those flags come from the checkout's own README and are applied automatically.
They are not decoration: on `tool-call-json-schema`, omitting `--thinking` sends
`thinking:{type:disabled}` instead of `enabled`, so a run without it measures a
different contract than the one the sheet certifies. `--reruns 3` likewise
decides whether a single sampled miss counts as a failure. Passing different
flags is not a faster run of the same test.

The report has four fields that matter: `counts` is what pytest printed,
`collected` is what that adds up to, `official` is the sheet's number, and
`match` is whether they agree. `match` is only computed when `comparable` is
true — that is, when this checkout collects the same number of tests the sheet
reports. When it collects a different number (a newer revision adds cases, or
adds offline mock assertions) the report says `official_suite_not_comparable`
and leaves `match` null, because "your 75 became my 220" is a property of the
checkout, not a verdict on the deployment. A `match` is still not a pass claim:
it says the official suite produced the official tally. `endpoint_requests` is always `null` because the suite makes its
own traffic, which this repository cannot count. A count mismatch is reported,
never rounded to the nearest expected value.

The key travels through `KIMI_API_KEY` in the child environment, never argv:
pytest writes its command line into the process table, where a `--api-key` would
be readable by every user on the host.

KVV keeps its case data in Git LFS. A checkout that never ran `git lfs pull`
still has every test file and directory, but collects fewer cases — a low count
that measures the checkout, not the deployment. `suite run` looks for LFS
pointer files and refuses with `official_suite_lfs_unfetched` instead of
reporting that number.

Every report also carries `revision`, the checkout commit. Read a count next to
it or not at all: the vendor adds cases between revisions, and some of what
collects is offline mock assertion rather than endpoint traffic. At `2839935`
the four suites collect 122 / 220 / 19 / 548 against a sheet that says
120 / 75 / 19 / 490 — so `match: false` on a count is not by itself a service
finding.

`精度验收-k3-features` – `精度验收-tool-call-json-schema` carry `method: KVV:<suite>`, so `items entry` resolves them
to a `suite run` command. The other precision rows are benchmarks this harness
only prints a launcher for — see [accuracy](docs/accuracy.md).

### Relaying a suite result into the report

A suite owns its verdict, so this repository never derives one — it relays what
the suite reported. Write the suite report, then hand it to `run`:

```bash
kimi-harness suite run --suite prompt-tokens ... --execute --out suite-prompt-tokens.json
kimi-harness run --plan "$PLAN" --service-access "$ACCESS" --execute \
  --suite-report suite-prompt-tokens.json > report.json
```

The report carries `official_suites` and the matching accuracy row. Only a
successful official run with a comparable, matching tally can yield `passed`.
See the [agent protocol](docs/agent-use.md#official-suite-results) for failure,
diagnostic and incomplete runs. The loader checks `official-suite.schema.json`.
Verify the origin and target of the file separately.

### Endpoint-only counts

Some suites ship offline tests that assert a Mock client and never open a
socket. Those tests belong to the official tally, but taking `passed` as endpoint
coverage would be wrong: `prompt-tokens` collects 220 of which 148 are offline,
so its `passed` describes the suite as much as the deployment. Every report
carries `breakdown: {collected, offline, endpoint}`, and `--endpoint-only`
deselects the declared offline tests for a view that only counts real requests.
That view is labelled `mode: endpoint_only` — it is a diagnostic, not the
official invocation.

## CLI

`kimi-harness` is the only installed test command; use `--help` for options.

| Command | Purpose | Endpoint traffic |
|---|---|---|
| `contracts` | List model keys, releases, contract digests, protocols and bindings | None |
| `plan` | Select cases, inspect requirements and budgets, freeze a target | None |
| `lint` | Validate all cases or exact files/ids with source locations | None |
| `doctor` | Verify local configuration, credential env and saved plan | None |
| `run` | Execute bounded endpoint cases | Requires `--execute` |
| `items validate/entry` | Check the registries or print an external entry point | None |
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
repeat/timeout overrides; its request ceiling may only be lowered. Changed code,
fixtures, profiles, wire configuration or public target identity need a new plan.
Plan hashes detect drift, not authorization or live-backend identity.

Selectors accept ids, capability paths, globs, `tag:`, `component:`, `role:` and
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
Default stdout is one versioned JSON document, including errors; `--help` and
`plan --format summary` are human views. Exit 0 means ready/passed, 1 failed,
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
Changed specifications or unit coverage remain not comparable. No comparison
status is candidate acceptance.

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
