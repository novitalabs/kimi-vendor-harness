# Response and SSE assembly

Assembly turns parsed channels into either a non-stream body or a stream of
SSE frames. This is where most client-visible regressions live, because the frame
sequence *is* the protocol.

The SSE envelope is small but strict. Every frame is `data: <json>` followed by a
blank line. The stream terminates with `data: [DONE]`. Frames carry a constant
`id`, `object: "chat.completion.chunk"`, `created` and `model`. A choice always
carries `index`, `delta` and `finish_reason`; the finish frame's `delta` is
literally `{}`.

Ordering rules that are easy to violate:

- The first frame has `role: "assistant"` **and** a `content` key (empty or
  null), and never `tool_calls`.
- `role` appears only in the first frame.
- Content and finish are separate frames: a frame either carries an increment
  with `finish_reason: null`, or an empty delta with a non-null finish reason.
- Usage summary, when requested, comes after all candidates finish and before
  `[DONE]`.
- Mid-stream failures are expressed as a `finish_reason`, never as an `error`
  frame.

**UTF-8 safety** deserves its own line. A multi-byte character split across
frames must be buffered so that each frame's `content` is valid Unicode. If it
is not, JSON encoding yields U+FFFD and CJK or emoji render as mojibake.

The `internal_content` extension rides on the same frames: alongside `delta` at
the choice level, never inside `delta`. Its `token_ids`/`logprobs` arrays must be
aligned and must appear on every substantive delta — a frame carrying content
without its token metadata is a violation, not an omission.

### Invariants

- `A1` frame envelope keys present and constant across the stream.
- `A2` first frame has role and a content key, and no tool_calls.
- `A3` content and finish never share a frame.
- `A4` no U+FFFD or lone surrogate in any delivered text.
- `A5` usage summary position, and absence when not requested.
- `A6` no mid-stream `error` frame.
- `A7` `id` matches `chatcmpl-<24 hex>`.
- `A8` `internal_content` sits on the choice and covers every substantive delta.

### Wire symptoms

| symptom | code |
|---|---|
| missing/constant-violating keys | `stream_envelope_changed` |
| role repeated | `stream_role_repeated` |
| content and finish in one frame | `stream_finish_delta_invalid` |
| split multi-byte character | `utf8_replacement_char`, `response_utf8_invalid` |
| summary emitted unasked | `stream_usage_summary_unrequested` |
| error frame mid-stream | `stream_error_frame` |
| wrong id shape | `stream_id_format_invalid` |
| metadata on the delta | `stream_internal_content_position` |

### Codes emitted at this stage

- `choice_index_invalid`
- `envelope_created_invalid`
- `envelope_field_invalid`
- `envelope_object_invalid`
- `field_type_invalid`
- `finish_reason_missing`
- `message_role_invalid`
- `response_byte_limit`
- `response_malformed`
- `stream_choice_count_invalid`
- `stream_content_type_invalid`
- `stream_data_after_done`
- `stream_data_after_finish`
- `stream_done_before_finish`
- `stream_done_missing`
- `stream_empty`
- `stream_envelope_changed`
- `stream_error_frame`
- `stream_finish_delta_invalid`
- `stream_first_content`
- `stream_first_tool_calls`
- `stream_id_format_invalid`
- `stream_logprob_entry_invalid`
- `stream_logprobs_invalid`
- `stream_logprobs_position`
- `stream_logprobs_unexpected`
- `stream_role_missing`
- `stream_role_repeated`
- `stream_scenario_unobserved`
- `stream_top_logprobs_invalid`
- `transport_failed`
