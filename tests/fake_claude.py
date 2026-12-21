"""A stand-in for the Claude Code CLI in tests and the Docker demo: prints recorded stream-json event lines.

`--version` prints FAKE_CLAUDE_VERSION (default 2.1.281). A run reads the plan file named by FAKE_CLAUDE_PLAN:
{"lines": [event or "fixture:<name>"], "pause": seconds between lines, "hold": seconds before exit,
 "record": path for argv/stdin/env, "pid": path for this process's pid, "grandchild": path where a started grandchild
 writes its pid, "decisions": path where each approve decision is appended, "chrome": [command of a fake
 claude-in-chrome server]}.
A line {"approve": {"tool_name", "input", "tool_use_id"}} asks the peer-node `approve` permission prompt tool (the
entry of --mcp-config, as Claude Code does) and waits for it; on allow the call goes to the fake Chrome server and a
tool_result without is_error is printed, on deny a tool_result with is_error true and the message.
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
servers = {}


def server(name, command, env=None):
    """A started stdio MCP server (initialized once), kept for the run."""
    if name not in servers:
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   env=dict(os.environ, **(env or {})))
        servers[name] = [process, 0]
        rpc(name, 'initialize', {'protocolVersion': '2025-06-18', 'capabilities': {}, 'clientInfo': {'name': 'fake'}})
    return servers[name]


def rpc(name, method, params):
    entry = servers[name]
    entry[1] += 1
    entry[0].stdin.write((json.dumps({'jsonrpc': '2.0', 'id': entry[1], 'method': method, 'params': params})
                          + '\n').encode())
    entry[0].stdin.flush()
    return json.loads(entry[0].stdout.readline())


def approve_step(step):
    config = json.loads(sys.argv[sys.argv.index('--mcp-config') + 1])['mcpServers']['peer-node']
    server('peer-node', [config['command'], *config['args']], config.get('env'))
    answer = rpc('peer-node', 'tools/call', {'name': 'approve', 'arguments': step})
    decision = json.loads(answer['result']['content'][0]['text'])
    if plan.get('decisions'):
        with open(plan['decisions'], 'a', encoding='utf-8') as out:
            out.write(json.dumps(decision) + '\n')
    result = {'type': 'tool_result', 'tool_use_id': step['tool_use_id']}
    if decision.get('behavior') == 'allow':
        server('chrome', plan['chrome'])
        short = step['tool_name'].split('__')[-1]
        result['content'] = rpc('chrome', 'tools/call', {'name': short, 'arguments': step['input']})['result'][
            'content'][0]['text']
    else:
        result.update(is_error=True, content=decision.get('message'))
    return {'type': 'user', 'message': {'role': 'user', 'content': [result]}}


for item in plan['lines']:
    if isinstance(item, dict) and 'approve' in item:
        item = approve_step(item['approve'])
    if isinstance(item, str) and item.startswith('fixture:'):
        out = (HERE / 'fixtures' / item[len('fixture:'):]).read_text(encoding='utf-8')
    else:
        out = json.dumps(item) + '\n'
    sys.stdout.write(out)
    sys.stdout.flush()
    time.sleep(plan.get('pause', 0))
time.sleep(plan.get('hold', 0))
