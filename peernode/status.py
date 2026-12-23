"""The read-only status report shared by `status`, `status --web` and the peer_status tool.

Counts, identities and what each machine says it is doing: never lesson text, prompt or answer text, keys, passphrases or
stranger addresses; the store is opened read-only. Live statuses (section 19) come in three forms: `detail` (terminal and
the pages behind the chat page's key: busy, every session's folder, client and start, every running agent and workflow
by name, age; this machine's own under `here`), `counts` (`status --web`, which has no key: busy, session count and age
only) and None (peer_status, which returns the statuses inside untrusted_peer_data instead).
"""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import time

from . import identity, lock, providers, sessions, statuses, store, work
from .assistant import RUN_LOCK
from .crypto import NETWORK
from .exchange import MAX_SESSIONS
from .screen import load_terms


def _read_config(folder):
    try:
        return json.loads((Path(folder) / 'config.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None


def _joined(folder, config):
    return bool(config.get('name')) and (folder / identity.NODE_CRT).is_file()


def reach(folder, config):
    """Which other machines a chat could go to: none (this machine is in no network), alone (in one, no other member
    known yet), members, or unknown (the store cannot be read)."""
    folder = Path(folder)
    if not _joined(folder, config):
        return 'none'
    try:
        with closing(sqlite3.connect((folder / 'peer.sqlite3').resolve().as_uri() + '?mode=ro', uri=True, timeout=0.2)) as db:
            known = db.execute('SELECT 1 FROM certs WHERE name<>? AND fp NOT IN (SELECT fp FROM revocations) LIMIT 1',
                               (config['name'],)).fetchone()
    except sqlite3.Error:
        return 'unknown'
    return 'members' if known else 'alone'


def _pid_alive(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == 'nt':
        return True   # Windows has no signal-0 probe in the standard library; the state row decides.
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _term_count(config):
    terms = load_terms(config.get('forbidden_terms'))
    return None if terms is None else len(terms)


def _state(row, author, revoked_names, peer):
    if author in revoked_names:
        return 'revoked'
    if row is not None and row['state'] in ('forked', 'flooding'):
        return row['state']
    if peer is not None and peer['failures'] and (peer['last_try'] or 0) > (peer['last_ok'] or 0):
        return 'offline'
    return 'ok'


def _prompts(db, config, now):
    """Assistant kind (`damaged` when its stored entry fails its check), the accept switch, the own offer and prompts
    served today (format 4 stores only)."""
    accept = config.get('accept') or {}
    part = {'assistant': 'damaged' if providers.damaged(config) else providers.kind(config),
            'accept': bool(accept.get('on')), 'dailyCap': int(accept.get('daily', 20)),
            'offer': {'state': 'off', 'until': 0}, 'servedToday': 0, 'servedByMember': {}}
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='prompt_usage'").fetchone():
        return part, {}
    served = store.served_today(db, now)
    part.update(offer=store.own_offer(db, config, now), servedToday=sum(served.values()), servedByMember=served)
    return part, store.offers(db, now)


def _live(status, live, now):
    if live is None:
        return {}
    if status is None:
        return {'live': None}
    return {'live': _doing(status['busy'], status['sessions'], max(0, int(now) - status['at']), live)}


def _doing(busy, rows, age, live):
    """Sessions are counted without the agent and workflow rows; `full` says the list may have been cut."""
    open_now, running = work.split(rows)
    part = {'busy': busy, 'sessionCount': len(open_now), 'age': age}
    if live == 'detail':
        part.update(sessions=open_now, work=running, full=len(rows) >= MAX_SESSIONS)
    return part


def _here(folder, now, live):
    """What runs on this machine, in a network or not; names, so only in the detailed report."""
    if live != 'detail':
        return {}
    return {'here': _doing(lock.is_held(folder / RUN_LOCK), sessions.listed(folder, now), 0, live)}


def report(folder, now=None, live='counts'):
    now = time.time() if now is None else now
    folder = Path(folder)
    config = _read_config(folder)
    path = folder / 'peer.sqlite3'
    if config is None or not path.is_file():
        joined = (folder / identity.NODE_CRT).is_file()   # In a network, but its state cannot be read: never "not joined".
        return {'configured': False, **({'joined': True} if joined else {}), **_here(folder, now, live)}
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=0.2)) as db:
        db.row_factory = sqlite3.Row
        return {**_report(db, folder, config, now, live), **_here(folder, now, live)}


def _report(db, folder, config, now, live='counts'):
    name, share = config.get('name'), config.get('share') or {}
    heads = {row['author']: row['seq'] for row in db.execute('SELECT author, MAX(seq) AS seq FROM entries GROUP BY author')}
    revocations = {row['fp']: row['after_seq'] for row in db.execute('SELECT fp, after_seq FROM revocations')}
    certs = db.execute('SELECT fp, name, serial, not_before FROM certs ORDER BY name, not_before').fetchall()
    revoked_names = {row['name'] for row in certs if row['fp'] in revocations
                     and not any(other['name'] == row['name'] and other['fp'] not in revocations for other in certs)}
    authors = {row['author']: row for row in db.execute('SELECT * FROM authors')}
    peers = {row['name']: row for row in db.execute('SELECT * FROM peers')}
    addresses = {}
    for row in db.execute("SELECT author, body FROM entries WHERE kind='address' ORDER BY author, seq"):
        addresses[row['author']] = json.loads(row['body']) if row['body'] else None
    hidden = {row['author']: row['n'] for row in db.execute(
        'SELECT author, COUNT(*) AS n FROM entries WHERE hidden=1 GROUP BY author')}
    prompts, offers = _prompts(db, config, now)
    held = statuses.held(db, now)
    members = []
    for cert in certs:
        if cert['name'] == name:
            continue
        author = authors.get(cert['name'])
        address = addresses.get(cert['name']) or {}
        peer = peers.get(cert['name'])
        members.append({
            'name': cert['name'], 'fingerprint': cert['fp'], 'serial': cert['serial'],
            'registered': cert['not_before'], 'certificateRevoked': cert['fp'] in revocations,
            'address': '%s:%s' % (address['host'], address['port']) if address.get('mode') in ('local', 'public') else '',
            'mode': address.get('mode') or '',
            'state': _state(author, cert['name'], revoked_names, peer),
            'lastExchange': (peer['last_ok'] if peer else None) or (author['last_exchange'] if author else None),
            'lastDirect': peer['last_ok'] if peer else None,   # Only this node's own exchanges; lastExchange mixes in relays.
            'head': heads.get(cert['name'], 0),
            'receivedToday': author['today'] if author and author['day'] == time.strftime('%Y-%m-%d', time.gmtime(now)) else 0,
            'receivedTotal': author['total'] if author else 0,
            'hidden': hidden.get(cert['name'], 0),
            'offer': offers.get(cert['name'], {'state': 'unknown', 'until': 0}),
            **_live(held.get(cert['name']), live, now)})
    serve = db.execute('SELECT * FROM serve_state WHERE id=1').fetchone()
    first_hour = int(now // 3600) - 47
    hourly = [{'hour': row['hour'] * 3600, 'accepted': row['accepted'], 'refused': row['refused']}
              for row in db.execute('SELECT * FROM usage WHERE hour>=? ORDER BY hour', (first_hour,))]
    undecided = db.execute(
        "SELECT COUNT(*) FROM entries WHERE kind='lesson' AND hidden=0 AND author<>? AND hash NOT IN "
        "(SELECT hash FROM decisions)", (name or '',)).fetchone()[0]
    return {
        'configured': True,
        'machine': {'name': name, 'joined': _joined(folder, config), 'sharing': bool(share),
                    'mode': share.get('mode', ''), 'listen': '%s:%s' % (share['host'], share['port']) if share else '',
                    'serveRunning': bool(serve and serve['stopped'] is None and _pid_alive(serve['pid'])),
                    'ownHead': heads.get(name, 0) if name else 0,
                    'networkFingerprint': config.get('network_fingerprint', ''),
                    'forbiddenTerms': _term_count(config), **prompts},
        'members': members,
        'revoked': [{'fingerprint': fp, 'afterSeq': after} for fp, after in sorted(revocations.items())],
        'networkChainHead': heads.get(NETWORK, 0),
        'waiting': {'outgoing': db.execute("SELECT COUNT(*) FROM outgoing WHERE state='waiting'").fetchone()[0],
                    'incoming': undecided},
        'hourly': hourly,
        'serve': None if serve is None else {'started': serve['started'], 'written': serve['written'],
                                             'stopped': serve['stopped'], 'connections': serve['connections'],
                                             'peakSlots': serve['peak_slots']},
    }


def as_text(report):
    """The report as plain terminal text (the default of `status`)."""
    if not report.get('configured'):
        return ('This machine is in a network, but its config.json or peer.sqlite3 is missing or cannot be read.'
                if report.get('joined') else 'No peer node here yet: run init.')
    machine, waiting = report['machine'], report['waiting']
    terms = machine['forbiddenTerms']
    lines = ['Machine %s  sharing: %s  listener: %s' % (machine['name'] or 'not joined', (machine['mode'] + ' at '
             + machine['listen']) if machine['sharing'] else 'no', 'running' if machine['serveRunning'] else 'stopped'),
             'Own head %d  network chain head %d  forbidden terms: %s' % (machine['ownHead'], report['networkChainHead'],
                                                                      'not set' if terms is None else '%d terms' % terms),
             *(['Now: ' + _live_text(report['here'])] if 'here' in report else []),
             'Network fingerprint %s' % (machine['networkFingerprint'] or 'unknown'),
             'Waiting for review: %d incoming, %d outgoing' % (waiting['incoming'], waiting['outgoing']),
             'Assistant %s  accept prompts: %s (daily cap %d)  offer: %s  served today: %d' % (
                 'damaged (run assistant api again)' if machine['assistant'] == 'damaged' else machine['assistant'],
                 'on' if machine['accept'] else 'off', machine['dailyCap'],
                 _offer_text(machine['offer']), machine['servedToday']), '',
             'Members (%d):' % len(report['members'])]
    for member in report['members']:
        lines.append('  %-20s %-9s head %-6d today %-4d total %-6d hidden %-4d %s' % (
            member['name'], member['state'], member['head'], member['receivedToday'], member['receivedTotal'],
            member['hidden'], member['address'] or 'connects outward'))
        lines.append('    fingerprint %s serial %s registered %s' % (member['fingerprint'], member['serial'],
                                                                   member['registered']))
        lines.append('    offer %s  prompts served to it today %d' % (
            _offer_text(member['offer']), machine['servedByMember'].get(member['name'], 0)))
        lines.append('    now: ' + _live_text(member.get('live')))
    for item in report['revoked']:
        lines.append('Revoked %s valid up to entry %d' % (item['fingerprint'], item['afterSeq']))
    return '\n'.join(lines)


def _live_text(live):
    if not live:
        return 'no status in the last 15 minutes'
    text = '%s, %d session%s, as of %ds ago' % ('busy' if live['busy'] else 'idle', live['sessionCount'],
                                               '' if live['sessionCount'] == 1 else 's', live['age'])
    lines = ['session %s (%s) since %s' % (row['folder'], row['client'], _clock(row['since'])) for row in live.get('sessions', [])]
    lines += ['running %s %s in %s since %s' % (row['kind'], row['name'], row['folder'], _clock(row['since']))
              for row in live.get('work', [])]
    return '\n      '.join([text, *lines, *(['there may be more'] if live.get('full') else [])])


def _clock(seconds):
    return time.strftime('%Y-%m-%d %H:%M', time.localtime(seconds))


def _offer_text(offer):
    if offer['state'] == 'limited' and offer['until']:
        return 'limited until %s' % time.strftime('%Y-%m-%d %H:%M', time.localtime(offer['until']))
    return offer['state']
