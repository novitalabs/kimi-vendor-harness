# Request validation

The first boundary decides what the deployment will even consider. For K3.1
this is not a generic OpenAI filter: sampling is pinned by policy, so a request
that asks for something the contract fixes is rejected rather than silently
coerced.

The pinned defaults are the substance of the contract:

| field | thinking enabled | thinking disabled |
|---|---|---|
| temperature | 1.0 | 0.6 |
| top_p | 0.95 | 0.95 |
| presence_penalty | 0 | 0 |
| frequency_penalty | 0 | 0 |
| n | 1 | 1 |

`max_tokens` defaults to 131072. A vendor must not inject a system prompt of its
own; when the official document asks for a prompt-token count, that count is the
only honest proof the injected context is unchanged.

### Why rejection rather than coercion

Returning 400 for a non-default temperature makes the policy observable. If a
deployment silently rewrites `temperature: 0.6` to 1.0, every downstream
"temperature has no effect" observation becomes ambiguous: it could be policy
compliance or a dropped parameter. A 400 separates those.

The same reasoning applies to `n > 1`. The contract explicitly permits a vendor
to decline multi-candidate generation, so `n=2 → 400` is a legitimate, checkable
posture. What is *not* legitimate is accepting `n=2` and returning one candidate.

### Invariants

- `V1` thinking-enabled requests with a non-default temperature are rejected.
- `V2` thinking-disabled requests with temperature 0.6 are accepted.
- `V3` omitting sampling parameters uses the pinned defaults and succeeds.
- `V4` `n > 1` is either rejected or fully supported, never silently truncated.
- `V5` `thinking.effort` is one of low/high/max; the retired K3 `medium` tier is
  not silently accepted.
- `V6` an omitted output cap resolves to 131072.

### Wire symptoms

| symptom | code |
|---|---|
| wrong status for a policy-violating request | `http_status_mismatch` |
| error body is not a JSON error object | `error_envelope_invalid` |
| deployment rejects a documented default | `http_status_mismatch` |
| `medium` accepted without complaint | `http_status_mismatch` |

### Codes emitted at this stage

- `error_envelope_invalid`
- `http_status_mismatch`
- `timeout_invalid`
- `token_parameter_invalid`
