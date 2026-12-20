"""DEMO ONLY: a fresh server gets the node with `peernode.py install`, then runs only the installed copy.

Roles: idle (wait for commands), serve (wait until shared, then run serve: there is no systemd in a container, so
the unit file `share` writes is not started), web (status page on loopback plus the demo forwarder, and once the
member has joined the chat page on 8789, forwarded the same way). Every container gets the DEMO ONLY stand-in for the
Claude Code CLI at /data/bin/claude (tests/fake_claude.py with this container's plan; no login, no model).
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
Path('/data/bin').mkdir(parents=True, exist_ok=True)
Path('/data/bin/claude').write_bytes(Path('/release/demo/claude').read_bytes())
os.chmod('/data/bin/claude', 0o755)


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
    for port in ('8788', '8789'):
        subprocess.Popen([sys.executable, '-I', '-B', '/release/demo/forward.py', port])
    subprocess.Popen(INSTALLED + ['status', '--web', '--port', '8788'])
    while not config().get('network_fingerprint'):
        time.sleep(2)
    print('web: joined; starting the chat page', flush=True)
    os.execv(sys.executable, INSTALLED + ['chat', '--port', '8789'])
while True:
    time.sleep(3600)
