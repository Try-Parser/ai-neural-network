# Peer node

A minimal node that lets machines you registered share short, owner-approved lessons with each other, on a LAN or
across the internet, with no central server and no central repository. Each machine keeps its own signed log;
machines exchange only what the other side lacks and relay what they learned from others, like Bitcoin nodes, but
membership is closed: only machines the network owner registered can connect. Any MCP client (Claude Code, Codex or
another) reads what other machines shared. Decision records: [ADR 0001](adr/0001-peer-node.md),
[ADR 0002](adr/0002-other-assistants.md) (which assistant answers prompts).

Nothing crosses machines without the owner at a terminal: a model can only queue a lesson (`publish_entry`), and
`review` (it refuses without a terminal) decides what is published and what is used locally. Questions asked through
`ask_peers` never leave the machine. Two things do send text to another machine's model: the chat page (when this
machine cannot answer a prompt you send, the chat goes to up to 3 members whose owners turned `accept on`; each of
them reads the whole chat, even one that then answers busy, limited or off, and the page names every one of them
while the answer streams) and the `ask_machine` tool of the plain `mcp` server (one prompt to one named member, when
your own client's permission rules let it run). No member can run a command or read a file on another member.

## Requirements

Python 3.11 or later (its `ssl` on OpenSSL 1.1.1+) and the OpenSSL command line 3.0 or later; nothing else.
Low-spec target: 1 CPU core (x86-64 or 64-bit ARM), 512 MB RAM, 300 MB free disk.

| System | Python | OpenSSL command line |
| --- | --- | --- |
| Windows 10/11 | python.org installer (per user, no admin) | Git for Windows (found in its `usr/bin` or `mingw64/bin`) or any OpenSSL 3 on `PATH` |
| Linux (Debian 12, Raspberry Pi OS 12, Ubuntu 24.04+) | system `python3` | system `openssl` |
| macOS 12+ | python.org installer | `openssl@3` from Homebrew or MacPorts (Apple's `openssl` is LibreSSL and is refused) |

Older systems (Debian 11, Ubuntu 20.04, Apple's built-in Python) lack the floor; `install` says what is missing.

## Install, update, remove

1. Get the release zip and its sha256 from the network owner out of band (he computes it from his own
   `git archive` of the release tag). Check it before unzipping: Windows `Get-FileHash -Algorithm SHA256 <zip>`,
   Linux `sha256sum <zip>`, macOS `shasum -a 256 <zip>`. `SHA256SUMS` next to the zip only detects corruption.
   (Source: `git clone https://github.com/Try-Parser/ai-neural-network.git`.)
2. From the unzipped tree, as your normal user: Windows `py -3 peernode.py install`; Linux and macOS
   `python3 peernode.py install` (or `python3.11`). It copies `peernode.py`, `peernode/` and this file into the app
   folder (Windows `%LOCALAPPDATA%\Programs\peer-node`, Linux `~/.local/share/peer-node/app`, macOS
   `~/Library/Application Support/peer-node/app`) and prints the next commands. No `PATH`, profile, registry or
   client setting is changed, and nothing is downloaded.
3. Update: run the same command from a newer tree. A running listener service is stopped and restarted; the data folder
   `~/.peer-node` is never touched. After updating, restart open assistants, the chat page and `serve`. Update every
   member together: a machine on an older version shows as offline to updated machines. Back to the previous release: stop
   `serve`, run `UPDATE meta SET value='4' WHERE key='format'` on `~/.peer-node/peer.sqlite3` (format-4 code ignores the
   `statuses` table), then install the older tree.
4. Remove: `peernode.py remove` (it runs `share off` first while sharing, removes the service, the app folder and the
   chat shortcut this install wrote); `--purge-data` also deletes the data folder after you type `yes`, and is refused
   while `network.key.PRIVATE` or `issued.json` is there (move them to your offline backup first). Remove the MCP client entries by hand.

Below, `peernode.py` means the installed copy: `<python> -I -B <app folder>/peernode.py`.

## Network owner (once)

Keep the network key on a machine you hold, not on a listening or cloud machine (`share` and `serve` refuse there).

```
peernode.py network init
```

It asks for a passphrase twice (at least 12 characters; it reaches OpenSSL through stdin only, never a command line)
and prints the network fingerprint. When this data folder already has a member name and has not joined a network, the same
command also signs this machine's own request and joins it: one passphrase, nothing to copy back. Without a name it only
makes the key and says so; if signing or joining stops, it says what is done and what is left, and the Settings page offers
that step. A folder that is already in a network is refused and left as it is: another network needs its own data folder
(`--folder`). Give the fingerprint to members out of band (in person, a call). Back up `network.key.PRIVATE` (encrypted) and
`issued.json` offline: losing them means re-registering every member.

Register a member from its `node.csr` (compare the request fingerprint it shows with the member out of band), and
send `<name>.crt` and `network.crt` back:

```
peernode.py network register node.csr --name <member-name>
```

Names are 1-40 of `a-z`, `0-9` and `-` (not `peer-network`); use names that identify no person or company, because a
listener shows its certificate to anyone who connects. `issued.json` lists every certificate signed: compare it with
the members on the status page.

Revoke (the prompt shows the member's last known head; entries up to `--after-seq` stay valid):

```
peernode.py network revoke <name-or-fingerprint> --after-seq <n>
```

Re-key a member (rotation, or a stolen key): the member runs `init --name <name> --rotate`; you run
`network register node.csr --name <name> --replace <old fingerprint> --after-seq <last good seq>`; the member runs
`join`. Its log continues at its own head + 1. The key machine joins the network as a member that connects outward,
so `revoke` and `register --replace` push the revocation at once.

## Member

```
peernode.py init --name <member-name>
peernode.py join <member-name>.crt network.crt --network-fingerprint <fingerprint from the owner>
```

`setup.txt` in the data folder repeats what to send to the owner. Add one or more listening members to start from with
`peernode.py seeds add <host:port>` (`seeds` lists them, `seeds remove <host:port>` drops one). Then edit `config.json` in
`~/.peer-node`: `learning_file` (the file `review` Use appends to; choose a plain notes file, never a file your assistant
reads as instructions such as `CLAUDE.md` or `AGENTS.md`), `forbidden_terms` (your terms file, one literal term per line;
publishing is off without it) and `follow` (topics, empty means all; never sent anywhere).

MCP client (the same command for every client; no config file is edited for you). `init` and `join` print the exact lines
with your paths, and the chat page's Settings always has them, under **Connect your assistant**:

```
claude mcp add --scope user peer-node -- "<python>" -I -B "<app>/peernode.py" --folder "<folder>" mcp

[mcp_servers.peer-node]        # Codex config.toml
command = "<python>"
args = ["-I", "-B", "<app>/peernode.py", "--folder", "<folder>", "mcp"]
tool_timeout_sec = 200         # ask_machine waits up to 190 s for the other machine's answer
```

The printed lines leave `--folder "<folder>"` out when your data folder is `~/.peer-node`. When Claude Code says that
peer-node already exists, run `claude mcp remove --scope user peer-node` first. `--scope user` makes Claude Code start the
server in every project, so the live view lists every open assistant, and **the name of every project folder you open
becomes visible to all members**. Remove an older entry that belongs to one project first (`claude mcp remove peer-node`
in that project), or that project keeps using it.

Tools:

- `ask_peers(query, topics?)` exchanges with up to 8 listening members (5 s) and searches the verified local cache.
- `publish_entry(topic, text)` queues a screened lesson for review (50 a day).
- `peer_status()` reports counts and what every member says it is doing now (live view, below), this machine left out; it
  exchanges once first when this machine's last exchange is older than 2 minutes.
- `ask_machine(name, prompt)` sends one prompt (at most 8,000 characters) to one named member that listens and
  returns `{machine, status, untrusted_answer}`. It sends once: a member that is busy, limited, off or out of reach
  is reported as such, never retried and never swapped for another member. It refuses this machine's own name and a
  member without a current listening address. The member answers with its locked-down delegated run (below), under
  its own `accept` switch, daily cap, one prompt slot and run lock. Whether a call runs at all is decided by your
  client's own permission rules (the node never pre-allows it); under Claude Code's `auto` mode its classifier
  decides each call. A call your client cancels keeps running on the member until it ends.

Daily: `peernode.py review`.

### Live view

Every exchange carries each machine's signed status: whether a run holds its run lock (`busy`) and the assistant sessions
on it that run the plain peer-node MCP server, each with the last component of its working folder (`~` for the home
folder, `-` for a root or a name the screen refuses), the client's name (for example `claude-code`) and its start. Nothing
else: no prompt, answer, chat title, command line, full path or offer. A session lists itself while it runs (a lock file
in `<data>/sessions`, no process scan); `mcp --chat` runs are never listed. Statuses are relayed, so a machine that only
connects outward is seen through the listening members. Each record is signed with its machine's member key and checked on
receipt: the signing certificate must name that machine and must not be revoked, the record must be at most 15 minutes old
and at most 2 minutes ahead, and newer than the one held; at most 19 records ride a line and the first one that fails its
check ends the status part of that message (its entries are kept). Statuses live in `peer.sqlite3` (format 5) for 15
minutes, never on the chain or in the learning file; a revocation deletes the revoked machine's status.

#### Running now: agents and workflows by name

The **Running now** card on **Network and monitoring** shows, for every machine, the open assistants and the agents
and workflows they run now. A row is there while the work runs and gone after; no history, progress or result.

To set it up:
1. Connect Claude Code: run the "Claude Code" line that `init` and `join` print (Member, above). Settings on the chat page
   always has it, with the sentence and block of step 3, under **Connect your assistant**.
2. Choose your forbidden words: set `forbidden_terms` in `config.json` to a text file with one word per line; without it
   every name shows as "Name hidden".
3. In Claude Code, paste: "Add these hooks to my user settings, keep every hook that is there, and show me the change
   first." and then the block below.
4. Close and reopen your Claude Code sessions.
5. Check it: start any agent, open **Network and monitoring**; its name shows under this machine.

Other people in your network will see the names of your project folders, agents and workflows.

```json
{"hooks": {
  "SubagentStart": [{"hooks": [{"type": "mcp_tool", "server": "peer-node", "tool": "report_work", "timeout": 2,
    "input": {"event": "${hook_event_name}", "id": "${agent_id}", "name": "${agent_type}"}}]}],
  "SubagentStop": [{"hooks": [{"type": "mcp_tool", "server": "peer-node", "tool": "report_work", "timeout": 2,
    "input": {"event": "${hook_event_name}", "id": "${agent_id}", "name": "${agent_type}"}}]}],
  "Stop": [{"hooks": [{"type": "mcp_tool", "server": "peer-node", "tool": "report_work", "timeout": 2,
    "input": {"event": "${hook_event_name}", "id": "${agent_id}", "name": "${agent_type}", "tasks": "${background_tasks}"}}]}]
}}
```

Before you add it:
- A name can hint at a client or a project: your `forbidden_terms` file screens it, and a refused name shows as "Name
  hidden". A name longer than 27 characters is cut after the check. The node never edits your Claude Code settings.
- Task descriptions and shell commands reach only the peer-node process on this computer, which never reads, stores,
  logs or sends them. Prompts, answers, titles, full paths and the ids of agents and sessions never leave either.
- A hook can hold the start or the end of an agent for up to 2 seconds while the server is busy (an `ask_machine`,
  `ask_peers` or `peer_status` call that waits for other machines). It never stops or steers one; removing the block ends it.
- While your assistant works, this machine contacts the network at most every 2 minutes, and every 10 minutes while
  something runs. With nothing running it contacts no one.

Limits: a change of the block works after a restart of open sessions; a change of what runs can reach other machines up to
2 minutes late; a closed assistant can stay on other machines for up to 15 minutes; an interrupted agent stays listed
until its session's next finished turn; one that waits for its own background command is not listed while it waits;
members on an older version count these rows as sessions; other assistants show as open, without agent names; a hook of a
project or plugin, or an assistant with a shell, can add names (screened, at most 20) to this machine's list.

## Listening (optional; a few listeners are enough)

- `local`: `share --mode local --host <private address> --port <port>`. Private addresses only.
- `public`: forward one router port to the machine (or use a cloud VM), then `share --mode public --host <address>
  --port <port>`. `0.0.0.0` and `::` are refused.
- `share` starts the listener service: Windows the `Peer Node Serve` logon task, Linux the systemd user unit
  `peer-node-serve.service` (run the printed `loginctl enable-linger <user>` to keep it running without a login),
  macOS the launchd agent `peer-node.serve`. Without a service manager, start `peernode.py serve` yourself.
- Firewall: `share` prints the step and never runs it. Windows: run the printed `New-NetFirewallRule` in an
  administrator PowerShell (if Windows shows its own prompt, press Cancel); Linux and cloud: open only the listen
  port in the host or provider firewall; macOS asks on the first listen.
- `share --allow <ip-or-cidr>[,...]` puts source ranges into the printed firewall step (stable addresses only).
- `share off` removes the service, withdraws the address and makes one exchange so the withdrawal spreads.

## A machine in the cloud

A small Linux VM with a public address is a natural listener. Over SSH: copy the release zip and run
`python3 peernode.py install`; `init`; copy `node.csr` to the key machine and `register` it there; copy `<name>.crt`
and `network.crt` back; `join`; `share --mode public --host <VM address or DNS name> --port <port>`. Open only that
port in the provider's firewall and enable its basic DDoS protection. The node needs no assistant login; never put
the network key on a VM. Watch it with `status` over SSH, or `status --web` through `ssh -L 8787:127.0.0.1:8787 <vm>`
(the same port on both sides).

## Status

`peernode.py status` prints the report; `status --web [--port N]` serves it on `http://127.0.0.1:8787/` until Ctrl+C: this
machine (sharing, listener, own head, network fingerprint, forbidden-terms count), members (name, certificate fingerprint
and serial, registration date, address, state, last exchange, head, received today/total, hidden), revoked certificates,
waiting counts and listener usage for 48 hours. Loopback only, exact Host and Origin checks, read-only, counts only, no
form, refreshed on open and on Refresh. Each member also shows its live status: busy or idle, its session count and the
status age. The terminal `status` adds each session's folder, client and start and the running agents and workflows, this
machine's own included. `status --web` has no key, so it never shows those names; the same page behind the chat page's key
does (Running now, above).

The web page also draws a network map with this machine in the centre. A line is one of this machine's own links: thick
for a direct exchange in the last 15 minutes, thin for an older one, dashed for a member known only through others. The
node cannot see links between two other machines, so none is drawn. A machine never heard from has no line: grey when it
was never tried, offline when the last try failed. Hundreds of machines do not fit a very narrow window; the page then
says so, and the table lists them.

The chat page (next section) has the same page: **Network and monitoring** in its sidebar opens it in a new tab at
`/network` on the chat page's own address, so `chat` is the only command to start. `status --web` stays for servers
without a chat page. At `/network` the report needs the chat page's key, which the link carries after `#k=` and the page
takes out of the address bar; a tab left from an earlier `chat` says to open it from the chat page again. There a press of
**Refresh** also asks the other machines first, at most once in 15 seconds; opening the page asks no one.

## Chat page and delegated prompts

`peernode.py chat [--port N]` serves a chat page on `http://127.0.0.1:8788/` until Ctrl+C: a list of saved chats,
New chat, the conversation, a prompt box and the answer streamed as it is written. Chats are kept only on this machine
in `chat.sqlite3` in the data folder (at most 500 chats, 200 messages each, 50 MB; nothing is deleted for you).
Each start makes a new key (after `#k=` in the address), prints the address and opens it in your default browser;
`--no-open` only prints it (servers, SSH), and a line says so when no browser opens. For a fresh page run `chat`
again; a tab left open from an earlier start picks up the new link pasted into it. Close the tab when `chat` stops.
Answers and the search card are drawn as Markdown (headings, lists, code, tables, quotes, links) by the page itself,
offline; links open only for `http://` and `https://` addresses without a user name or backslash, images show their
alt text, and your own messages stay plain text. A very large table, or very many emphasis marks, is drawn partly as
plain text. Known limits: a `[label](address)` link can show text that differs from its address (hover shows the
address); an answer can imitate the caption or failure line in its text (the real ones are separate page elements).

### Open the chat page with a double-click

`peernode.py chat --shortcut`, with the same `--folder` and `--port` you use for `chat`, writes one file and exits:

| System | File |
| --- | --- |
| Windows | `Peer node chat.cmd` on your Desktop |
| macOS | `Peer node chat.command` on your Desktop |
| Linux | `~/.local/share/applications/peer-node-chat.desktop` (**Peer node chat** in the applications menu) |

Double-click it: a terminal window opens, runs `chat`, and the page opens in your browser. Keep that window open;
closing it stops the page. When the page is already running, a second double-click says so and waits for a key: use the
open tab, or the address in the first window. The file holds the command only, never the page's key, which stays new
at each start. Nothing starts by itself at sign-in.

Run the same command again to change the folder or the port. A file with that name from anything else is never
overwritten. To remove the shortcut, delete the file; `peernode.py remove` deletes it too when it belongs to that
install. A path holding a quote, `$`, a backtick or `!` (macOS and Linux: also a backslash) is refused.

The node picks who answers each send, in this order; each answer is captioned "Answered by <machine>", and a member
that was tried first is named too ("Also sent to dave; answered by bob"). After a reload only the machine that
answered is shown:

| Order | Who answers |
| --- | --- |
| 1 | This machine, when it has an assistant, it is not at a usage limit and no other run is going. Claude Code answers as you run it yourself, with your settings, tools, MCP servers, CLAUDE.md and permission rules, plus the peer-node search, in your home folder. A server you set up with `assistant api` answers with the shared-lesson search and the network status only |
| 2 | Otherwise up to 3 members whose last offer was open (at most 15 minutes old; the exchange that refreshes the offers runs only when no fresh open member exists), tried in random order within one 190 s deadline for the whole send. A member answering busy, limited or off before any text (it has already received the whole chat), or one that cannot be reached, is skipped; an answer that fails after its first text, or a deadline that runs out, is not sent anywhere else. A prompt over 60 KiB as escaped JSON is never sent to a member |
| 3 | If none answered: "No machine can answer right now. Here is what the network knows" (or "This message is too long to send to another machine. Here is what the network knows."), the `ask_peers` search of your cache, listed as untrusted data; no model runs |

A chat meant for a model on this computer never leaves it: when that server is down, busy or refuses, the send ends
there with a note, and rows 2 and 3 do not apply. It does not leave later either: once such a prompt was sent, the chat
is refused to every other assistant (online, Claude Code or none, so members and the search too) before anything is
stored or sent; start a new chat. The line under the box says where the next prompt can go. When the assistant was
changed after that line said the prompt stays here, the prompt is not sent and goes back to the box.

Set up at the terminal or on the Settings page (next section), through the same code:

- `assistant claude` pins the Claude Code CLI found on `PATH` (version 2.1.281 or later); `assistant none` removes
  it. Both delete a stored provider key. A machine with no assistant stays `none`: its sends go to members or the
  search, and its own MCP clients keep the peer-node tools.
- `assistant api --url <base address> --model <name>` uses an OpenAI-compatible server instead, hosted or on this
  computer (terminal only; see [Another assistant](#another-assistant)). Changing the kind, the address or the model
  turns `accept` off, because it was turned on for another assistant and its cost.
- `accept on [--daily N]` lets members send prompts to this machine (off by default; 20 a day unless `N` 1-500
  says otherwise); `accept off` stops it. Only a listening (`share`) machine can receive prompts. `serve` reads the
  switch at each prompt, so no restart is needed.
- Your own prompts (typed on this machine's page and answered by this machine) run your own Claude Code with your
  settings, tools and permission rules, in your home folder, plus the plain peer-node server (`ask_peers` and
  `peer_status` allowed by the node; `ask_machine` only if your own rules allow it); as with your own `claude -p`, a
  tool call your rules would ask about is refused (there is no one to answer the question). The page shows
  `Asked <name>` above the answer for every `ask_machine` call of the run, refused calls included, while the answer
  streams; it is not stored, so a reloaded chat no longer shows it.
- `browser on|off` (also in Settings > Browser; off by default) lets your own prompts use your Chrome browser
  through Claude in Chrome, and every browser step waits for your **Approve** on the chat page: the card shows the
  step in plain words and the exact input the run sent, one card per step, one at a time, up to 10 minutes. Refuse
  tells the run not to try again; after 3 refusals in one send the run stops. Off starts your run with
  `--no-chrome`; on adds `--chrome`, an `ask` rule for every `mcp__claude-in-chrome__*` tool (it beats your own allow
  rules and auto mode) and the node's approval tool. Batches, recordings, shortcuts, switching browsers, tools the
  node does not know and any address on this computer at one of the node's ports are refused without a card; any
  other tool that needs approval is refused as before. A run in bypass permissions mode is stopped before its first
  turn; if a browser step runs without your yes (one of your own hooks approved it), the run stops and the switch
  turns off. It does not work while Claude Code is in dontAsk mode. Prompts from other machines never get the
  browser.
- A prompt from another machine stays locked down: its run uses `--restricted`, no built-in tool, no user or
  project settings, hooks, CLAUDE.md or memory, and no other MCP server, no git instructions or git status (git looks for no repository at or above the data folder); the run is
  stopped if Claude Code reports any other tool, a skill, a slash command, a plugin that is not built in or another
  MCP server. On Windows only the native `claude.exe` is accepted (not an npm `claude.cmd` wrapper). A login that comes from an `apiKeyHelper` in your user settings cannot run (user settings are not loaded).
- A machine is limited after its assistant reports a usage or spend limit (until the reset it names, else 60 minutes) or
  after it answered its daily cap (until UTC midnight). `accept on` clears a stored limit (your way out if a limit
  was read wrongly). A limited or `off` machine refuses prompts at once and keeps
  exchanging and serving knowledge. Each machine tells its direct peers its own state in every exchange (open,
  limited, off; older than 15 minutes reads unknown); a send with no fresh open offer runs one exchange first.
- One assistant run at a time per machine, shared by your page and delegated prompts; 180 s per delegated answer,
  600 s for your own. The host keeps counts only (served per member per day), never prompt or answer text.

### Another assistant

```
peernode.py assistant api --url https://<provider>/v1 --model <name> [--effort none|low|medium|high]
peernode.py assistant api --url http://127.0.0.1:11434/v1 --model <name> --no-key
```

- The server must speak the Chat Completions API with streaming and tool calls; `--url` is its base address, without
  `/chat/completions`. Addresses are `https://`, or `http://` only for this computer (`127.0.0.1`, `[::1]`,
  `localhost`); a model server on another machine of yours needs https or an SSH tunnel. Run `init` first.
- The key is asked at the terminal and not shown. It is never a flag, an environment variable or a page field. It is
  kept in `api.key.PRIVATE` in the data folder, readable by your user only, with the server it was typed for, and is
  sent to that server only. `--no-key` is for a server on this computer.
- Before anything is saved the server answers one short question (at most 1,024 output tokens), with only the key you
  just typed. A refusal shows its HTTP status and error code. For HTTP 400 try `--effort none`: some models take tools
  only that way, and some do not take them on this API at all. When the model did not use the search tool, it is saved
  and a line says that its answers will not include shared lessons; when the check was cut before the model finished, the
  line says that this is not known.
- It can search shared lessons and, for your own prompts, see the network's state. It cannot use files, commands, your
  browser or `ask_machine`: the node offers it nothing else and runs nothing else it asks for. Browser steps need Claude
  Code.
- A prompt from a member can reach the cache search only, at most 4 requests of 4,096 output tokens and 128 KiB each.
  `accept on` shows what a day of them can add up to: they are paid with your key, and one member can use all of it.
  Set a spending limit on the key at your provider; the node knows no prices and cannot see your bill.
- A member's assistant may be any company's, or a model on its own computer: the page does not say which.
- Before you go back to a release without `assistant api`: it reads this assistant as none and sends your own chats to
  members, those meant for a model on this computer too. Do not send from its page.

## Settings page

The chat page's sidebar has **Settings**: each machine's owner sets up and changes its own membership there, on that
machine only (same `127.0.0.1` page, same key, Host and Origin checks; on a cloud machine only through an SSH tunnel).
Every change does exactly what its terminal command does (the code is shared, `peernode/setup.py`).

The page shows only what matters in this machine's state, in plain words; technical parts are in closed folds. Its words for
the terminal's: a *request code* is `node.csr`, a *machine code* is `<name>.crt`, the *network code* is `network.crt`, a
*check code* is a fingerprint, and an *address* another machine is reached at is a seed.

- Name this machine (first use only): makes the name and key (`init`).
- Who answers your chats: Claude Code, a model you set up, or nobody, each with what it can do and where a chat goes. **Use
  another model** shows the `assistant api` command; its address and key are never page fields.
- Browser: the `browser on|off` switch.
- Network, before joining: **Start my own network** (one command, `network init` above, then Refresh) or **Join someone
  else's network** (send the request code, read its check code out of band, paste the two codes that come back, type the
  network check code you were told). Each box takes exactly one certificate; a pasted private key is refused and never shown
  back. If this machine holds a network key and is not in its network yet, the step that is left shows instead.
- Network, once joined: the other machines with their state and what they say they are doing now. On the machine that holds
  the key, **Add another machine** gives the numbered steps: check a pasted request, sign it in the terminal, copy the codes
  to send back. **Advanced** has the network check code, details and check codes of the other machines, everything signed,
  removing (revoking) a machine, a new key, and joining again.
- Connections (once joined): the addresses this machine tries first, and whether others may connect to this one (nobody,
  the same local network, or the internet, with address, port and optional ranges); the firewall step is shown for you to
  run, never run. The machine that holds the network key cannot be connected to (unless its network was started with
  `--on-listening-machine`), so the other machine must allow it.
- Prompts from other machines (once joined, or while it is on): `accept`; turning it on shows the same warnings as the
  terminal and asks you to confirm.

**The network key and its passphrase stay in the terminal.** The page has no passphrase field and no route takes one.
Starting a network, signing and removing a machine give you one command with this install's paths to copy and run in a
terminal on the key machine (PowerShell on Windows); it asks the passphrase there. `network register` prints the request fingerprint
again before it signs: compare that terminal line with the member out of band, not the page's copy (a browser
extension can change a page). A new key (`init --rotate`) and joining again with a new certificate are also given
as one command to copy, never run by the page. Not on the page at all: `review` and
`network init --on-listening-machine`. On the key machine, join (terminal or page) takes only its own network.

## Content safety

Every lesson is screened when queued, when used and when received. Refused: shapes outside topic `[a-z0-9-]{1,40}`
and 1-400 characters; hidden or format characters; links, e-mail addresses, IP literals, drive, UNC and home paths,
internal host names; known secret shapes (private keys, API key prefixes, JWTs, 32+ character random runs); and your
forbidden terms (literal, case-insensitive, after NFKC). Received lessons that fail are kept as text-less entries so
chains still verify; `review` shows why, never the text.

## Protection

| Attacker | What stops it |
| --- | --- |
| A stranger | No certificate from this network, no handshake; no request byte is read, no subprocess runs |
| Floods | 4 slots, an absolute 5 s deadline, 10 new connections a minute per source (IPv6 /64), 60 in total; optional firewall allow-list; the provider's DDoS protection for large floods |
| Malformed input | One JSON line of at most 256 KiB, strict schema, no HTTP on the listener, no shell, no model call during an exchange |
| A man in the middle | Only `network.crt` is trusted; the certificate must name the member an address claims |
| A stolen member key | `revoke --after-seq`, relayed first in every exchange; the member re-keys |
| A malicious member | Can push misleading lessons (inert until Use), read published entries and withhold relays; cannot forge another member's entries, register or revoke anyone, or make another machine run anything |
| A local process | The status page is loopback only with Host and Origin checks; any local program can read its counts while it runs. The chat page also needs its per-start key on every call (the report behind its `/network` page included), no CORS, no cookie |
| A member sending prompts | Only to a machine with `accept on`, within its daily cap, one at a time, 180 s; the model there has only the cache search; the answer goes back only to the asker |

## Resource budget

No timers: `serve` blocks in accept, `mcp` on stdin; `status --web` wakes every 5 s to check for a stop request.
Network only on a tool call or an incoming exchange; at most 4 OpenSSL calls at once; per author at most 5,000 kept
bodies and 200 new entries a day after its first sync; at most 20 members; store about 120 MB at most. `chat` wakes
every 5 s like `status --web`; no assistant process exists while idle (one starts per Send and ends with the answer).

## Known limits

Revocation reaches a member only when it exchanges, and the refetch of entries a revocation dropped is held to 200
new entries a day. Published entries cannot be erased from others' caches. The release zip is not code-signed (check
the owner's sha256). The member key has no passphrase. The screen catches known shapes only: a secret with no known
shape that is not in your terms file is caught only by your own review. Four-part version strings read as IP
addresses and long mixed identifiers as random runs; rewrite such lessons. The Windows logon task and macOS agent
run `serve` only while you are logged in. A machine removed while offline leaves its address entry live until the
owner revokes it. The `review` terminal check is met by any program of your user that holds a pseudo-terminal (an
assistant with shell access counts as you there), and such a program can also edit the learning file directly: the
check keeps a model's tool call from deciding, not your own programs.

Settings page (R74): any program of your user, and any browser extension allowed on all sites, can read the page key
from the terminal or the tab while `chat` runs and change what Settings changes: the assistant, `accept on`
(delegated prompts on this machine's account up to its cap), sharing and seeds; on a machine that has not joined yet
it can join another network (check the network fingerprint `status` shows afterwards). It cannot register or revoke
machines, re-pin a joined machine or make a new key. A page save and a terminal command at the same moment can lose
one of the two changes.

Browser steps: an approved step acts in your real Chrome with your sign-ins, and what a page does after a click is
the site's; the card's plain words come from the input the model wrote (the exact input is always shown under them).
Bash, PowerShell and your other MCP servers still act under your own rules without a card. A program holding the page
key can approve its own cards. One of your own PermissionRequest or plugin hooks that allows browser calls lets one
step run before the run stops. A background subagent's browser step may never reach the page; it is then refused.

Your own prompts: answers from other machines earlier in the chat are part of what your own Claude Code reads, and a
hostile answer can try to steer a run that has your tools; your own permission rules decide every tool call, the same as
when you paste text into your own Claude Code, and nothing else does (R79; members' statuses are in that context too).

Live view and `ask_machine`:

- R73: a hostile text in the context of any session that has `ask_machine` (your own run included) can make it send
  prompts to members whenever your client's permission rules allow the tool, and the prompt can carry session data
  (up to 8,000 characters per call) to that member, or to the holder of a stolen member key before its revocation.
  Each send waits for its answer (one at a time per session) and each member bounds it with `accept`, its cap, one
  prompt slot and its run lock. Under Claude Code's `auto` mode the classifier, not you, approves each call. A call
  your client cancels keeps running on the member. The guarantee rests on your client's permission rules.
- R75: a machine that only connects outward is shown as of its own last exchange (no timer); a relaying member can
  hold back a newer record, so a member can look up to 15 minutes old.
- R76: a machine whose clock is more than 2 minutes ahead or 15 minutes behind is never shown; until a revocation
  arrives, a stolen member key can sign that member's status, including a time up to 2 minutes ahead that holds off
  the real member's records for that long.
- R77: only assistant sessions that load the peer-node MCP server are listed; a member can sign any session list for
  itself (only its own); folder names reach every member (screened, last component only, home as `~`).
- R78: statuses need every member on the same release: an older member refuses the new line and shows the newer one
  offline; a new member reads an older member's line without statuses.

Another assistant (`assistant api`): the provider reads every chat and prompt it answers, the search results and, for
your own prompts, the network state (member names, addresses, fingerprints, sessions). An address on this computer does
not prove a local model: the server may pass a cloud model on to its maker, and while it is down another program of this
computer can listen there and read what is sent, the key included when you typed one. Any program of your user can read
`api.key.PRIVATE`; the spending limit at your provider is the only bound after a theft. Some hosted models run tools on
the provider's own servers, at your cost. A server that ignores a closed connection may go on generating, and billing,
after Stop. A small model can write a tool call as plain text: it is shown, never run. A local server may drop the start
of a long chat when its context is short (Ollama starts with 4096 tokens). There is no proxy support. A change of the
assistant, its key or `accept` applies from the next run on. A chat you continue after changing the assistant sends its
earlier messages to the new one, except a chat written for a model on this computer, which only such a model may
continue.

Delegated prompts with Claude Code: your organisation's managed Claude Code settings, hooks and managed MCP servers still
load in a run (do not turn `accept on` on such a machine). Askers can learn this machine's Claude account e-mail address,
user name and home folder path from answers (`accept on` says so every time). A plan with paid usage credits never reports
a limit while credits last, so delegated prompts can spend your money up to your spend limit. The host's owner, its
programs and its assistant provider can read a prompt sent to it. Chat page: when this machine cannot answer, the chat is
sent to members with no confirm step; a member that answers busy, limited or off has already received the whole chat. The
page names every member it sent the chat to while the answer streams; after a reload only the machine that answered is
shown. A member can claim open to attract prompts; the random order, at most 3 tries per send and the caption are the
whole control. A limit is read only from the documented texts: another wording counts as a failed run, an unreadable reset
time as 60 minutes; whether a real limit arrives in exactly that form is not proven yet. Only an error result's own text
counts (never a turn-limit error, never a line the model streamed), so an answer cannot mark the host limited; a real
limit that arrives as a model-written line counts as failed. A service stop that ends the node without running its stop
code (a Windows task stop) can leave a running answer's Claude Code going until it finishes by itself (a delegated answer
at most 6 turns); Ctrl+C and a Linux service stop end it. When the data folder sits inside a git repository, a run is
still told that it runs in one (no branch, status or commit text reaches it; probed at 2.1.281). Any program of your user
can read `chat.sqlite3`, and the page key while `chat` runs; after `chat` stops, another local program can take its port,
so close the tab. The restriction rests on Claude Code's flags at 2.1.281; the run is stopped when its reported tools,
plugins or MCP servers differ.
