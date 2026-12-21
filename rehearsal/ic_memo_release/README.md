# IC Memo release-image rehearsal (harness only)

Run by `.github/workflows/ic-memo-release-rehearsal.yml` on pushes to `rehearsal/ic-memo-release-31b09f6`.
The image is built from `git archive 31b09f6` (tree `01fe21c8`, the same tree CI tested as PR #329's merge
`c37b421`); nothing in this directory is in the build context or the image.

- `drive.py`: the walk. It runs on the runner, starts the containers and records each check.
- `fake_stripe.py`: a **simulated** Stripe API with the app's own catalog. There is no Stripe account or key.
- **Payments are simulated:** `checkout.session.completed` webhooks signed with a random per-run dummy secret.
- `site/`: hooks mounted into the rehearsal containers only:
  - the simulated Stripe base URL;
  - a self-test fault switch;
  - a replay of saved fixtures, so no model call is made.
- `fixtures/`: four synthetic decks, plus the recorded replies and check outcomes of the P22 fixture run (528b140).
- `grader/`: the offline IC Memo grader (528b140). `probes/`: read-only state probes run inside the containers.

No live credential is used. Nothing is deployed, and production is not contacted.

Report checks: K4 grades the saved browser page text directly (the grader's designed input). K3/K3b check the
exported PDF on its own terms: it opens, holds every cited evidence entry, and its text equals the page text apart
from screen-only chrome and line-break spacing. K3c records the grader's reading of the extracted PDF text
(informational: extraction splits ligatures and wrapped lines). `fixtures/expected/` holds the memos the release
tree produced from the same fixtures (K5).

Worker-stop checks (L1, L2) restart the disposable web container with the purchase flag on, and require checkout
open right before each stop, so only worker readiness can close it. The production default stays off in code.
