# The Kimi request pipeline

A K3.1 deployment is a chain of boundary conversions. Each boundary has a wire
contract, and each contract has cases that fail loudly when it breaks. This
directory documents the chain so that a reader can reason about **where a
symptom comes from**, and then find the code themselves in the engine they were
given.

These pages deliberately do **not** name engine source files. A file map answers
"where do I edit" with an answer that goes stale; it also invites copying a
structure instead of understanding the contract. What is stable, and what only
this repository can tell you, is: what must be true, what failure looks like on
the wire, and which case proves it.

## The chain

```
request ──▶ validate ──▶ normalize ──▶ render ──▶ constrain ──▶ sample
                                                                   │
response ◀── assemble ◀── parse ◀──────────────────────────────────┘
   │
   └──▶ usage
```

| Stage | Page | What it owns |
|---|---|---|
| validate | [validate.md](validate.md) | API-level acceptance: sampling policy, caps, request shape |
| normalize | [normalize.md](normalize.md) | messages and tools into one ordered model input |
| render | [render.md](render.md) | that input into a token id sequence |
| constrain | [constrain.md](constrain.md) | tool-call and JSON grammars attached to generation |
| sample | [sample.md](sample.md) | thinking budget, logits, termination |
| parse | [tool.md](tool.md) | generated token text back into channels and calls |
| assemble | [assemble.md](assemble.md) | channels into a non-stream body or SSE frames |
| usage | [usage.md](usage.md) | token accounting, cache details, response headers |
| structured | [structured.md](structured.md) | `response_format` constraining the public turn |

`authoring` is not a pipeline stage. It is the family of codes that fire before
any request is sent — case, plan, profile and selector problems.

## How to use this while adapting an engine

1. `kimi-harness plan --format items` lists the official rows and the pipeline
   stage each one lands on. Pick a row.
2. Read its stage page **before** changing code. Each page ends with the
   invariants and the wire symptoms of breaking them.
3. `kimi-harness plan --select item:<id> --format summary` shows which cases will
   run and what they cost.
4. Run, then take each failure code to [../failures.yaml](../failures.yaml). The
   registry maps every code to its stage, so a code leads straight back to a page.
5. Fix, re-plan, re-run. A requirement row's verdict moves only when all of its
   witnesses move.

## Reading a verdict

`report.items[].verdict` is deliberately narrow:

| verdict | meaning |
|---|---|
| `passed` | every declared witness ran and passed, and the row is fully wired |
| `observed` | witnesses are observation-only; they did not fail, but they cannot gate |
| `partial` | some witnesses passed, but the row is not fully exercised |
| `failed` | at least one witness failed |
| `blocked` | a witness could not produce a contract verdict (service/execution error, unknown contract) |
| `not_run` | no witness ran, or the row has no exercising case |
| `external` | an external suite owns the verdict; this repository never claims one |

`partial` and `not_run` are not softer ways of saying `passed`. If a row says
anything other than `passed`, do not report it as met.

## Precedence that trips people up

The delta channel order is **reasoning → content → tool_calls**, and it is not
reversible. Tool calls after content is legal; content after tool calls is a
contract violation (`stream_content_after_tools`). The empty reasoning boundary
frame exists so a client can switch its UI without guessing. Treat channel order
as state machine, not as a set.
