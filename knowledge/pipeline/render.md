# Prompt rendering and encoding

Rendering turns the normalized conversation into the token id sequence the
engine actually consumes. For Kimi the interesting part is that messages are not
rendered as plain text: they are encoded into a structured form with special
tokens delimiting role, channel and message boundaries.

The consequence that bites deployments: **the generated stream begins with
special tokens too**. With `include_internal_content`, the first tokens of a
response are not model-chosen content, they are the channel opening sequence.
The official contract fixes them:

| mode | opening sequence |
|---|---|
| thinking enabled | `163587, 39964, 163589` — `[extra_id_1]think[extra_id_3]` |
| thinking disabled | `163587, 12092, 163589` — `[extra_id_1]response[extra_id_3]` |

and, when a tool call follows thinking, the think channel must first be closed
with `163588, 39964, 163589` before the tool channel opens with
`163587, 10257, 4453`.

This is the single most useful diagnostic in the whole harness. If the prefix is
wrong, the deployment is rendering the *wrong channel opener for the mode it
claims to be in* — which means the renderer and the reasoning parser disagree
about the current channel. That is a renderer/state-machine bug, not a sampling
bug, and no amount of prompt tweaking will fix it.

Rendering is also where prompt-token identity lives. The official preserve-
thinking validation fixes a three-message request at **prompt_tokens = 160**. If
a deployment injects any system prompt of its own, that number moves. This is
the only exact numeric anchor in the contract, and it is exact precisely because
the tokenizer is fixed.

### Invariants

- `R1` the generated prefix matches the mode the request asked for.
- `R2` closing think before opening tools, in thinking mode.
- `R3` the first three `internal_content` slots carry the missing-score sentinel.
- `R4` a fixed reference request yields the documented prompt token count.
- `R5` literal marker text stays data; only real special ids become control.

### Wire symptoms

| symptom | code |
|---|---|
| wrong opening ids for the mode | `stream_internal_prefix_invalid` |
| tool channel opened without closing think | `stream_internal_think_close_missing` |
| prompt tokens differ from the anchor | `prompt_tokens_mismatch` |
| markers leak into public text | `marker_leaked` |
| stream shorter than the prefix | `stream_internal_pending_prefix_short` |

### Codes emitted at this stage

- `content_literal_missing`
- `marker_leaked`
- `prompt_comparison_unavailable`
- `prompt_delta_mismatch`
- `prompt_parity_mismatch`
- `prompt_tokens_mismatch`
- `response_utf8_invalid`
- `stream_internal_content_invalid`
- `stream_internal_content_position`
- `stream_internal_logprobs_invalid`
- `stream_internal_pending_logprob_invalid`
- `stream_internal_pending_prefix_short`
- `stream_internal_prefix_invalid`
- `stream_internal_think_close_missing`
- `stream_internal_token_ids_invalid`
- `utf8_replacement_char`
