# Complete Bundle: included match reassessment

This implements walkthrough F01: the $49.99 Complete Bundle includes the five
existing reports and an optional, separate match-reassessment document. The five
individual reports total $37.95; the bundle is an added-benefit offer, not a
claim of report-price savings. The individual products and 3-Report Pack do not
include reassessment. Prices and existing role catalogs are unchanged.

## Customer flow

1. Open a paid, ready Complete Bundle from Library. Open the original Truth
   Delta report separately; it is not rewritten by reassessment. Each prepared
   comparison also captures that exact Truth Delta source version for viewing,
   downloading and printing, so later verification cannot silently change its
   source document.
2. Select a discoverable counterparty and confirm the evidence describes the
   purchaser's company. Exact normalized company-name association is required;
   it is an explicit association, not verification of representation authority.
   An external company's report cannot be attached to the purchaser's profile.
3. Prepare a free preview from saved findings. A local worker compares the
   findings; it does not generate another report or call a paid API.
4. Review the original and proposed alignment bands, evidence used, sources,
   reporting periods, conflicting findings and missing information.
5. Choose **Apply update** or **Keep current alignment**. Nothing applies on
   purchase, report completion, opening a page or downloading a document.
6. Both documents have an HTML download and **Print / Save as PDF** control.

The current bundle is offered to Founders and Sellers. Investor/Buyer product
eligibility is not expanded by this patch. Increases, introductions, financing
and acquisitions are not guaranteed.

## Scope of an applied update

- It affects only the purchaser's own Founder/Seller discovery dashboard.
  A labeled link opens the evidence comparison and original alignment.
- Public profile fields, stored embeddings, global Match Score, AIMatch cache,
  the counterparty's dashboard, digests and alerts remain unchanged.
- The existing public vocabulary is alignment bands, not percentage scores.
  An update can improve ordering within the same band.
- No purchase, document count, confidence/completeness number or generic
  company-quality finding is itself an alignment signal.
- The original profile alignment is preserved. This is an optional positive
  overlay, not a complete risk-adjusted reassessment. Contradictions are shown
  and prevent a boost; missing or irrelevant evidence gives no increase.
- A source/profile/report change invalidates prior approval. Withdrawn access,
  deactivated users and unavailable/private/archived counterparties remove the
  overlay. Invalid or obsolete evidence must not remain a permanent boost.
- Decisions and superseded previews are retained in the record's history.

## Evidence admission and comparison

The canonical `GroundedContext`, current stamped Truth Delta semantics and
claim-specific stored comparisons decide what is supported. Legacy/unknown
semantics, missing establishing provenance, informational observations,
corroborator dissent and contradictory comparisons earn no boost. The original
Truth Delta verdicts are not reinterpreted from a generated memo's prose.

For Founder/Investor comparisons, only a supported metric explicitly discussed
in the investor's focus can supply a local semantic signal. Free-text numeric
requirements are not evaluated by embeddings and therefore receive no boost.
Version `bundle-alignment.2` compares each unambiguous supported numeric fact
in the context of the first 100 characters (word-bounded) of the owner's existing
business description. This context is explicitly self-reported, not externally
verified narrative. The embedded fact retains its metric, observed value,
currency (where applicable) and reporting period. Ambiguous values or periods in
the same category are withheld; repeated copies do not stack.

The same bounded context and framing without the fact is embedded as a control.
The only credited increment is the enriched similarity above the larger of the
context-only similarity and original semantic similarity. That increment replaces
the existing semantic component; it never creates a second correlated signal or
credits the self-reported context by itself. The public report identifies this
context and limitation. It is not independent corroboration of sector/stage.
Unavailable model weights or vectors leave the alignment unchanged. The pinned
local model may need its existing cache; no Anthropic or other paid API is used.

For Seller/Buyer comparisons, supported annual revenue is compared to that
buyer's explicit revenue target. Currency and annual reporting periods must
match; ambiguous/conflicting values do not qualify. Revenue is not substituted
for EBITDA, ARR, asking price or equity value. Report dates and limitations remain
visible; historical figures are not represented as current performance.

Internal ordering arithmetic stays inside the existing band contract. This
first implementation is conservative and is not evidence of calibrated outcome
prediction or of improved investment performance.

## Data and authorization

Migration `billing.0008_bundle_reassessment` adds a table only. No backfill,
paid-report regeneration or existing score migration is needed. Existing bundles
can use the benefit once paid and ready. Preparing and deciding require normal
CSRF-protected POSTs, a live request principal and owner access. Impersonation
remains read-only. A worker uses the order owner's active task principal.

