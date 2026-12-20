"""Receive check per author: one signature on the batch head, then sha256 links back to the cached head.

Only authenticated entries count toward a fork; caps (5,000 bodies, 200 new per author per day after the first day,
40 network entries) and the revocation rule by seq are applied here. Lessons are screened again; failing ones are
stored hidden.
"""
import time

from . import store
from .crypto import NETWORK, PeerError, cert_fingerprint
from .exchange import MAX_NETWORK, canonical, pem_fingerprint_ok


def known_key(app, author, fp, certs, budget=None):
    """The public key of a certificate valid for this author, or None. A new certificate is checked once. budget
    (the entries part of one message): at most MAX_NETWORK new certificates are checked, none after the first one
    that fails."""
    row = store.cert(app.db, fp)
    if row is not None:
        return row['pubkey'] if row['name'] == author else None
    pem = certs.get(fp)
    if not pem or not pem_fingerprint_ok(fp, pem):
        return None
    if budget is not None:
        if budget['stopped'] or budget['left'] <= 0:
            return None
        budget['left'] -= 1
    try:
        fields = app.tool.check_cert(app.network_pem, pem)
        if fields['name'] != author:
            if budget is not None:
                budget['stopped'] = True
            return None
        revoked = store.revoked(app.db)
        others = [r['fp'] for r in app.db.execute('SELECT fp FROM certs WHERE name=? AND fp<>?', (author, fp))]
        if fp not in revoked and any(other not in revoked for other in others):
            return None   # A second certificate for a known name waits for the revoke of the first.
        key = app.tool.public_key(pem)
    except PeerError:
        if budget is not None:
            budget['stopped'] = True   # A failing new certificate ends the new-certificate checks of the message.
        return None
    store.save_cert(app.db, fp, fields, pem, key, app.clock())
    return key


def _fork_or_new(app, author, items):
    """(fresh items, common, refused, top) against the cached head; a gap above the head yields nothing.

    Only a full entry linked to the signed head through full entries is fork evidence: a stub's prev is not covered
    by any signature, so a stub (or anything below one) that disagrees with the cache refuses the batch instead.
    common is None when no fork is shown. It is the exact last shared seq only when the batch itself carries an entry
    at or below the head that disagrees with the cache; when only the first fresh entry's prev misses the head (the
    normal case, since exchanges send entries above the receiver's head) the split depth is unknown and common is 0,
    so a reset drops every cached entry of the author and the refetch starts from seq 1."""
    top, top_hash = store.head(app.db, author)
    last_stub = max((index for index, item in enumerate(items) if item[4] is None), default=-1)
    fresh, common, refused = [], None, False
    for index, item in enumerate(items):
        if item[1] <= top:
            row = app.db.execute('SELECT hash FROM entries WHERE author=? AND seq=?', (author, item[1])).fetchone()
            if row is not None and row['hash'] != item[2]:
                if index > last_stub:
                    common = item[1] - 1 if common is None else min(common, item[1] - 1)
                else:
                    refused = True
        else:
            fresh.append((index, item))
    if fresh and fresh[0][1][1] == top + 1 and fresh[0][1][3] != top_hash:
        if fresh[0][0] > last_stub:
            if common is None:
                common = 0   # Only the link misses: the split may be anywhere at or below the head.
        else:
            refused = True
    fresh = [item for _, item in fresh]
    if fresh and fresh[0][1] != top + 1:
        fresh = []
    return fresh, common, refused, top


def _screened(app, entry):
    """(body, hidden, reason): a lesson failing the screen is stored hidden with the rule's name, never its text."""
    if entry is None:
        return None, True, None   # A text-less stub from a relay.
    body = {key: value for key, value in entry.items() if key not in ('v', 'node', 'seq', 'prev', 'kind')}
    if entry['kind'] != 'lesson':
        return body, False, None
    reason = 'no screen' if app.screen is None else app.screen.reason(entry['topic'], entry['text'])
    if reason is None and app.screen.clean(entry['topic'], entry['text']) != entry['text']:
        reason = 'whitespace'
    if reason is not None:
        return None, True, reason   # Stored hidden: the chain is accepted, the text is not kept.
    return body, False, None


def accept_batch(app, author, items, certs, budget=None):
    """Store one author's verified batch; returns how many entries were stored."""
    for earlier, later in zip(items, items[1:]):
        if later[1] != earlier[1] + 1 or later[3] != earlier[2]:
            return 0
    db, now = app.db, app.clock()
    with store.transaction(db):
        fresh, common, refused, top = _fork_or_new(app, author, items)
        forked = common is not None
        if refused or (not fresh and not forked):
            return 0
        head = items[-1]
        if head[4] is None or head[5] is None:
            return 0
        if author == NETWORK:
            key, fp = app.network_key(), app.network_fp
        else:
            fp = head[6]
            key = known_key(app, author, fp, certs, budget)
            after = store.revoked(db).get(fp)
            if key is None or (after is not None and head[1] > after):
                return 0
        if not app.tool.verify(key, canonical(head[4]), head[5]):
            return 0
        if forked:
            store.mark_forked(db, author, common)
            return 0
        if author == NETWORK:
            if top + len(fresh) > MAX_NETWORK:
                return 0
        elif store.new_today(db, author, now) + len(fresh) > store.daily_limit(db, author, now):
            store.set_state(db, author, 'flooding')
            return 0
        for item in fresh:
            body, hidden, reason = _screened(app, item[4])
            kind = item[4]['kind'] if item[4] is not None else 'stub'
            # Other signatures are kept unverified for relaying; whoever relies on one verifies it first.
            store.insert(db, author, item[1], item[2], item[3], kind, body, item[5], item[6] or fp, fp, hidden, now,
                         reason)
            if author == NETWORK:
                store.apply_revocation(db, item[4]['fingerprint'], item[4]['after_seq'], now, app.own)
        if author != NETWORK:
            store.count_new(db, author, len(fresh), now)
            store.cap_bodies(db, author)
        return len(fresh)


class Applier:
    """Applies one received message: network chain first, then the caller or callee check, then member entries."""

    def __init__(self, db, tool, network_pem, own_name, screen=None, clock=time.time):
        self.db, self.tool, self.network_pem, self.own = db, tool, network_pem, own_name
        self.screen, self.clock = screen, clock
        self.network_fp = cert_fingerprint(network_pem)
        self._network_key = None

    def network_key(self):
        if self._network_key is None:
            self._network_key = self.tool.public_key(self.network_pem)
        return self._network_key

    def groups(self, entries):
        result = {}
        for item in entries:
            result.setdefault(item[0], []).append(item)
        for author in result:
            result[author].sort(key=lambda item: item[1])
        return result

    def apply_network(self, items):
        if items:
            accept_batch(self, NETWORK, items, {})

    def apply_members(self, groups, certs, sender=None):
        stored, budget = 0, {'left': MAX_NETWORK, 'stopped': False}
        for author, items in groups.items():
            if author in (NETWORK, self.own):
                continue
            if sender is not None and author != sender:
                continue   # A pushed member entry must come from the TLS-authenticated caller.
            stored += accept_batch(self, author, items, certs, budget)
        return stored
