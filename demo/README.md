The `claude` in this demo is a stand-in model for screenshots (it prints recorded answers), not a working assistant.

# Peer network demo (Docker, DEMO ONLY)

Four peer nodes on one Docker network, walked through the whole story: each container installs the node from the
release tree with `peernode.py install` (as a fresh server would) and then runs only the installed copy; the network
owner creates the key and registers every machine; a listener starts; a stranger is refused; lessons are queued
through the MCP tool and approved at the owner's terminal; members exchange them through the listener. Nothing here
is for real use: the passphrase in `demo.env` is public, and `drive.py` answers terminal prompts so the walk-through
runs unattended.

| Container | Role |
| --- | --- |
| `keyholder` | Holds the network key (passphrase from `demo.env`); a member that connects outward |
| `hub` | Listener in `public` mode on `hub:7700`; containers have no systemd, so its start script runs the installed `serve` once it is shared (`share` still writes the systemd user unit); `accept on` |
| `alice` | Member that connects outward; runs `status --web --port 8788` and `chat --port 8789`, relayed by the demo-only `forward.py` |
| `bob` | Listener on `bob:7702` with `accept on`, whose stand-in assistant reports a usage limit, so it refuses prompts and keeps serving knowledge |

No container has a real Claude Code login: `claude` on their `PATH` is the DEMO ONLY stand-in `demo/claude`, which
runs `tests/fake_claude.py` with the container's plan in `demo/plans/` (it prints recorded-style events; no model).

Run from this folder (Docker Desktop or Docker Engine with Compose):

```
docker compose up -d --build
python run_demo.py
```

Then open the status page of `alice`: http://127.0.0.1:8788/ (published to host loopback only; the page itself
binds the container's loopback, `forward.py` relays the same port and keeps the Host header), and its chat page at
the address `run_demo.py` prints last (http://127.0.0.1:8789/#k=...): a local answer, a prompt delegated to `hub`,
`bob` limited, a shared-knowledge search, all in one saved chat.

Look around (the installed copy lives in `/data/.local/share/peer-node/app`, the data in `/data/.peer-node`):

```
docker compose exec hub python -I -B /data/.local/share/peer-node/app/peernode.py status
docker compose exec bob cat /data/notes/peer-lessons.md
docker compose exec -T bob python -I -B /release/demo/load.py 2
docker compose logs hub
```

Stop and remove everything, keys and stores included:

```
docker compose down -v
```

Run `python run_demo.py` only once per `up` (registration refuses a name that was already issued); after
`down -v` it starts from nothing again.
