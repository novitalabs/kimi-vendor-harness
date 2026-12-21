# Structured output

`response_format` constrains the public turn. It is a third kind of
constraint alongside tool grammars (`constrain`) and is judged on the delivered
`content`, not on the grammar.

The failure modes are subtle because the output is well-formed JSON either way.
What matters is whether the *declared* schema was honored: a `json_object`
request must produce a parseable object rather than prose, and a `json_schema`
request must produce an instance that validates against the given schema. A
deployment that ignores `response_format` and merely prompts the model will
usually produce JSON — just not guaranteed to match.

The interaction with reasoning matters too: `response_format` must not change
the shape of the reasoning channel. A deployment that folds the JSON constraint
into the thinking phase will produce a correct body with damaged reasoning
structure.

See [constrain.md](constrain.md) for compilation and composition.

### Invariants

- `O1` `json_object` yields a parseable object with no prose wrapper.
- `O2` `json_schema` output validates against the declared schema.
- `O3` the reasoning channel keeps its structure when a format is set.
- `O4` an invalid `response_format` is rejected before generation.

### Wire symptoms

| symptom | code |
|---|---|
| content is not an object | `content_object_required` |
| output violates the schema | `content_schema_mismatch` |
| content is not parseable JSON | `content_json_invalid` |
| empty object where a key was required | `content_empty_key` |
| invalid format accepted | request succeeds instead of 400 |

### Codes emitted at this stage

- `content_empty_key`
- `content_json_invalid`
- `content_object_required`
- `content_schema_mismatch`
