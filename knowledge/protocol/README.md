# API parameters

The current endpoint case is `工程验收2-02`. It sends one selected
wire cap and checks reported completion usage; it does not measure actual token
ids. Source inspiration: KVV `kvv_selftest/test_completion_params.py` and K31
guide §3.2. Wire-field exclusivity is separately tested as a harness invariant.

Check API validation → request normalization → renderer kwargs → output cap.
`max_tokens` and `max_completion_tokens` are wire aliases, not two independent
budgets. A test must state which it uses. There are no SDK hidden retries.

KVV's fixed temperature/top_p/penalty rules are **Kimi-platform policy**, not a
universal OpenAI or bare-engine contract. `eval/validate` and `eval/sample`
encode the current posture:

- `工程验收1-01` sends a non-default
  temperature with thinking enabled and requires HTTP 400;
  `工程验收11-01` sends 0.6 with thinking
  disabled and requires success.
- `共享-validate-01` omits every sampling field,
  which is the only way the fixed defaults can be exercised through this API.
- `共享-validate-02` sends `n=2` and accepts either legal
  outcome: a 400 at request validation, or a well-formed response carrying two
  complete candidates. Official P0.16 lets the vendor choose, so pinning only
  the 400 branch would fail a conforming implementation.
- `共享-sample-01` pins the retired `medium` tier to
  400; only low/high/max are claimable, and the profile effort map is the
  authority for which tiers a case may select.

These are policy probes against one deployment, not proof that a bare engine
rejects the same values. A 429/timeout/500 is not evidence that an invalid
parameter was correctly rejected (the old boolean helper conflated these).

`工程验收2-01` sends no output cap at all and keeps
`max_output_tokens` in the plan budget only, so the 131072 default is exercised
without the harness implying a completion length.

`共享-usage-01` requires
`X-Msh-ProviderDeployId` and an integer `X-Msh-Usage-Prompt-Tokens` equal to the
final usage block. `工程验收31-01` adds
`X-Msh-Usage-Cached-Tokens` against `usage.prompt_tokens_details.cached_tokens`
and is a diagnostic. A header that disagrees with usage is a failure; an absent
or differing deployment id says nothing about model quality.

Model binding must consistently select renderer, tokenizer regex, tool parser,
reasoning parser and multimodal processor. A model-id substring match in one
component cannot compensate for a wrong renderer in another. Source: guide §3.1.
