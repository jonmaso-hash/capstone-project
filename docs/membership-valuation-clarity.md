# Membership and valuation access (W02)

Membership now explains the user's existing tool access, benefits, usage windows
and links even when an active subscription replaces the prospective plan card.
The same valuation explanation appears on Membership and the standalone intake.
Public plan cards also list the benefits. No entitlement or price changes.

## Sources and boundaries

- `billing/benefits.py` reads the existing profile flags and quota helpers. The
  subscription record still describes billing; it does not silently repair or
  grant Premium profile access. A subscription/access mismatch points to support.
- AI analyses use both the existing rolling 30-day and rolling 7-day limits.
  Counts are not invoice-date resets. Purchased Truth Delta wallet credits are a
  separate balance, not an assertion that all paid analyses bypass usage limits.
- Investor/Buyer Premium allows 30 new full valuation requests in the trailing
  30 days. A Firm seat allows 250. Failed requests are excluded; full-access
  requests count even if separately paid. These are existing `zelda_api.quotas`
  rules, not a new monthly grant. Staff bypass remains explicit.
- Founder/Seller Premium has no included full-valuation allowance. Free
  Investor/Buyer users can upgrade for that allowance. Upgrading does not unlock
  an already saved preview. New paid catalog reports and saved-preview unlocks
  remain distinct paths: the catalog currently lists $0.99; preview-unlock prices
  are shown by Checkout and are not restated from unverified settings.
- Founder Premium's full own-company IC Memo view uses existing analyzed
  evidence. A newly purchased Zelda IC Memo is a separate analysis. The tool link
  selects the canonical own-company analyzed document, excluding external-subject
  documents. Existing ownership/sharing gates still authorize the destination.
- CRM leads use the existing calendar-month limit; Highlight uses its actual
  duration/cooldown. Data Room display reads only its pure limit helper, not the
  legacy usage helper which can write file metadata.
- Existing Firm seats keep their access. New Firm subscriptions stay closed;
  no unverified Firm price or billing period is newly advertised.

## Historical acquisition

Valuation history uses an owned redeemed `ValuationPurchase`, or an owned paid
Zelda order with a valuation member, to identify known acquisition. Unpaid,
canceled and another user's orders do not qualify. A saved full report without
such a record is labeled "Full report — original acquisition not recorded".
Today's membership does not prove how an earlier report was obtained.

There is no generation-time plan/acquisition ledger for included reports. This
patch neither backfills guesses nor creates that ledger: newly included reports
can also lack a recorded acquisition. Report tier/access, versions, trends and
all existing authorization remain unchanged.

## Regression and browser acceptance

`billing.tests_membership_clarity` exercises all four Free/Premium roles, changed
limits, rolling-window exhaustion/recovery, distinct AI windows and wallet,
existing Firm seats, billing/profile disagreement, own-company memo selection,
roleless/staff intake, historical plan changes, paid-order ownership and the
Buyer's direct valuation action. Existing billing and valuation tests retain
their checks with corrected wording.

After review, update preserved Windows QA to the exact PR head using HANDOFF.md.
Back up and preserve accounts, sessions, fixtures and decisions; do not reseed.
Check desktop and narrow-screen Pricing, active Membership and standalone
valuation intake for Free/Premium Founder, Investor, Seller and Buyer. Check the
existing Firm-seat and exhausted-allowance fixtures if available; record missing
fixtures rather than claiming they passed. Follow included tool links only to
existing saved results, check the Buyer's valuation action, and compare paid-order
and unrecorded-acquisition history rows before/after a local plan change.

Keep one QA server and memory protections. Do not pay, subscribe, consume a
credit, upload/generate another report, call paid APIs or change production.
Browser acceptance of this patch remains pending until that pass occurs.

No schema/migrations, quota gates, Stripe configuration, catalog eligibility,
dependency pins or matching behavior changed. Other held semantic work remains
on hold.
