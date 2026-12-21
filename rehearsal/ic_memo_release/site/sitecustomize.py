"""
REHEARSAL ONLY. Never part of the release image: the rehearsal workflow mounts this directory read-only and puts it
first on PYTHONPATH of the containers it starts. Each hook is off unless its environment variable is set.

  REHEARSAL_STRIPE_API_BASE  the Stripe library talks to the simulated Stripe API (fake_stripe.py), not Stripe.
  REHEARSAL_FAULT_FILE       while that file exists, this process's renderer self-test reports failure.
  REHEARSAL_REPLAY_DIR       before the first task runs, model calls are blocked and memo replies and check outcomes
                             come from the recorded fixtures in that directory (rehearsal_replay.py).
"""
import os
import sys


def _log(*parts):
    print('[rehearsal]', *parts, file=sys.stderr, flush=True)


_base = os.environ.get('REHEARSAL_STRIPE_API_BASE')
if _base:
    try:
        import stripe
        stripe.api_base = _base
        _log('Stripe API base is the simulated Stripe API:', _base)
    except Exception as exc:  # noqa: BLE001
        _log('Stripe hook FAILED:', type(exc).__name__, exc)

_fault = os.environ.get('REHEARSAL_FAULT_FILE')
if _fault:
    try:
        import zelda_api.ic_memo_readiness as _readiness
        _original_self_test = _readiness.renderer_self_test

        def renderer_self_test():
            if os.path.exists(_fault):
                return False, 'rehearsal fault: renderer self-test forced to fail'
            return _original_self_test()

        _readiness.renderer_self_test = renderer_self_test
        _log('fault hook installed; fault file', _fault)
    except Exception as exc:  # noqa: BLE001
        _log('fault hook FAILED:', type(exc).__name__, exc)

if os.environ.get('REHEARSAL_REPLAY_DIR'):
    try:
        from celery.signals import task_prerun

        def _install_replay(**_kwargs):
            import rehearsal_replay
            rehearsal_replay.install()

        task_prerun.connect(_install_replay, weak=False)
        _log('replay hook armed; fixtures in', os.environ['REHEARSAL_REPLAY_DIR'])
    except Exception as exc:  # noqa: BLE001
        _log('replay hook FAILED:', type(exc).__name__, exc)
