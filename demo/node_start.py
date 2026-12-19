"""DEMO ONLY: a fresh server gets the node with `peernode.py install`, then runs only the installed copy.

Roles: idle (wait for commands), serve (wait until shared, then run serve: there is no systemd in a container, so
the unit file `share` writes is not started), web (status page on loopback plus the demo forwarder).
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

ROLE = sys.argv[1]
RELEASE = '/release/peernode.py'
APP = Path('/data/.local/share/peer-node/app/peernode.py')
CONFIG = Path('/data/.peer-node/config.json')
INSTALLED = [sys.executable, '-I', '-B', str(APP)]

subprocess.run([sys.executable, '-I', '-B', RELEASE, 'install'], check=True)


def config():
    try:
        return json.loads(CONFIG.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


if ROLE == 'serve':
    while not config().get('share'):
        time.sleep(2)
    print('serve: shared; starting the installed serve (no systemd here)', flush=True)
    os.execv(sys.executable, INSTALLED + ['serve'])
if ROLE == 'web':
    subprocess.Popen([sys.executable, '-I', '-B', '/release/demo/forward.py', '8788'])
    os.execv(sys.executable, INSTALLED + ['status', '--web', '--port', '8788'])
while True:
    time.sleep(3600)
