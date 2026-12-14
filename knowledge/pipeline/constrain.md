# Tool-call and JSON constraints

Structured output and tool calls are enforced by attaching a grammar to
generation, not by post-hoc repair. The engine compiles the declared JSON schema
(or the tool declaration) into a constraint the sampler must satisfy.

Three properties matter, and they fail in different ways.

**Compilation.** A schema the engine cannot compile should be rejected at request
time with 400, not accepted and then violated during generation. `$ref`
resolution, `additionalProperties`, `required` arrays and nested typed objects
are the usual stress points.

**Composition.** When several constraints apply at once — a required tool call
*and* a `response_format` — they must compose rather than one silently winning.
A deployment that lets `response_format` suppress the tool grammar will produce
a well-formed JSON body and no call, which looks like model behaviour and is
actually grammar composition.

**Bounds.** A constraint applies to the channel it belongs to. `response_format`
constrains final `content`; it must not change the shape of tool-call chunks and
must not alter the `reasoning_content` structure.

### Invariants

- `C1` an uncompilable schema is rejected before generation.
- `C2` the emitted arguments satisfy the declared schema.
- `C3` tool grammar and response format compose when both are requested.
- `C4` `response_format` does not reshape tool chunks or reasoning fields.
- `C5` `strict` is honored as declared; `strict: false` is still constrained by
  the schema's structure, just not by additionalProperties.

### Wire symptoms

| symptom | code |
|---|---|
| arguments violate the schema | `arguments_schema_mismatch` |
| arguments are not parseable JSON | `arguments_json_invalid` |
| required call missing when format also set | `tool_call_missing` |
| content does not match the schema | `content_schema_mismatch` |
| empty `{}` where a key was required | `content_empty_key` |

### Codes emitted at this stage

- `arguments_json_invalid`
- `arguments_object_required`
- `arguments_schema_mismatch`
- `tool_call_count_exceeded`
- `tool_call_forbidden`
- `tool_finish_mismatch`
- `tool_id_invalid`
- `tool_name_empty`
