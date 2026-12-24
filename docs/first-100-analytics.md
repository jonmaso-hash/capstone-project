# First 100 launch users

This branch adds the admin dashboard and first-party cohort tracking to `growth`.
The cohort begins at a configured launch timestamp, as requested. It is disabled
until an administrator creates and enables a cohort. No production setting,
subscription price, checkout behavior, or existing product availability changes.

## What is available

The dashboard has exactly 50 numbered questions in seven sections. It displays
25 measurements from existing business records and new observations. The other
25 display **Needs tracking** with the precise missing source or integration.
These placeholders are an explicit implementation backlog, not completed analytics.

Implemented measurements:
**1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 14, 15, 16, 20, 21, 29, 34, 36, 39, 40, 42, 43, 47.**

Each card states its denominator and coverage. Icon purchase conversion uses
ordered events and a matured seven-day attribution window. Retention uses exact
signup-relative Day 1/7/30 windows with only fully matured users in the denominator.
No denominator is assumed to be 100 before 100 people join. Deleted accounts keep
their cohort slot, lose their account link and do not get replaced.
Role, subscription and purchase summaries currently read the surviving business
records. Account deletion can remove those records under existing cascade rules;
the dashboard does not reconstruct historical cash or roles for deleted users.
An anonymized live-payment ledger is needed before historical revenue can be
treated as deletion-independent accounting.

Real cash product sales require `paid_at` and a `cs_live_` Stripe checkout ID.
Test sessions, unpaid checkouts and credit redemptions are excluded. Credit-pack
sales are separate SKUs. Currency totals remain separate, with no conversion or
assumption that all currencies have the same minor-unit exponent (USD is formatted
as dollars; other currencies show their stored minor units). Legacy valuation
unlocks count toward buyer/product metrics; their charge amounts were not stored,
so their number is disclosed separately and excluded from the cash total.
One-time gross sales are not MRR or net revenue.

## Cohort definition

The cohort is **the first 100 eligible accounts enrolled after successfully
completing signup**. Enrollment runs when a signup's database transaction
commits, and it sees only committed accounts. Positions follow that order.

This is not the same as "the first 100 by signup timestamp". `date_joined` is
stamped when the request creates the account, before it commits. Under
simultaneous signups the two orders can differ:

- Before the cap, only positions change. The same accounts are enrolled, but a
  signup stamped earlier can hold a later position. A PostgreSQL 18 rehearsal of
  150 simultaneous signups had 87 of 100 positions in timestamp order.
- At the cap, membership can change. A signup stamped before the 100th member
  but committed after slot 100 was filled stays out permanently; admin recovery
  adds nobody once 100 positions exist. The difference is at most the signups
  still committing when slot 100 fills.

When enrollment catches up in one pass (the admin recovery action, or several
committed signups enrolled together), it uses `(date_joined, pk)` order.

## Enrollment and launch

1. Run the additive `growth` migration with the normal release procedure.
2. In admin → Growth → Launch cohorts, create the cohort with the actual launch
   timestamp and designate existing QA/test accounts before enabling it.
3. Staff, superusers, explicitly excluded accounts, prelaunch accounts and
   marketplace profiles already marked internal are ineligible. New QA accounts
   must be provisioned before launch and designated, or created as staff; the
   system cannot infer whether an arbitrary new public signup is a tester.
4. Enable the cohort. User creation schedules enrollment after transaction
   commit. A cohort row lock serializes allocation on PostgreSQL; signup time and
   primary key determine the order among committed, eligible accounts available
   for enrollment. The database enforces unique positions and the 1–100 bounds.
5. The admin action **Enroll eligible launch signups** recovers enrollment after
   telemetry outages without assigning an existing user twice. It never writes
   from a dashboard GET. The timestamp and exclusion list become read-only after
   enrollment to prevent silently redefining the cohort.
6. Open **Open dashboard** beside the cohort. Access requires active staff admin
   access and permission to view Launch cohorts. The member roster is read-only.
   No production cohort has been created or enabled by this implementation.

## Checkout abandonment and first payment (cards 20 and 21)

