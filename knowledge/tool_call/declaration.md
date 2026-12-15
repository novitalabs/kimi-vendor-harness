# Tool declaration and dynamic tools

## Contract

Kimi feature tests may declare tools at request level and, for Kimi-specific
new-model behavior, inside system messages. Dynamic tools must retain their
message position and must be merged with global tools without silently changing
names or order.

## Implemented case families

- global function declaration
- duplicate names within one declaration
- global plus dynamic declaration
- dynamic tools in first, middle and last system messages
- nested parameter schema
- invalid tool name/type/shape
- dynamic message role/content validation
- merge and validation matrix in `eval/normalize` and `eval/tool`

The dynamic-tool probes in `eval/normalize` and `eval/tool` cover the rejection and merge cases
that used to be missing:

- `unsupported_type` and `mixed_valid_and_bogus_type` require HTTP 400 for a
  non-`function` message-level tool, alone and next to a valid sibling.
- `duplicate_names_across_messages` requires 400 when two dynamic messages would
  produce an ambiguous registry entry.
- `tool_role_without_call_id` requires 400 for a tool message that cannot be
  matched to a call.
- `three_in_one_message`, `two_messages_distinct_tools`,
  `required_with_only_dynamic_tools` and `strict_false` require a single call to
  a declared name. They establish that the merge produces a usable registry, not
  that the model picks the best tool.

Role/content/name validation is a pinned Kimi-platform contract, not a universal
OpenAI rule. Those author-validation probes are `platform` role and `opt_in`; the
merge/validation matrix above is not, so it runs in a normal selection. The
128-character name boundary and the full upstream matrix remain out of scope.

## Likely implementation components

- OpenAI message schema and request normalization
- dynamic-tool extraction
- Kimi prompt renderer (`New Tools Available` section)
- tool registry and grammar schema conversion
- response tool-name validation

## Source

Adapted from `MoonshotAI/kvv-k3` `tests/k3_features/test_dynamic_tools.py`
at the revisions recorded in `sources/provenance.yaml`. The KVV runtime is not
required to run the capability catalog.