The order is locked for creation; a generation token prevents stale tasks from
overwriting newer previews. Approval names the exact input fingerprint. Evidence,
report, source content, profiles and rule versions participate in invalidation.
Downloads use the same live ownership/access checks and escape stored content.

A later deployment needs this additive migration and the reviewed image on both
web and worker, preserving their existing runtime settings and rollback
containers. This PR does not authorize a deployment.

## Validation and remaining acceptance

The regression tests use synthetic accounts, a disposable SQLite database,
stored canonical findings and controlled embedding vectors. They test behavior,
not live analysis quality. The existing outbound-network test ban stays enabled.
No production data, purchases or paid APIs are part of validation.

Before rollout, install the reviewed head in the preserved Windows QA worktree:

1. Use HANDOFF.md. Back up the QA database, keep accounts/fixtures/sessions and
   unrelated changes, and apply only the new additive migration. Keep memory
   protections and one server on 127.0.0.1:8020.
2. Add only missing, clearly labeled local bundle/reassessment fixtures. Include
   positive support, no increase, contradictory evidence, pending and failed
   previews. Do not reseed existing accounts or invoke paid report jobs. Keep
   any mocked vectors/results explicitly labeled as fixtures.
3. On desktop and a narrow screen, inspect the bundle's pre-payment disclosure,
   ready-order link, subject/counterparty selection, preview, Apply/Keep controls,
   original report link and labeled private dashboard result.
4. Confirm an individual report/3-Report Pack has no reassessment entitlement;
   another user's order and an unpaid/unfinished bundle are refused.
5. Save both HTML downloads and inspect actual browser print/PDF output: long
   evidence, every source/period/limitation, last page, page breaks and omitted
   navigation/actions. Do not infer a print pass from template tests alone.
6. Change a local source/profile or revoke a local counterparty's discoverability;
   confirm the old preview cannot be approved and its overlay is withdrawn.

The Windows browser/print checks and a real cached-model quality review remain
separate acceptance steps. This patch does not claim production deployment or
resume other held matching work.

## Contextual comparison acceptance follow-up

The reported PR #318 acceptance run used actual cached model embeddings and
synthetic externally supported verdicts. All four predeclared Founder cases
remained unchanged: the numeric-only input was less related to the mandate than
the original description. Stale approvals were refused; Seller overlays were
withdrawn after source/access changes. That run does not establish the usefulness
of Founder increases or real-world external verification quality.

The contextual change is a hypothesis to test, not a promise that those original
four cases will improve. Rerun them unchanged on a disposable copy, without tuning
texts or vectors to force a result. A separately predeclared CI positive control
uses “We manufacture modular conveyors for warehouses.”, the investor focus
“Manufacturing companies with annual recurring revenue and established customers”,
and a synthetic supported USD 2,000,000 annual recurring revenue finding for
FY2025. Both profile vectors and every comparison vector must come from the pinned
local model. No copied vector is permitted. This test also applies the private
update and checks source-change withdrawal. It fails if the real model is absent
or if this pair does not improve. It does not validate actual external sources.

The `real_model` test tag is included by default in CI, whose existing preload
provisions the pinned offline cache. A web-only local environment may explicitly
exclude that tag; report those test results separately from real-model results.

Version 2 changes the approval fingerprint. Version 1 previews/approvals become
historical and require a fresh preview/decision; existing snapshots and history
are preserved. No schema migration or paid-report regeneration is needed.

Complete real-model QA (including unchanged, irrelevant, missing and contradictory
cases), Founder mandate/privacy withdrawal, narrow-screen layout and both actual
printed/PDF documents before F01 sign-off.

## Observed Chrome PDF follow-up

The supplied reassessment PDF contains all expected text, but its third page
has only Chrome's headers/footers and a short finding is split from its source.
The supplied captured Truth Delta PDF is complete on one page. Raw legacy
verdict/reason/value formatting in that source remains separate report-readability
work; saved source sections must not be rewritten here.

The follow-up resets print-only main padding (including Bootstrap's `py-4`),
hides the app sidebars explicitly and keeps normal-size evidence findings with
their source notes. Long findings remain splittable when they exceed a page;
there is no clipping, fixed-height container or forced total page count.
Actual Chrome PDF pagination must be checked again on the patched QA build.

The profile input is displayed as a quoted excerpt with an omission mark when
the still-current profile confirms truncation. Historical snapshots do not guess
at an old full description. This is presentation only; no saved input/vector,
comparison version, score or approval fingerprint changes.

Initial decisions say Apply update / Keep original alignment. An applied
comparison offers Restore original alignment; a kept comparison can be applied
again. All use the existing owner-only, CSRF-protected, fingerprint-checked POST
and retain decision history. Downloads/printing omit decision controls.
