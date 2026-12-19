"""DEMO ONLY: run one installed peernode.py command in a pseudo-terminal and answer its prompts from stdin.

The node asks for passphrases with getpass and runs review only on a terminal; this demo plays the owner at that
terminal so the walk-through runs unattended. Input on stdin: {"command": [...], "answers": [...]} (JSON), so no
passphrase ever appears on a command line. Never use this outside the demo: review exists so a person decides.
"""
import json
import os
import pty
import select
import sys

job = json.loads(sys.stdin.read())
answers = list(job['answers'])
pid, fd = pty.fork()
if pid == 0:
    os.execv(sys.executable, [sys.executable, '-I', '-B', '/data/.local/share/peer-node/app/peernode.py', *job['command']])
pending = b''
while True:
    ready, _, _ = select.select([fd], [], [], 60)
    if not ready:
        os.kill(pid, 15)   # A prompt nobody answers: stop instead of hanging.
        break
    try:
        chunk = os.read(fd, 4096)
    except OSError:
        break
    if not chunk:
        break
    sys.stdout.write(chunk.decode('utf-8', 'replace'))
    sys.stdout.flush()
    pending = (pending + chunk)[-200:]
    if pending.endswith(b': '):
        os.write(fd, (answers.pop(0) if answers else '').encode() + b'\n')   # Enter skips once answers run out.
        pending = b''
_, status = os.waitpid(pid, 0)
sys.exit(os.waitstatus_to_exitcode(status))
