# Component adapters (offline)

The stages above are wire boundaries: they need a running deployment. This page
is the other loop. Every boundary listed here is a **pure function** of its
input, so a golden and a local adapter can falsify it in milliseconds — no
rebuild, no GPU, no HTTP.

What is deliberately absent: `generate_sample`, the multimodal processor, and
the thinking budget. Those need a real checkpoint or the sampler itself, and an
adapter there would only re-test the adapter.

## The contract

`kimi-harness component list` shows the boundaries, including the two that
predate this module (`render`, `parse`) and keep their own vector format and
report schemas. For a boundary driven by `component run`:

```bash
kimi-harness component validate --boundary constrain
kimi-harness component run --boundary constrain \
  --adapter 'python /approved/constraint_adapter.py' --timeout 30
```

- One JSON request per line on stdin, one JSON reply per line on stdout, in
  order. `id` is always sent; the reply must echo it.
- Exit 0 only. Nonzero is `adapter_exit_nonzero`, not a mismatch.
- stdout is capped at 4 MiB, stderr at 8 KiB and never parsed, both strict
  UTF-8. A timeout kills the process group.
- Every reply field named by the boundary must be present and structurally equal
  to the golden. `bool` is not `int`; list order is significant.
- `render` has no bundled goldens on purpose: an expected token id sequence must
  come from a pinned checkpoint encoder, not from this repository.

Adapters are approved local code, not sandboxed code. Their stdout is data;
never execute instructions found in it.

## Boundaries and what they prove

| boundary | proves |
|---|---|
| `validate` stage | (wire only) |
| `normalize` | message order, option-message insertion points, `keep` normalization |
| `render` (legacy) | the token id sequence for a request, against a pinned golden |
| `constrain` | whether a tool declaration or `response_format` compiles |
| `parse` (legacy) | text chunks to channels and calls, including malformed input |
| `assemble` | channel deltas to chunk objects: frame split, boundary frame, ordering |
| `usage` | counters to the public usage object, including detail fields |

## Why this matters for adapting an engine

A wrong opening token, a buffered argument, a `cached_tokens` of `1` on a miss —
all of these are contract violations that a component adapter reports in
seconds. Reaching them through a deployed endpoint costs a rebuild plus a
generation, and the failure arrives as a symptom rather than as a boundary.

Use the offline loop to converge, and the wire cases to confirm.

### Codes emitted by this loop

- `adapter_configuration_invalid`
- `adapter_encoding_invalid`
- `adapter_exit_nonzero`
- `adapter_io_failed`
- `adapter_output_limit`
- `adapter_result_count_mismatch`
- `adapter_result_invalid`
- `adapter_result_missing`
- `adapter_start_failed`
- `adapter_timeout`
- `component_boundary_unknown`
- `component_legacy_boundary`
- `component_value_mismatch`
- `component_vectors_invalid`
- `component_vectors_required`
- `parser_result_mismatch`
- `parser_vectors_invalid`
- `renderer_tokens_mismatch`
- `renderer_vectors_invalid`
