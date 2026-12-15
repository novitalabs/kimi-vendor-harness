# Usage accounting and response headers

Usage is billing evidence, so its failures are silent and expensive. The
contract fixes types as well as presence: `prompt_tokens`, `completion_tokens`,
`total_tokens`, `prompt_tokens_details.cached_tokens` and
`completion_tokens_details.reasoning_tokens` are all **integers**. Zero is a
value; missing, null, float or string is a violation. "No cache hit" is `0`, not
absent.

Two placement rules interact. A per-candidate finish frame carries
`choices[0].usage` regardless of `stream_options.include_usage`; the optional
summary frame carries top-level `usage` after all candidates finish. Intermediate
frames must carry `null` or no usage — a deployment that puts a usage object on
every frame makes clients accumulate a bogus running total.

The response headers exist precisely for the case where no usage frame arrives.
`X-Msh-Usage-Prompt-Tokens` and `X-Msh-Usage-Cached-Tokens` are sent **before**
the stream begins, so a truncated stream can still be billed. They must agree
with the final usage when it does arrive. `X-Msh-ProviderDeployId` is separate:
it identifies the deployment revision, not the request.

Prompt-token identity is the cross-check that keeps all of this honest. Two
requests with the same messages must report the same `prompt_tokens` in both
stream and non-stream mode, and adding a message must move it. A fixed reference
request pins the absolute number.

### Invariants

- `U1` all usage counters are nonnegative integers; details always present.
- `U2` `total_tokens == prompt_tokens + completion_tokens`.
- `U3` finish-frame usage present regardless of `include_usage`.
- `U4` intermediate frames carry no usage.
- `U5` usage headers present, integer, and equal to final usage.
- `U6` prompt tokens agree across stream modes for equal messages.

### Wire symptoms

| symptom | code |
|---|---|
| counter missing or wrong type | `usage_value_invalid` |
| totals do not add up | `usage_total_mismatch` |
| details absent | `usage_details_invalid` |
| header missing or disagrees | `response_header_missing`, `response_header_mismatch` |
| stream/non-stream prompt count differs | `prompt_parity_mismatch` |
| completion exceeds the cap | `completion_cap_exceeded` |

### Codes emitted at this stage

- `completion_cap_exceeded`
- `response_header_invalid`
- `response_header_mismatch`
- `response_header_missing`
- `stream_finish_usage_missing`
- `stream_usage_duplicate`
- `stream_usage_invalid`
- `stream_usage_order_invalid`
- `stream_usage_position`
- `stream_usage_summary_missing`
- `stream_usage_summary_unrequested`
- `usage_details_invalid`
- `usage_total_mismatch`
- `usage_value_invalid`
