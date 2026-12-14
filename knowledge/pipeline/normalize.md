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

`thinking.effort` precedes the input messages after global tool declarations.
Changing the effort can change the shared prefix. `response_format` and
`tool_choice` are tail options. Check message ordering with the `normalize`
component. Use the [thinking component](../reasoning/README.md) for the actual
tier, opening channel and presence or absence of the normalized keep key.

### Invariants

- `N1` every message-level tool declaration keeps its message position.
- `N2` global and dynamic declarations merge without renaming or reordering.
- `N3` a tool-role message must bind to a call by id; an unbound one is rejected.
- `N4` duplicate tool names across messages are ambiguous and rejected.
- `N5` insert each option at its documented position. Only tokens before
  a changed option can be assumed to have the same prefix.

### Wire symptoms

| symptom | code |
|---|---|
| a declared dynamic tool is never callable | tool never appears in `tool_names` |
| the model calls a name that was declared | `tool_name_undeclared` on the inverse |
| an unbound tool result is accepted | request succeeds instead of 400 |
| an option differs from the expected position or value | `component_value_mismatch` |

### Codes emitted at this stage

- `arguments_history_repeated`
- `scenario_byte_limit`
- `scenario_call_count_mismatch`
- `scenario_dependency_invalid`
- `scenario_message_limit`
- `scenario_tool_unknown`
- `tool_id_history_mismatch`
