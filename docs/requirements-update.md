# Updating the acceptance item registries

You are reading this because a vendor document changed, or a new Kimi model
arrived, and the item registries must move with it. This page is the procedure.
Follow it literally; the checks below are what make the registries trustworthy.

## What lives where

```
sources/requirements/<model>/index.yaml          model -> document revisions
sources/requirements/<model>/<revision>/items.yaml   one official document
```

`index.yaml` names `primary` (the revision a bare `items validate` reports on)
and `documents` (every revision that must validate together). Adding a document
means adding a file **and** listing it in `documents`.

## Rules that are not negotiable

1. **One item per official row.** The [model profile](model-contracts.md)
   selects the case files and provenance registry. Kimi uses two families.
   - an engineering row is `工程验收<n>`, numbered across all documents in
     `index.yaml` order. Numbers are **append-only**: a new row takes the next
     free number, never the slot its position suggests, because renumbering
     would rewrite every case id and every witness that points at it;
   - an accuracy row is `精度验收-<job>`, named after the job it runs
     (`精度验收-toolcall_thinking_effort-high`), so a row is recognisable without
     the sheet open.

   The document's own locator goes in `source`, not in the id. Do not merge two
   rows, and do not invent an `OTHER` catch-all.
2. **`requirement` is the document's wording, copied.** Not a paraphrase, not a
   summary. If the document is bilingual, copy the Chinese original.
3. **`source` is the locator, copied.** Section number, table row, sheet cell —
   whatever a reader would use to find it. "§P0.11" is a locator; "streaming
   stuff" is not.
4. **Never demote `mandatory` to silence a check.** If a mandatory row cannot be
   exercised, it gets `coverage: gap` and a `gap_reason`. The gap is reported on
   every gate summary; that visibility is the point.
5. **Never claim `wired` without witnesses that exist.** `wired` means every
   listed case is a real endpoint case that failed-tests this row. If only part
   of the row is covered, use `partial` and say what is missing in `notes`.

## Field reference

| field | required | meaning |
|---|---|---|
| `id` | yes | stable local identifier unique across the documents of one model contract. Kimi uses the two families above. Other contracts may use dotted local ids |
| `source` | yes | copied locator |
| `requirement` | yes | copied requirement text |
| `group` | yes | `feature`, `precision`, or `operations` |
| `mandatory` | yes | true when the document makes it part of acceptance |
| `entry` | yes | `wire` (endpoint case) or `external` (another suite owns it) |
| `coverage` | yes | `wired`, `partial`, or `gap` |
| `stage` | when `entry=wire` | the pipeline step the row lands on: one of `validate`, `normalize`, `render`, `constrain`, `sample`, `tool`, `structured`, `assemble`, `usage`, `component`. It names a page under `knowledge/pipeline/`, so a failure routes to a document. `null` only where no stage owns the requirement |
| `witnesses` | when `wired`/`partial` | endpoint case ids that can fail this row |
| `assertions` | optional | Codes specifically owned by this row for its shared witnesses. Unclaimed errors remain shared. |
| `aggregate_of` | optional | Mandatory leaf wire rows whose union of cases this item selects. A gap prevents full coverage. |
| `conflicts` | optional | Reviewed case and step indices, competing source and both expectations. Does not edit the raw verdict. |
| `benchmark` | external job | Native task ID, effort and sheet cap. Preview uses the selected source. |
| `model_checks` | optional on partial wire rows | independent model-input expectations for a positive witness step, checked by [thinking verification](thinking-verification.md) for every mode and repetition |
| `gap_reason` | when `gap` | why no case exists; a gap cannot also carry witnesses |
| `notes` | when `partial` | what is still missing |
| `purpose` | optional | the sheet's own 用途 column, copied; it says which review the row belongs to |
| `official_result` | optional | the document's own expected number or pass count |
| `method` | when `external` | the suite or procedure that owns the verdict. `KVV:<suite>` names a suite listed in the contract. Four have a sheet row. Tool rejection is supplemental. Other external methods need an explicit entry or stay unresolved |

## Procedure

1. **Pin the revision.** Add or bump the entry in `sources/provenance.yaml` with
   the document's revision (the Changelog date when it has one, otherwise the
   date you last verified it). Also record the revision in the registry's
   `document:` block.
2. **Create or edit the registry** under `sources/requirements/`.
3. **Attach witnesses.** For each `wired` row, list the cases that would fail if
   the requirement were violated. Check the case actually asserts it — read
   `steps[].expect`, not the title.
4. **Record gaps honestly.** A row nothing can exercise is `gap`. This is normal
   and expected for platform-level requirements.
5. **Validate:**

   ```bash
   kimi-harness items validate
   kimi-harness lint
   kimi-harness plan --select all --format summary
   ```

   `items validate` fails on: duplicate ids, unknown witness case ids, a
   `wired`/`partial` row with no witnesses, a `gap` with witnesses or without a
   reason, a `partial` with no notes, and a document source that is not a
   `sources/provenance.yaml` key.

   `unmapped_cases` is reported but does not fail. Work it down: a case no
   requirement row claims is either a missing item or a harness-owned regression.

6. **Expect `mandatory_gaps`.** These are real holes in the acceptance surface.
   They are printed, not fatal, because a hard error would only teach people to
   demote `mandatory`.

## A row may accept more than one legal outcome

Some rows let the vendor choose. P0.16 is the example: it accepts `n>1` served
as complete candidates, **or** rejected with a 400 at request validation. Write
that as `expect.any_of`, one branch per legal outcome:

```yaml
expect:
  any_of:
    - {status: 400, error_object: true, error_parameter: n}
    - {status: 200, multi_candidate: {n: 2}}
```

The row is met when one branch holds end to end. A 400 with no evidence that
validation rejected `n` leaves this probe inconclusive. When no legal branch can hold, the report
carries `alternative_none_matched` plus the problems of the closest branch, so
a real violation stays visible. Pinning a single branch is wrong whenever the
document offers a choice: it fails a conforming implementation.

## What the checks cannot tell you

`items validate` proves structure and join integrity, not that a witness is a
*good* witness. A witness that can never fail — an observation case that only
asserts `status: 200` — satisfies every structural check while adding nothing;
`items validate` will not notice. A row whose witness only passes because the assertion is weak
will validate cleanly. When reviewing a registry change, read the witness case's
`expect` block and ask what would have to break for it to fail.

The registry itself is hashed into every frozen plan (`inputs`), so editing it
invalidates existing plans. That is intended: an approval covers a specification,
and this file is part of the specification.
