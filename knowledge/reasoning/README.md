# Reasoning and channel state

## K3.1 acceptance

Use the K3.1 serving requirements and new model features §4 in the
[source register](../../sources/provenance.yaml). Preview the wire matrix with
`kimi-harness plan --select tag:thinking --format summary`. Use `think_mode: kimi`
for acceptance. Smoke diagnostics can also use the compatibility dialect.

| Input | Required behavior | How to verify |
|---|---|---|
| Absent `thinking`, absent `type`, or `type=enabled` | Enable thinking. Without an effort field, default to `max`. | Inspect the actual request for omissions and both reply channels. Confirm the tier in the rendered input. |
| `thinking.effort` | Accept `low`, `high`, `max`. Use this value even when `reasoning_effort` differs. | Exercise each tier in stream and nonstream modes. Check both conflict directions at the model boundary. |
| Only `reasoning_effort` supplies an effort | Use the compatibility fallback when the inner field is absent. | Check acceptance with and without a thinking object. Compare normalized fields with an independent capture. |
| `type=disabled` | Ignore valid efforts and keep. Return a public answer with no reasoning. | Check text, alias fields and zero reported reasoning tokens. A positive intermediate count still fails when the final count is zero. |
| Enabled with `keep=all` or no keep | Normalize to an explicit `keep=all`. | Check the key in the adapter. Compare a stripped history, a retained history and the same history with keep omitted. |
| Enabled with `keep=interleaved` | Delete the keep key. | The adapter requires key absence. JSON null still leaves a key. |

The official request table and script list three tiers. A model-facing example
still mentions `medium`. The harness requires a field-specific HTTP 400 for
`thinking.effort=medium` as a negative control. This rule does not apply to
top-level `reasoning_effort=medium`. See [parameter checks](../protocol/README.md).

`include_reasoning=false` can hide generated text while usage still counts
reasoning tokens. A missing counter cannot certify disabled mode. Also
distinguish nested template controls from official inputs. A gateway may
translate, discard or reject a field before the inference frontend sees it.
Record the exact client body, upstream attempt and model name separately.
The last upstream body only shows what entered the frontend.

### What the token counts prove

- `工程验收3-01` uses the single-user `k3_basic_chat` fixture. The vendor's
  streaming prompt test allows **91–94** tokens. There is no reasoning history
  to lose. A count mismatch alone does not locate a prompt change.
- `工程验收58-03` uses the published `k3_effort_*` fixtures with just
  `reasoning_effort`. The allowed bands are 104–107 for low and high, and
  103–106 for max. Their overlap prevents inferring the tier from the count.
- `工程验收59-03` checks that retained reasoning increases the prompt size
  and omitting keep gives the same size as all. These comparisons and the
  preceding prompt probes cap output at one token and allow a length finish.
- `共享-render-01` is the separate [preserve probe](../../eval/fixtures/reasoning/preserve-thinking.json)
  for 工程验收12. Leave `effort` absent and use `max_tokens=10240`. Require
  exactly 160 prompt tokens and the five whole numbers 473, 921, 235, 215, 222
  in order in public content. Truncation is inconclusive. Numbers in reasoning
  cannot satisfy this check.

Absolute prompt counts here use the platform convention. The pinned
[KVV prompt suite](https://github.com/MoonshotAI/Kimi-Vendor-Verifier/blob/28399351e21dfb5ed94d509c7fb1874b1fea7d20/tests/prompt_tokens/test_prompt_tokens.py#L214-L232)
adds three tokens to the baseline for `opensource` before applying its
one-sided tolerance. The harness rejects these platform fixtures at plan
binding under that mode. Use the vendor suite for its separate convention.

### Checking the effective controls

`kimi-harness component validate --boundary thinking` checks the
[JSONL vectors](../../components/thinking/vectors.jsonl).
`kimi-harness component run --boundary thinking --adapter "$THINKING_ADAPTER"`
executes an independent adapter. Each input line carries `id` and `request`.
Read the rendered opening channel and the effective normalized controls
from the implementation or an exact, revision-bound request capture. Preserve
the served model name. Some frontends use it to select normalization.
Never calculate an answer from the request fields or read a vector's `expect`.
For example, the low-over-high case expects one reply line of this form.

```json
{"id":"thinking.inner_low_over_high","channel":"think","controls":{"enabled":true,"effort":"low","keep":"all"}}
```

Disabled mode uses `channel="response"`, `enabled=false`, `effort=null`
and no keep key. If only downstream parser settings are available, a missing
key proves a difference at that boundary. Check the actual history in the
rendered prompt before concluding that earlier reasoning was lost.

For [same-request verification](../../docs/thinking-verification.md), run
`kimi-harness items verify-thinking --run-dir "$RUN" --observations "$OBSERVATIONS"`.
Each trace, body digest and model-input record has to match a saved unit.
The combined result can establish what a particular conflict rendered.

In the original wire report, successful conflicts remain observations. A 200, a model's self-report
and the length of generated reasoning cannot prove precedence. Component
checks do not change the endpoint item verdicts or replace official suites.

## Other channel checks

See KVV `test_thinking_effort.py`, `test_thinking_extra_body.py` and the
K31 guide §§3.2–3.6.

- Preserve whitespace-only historical reasoning; exact empty string and whitespace
  are not interchangeable (guide §3.3, reference f45980be67).
- After think closes, require response or tools; allowing immediate termination
  can produce HTTP 200 with an empty public turn.
- Think-close and message-close share a token prefix. A blanket close-token ban
  can deadlock generation. Grammar activation must follow the current channel,
  not any historical close marker, and should be incremental in long contexts.
- Stop matching belongs in response content, not reasoning/tool argument text.
  The pinned KVV [stop test](https://github.com/MoonshotAI/Kimi-Vendor-Verifier/blob/27b62bb301cb017c1d2be253348a772083edfd72/tests/k3_features/test_stop.py#L6-L23)
  motivates only an [offline control](../../tests/unit/test_capability_runtime.py)
  here. A complete sample includes the full sentinel in reasoning, exactly the
  pre-stop prefix in public content, no calls, `stop`, and a valid finish frame
  followed by `[DONE]` in SSE. A normal finish alone does not establish a match
  or reasoning transparency. The synthetic replies test observation of these
  channels, not stop handling on a service. `工程验收32-01` adds the
  live probe: it requests `stop: ["SENTINEL"]` and fails if the marker appears in
  delivered `content`. It does not assert that generation stopped at the right
  byte or that the pre-stop prefix length matches.
  See the [retained MIT notice](../../sources/licenses/kimi-vendor-verifier.MIT.txt).

Canonical thinking intent compiles to the selected service dialect. Use raw
request fields for deliberate omission, literal official fields and conflicts.
Mixing these with canonical intent in the same step is rejected.