Both cards read a payment ledger in `billing` (`StripeCheckoutRecord`, one row per
Checkout session, and `StripeInvoicePayment`, one row per paid invoice). The
ledger is written when a Checkout session is opened (memberships, Investor Firm,
Zelda products, credit packs and legacy valuation unlocks) and from signed Stripe
webhooks. It never grants access or changes an order; the billing handlers stay
the source of truth for fulfilment. A ledger failure is logged and billing
carries on unchanged.

- **Live only.** Stripe's own `livemode` flag decides, and a `cs_test_` Checkout
  ID is never live. Invoice IDs carry no mode prefix, so for invoices the flag is
  the only signal. Sandbox rows are recorded as not live and every reader
  excludes them.
- **Stripe's times.** Times come from Stripe event `created` (and an invoice's
  `status_transitions.paid_at`), never from when the webhook was processed. The
  earliest time wins, so duplicate and out-of-order deliveries are harmless.
- **Outcomes.** Open, completed (paid; delayed payment pending; delayed payment
  failed; no payment required) or expired. A completed session never becomes
  expired and an expired one never becomes completed. A failed delayed payment
  is never replaced by a later success event.
- **Card 20** = expired / (expired + completed) for the cohort's live sessions.
  Completed includes delayed payments that are pending or later failed: the
  customer finished Checkout. Open sessions are shown separately and excluded,
  with a count of open sessions past their expiry and no Stripe event yet.
- **Card 21** = signup to the earliest positive live payment Stripe confirmed: a
  paid Checkout session, a delayed payment that succeeded, or a paid membership
  invoice. A $0 trial or fully discounted first month counts from its first
  positive Stripe-collected payment. Invoices are matched to users when the
  dashboard reads them, so an invoice that arrives before its
  `checkout.session.completed` still counts.
  The card shows payers / members with median and mean time, and how many of
  the cohort's invoices still await Stripe verification (not counted yet).

### Invoice verification (card 21)

`invoice.paid` also fires when an invoice is marked paid outside Stripe, and the
event cannot say so (`amount_paid` includes off-Stripe amounts; `payments` and
`amount_paid_off_stripe` are not in event payloads). So:

- **The webhook never calls Stripe.** It stores each positive live invoice as
  *pending*, keyed by the Stripe invoice ID, with Stripe's own payment time. The
  billing handlers run first; only then is a verification task queued, without
  broker retries, on a broker connection of its own with 2 s connect and socket
  timeouts (the shared producer pool's Redis connections have none, so a broker
  that accepts connections but never answers would otherwise hold the request
  open). A slow or unavailable Stripe API cannot delay the webhook; a broker that
  is down or hung costs it at most a few seconds, and the invoice is released for
  recovery.
- **A background task verifies it.** `billing.tasks.verify_launch_invoice` asks
  Stripe for the invoice with `amount_paid_off_stripe` expanded, through a client
  with a 3 s connect / 10 s read timeout and no SDK retries. It stores
  `amount_collected = amount_paid - amount_paid_off_stripe` and marks the invoice
  *verified*; only verified invoices with a positive collected amount count, at
  their original payment time. An invoice paid entirely off Stripe is verified
  with 0 collected. A Stripe answer for a different, Sandbox or inconsistent
  invoice marks it *rejected* (not counted). Sandbox and $0 invoices need no lookup.
- **Failures stay pending, never dropped.** A timeout or API error records the
  attempt and the task retries with backoff (1, 2, 4, 8, 16 minutes). A pending
  invoice is verified at most once, however many tasks or duplicate webhooks
  touch it.
- **Recovery needs no scheduler** (production runs no Celery beat). A pending
  invoice not verified within its retry window plus 15 minutes is picked up by
  the next Stripe webhook of any kind, and by every worker start. After a queue
  outage it can also be verified directly, without a worker:
  `python manage.py verify_launch_invoices` (one attempt each; `--include-queued`
  also takes invoices a queue already holds).

### When reliable tracking begins

Nothing before the ledger migration (`billing.0010_launch_payment_ledger`) was
recorded, and the dashboard shows that migration's applied time on both cards.
During a release the old web containers keep serving webhooks for a short window
after the migration, so create and enable the cohort only after the release that
contains this ledger is live. If a cohort's start is earlier than the applied
time, both cards say **Incomplete**.

