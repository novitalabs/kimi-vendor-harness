# Message and tool normalization

Between the wire request and the model input there is a flattening step:
messages become one ordered sequence, and tools — global or declared inside
`system` messages — become one registry with the prompt-rendering of each
declaration inserted at its message position.

Kimi's tool declarations are unusual in that a `system` message may carry
`tools`. That declaration is *context*, not metadata: it enters the tokenized
context at the message's position and therefore participates in prefix-cache
identity. Two things follow.

First, merge order is observable. A tool declared in the second system message
sits after the first message's tokens; reordering declarations changes the
prompt even when the registry content is identical.

Second, `tool_choice` is not a request-header flag. It is rendered as a
one-shot option message appended after the input messages (`required` and `none`
insert text; `auto` inserts nothing). That is why setting `tool_choice` should
not invalidate a prefix cache: the inserted message is at the tail.

`response_format` and `thinking.effort` are rendered the same way, and their
insertion points differ — effort goes before the input messages and after tool
declarations, the others go after. Getting these positions wrong produces a
prompt that is individually plausible and collectively wrong.

### Invariants

- `N1` every message-level tool declaration keeps its message position.
- `N2` global and dynamic declarations merge without renaming or reordering.
- `N3` a tool-role message must bind to a call by id; an unbound one is rejected.
- `N4` duplicate tool names across messages are ambiguous and rejected.
- `N5` `tool_choice` / `response_format` / `thinking.effort` insert at their
  documented positions and do not disturb prefix-cache identity.

### Wire symptoms

| symptom | code |
|---|---|
| a declared dynamic tool is never callable | tool never appears in `tool_names` |
| the model calls a name that was declared | `tool_name_undeclared` on the inverse |
| an unbound tool result is accepted | request succeeds instead of 400 |
| effort or format changes the prompt cache prefix | prompt-token drift across otherwise equal requests |

### Codes emitted at this stage

- `arguments_history_repeated`
- `scenario_byte_limit`
- `scenario_call_count_mismatch`
- `scenario_dependency_invalid`
- `scenario_message_limit`
- `scenario_tool_unknown`
- `tool_id_history_mismatch`
