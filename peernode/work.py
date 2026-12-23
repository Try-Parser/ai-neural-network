"""What an assistant session runs now: agents and workflows, by name (section 19.5).

Claude Code's own hooks call the unlisted `report_work` tool of the plain `mcp` server; this module keeps the list in
that process's memory, keyed by the ids the hooks send. Only `{client, since}` rows leave it: `client` is `agent.<name>`
or `workflow.<name>`, screened as a whole and only then cut. Ids are never written; descriptions, commands and any other
field of a hook's list are never read.
"""
import json
import re
import threading
import time

KINDS = {'subagent': ('agent', 'agent_type'), 'workflow': ('workflow', 'name')}   # Hook type -> kind, its name field.
ROW = re.compile(r'(agent|workflow)\.([A-Za-z0-9._-]*)')
NAME = re.compile(r'[A-Za-z0-9._-]+')
MAX_NAME, MAX_WORK, MAX_ID = 27, 20, 200
MAX_KEPT = 200   # Items in memory: more than are sent, so one that still runs comes back when newer ones end.
AGAIN = 600   # While something runs, the status goes out again every 10 minutes, inside the 15 it is shown for.


def label(name, screen):
    """The name as members see it: `:` (plugin agents) as `.`, `-` when it is empty, has another character or the own
    screen refuses it, whole; only a name that passes is cut."""
    if not isinstance(name, str) or not name:
        return '-'
    shown = name.replace(':', '.')
    if not NAME.fullmatch(shown) or any(screen.reason('status', text) is not None for text in (name, shown)):
        return '-'
    return shown[:MAX_NAME]


def split(rows):
    """(assistant sessions, work) of a status's rows; a work item is {kind, name, folder, since}."""
    sessions, work = [], []
    for row in rows:
        found = ROW.fullmatch(row['client'])
        if found is None:
            sessions.append(row)
        else:
            work.append({'kind': found[1], 'name': found[2] or '-', 'folder': row['folder'], 'since': row['since']})
    return sessions, work


def _listed(tasks):
    """[(id, kind, name)] of the running agents and workflows in a Stop list; None when it cannot be read."""
    try:
        items = json.loads(tasks) if isinstance(tasks, str) else None
    except (ValueError, RecursionError):
        return None
    if not isinstance(items, list):
        return None
    return [(item['id'], *(KINDS[item['type']][0], item.get(KINDS[item['type']][1]))) for item in items
            if isinstance(item, dict) and _id(item.get('id')) and isinstance(item.get('type'), str)
            and item['type'] in KINDS and item.get('status') == 'running']


def _id(value):
    return isinstance(value, str) and 0 < len(value) <= MAX_ID


class Work:
    """The running agents and workflows of one session."""

    def __init__(self, screen, clock=time.time):
        self.screen, self.clock, self.items = screen, clock, {}   # id -> (kind, screened name, since)

    def _add(self, key, kind, name):
        if key not in self.items:   # A resumed agent starts again under its id: one row, its first start.
            self.items[key] = (kind, label(name, self.screen), int(self.clock()))

    def take(self, event, key, name, tasks=None):
        """Apply one hook call; anything unknown or unreadable changes nothing."""
        if event == 'SubagentStart' and _id(key) and isinstance(name, str) and name:
            self._add(key, 'agent', name)   # Claude Code's internal agents have no type: never shown.
        elif event == 'SubagentStop' and _id(key):
            self.items.pop(key, None)
        elif event == 'Stop':
            self._settle(_listed(tasks))
        for key in list(self.items)[:-MAX_KEPT]:
            del self.items[key]

    def _settle(self, listed):
        """The list at Stop is the truth, except for agents while a workflow runs: a workflow's own agents are never
        listed, so they wait for their own SubagentStop."""
        if listed is None:
            return
        named = {key for key, _, _ in listed}
        agents_too = all(kind != 'workflow' for _, kind, _ in listed)
        for key, (kind, _, _) in list(self.items.items()):
            if key not in named and (kind == 'workflow' or agents_too):
                del self.items[key]
        for key, kind, name in listed:
            self._add(key, kind, name)

    def rows(self):
        """The newest 20."""
        return [{'client': '%s.%s' % (kind, name), 'since': since}
                for kind, name, since in list(self.items.values())[-MAX_WORK:]]


class Sender:
    """Sends this machine's status after a hook call, on one daemon thread that ends once nothing runs.

    `claim()` returns 0 when this process may exchange now, else the seconds until it may ask again; `exchange()` makes
    the exchange; `running()` says whether the session still has work."""

    def __init__(self, claim, exchange, running, again=AGAIN):
        self.claim, self.exchange, self.running, self.again = claim, exchange, running, again
        self.guard, self.changed, self.ended, self.thread = threading.Lock(), threading.Event(), threading.Event(), None

    def mark(self):
        with self.guard:
            self.changed.set()
            if self.thread is None and not self.ended.is_set():
                self.thread = threading.Thread(target=self._run, daemon=True)
                self.thread.start()

    def close(self):
        self.ended.set()
        self.changed.set()

    def _run(self):
        try:
            while not self.ended.is_set():
                left = self.claim()
                if left > 0:
                    self.ended.wait(left)   # Calls made meanwhile go with the same exchange.
                    continue
                self.changed.clear()
                if self.ended.is_set():   # Closed during the claim: clear() may have taken away its wake-up.
                    return
                try:
                    self.exchange()
                except Exception:   # One failed exchange: the next one is made as if it had worked.
                    pass
                if self.running():
                    self.changed.wait(self.again)
                    continue
                with self.guard:
                    if not self.changed.is_set():
                        self.thread = None
                        return
        except Exception:   # The store cannot be read now: the next hook call starts again.
            with self.guard:
                self.thread = None
