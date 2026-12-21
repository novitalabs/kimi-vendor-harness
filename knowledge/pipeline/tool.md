# Tool-call parsing

Generation produces tokens; the parser turns them back into structured
calls. Everything here is about incrementality and identity.

**Incrementality.** Arguments stream in fragments. The first block for a call
carries `index`, `id`, `type`, `function.name` and `arguments: ""`. Continuation
blocks carry **only** `index` and `arguments` — no id, no type, no name. A
deployment that repeats the header on every fragment forces clients to
de-duplicate and breaks naive concatenation.

Buffering is the other failure. Arguments must arrive across multiple frames as
they are generated; dumping the whole JSON in one frame after generation defeats
the purpose of streaming and is explicitly called out in the contract, including
for long strings nested inside objects. Splitting only the outer JSON keys while
returning a nested long value whole is still buffering.

**Identity.** `tool_call.id` must be globally unique across the conversation. If
it repeats an id already present in message history, the client's tool result
will bind to the wrong call. The `<func_name>_<idx>` form encodes this: the
index is global across the tokenized context, not reset per message or per
chunk. Note the subtlety the contract stresses — the next index is
`max(existing suffix) + 1`, not `count of existing calls + 1`, because compaction
can remove calls without renumbering.

**Ordering.** Indices start at zero and advance by one. Blocks for one index
cluster together; they do not interleave with another call's blocks. And once any
tool call appears, no independent `content` frame may follow before the finish
frame — including an empty one.

### Invariants

- `T1` first block carries index/id/type/name and empty arguments.
- `T2` continuation blocks carry only index and arguments.
- `T3` arguments stream across ≥2 frames for non-trivial payloads, nested
  long strings included.
- `T4` indices start at zero, advance by one, and cluster.
- `T5` new ids never collide with history; suffix arithmetic uses max+1.
- `T6` no independent content frame after the first tool call.

### Wire symptoms

| symptom | code |
|---|---|
| a continuation block repeats the header | `stream_tool_continuation_invalid` |
| arguments arrive in one frame | `stream_tool_arguments_buffered` |
| index order or clustering wrong | `stream_tool_index_order` |
| id repeats history | `stream_tool_id_reused`, `tool_id_history_mismatch` |
| content frame after tools | `stream_content_after_tools` |
| declared tool never called | `tool_call_missing` |

### Codes emitted at this stage

- `stream_arguments_type_invalid`
- `stream_content_after_tools`
- `stream_first_arguments_invalid`
- `stream_tool_arguments_buffered`
- `stream_tool_continuation_invalid`
- `stream_tool_header_invalid`
- `stream_tool_id_changed`
- `stream_tool_id_reused`
- `stream_tool_id_suffix`
- `stream_tool_index_invalid`
- `stream_tool_index_order`
- `stream_tool_name_changed`
- `tool_call_missing`
- `tool_name_undeclared`
- `tool_type_invalid`
