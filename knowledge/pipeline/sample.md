# Generation and reasoning channels

Sampling itself is opaque from outside — but the reasoning channel is not.
K3.1 emits thinking through `delta.reasoning_content`, and the way it transitions
out of thinking is contractual.

The rule that catches people: thinking does not end by the model simply starting
content. It ends with an **empty** `reasoning_content` frame — a dedicated
boundary marker. A client that switches its UI on the first content delta will
behave differently from one that waits for the boundary, and only the boundary is
correct.

Channel exclusivity follows from this. A single non-terminal delta carries at
most one of `content`, `reasoning_content`, `tool_calls`. Note "carries the key"
counts even when the value is empty or null: an empty `content: ""` on a tool
frame is a violation, not a harmless placeholder. That is stricter than most
implementations assume, and it is why the corresponding probe is opt-in.

K3.1 defaults to thinking with max effort. While enabled, `thinking.effort`
overrides top-level `reasoning_effort`. An explicit `keep=interleaved` removes
the keep key. Both omitted keep and `keep=all` normalize to an explicit
`keep=all`. Disabled mode ignores effort and keep. Inspect the effective
controls and rendered history separately. The [thinking checks](../reasoning/README.md)
explain what can be verified from the wire and from component captures.

Stop sequences are content-only: they truncate `delta.content` and must not
touch reasoning or tool arguments, and the marker itself must never be delivered.

### Invariants

- `S1` reasoning ends with an empty `reasoning_content` boundary frame.
- `S2` at most one channel key per non-terminal delta, counting empty values.
- `S3` `keep` is normalized as documented before reaching the model.
- `S4` stop markers truncate content only and are not delivered.
- `S5` `finish_reason` is one of the standard four or the six documented
  extensions, and appears exactly once per index.

### Wire symptoms

| symptom | code |
|---|---|
| content began before the boundary frame | `stream_thinking_boundary_missing` |
| reasoning resumed after the boundary | `stream_reasoning_after_boundary` |
| two channel keys in one delta | `stream_channel_keys_overlap` |
| stop marker delivered | `stream_stop_leaked` |
| unknown finish reason | `finish_reason_invalid` |

### Codes emitted at this stage

- `finish_reason_invalid`
- `finish_reason_mismatch`
- `generation_filtered`
- `generation_interrupted`
- `output_truncated`
- `public_turn_empty`
- `reasoning_presence_mismatch`
- `stream_channel_keys_overlap`
- `stream_channels_overlap`
- `stream_finish_count_invalid`
- `stream_finish_field_missing`
- `stream_finish_reason_empty`
- `stream_reasoning_after_boundary`
- `stream_stop_leaked`
- `stream_thinking_boundary_missing`
