# Multimodal feature cases

Source: KVV vision prompt-token fixtures and K31 guide §§3.1, 3.3, 3.7.
`eval/normalize` carries the multimodal transport probes, not visual reasoning
quality. No OCRBench or MMMU dataset/score is included.

- `共享-normalize-01` (gate) and
  `工程验收4-02` (diagnostic) carry a 1x1 PNG inline, so the
  case has no external dependency and no server-side fetch.
- `工程验收4-01` covers an image returned by a tool, which
  is a separate capability from user-image support.
- `工程验收4-28` is `opt_in` and `observation`: a remote URL makes
  the server fetch external bytes, so it stays out of every default run and
  currently carries a placeholder host. Replace it with an approved asset before
  running; it asserts acceptance and a public turn, not description accuracy.

A pinned fixture is still the rule for byte-exact accounting: record dimensions,
resize method and detail value by hash, and never silently fetch a mutable
external image. Check multimodal processor binding → message part order → encoder
placeholder expansion → usage accounting. Counts cannot be reused across
checkpoint, crop strategy or frontend accounting without revalidation. Large
image-count/limit probes require explicit selection.
