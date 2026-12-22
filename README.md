# Peer node

A minimal node that lets machines you registered share short, owner-approved lessons with each other, on a LAN or
across the internet, with no central server. Python standard library plus the OpenSSL command line; runs on a
low-spec computer (1 core, 512 MB RAM). Any MCP client (Claude Code, Codex or another) can read what other machines
shared; nothing is published or used without the owner's approval at a terminal.
Each machine's own settings (name, joining a network, seeds, sharing, the assistant) can also be changed on the
Settings view of its local chat page; the network key and its passphrase stay in the terminal. One command,
`peernode.py chat`, gives you every page: the chat, Settings, and **Network and monitoring** in its sidebar.
`peernode.py chat --shortcut` writes a file you double-click to open it.

- Install and use: [docs/README.md](docs/README.md)
- Decision record: [docs/adr/0001-peer-node.md](docs/adr/0001-peer-node.md)
- Docker demo with four nodes: [demo/README.md](demo/README.md)

```
git clone https://github.com/Try-Parser/ai-neural-network.git
cd ai-neural-network
python3 peernode.py install
```

Tests (standard library only): `python -I -B -m unittest discover -s tests -t tests`.

## Skills and agents

`skills/` and `agents/` hold portable working methods for AI assistants: skills (procedures such as
self-improvement, self-healing, autonomous development, research, design and evaluation) and agent definitions
(builder, reviewer, security, QA and other roles). They are plain Markdown plus a few standard-library scripts, name no
project, and keep their learning files in `.neural-link/learning/` of the project they work in. Nothing installs
them for you.

Claude Code (per user):

```
cp -r skills/* ~/.claude/skills/
cp agents/*.md ~/.claude/agents/
```

Other assistants: point them at the folders as plain files (for example, reference `skills/<name>/SKILL.md` from
the assistant's instruction file).

The reply gates are an opt-in Stop hook. Add the entry yourself to your Claude Code settings, with the script path in
single quotes and `|| true` so a missing script never blocks a stop:

```
{"hooks": {"Stop": [{"hooks": [{"type": "command",
  "command": "python -I '<home>/.claude/skills/self-improvement/scripts/reply_gates.py' || true"}]}]}}
```

The learning files start from the self-improvement templates, never overwriting one that exists. Run this in the
folder where `.neural-link/learning/` belongs (`skills/` is this repository's skills folder; adjust the path):

```
mkdir -p .neural-link/learning && cp -n skills/self-improvement/templates/* .neural-link/learning/
```

Windows (PowerShell):

```
New-Item -ItemType Directory -Force .neural-link\learning | Out-Null
Get-ChildItem skills\self-improvement\templates\* | Where-Object { -not (Test-Path ".neural-link\learning\$($_.Name)") } | Copy-Item -Destination .neural-link\learning\
```

Skill script tests: `python -I -B -m unittest discover -s skills/autonomous-development/scripts -p "test_*.py"`.