The ledger relies on the live webhook endpoint sending `checkout.session.completed`,
`checkout.session.expired`, `checkout.session.async_payment_succeeded`,
`checkout.session.async_payment_failed` and `invoice.paid`. Confirm that event
list in the Stripe Dashboard before activation; without the expiry event, open
sessions never resolve, and the card counts them as past expiry. Sessions only
reconciled by polling Stripe (no webhook) are not in the ledger.
The ledger's user link is cleared if an account is deleted, so that account's
sessions and payments drop out of both cards.

## Event handling

- Existing signup, purchase and report-ready events are saved locally after
  commit even if Mixpanel is unconfigured. The existing Mixpanel delivery remains.
- Logins are server observations. Profile saves record the first observed vector
  completion after the existing vector-generation signals write to the database.
  Bulk database updates that bypass these saves are not backdated or fabricated.
- Only enrolled users get the extra browser script. It records icon clicks, panel
  open/close and visible-open time in 30-second intervals, capped at 60 seconds
  per heartbeat. Hidden time is excluded. Browser records are best-effort and
  user-controlled; they never prove payment, trust or report completion.
- Browser POSTs require authentication and CSRF, accept only four allowlisted
  observation types, enforce payload bounds, UUIDs and finite duration values,
  and limit enrolled users to 120 accepted attempts per minute through the cache.
- URLs, query strings, evidence, messages, email addresses and card details are
  not accepted as browser properties. Staff impersonation does not create events.
- The dashboard is private/no-store. The privacy page explains first-party cohort
  usage and the retention of anonymized positions after account deletion.

## Remaining integrations (25 cards)

| Cards | Required work |
| --- | --- |
| 13, 25–28, 32 | Tool invocation/job lifecycle, actual match/room views, authorized report reads/downloads/shares, retries and failure/timeout states, with stable occurrence IDs. |
| 17–19, 22–24 | Extend the live payment ledger with actual discounts, promotion codes and recurring intervals, renewal invoices at the undiscounted price, payment failures, refunds and disputes. Do not use membership flags as proof of cash payment. |
| 30 | Reviewed upload-quality labels; do not infer legitimacy from an unvalidated AI output. |
| 31, 49 | Provider request usage, token/cache counts, effective rate versions, registry/compute costs and entitlement at request time. Missing usage is unknown, not free. |
| 33, 35, 37, 38 | Match impressions/clicks, room lifecycle across chat paths, listing-to-request attribution and message/request-to-reply links with matured 72-hour windows. |
| 41, 44–46 | Session boundaries/visible time, optional cancellation reasons, deduplicated support intake and verified email engagement linked to later logins. |
| 48, 50 | Dated channel spending, net paid cash ledger and comparable observation windows; first-session tool use linkage. Correlation cannot establish causation. |

Prices must come from actual live invoices and configured offers. The proposed
$50/$100 standard prices and $25/$50 promo figures in the request differ from
the most recent $25/$50 app pricing; this branch does not change pricing or
assume the proposed figures apply to real invoices.

## Validation

Local result: **50 Django tests passed**, including all existing Growth tests
and the existing product-analytics tests; **3 JavaScript tests passed**.
Django system checks and migration-drift checks passed. Django, Celery and
allauth used the repository's pinned versions; the interpreter was Python 3.12
(CI uses Python 3.14). Other installed dependency versions were not all pinned.

Run `python manage.py test growth matchmaking.tests_product_analytics` using local
test credentials and ephemeral storage, and `node --test tools/tests/launch_telemetry.test.cjs`.
The repository test runner blocks real provider HTTP, substitutes Stream, isolates
Celery to an in-process broker and uses a local cache. SQLite verifies behavior
and constraints; PostgreSQL concurrency/locking needs a separate staging run.

Before rollout, also verify the real admin layout and sidebar in staging and
check that the event endpoint is reachable under the production CSP/CSRF settings.
The remaining 25 integrations are required before this can be called a fully
instrumented 50-metric dashboard.
