# Migration to kimi-vendor-harness v1

The v1 framework uses [model contracts](model-contracts.md) to select
requirements, tests and protocols. Existing installations keep the Python
distribution `kimi-agentic-harness` and the `kimi-harness` command. Verify the
installed version with `kimi-harness --version`. Regenerate frozen plans
and consult the [file format reference](agent-use.md#machine-output) before
using historical reports.

## Saved plans and reports

The current release establishes v1 as the baseline for every versioned
harness file. Keep the original bytes of historical plans and receipts.
Editing a version number invalidates their integrity checks.

- New v1 plans freeze eligible model-input field names and optionally require
  an explicit cap for every request. Recreate plans after this update.
  For the known v1 producers at `1c7e27b`, `ab4d0a9` and `eac66f2`,
  old item gates excluded rows without registered witnesses. The reader
  uses the frozen producer fingerprint to reproduce those totals and
  checks the current review obligations separately. Supplied historical
  verifications remain reference material. A newly generated engine import
  identifies its comparison contract. Never copy observed values between runs.
- The reader recognizes archived plan formats 5 and 6 for inspection.
  Regenerate the plan with the current checkout before execution or replay.
- Archived endpoint report formats 4 and 5 remain readable. Compare only
  reports of the same format with compatible contracts and scenarios.
  A cross-format comparison cannot establish a fix or regression.
- Contract `2026-12-15.1` adds reviewed vendor populations, scoped shared
  assertions, P0/P1 aggregation and explicit attachment fidelity. Retain the
  previous result as recorded. Recreate the wire plan before any retest.
  A redacted static request can be verified offline when both the exact
  original fixture digest and the redacted body agree with the frozen plan.
- The v1 contract revision `2026-12-14.2` identifies Kimi K3.1 test
  groups, usage accounting, the official suite source and the revised
  coverage of engineering row 2. Existing v1 runs with intact receipts
  can be inspected with [report](gateway-evidence.md). New runs carry
  an explicit selection and cost breakdown. Refreeze before execution.
- New reports include compiled request and assertion fingerprints,
  scenario definitions and evaluator identity. A CLI or reporting-only
  change can leave those inputs identical even when the producer changes.
  The frozen-plan execution check still requires an exact producer match.
  Missing semantic identities, a different contract, or a change in the
  evaluator prevents an equivalence claim. Two original reports continue
  to use their original full fingerprints.
- Changing the profile format affects the contract digest even when every
  acceptance requirement and every compiled request stays the same. Use the
  new contract digest for new runs and associated suite reports.

## Previous catalog

The following notes explain which parts of the earlier K3 harness were
retained when building the K3.1-Pro catalog.

## Retained

- Novita-owned request/response and stream regressions, where they are small,
  reproducible and explain an engine boundary.
- K3/K3-Flash feature cases adapted from KVV: tool choice, dynamic tools,
  response formats, thinking fields, selected schema cases and prompt/stream
  contracts.
- Kimi XTML parser vectors under `eval/parser/`.
- K31 tool-call guide knowledge, decomposed by capability.

## Adapted

KVV cases are not copied as a second official suite. Each retained case records:

- source repository/path/test and observed commit;
- the exact adaptation;
- capability, likely implementation components and request budget;
- determinism and model-specific assumptions.

A selected KVV case is therefore a development contract, not proof of official
coverage or vendor acceptance.

## Excluded

The following are deliberately removed from the active repository surface:

- BEAM, OCRBench, MMMU Pro and DeepSWE execution;
- large tool-call quality benchmark runners and score thresholds;
- official ten-repeat orchestration, formal acceptance modes and acceptance
  sessions;
- remote runtime packs, judge access and benchmark-specific artifact schemas;
- the full vendored KVV checkout as a runtime dependency.

The historical KVV source was inspected at
`MoonshotAI/kvv-k3@9ad4c1871574d7117a0297fcac9365722253d15c`; the harness does
not require that checkout to run. The pinned parser vectors retain their own
vLLM-int provenance. Future KVV refreshes should re-extract feature cases and
update provenance rather than reintroducing a whole vendor tree.

The [pinned public KVV citations](../knowledge/tool_call/schema.md#supplemental-public-kvv-evidence)
are supplementary, not a change to nvst, model profiles or acceptance pins.
They do not establish deployed regex/stream dialect support, public-only stop
behavior, checkpoint token parity or full Walle coverage. Recursive reference,
typeless-schema and tokenizer-seam coverage were not imported.

## Why

Benchmarks can expose a useful defect. When that happens, minimize the defect
into a capability or regression case and link the benchmark incident in
`knowledge/regressions/`. Do not add the benchmark runner or turn its score into
a capability verdict.
