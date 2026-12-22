# 0002: A machine's assistant is Claude Code or one OpenAI-compatible server, with the tool loop in the node

Status: Accepted
Decision date: 2026-12-22

## Context

A prompt typed on a machine's chat page, and a prompt a member sends to it, could be answered by Claude Code only. The
owner wants other providers, hosted or on his own computer, with the same rule for members as before: nobody makes this
machine run a command or read a file. A command-line assistant can only promise that through its own flags.

## Decision

- A machine's assistant is Claude Code, one server that speaks the OpenAI-compatible Chat Completions API with
  streaming and tool calls, or none. One provider per machine answers both its owner's and its members' prompts.
- For such a server the node runs the tool loop itself. The model is offered functions, never programs: a member's
  prompt can reach the search of the local cache and nothing else, an own prompt also `peer_status`. A function name
  the model invents reaches nothing.
- The server and the key are chosen in the terminal only. The key is typed at a prompt, kept in its own owner-only file
  with the origin it was typed for, and sent to that origin only, over verified TLS or to this computer.
- A chat meant for a model on this computer never goes to a member or the search when that model fails, and never to
  another assistant chosen later: the chat is marked in the store and its next prompt is refused.
- `accept` is a consent to one assistant and its cost: another kind, address or model turns it off.
- States (limited, busy, off) are read from the HTTP status, headers and error object, never from answer text.

## Alternatives considered

- The Responses API: recommended by one vendor, but fewer providers serve it; both together are two wire formats.
- One command-line assistant per vendor: more code, and the lockdown of members' prompts would rest on each program's
  flags.
- No tools, the node pasting search results into the prompt: a weak search.
- The key as a flag, an environment variable or a page field: visible in the process list, inherited by child
  processes, or open to whoever controls the page.

## Consequences

- Models that take tools only through another API cannot use the search; some need `--effort none`.
- An own prompt answered by such a server has no files, commands or browser.
- Members' prompts cost the host's money or computing time; the node bounds the requests and shows no bill.
- An older release reads such an assistant as none and sends own chats to members.

## Verification

`tests/` plays the documented stream shapes from a server on the same computer: the lockdown, the states, Stop, the key
and its origin, the set-up check, the order of the writes and the cost warnings.

## Revisit when

A provider in use drops Chat Completions, or a third connector appears.
