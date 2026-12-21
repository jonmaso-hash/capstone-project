#!/usr/bin/env python3
"""REHEARSAL ONLY: run the candidate's own blocking CI job (`check` in its .github/workflows/ci.yml) against its own
checkout, so the exact commit is tested without opening a PR. Every `run:` step is executed in order, in the
candidate directory, with the workflow's env and the job's env; `uses:` steps (checkout, setup-python, cache) are
provided by this workflow instead. argv: candidate_dir"""
import os
import subprocess
import sys

import yaml

cand = os.path.abspath(sys.argv[1])
wf = yaml.safe_load(open(os.path.join(cand, '.github', 'workflows', 'ci.yml'), encoding='utf-8'))
job = wf['jobs']['check']
env = dict(os.environ)
env.update({k: str(v) for k, v in (wf.get('env') or {}).items()})
env.update({k: str(v).replace('${{ github.workspace }}', cand) for k, v in (job.get('env') or {}).items()})
failed = []
for step in job['steps']:
    if 'run' not in step:
        print(f"-- skip uses: {step.get('uses')}", flush=True)
        continue
    name = step.get('name', step['run'][:60])
    print(f'::group::{name}', flush=True)
    rc = subprocess.run(['bash', '-eo', 'pipefail', '-c', step['run']], cwd=cand, env=env).returncode
    print('::endgroup::', flush=True)
    print(f'-- {name}: exit {rc}', flush=True)
    if rc != 0:
        failed.append(name)
        break
    if step.get('name') == 'Resolve the embedding model identity':
        # that step appends to $GITHUB_ENV for the next steps; read it back here
        for line in open(os.environ['GITHUB_ENV'], encoding='utf-8').read().splitlines():
            if '=' in line and line.split('=', 1)[0] in ('EMBEDDING_MODEL', 'EMBEDDING_REVISION'):
                key, value = line.split('=', 1)
                env[key] = value
print('CI CHECK RESULT:', 'FAILED at ' + failed[0] if failed else 'all run steps passed', flush=True)
sys.exit(1 if failed else 0)
