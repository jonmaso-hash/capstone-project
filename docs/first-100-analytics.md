# First 100 launch users

This branch adds the admin dashboard and first-party cohort tracking to `growth`.
The cohort begins at a configured launch timestamp, as requested. It is disabled
until an administrator creates and enables a cohort. No production setting,
subscription price, checkout behavior, or existing product availability changes.

## What is available

The dashboard has exactly 50 numbered questions in seven sections. It displays
23 measurements from existing business records and new observations. The other
27 display **Needs tracking** with the precise missing source or integration.
These placeholders are an explicit implementation backlog, not completed analytics.

Implemented measurements:
**1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 14, 15, 16, 29, 34, 36, 39, 40, 42, 43, 47.**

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

## Remaining integrations (27 cards)

| Cards | Required work |
| --- | --- |
| 13, 25–28, 32 | Tool invocation/job lifecycle, actual match/room views, authorized report reads/downloads/shares, retries and failure/timeout states, with stable occurrence IDs. |
| 17–24 | Live-mode invoice/payment ledger, actual discounts and recurring intervals, checkout terminal states, payment failures, refunds and disputes. Store source Stripe IDs and `livemode`; do not use membership flags as proof of cash payment. |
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
The remaining 27 integrations are required before this can be called a fully
instrumented 50-metric dashboard.
