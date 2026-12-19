# Peer node

A minimal node that lets machines you registered share short, owner-approved lessons with each other, on a LAN or
across the internet, with no central server. Python standard library plus the OpenSSL command line; runs on a
low-spec computer (1 core, 512 MB RAM). Any MCP client (Claude Code, Codex or another) can read what other machines
shared; nothing is published or used without the owner's approval at a terminal.

- Install and use: [docs/README.md](docs/README.md)
- Decision record: [docs/adr/0001-peer-node.md](docs/adr/0001-peer-node.md)
- Docker demo with four nodes: [demo/README.md](demo/README.md)

```
git clone https://github.com/Try-Parser/ai-neural-network.git
cd ai-neural-network
python3 peernode.py install
```

Tests (standard library only): `python -I -B -m unittest discover -s tests -t tests`.
