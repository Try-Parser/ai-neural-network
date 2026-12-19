# 0001: Registered machines share owner-approved learning as signed logs over mutual TLS

Status: Accepted
Decision date: 2026-12-19

## Context

Machines that each run an AI assistant learn lessons separately. The owner wants them to share learning like a
distributed brain instead of pulling one central repository; any MCP client must be able to use it, not only one
model; it must work on a LAN and across the internet like Bitcoin nodes; only registered machines may connect; and
it must stay minimal enough for a low-spec computer.

## Decision

- A standalone project: `peernode.py` with the package `peernode/`, Python standard library plus the OpenSSL command
  line, nothing else; installed per user by `peernode.py install`, with no installer, bundled runtime or downloads.
- Membership is closed and registered once: an owner-held, passphrase-encrypted network key (a one-level CA named
  `peer-network`) signs each machine's certificate. Every connection, both directions, is mutual TLS 1.3 trusting
  only the pinned `network.crt`; strangers get a refused handshake and no request byte is read.
- Each machine keeps an append-only, hash-chained log of its own entries (`lesson`, `address`) signed with its key.
  Exchanges move only entries above what the other side has; the network chain (revocations signed by the network
  key) is always applied first. Members relay others' entries, so a few listeners reach everyone.
- Revocation is a relayed entry with `after_seq`: a revoked certificate stays valid for its entries up to that seq.
  A member's own log never rewinds; after re-keying it continues at its own head + 1.
- Nothing crosses machines without the owner at a terminal: `publish_entry` only queues (screened by the node's own
  screen and the owner's forbidden-terms file), and `review` (which refuses without a TTY) publishes or uses
  entries. Received lessons are screened again; failing ones are kept as text-less entries. Questions never leave
  the machine.
- `mcp` is a stdio MCP server with three tools (`ask_peers`, `publish_entry`, `peer_status`) and no listener.
- `status --web` serves a read-only page on 127.0.0.1 only while the owner runs it: counts and identities, no token,
  no form, no lesson text.
- `share` starts a per-user listener service (Windows logon task, systemd user unit, launchd agent) and prints the
  firewall step; the node never runs a firewall command.
- Bounded resources: no timers, 4 slots, one absolute 5 s deadline, 10 new connections a minute per source and 60 in
  total, 5,000 bodies and 200 new entries a day per author, at most 20 members.

## Alternatives considered

- A central repository or relay server: rejected by the owner (pulling everything, one point to attack).
- Pairwise peering: n squared pairings; one registration per machine is the least machinery for "any registered
  machine connects to any other".
- Consensus, a DHT, mDNS, UPnP, hole punching, revocation lists or OCSP, a third-party crypto library or MCP SDK:
  not built; revocation rides the log, discovery rides signed address entries and a seed list.
- A web form for setup or registration: rejected; passphrases and logins stay in the terminal.
- An installer package (MSI, pkg, deb) or bundled Python: rejected; one pure-Python tree for every OS.

## Consequences

- A registered member can read every published entry and push misleading lessons; they stay inert until the
  owner's Use. Revocation spreads only as fast as members exchange.
- Losing the network key or its passphrase means re-registering every member.
- The own screen recognises known shapes and the owner's literal terms only; the owner's review is the last check.

## Verification

`tests/` covers registration, strict certificate checks, caps, revocation by seq, rotation after theft, the sender
rule, deadlines and limits, discovery, the screen, the status page, the service files, install and remove, and a
standalone guard (standard library only, top-level imports). `demo/` runs four installed nodes in Docker.

## Revisit when

A network needs more than 20 members, a second CA level, or automatic registration.
