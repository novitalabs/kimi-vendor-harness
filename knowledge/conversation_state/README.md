# Conversation state

Source: K31 guide §§3.3, 3.6, 3.7 and historical Row 18 recovery fixtures.
Check history normalization → prompt renderer → id allocation → parser.

- Associate tool results using tool_call_id against the most recent assistant
  tool-call turn; tool result name may be stale and completion order may differ.
- Compressed history can retain sparse numeric ID suffixes. For IDs that follow
  the selected Kimi naming convention, use the maximum suffix across all
  recognized tool names plus one plus the response-local index. Do not count
  surviving calls or reset the suffix per name. Opaque IDs are still accepted
  if they do not collide with history.
- Preserve reasoning/content/tool-call channels and malformed historical
  arguments as required by the checkpoint encoder.
- Historical Row 18 has two long requests (143/19 replayed messages). They remain
  opt-in expensive regressions with one pass, not hidden six-attempt acceptance.

`conversation_state.bound_tool_roundtrip` adds a real two-step response-bound
scenario in both wire modes (four requests). It preserves the actual generated
call identity, appends an approved fixed result and checks the continuation.
`continue_from` is declarative and bounded; no tools or generated commands are
executed. A failed parent skips its child without spending that request budget.
Evidence distinguishes frozen templates and actual sent requests. Full case
replanning preserves the dependency closure. See `docs/framework-bringup.md`.

A semantic reorder probe is not a token-level oracle: a model can answer by
reading content even if associations were rendered incorrectly. Strong ordering
proof needs an encoder adapter comparing token ids. Concurrent request/finish
metadata tests belong in harness unit tests, not a model-quality score.
