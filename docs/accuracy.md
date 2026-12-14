# Accuracy suite: launch only

This repository performs **engineering acceptance**: wire-level capability and
regression cases against a deployed endpoint. Accuracy scoring is not
implemented here, and no accuracy number ever enters a case oracle or a gate
summary.

The accuracy environment already exists outside the checkout — the kimi-cli
`tests_ai/accuracy_smoke` suite on harbor with terminal-bench 2 tasks. It owns
the tasks, the agent, the container and the reward computation. This repository
only binds its own secret-safe service-access contract to the environment
variables that suite reads, through
[`examples/accuracy-launch.sh`](../examples/accuracy-launch.sh).

## What the external suite needs

| Variable | Source |
|---|---|
| `KIMI_VENDOR_BASE_URL` | access file `base_url` |
| `KIMI_VENDOR_API_KEY` | the environment variable named by `api_key_env` |
| `HARBOR_MODEL` | `kimi/` + access file `served_model` |
| `KIMI_MODEL_CAPABILITIES` | defaults to `thinking` |
| `KIMI_MODEL_THINKING_KEEP` | defaults to `all` (K3.1 preserve-thinking) |

`KIMI_VENDOR_INFER_ID` is irrelevant to a direct deployment: it exists to carry
an `X-Infer-ID` header on a routed upstream and must stay empty here.

The last two variables are not cosmetic. kimi-cli sends
`thinking={type:enabled, keep:all}` only when the model advertises a thinking
capability and `KIMI_MODEL_THINKING_KEEP` is set; without both, the agent
requests `thinking.type=disabled` and the run measures a different contract from
the one this repository gates.

## Moving from the K3 run to K3.1

The K3-era smoke snapshot hardcoded a base URL, an inline API key and
`VLLM_MODEL_ID=kimi-k26`. For K3.1 the only intended differences are:

- the endpoint and model id come from the access file, not from the script;
- `HARBOR_MODEL` resolves to `kimi/<served_model>` for the K31 deployment;
- preserve-thinking stays on, so the suite exercises `thinking.keep=all`.

Do not fork the suite's task list or reward logic into this repository. If a
case here and a task there disagree, they measure different things.

## The vendor's own suites

Four accuracy rows are not benchmarks with a launcher — they are suites Moonshot
wrote and shipped in `Kimi-Vendor-Verifier`. `kimi-harness suite run` invokes
that checkout directly and reports pytest's own tally beside the sheet's:

```bash
kimi-harness suite list
kimi-harness suite run --suite k3-features --checkout "$KVV_CHECKOUT" \
  --service-access "$ACCESS" --python "$KVV_CHECKOUT/.venv/bin/python" --execute
```

Three boundaries hold this honest:

- **The suite owns the verdict.** This repository reads `counts` and compares
  them to `official`; it does not re-derive, filter or re-weight a test.
- **`match: true` is not a pass claim.** It means the official suite printed the
  official numbers. Whether those numbers are good enough for the vendor is the
  acceptance decision, not a harness field.
- **`endpoint_requests` is `null`.** The suite makes its own traffic; a harness
  that claimed a count here would be guessing.
- **`passed` is not endpoint coverage.** `prompt-tokens` carries 148 offline
  assertions against a Mock client; they are part of the official tally but they
  never reach the deployment. `breakdown` splits the collection, and
  `--endpoint-only` gives the deployment-only number under a different `mode`.
- **A relayed verdict is still the suite's.** `run --suite-report` copies the
  suite's own result into the matching accuracy row; it never re-derives it. A
  report whose counts are not comparable to the sheet reads `partial`, not
  `passed`.
- **The flags are part of the test.** `tool-call-json-schema` is officially run
  with `--thinking --reruns 3 -n 4`; `--thinking` switches the request from
  `thinking:{type:disabled}` to `enabled`, so a run without it answers a
  different question. Each suite's documented flags live in `OFFICIAL_SUITES`
  and are appended automatically; caller `--extra` arguments come last.
- **The checkout pins the case set, the sheet pins the baseline.** KVV stores
  its case data in Git LFS, so a checkout without `git lfs pull` silently
  collects fewer tests. That is a mismatch to report, not a number to round
  away: the report's `counts` will disagree with `official` and say so.
- **`match` is only meaningful when `comparable`.** The sheet's totals were
  taken on the vendor's tree at certification time. A checkout that collects a
  different number of tests gets `comparable: false`, `match: null` and
  `official_suite_not_comparable` — reported, not dressed up as a mismatch.
- **Read every count next to `revision`.** The vendor adds cases between
  revisions — at `2839935` the suites collect 122 / 220 / 19 / 548 against a
  sheet that says 120 / 75 / 19 / 490. Some of that is growth, some is offline
  mock tests (144 in `prompt_tokens`) that never reach the endpoint. The report
  carries the checkout commit so a number is never read free of the tree that
  produced it.

`-o addopts=` is passed to pytest on purpose. The checkout ships `addopts = "-q"`,
and stacking another `-q` on top silences the tally line entirely — the one line
this layer exists to read.

## Rules

- The API key comes from the current shell. Never put it in a file, Git, argv,
  a manifest or a log — including when copying an older smoke script that
  embedded one.
- Run accuracy only against a target and volume the owner named. A capability
  `doctor` pass is not permission to start a benchmark.
- Report the suite's rewards as that suite's results. They are not
  engineering-acceptance evidence and this repository does not re-derive them.
