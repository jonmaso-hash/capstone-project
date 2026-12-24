#!/usr/bin/env python3
"""Host side: write a running container's own settings (its env minus its image's defaults) to a 0600 env file, so a
one-off container connects exactly as that container does. Values are never printed; only the count of names.

  env_from_container.py <container> <envfile> <docker-prefix...>
"""
import json
import os
import subprocess
import sys

name, envfile, docker = sys.argv[1], sys.argv[2], sys.argv[3:] or ['docker']


def inspect(kind, ref):
    return json.loads(subprocess.check_output(docker + [kind, 'inspect', ref]))[0]


c = inspect('container', name)
image_env = set(inspect('image', c['Image'])['Config'].get('Env') or [])
own = sorted(e for e in (c['Config'].get('Env') or []) if e not in image_env)
fd = os.open(envfile, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, 'w') as fh:
    fh.write('\n'.join(own) + '\n')
print(f'{len(own)} settings copied from {name}; network {c["HostConfig"].get("NetworkMode")}')
