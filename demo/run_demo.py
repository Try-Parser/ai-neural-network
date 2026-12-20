#!/usr/bin/env python3
"""DEMO ONLY: walk four Docker containers through the whole peer network story (see README.md).

Run from the host after `docker compose up -d --build` in this folder. Every container installed the node from the
release tree with `peernode.py install`; every command below runs the INSTALLED copy. It plays the network owner
(keyholder) and the owners of hub, alice and bob at their terminals; the passphrase comes from demo.env via stdin.
"""
import json
from pathlib import Path
import re
import subprocess
import sys
import time
import urllib.request

HERE = Path(__file__).resolve().parent
APP = '/data/.local/share/peer-node/app/peernode.py'
DATA = '/data/.peer-node'
NODE = ['python', '-I', '-B', APP]
MEMBERS = ('keyholder', 'hub', 'alice', 'bob')
LESSONS = {
    'alice': [('testing', 'Write the failing test first, then the smallest change that makes it pass.'),
              ('review', 'Ask for review on one logical change at a time.')],
    'bob': [('testing', 'Prefer a real run over a mocked one before calling a change done.'),
            ('debugging', 'Read the error and the code path before guessing at a cause.')],
}


def passphrase():
    for line in (HERE / 'demo.env').read_text(encoding='utf-8').splitlines():
        if line.startswith('DEMO_ONLY_PASSPHRASE='):
            return line.split('=', 1)[1].strip()
    raise SystemExit('demo.env has no DEMO_ONLY_PASSPHRASE')


def exec_in(service, argv, stdin=None, check=True):
    done = subprocess.run(['docker', 'compose', 'exec', '-T', service, *argv], cwd=HERE, input=stdin,
                          capture_output=True, text=True, encoding='utf-8')
    if check and done.returncode:
        raise SystemExit('%s %s failed (%d):\n%s%s' % (service, argv, done.returncode, done.stdout, done.stderr))
    return done.stdout + done.stderr


def driven(service, command, answers):
    """A command at a terminal, prompts answered from stdin (the demo stands in for the owner)."""
    job = json.dumps({'command': command, 'answers': answers})
    return exec_in(service, ['python', '-I', '-B', '/release/demo/drive.py'], stdin=job)


def mcp(service, *calls):
    lines = [{'jsonrpc': '2.0', 'id': 0, 'method': 'initialize', 'params': {'protocolVersion': '2025-06-18'}},
             {'jsonrpc': '2.0', 'method': 'notifications/initialized'}]
    lines += [{'jsonrpc': '2.0', 'id': index + 1, 'method': 'tools/call', 'params': {'name': name, 'arguments': args}}
              for index, (name, args) in enumerate(calls)]
    out = exec_in(service, NODE + ['mcp'], stdin=''.join(json.dumps(line) + '\n' for line in lines))
    replies = [json.loads(line) for line in out.splitlines() if line.startswith('{')]
    return [reply['result']['content'][0]['text'] for reply in replies if reply.get('id', 0) > 0]


def step(text):
    print('\n== ' + text, flush=True)


CHAT = 'http://127.0.0.1:8789'


def chat_key():
    for _ in range(30):
        found = re.findall(r'#k=([A-Za-z0-9_-]{20,})', subprocess.run(
            ['docker', 'compose', 'logs', 'alice'], cwd=HERE, capture_output=True, text=True).stdout)
        if found:
            return found[-1]
        time.sleep(2)
    raise SystemExit('the chat page of alice did not start')


def chat(key, path, body=None):
    """One call to alice's chat page from the host, as the page makes it (key header, same Origin)."""
    headers = {'X-Peer-Chat-Key': key}
    data = None
    if body is not None:
        headers.update({'Origin': CHAT, 'Content-Type': 'application/json'})
        data = json.dumps(body).encode()
    with urllib.request.urlopen(urllib.request.Request(CHAT + path, data=data, headers=headers), timeout=60) as reply:
        raw = reply.read().decode()
    return [json.loads(line) for line in raw.splitlines()] if path == '/api/send' else json.loads(raw)


def ask(key, text, target, session=None):
    lines = chat(key, '/api/send', {'session': session, 'text': text, 'target': target})
    answer = ''.join(line.get('d', '') for line in lines if line['t'] == 'text')
    done = lines[-1]
    print('  to %-7s -> %-8s %s' % (target, done['status'], answer.strip().replace('\n', ' | ')[:150]))
    return lines[0]['id']


