# Streaming

Source: pinned Moonshot Stream Spec revision 244 and K31 guide §§3.6–3.7.
Keep raw frames: accumulating first can conceal missing role, missing finish,
missing usage, duplicate finish and wrong call index.

Check SSE decoder → incremental parser → tool deltas → response serializer.
Track choice index separately from tool index. First tool delta carries id/type/
name and empty arguments; later deltas concatenate arguments at the same index.
A finish frame and [DONE] are distinct. Missing finish or DONE is incomplete,
not a default `stop`. Usage may be top-level or choice-level per the selected
contract. Different choices must not be merged into choice zero.

## Select focused regressions

`kimi-harness plan --select tag:stream-p0 --format catalog` lists the selected
wire checks for token metadata, usage positions, and tool IDs with history.
Use `tag:stream-p1` for opening-frame keys, channel exclusivity, requested
token alternatives, incremental arguments, or content after tool calls; use
`tag:stream-p2` for unrequested usage summaries. These tags cover only the
focused cases, not all checks of that priority. P1 and P2 diagnostics are
separate from the required case summary. No priority flag or extra runner is
needed.

`streaming.channel_exclusivity` checks each non-terminal delta for at most one
of `content`, `reasoning_content`, and `tool_calls`. A key counts even when its
value is empty or null. That stricter key-presence check is why the probe is
`opt_in`, not the fact that it requires a tool call. Execution needs
`--allow-opt-in` in addition to the usual approval and budget checks. This is
independent of `streaming.no_content_after_tools`, which checks the order of
standalone content frames. An empty `content` key on a tool frame is a
channel-exclusivity failure, not an ordering failure; a standalone
`content` frame after tool output is an ordering failure even
when it carries only one key.

`conversation_state.stream_tool_ids` asks for two lookups in one request.
A single response-local tool slot can show index reset and ID continuity,
but cannot show clustering. The required gate stays incomplete unless tool
starts appear in separate frames; observed index or ID violations still fail.

The harness still requests a usage summary by default. An explicit
`stream_options` object is sent as authored, including an empty object or
`include_usage: false`. Cases that check usage placement read the finish
and summary separately, before either can hide a missing or malformed field.

`streaming.internal_content` checks that token IDs and selected logprobs are
aligned on the choice. In the selected Kimi streams, the first three slots
in stream order across entries and frames must carry the missing-score sentinel
`-9999.0` in both thinking modes. A complete response with the expected delta
channels but fewer than three aligned slots fails. Later scores must be finite
and non-positive; both zero and the sentinel are allowed there. This does not
verify checkpoint token identities or determine which later positions are missing.

The separate `streaming.logprobs` check uses the public `choices[].logprobs`
field on a text-only request. Its selected and candidate token strings must be
UTF-8 encodable even when their `bytes` field is null. Tool incrementality is
measured in distinct SSE frames with argument payload, not HTTP writes or
latency. JSON whitespace outside strings counts toward neither the payload
length nor the frame count;
whitespace inside strings counts as payload. Too-short arguments or missing
separate tool-call starts in the between-calls probe are inconclusive, not
passes. At a clean EOF, a normal `tool_calls` finish closes
the arguments even if `[DONE]` is missing. Known argument or buffering
failures still fail; without a known failure, missing `[DONE]` is incomplete.
An unfinished tool call does not establish argument validity or buffering.

Parser vectors exercise arbitrary chunk boundaries and malformed calls, but
cannot prove real endpoint traffic. Text vectors cannot establish token-id
identity; literal-marker versus special-id behavior requires a token-aware
adapter. Stream lifetime after DONE is also distinct from content correctness.
