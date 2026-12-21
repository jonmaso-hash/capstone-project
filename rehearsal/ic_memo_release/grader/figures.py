"""Numbers stated in text: zelda_api/evidence_memo/figures.py, re-exported for the grader."""
import os
import sys

# The ledger, renderer and figure parser run in the app (zelda_api/evidence_memo); the grader adds only what needs an
# answer key or a saved memo. The repository root goes last on the path, so no grader module is shadowed.
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
if _ROOT not in sys.path:
    sys.path.append(_ROOT)

from zelda_api.evidence_memo import figures as _core  # noqa: E402

globals().update({k: v for k, v in vars(_core).items() if not k.startswith('__')})