def main():
    secret = passphrase()
    step('Every container installed the node from the release tree; commands run the installed copy')
    for name in MEMBERS:
        print('  %s: %s' % (name, exec_in(name, ['ls', '-1', APP, APP.rsplit('/', 1)[0] + '/peernode']).split()[0]))
    step('Network owner creates the network key on keyholder')
    out = driven('keyholder', ['network', 'init'], [secret, secret])
    fingerprint = re.search(r'\b[0-9a-f]{64}\b', out).group(0)
    print('network fingerprint (given to members out of band):', fingerprint)
    for name in MEMBERS:
        step('%s: init, request to the owner, register, join' % name)
        exec_in(name, NODE + ['init', '--name', name])
        exec_in(name, ['cp', DATA + '/node.csr', '/exchange/%s.csr' % name])
        out = driven('keyholder', ['network', 'register', '/exchange/%s.csr' % name, '--name', name], [secret, 'yes'])
        print('  ' + next(line for line in out.splitlines() if line.startswith('Signed')).strip())
        exec_in('keyholder', ['cp', '%s/%s.crt' % (DATA, name), DATA + '/network.crt',
                              '/exchange/'])
        print('  ' + exec_in(name, NODE + ['join', '/exchange/%s.crt' % name, '/exchange/network.crt',
                                           '--network-fingerprint', fingerprint]).splitlines()[0])
        exec_in(name, ['python', '-I', '-B', '/release/demo/configure.py'] + ([] if name == 'hub' else ['hub:7700']))
    step('The key machine refuses to listen (exit 78)')
    print('  ' + exec_in('keyholder', NODE + ['share', '--mode', 'public', '--host', 'keyholder', '--port', '7701'],
                         check=False).strip())
    step('hub shares a public listener; no systemd here, so its container starts the installed serve itself')
    print(exec_in('hub', NODE + ['share', '--mode', 'public', '--host', 'hub', '--port', '7700']).strip())
    print('  unit file:', exec_in('hub', ['grep', 'ExecStart', '/data/.config/systemd/user/peer-node-serve.service']).strip())
    exec_in('hub', ['python', '-c', 'import socket,time\nfor _ in range(30):\n    try:\n        socket.create_connection(("hub",7700),1).close();break\n    except OSError: time.sleep(1)'])
    step('A stranger without a registered certificate tries the hub')
    print(exec_in('bob', ['python', '-c', 'import socket,ssl\nc=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT);c.check_hostname=False;'
                                         'c.verify_mode=ssl.CERT_NONE\ns=c.wrap_socket(socket.create_connection(("hub",7700),5))\n'
                                         'try:\n    s.sendall(b"{}\\n");print("answer:",s.recv(100))\nexcept (ssl.SSLError,OSError) as e:'
                                         ' print("refused:",type(e).__name__)'], check=False).strip())
    for name, lessons in LESSONS.items():
        step('%s: a model queues lessons with publish_entry, the owner reviews them (Use)' % name)
        for text in mcp(name, *[('publish_entry', {'topic': topic, 'text': text}) for topic, text in lessons]):
            print('  publish_entry ->', text)
        print('  ' + driven(name, ['review'], ['u'] * len(lessons)).strip().splitlines()[-1])
    step('A lesson with a forbidden term is refused before it can queue')
    print('  publish_entry ->', mcp('alice', ('publish_entry', {'topic': 'testing', 'text': 'Remember demo-codename plans.'}))[0])
    for name in ('alice', 'bob', 'alice', 'keyholder'):
        step('%s: ask_peers (exchanges with the listeners it knows, then searches its verified cache)' % name)
        result = json.loads(mcp(name, ('ask_peers', {'query': 'test change review error'}))[0])
        for item in result['untrusted_peer_data']:
            print('  from %(from)s [%(topic)s] %(text)s' % item)
        print('  offline:', result['offline'])
    step('bob: the owner uses one incoming lesson in its learning file')
    driven('bob', ['review'], ['u', 's', 's'])
    print(exec_in('bob', ['cat', '/data/notes/peer-lessons.md']).strip())
    step('alice, hub and bob: assistant claude (the DEMO stand-in for Claude Code is on PATH)')
    for name in ('alice', 'hub', 'bob'):
        print('  %s: %s' % (name, exec_in(name, NODE + ['assistant', 'claude']).strip()))
    step('hub and bob turn accept on at their terminals (the warnings print every time)')
    for name in ('hub', 'bob'):
        print('\n'.join('  ' + line for line in exec_in(name, NODE + ['accept', 'on']).strip().splitlines()))
    step('bob also listens (only a listening machine can receive prompts); bob exchanges once so hub learns it')
    print('  ' + exec_in('bob', NODE + ['share', '--mode', 'public', '--host', 'bob', '--port', '7702']).splitlines()[0])
    exec_in('bob', ['python', '-c', 'import socket,time\nfor _ in range(30):\n    try:\n        socket.create_connection(("bob",7702),1).close();break\n    except OSError: time.sleep(1)'])
    mcp('bob', ('ask_peers', {'query': 'test'}))
    step('alice: the chat page (driven here through its own API, as the page does)')
    key = chat_key()
    for _ in range(2):
        state = chat(key, '/api/refresh', {})
    print('  targets:', ', '.join('%(value)s (%(state)s)' % item for item in state['targets']), '| default:', state['default'])
    session = ask(key, 'How should I start a change?', 'local')
    ask(key, 'What would you add?', 'hub', session)
    ask(key, 'And you, bob?', 'bob', session)
    ask(key, 'Again, bob?', 'bob', session)
    ask(key, 'test change review', 'search', session)
    print('  bob is limited for prompts but still serves knowledge: the search above exchanged with it.')
    print('  sessions kept on alice:', [item['title'] for item in chat(key, '/api/sessions')['sessions']])
    step('alice: status (the same report the status page shows)')
    print(exec_in('alice', NODE + ['status']).strip())
    print('\nStatus page of alice: http://127.0.0.1:8788/')
    print('Chat page of alice:   %s/#k=%s' % (CHAT, key))
    print('Stop: docker compose down -v')


if __name__ == '__main__':
    sys.exit(main())
