"""A stand-in for the Claude Code CLI in tests and the Docker demo: prints recorded stream-json event lines.

`--version` prints FAKE_CLAUDE_VERSION (default 2.1.281). A run reads the plan file named by FAKE_CLAUDE_PLAN:
{"lines": [event or "fixture:<name>"], "pause": seconds between lines, "hold": seconds before exit,
 "record": path for argv/stdin/env, "pid": path for this process's pid, "grandchild": path where a started grandchild
 writes its pid}.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
if '--version' in sys.argv:
    print(os.environ.get('FAKE_CLAUDE_VERSION', '2.1.281') + ' (Claude Code)')
    sys.exit(0)
plan = json.loads(Path(os.environ['FAKE_CLAUDE_PLAN']).read_text(encoding='utf-8'))
prompt = sys.stdin.buffer.read().decode('utf-8')
if plan.get('record'):
    Path(plan['record']).write_text(json.dumps({'argv': sys.argv[1:], 'stdin': prompt, 'cwd': os.getcwd(),
                                                'env': {k: v for k, v in os.environ.items() if k.startswith(
                                                    ('CLAUDE', 'ENABLE_CLAUDEAI', 'GIT_'))}}), encoding='utf-8')
if plan.get('pid'):
    Path(plan['pid']).write_text(str(os.getpid()), encoding='utf-8')
if plan.get('grandchild'):
    subprocess.Popen([sys.executable, '-c', 'import os,sys,time;open(sys.argv[1],"w").write(str(os.getpid()));'
                      'time.sleep(120)', plan['grandchild']])
for item in plan['lines']:
    if isinstance(item, str) and item.startswith('fixture:'):
        out = (HERE / 'fixtures' / item[len('fixture:'):]).read_text(encoding='utf-8')
    else:
        out = json.dumps(item) + '\n'
    sys.stdout.write(out)
    sys.stdout.flush()
    time.sleep(plan.get('pause', 0))
time.sleep(plan.get('hold', 0))
