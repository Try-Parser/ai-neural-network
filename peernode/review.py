"""review: the owner's terminal step. Outgoing and incoming Use / Don't use, and fork reset (docs/README.md).

It needs a terminal on both ends (a model's tool call has none), so nothing crosses machines without the owner.
"""
from contextlib import closing
import json
from pathlib import Path
import sys
import time

from . import store
from .crypto import PeerError

CHOICES = '[u] Use  [d] Don\'t use  [s] Skip  [q] Quit: '


def ask(prompt, read):
    answer = read(prompt).strip().lower()[:1]
    return answer if answer in ('u', 'd', 's', 'q') else 's'


def review(node, screen, read=input, write=print, terminal=None):
    terminal = (sys.stdin.isatty() and sys.stdout.isatty()) if terminal is None else terminal
    if not terminal:
        raise PeerError('review needs a terminal: the owner decides, never a tool or a script.')
    node.require_member()
    done = {'published': 0, 'refused': 0, 'used': 0, 'skipped': 0, 'reset': 0}
    with closing(node.open()) as db:
        for row in db.execute("SELECT * FROM outgoing WHERE state='waiting' ORDER BY id").fetchall():
            write('\nOutgoing lesson [%s]\n  %s' % (row['topic'], row['text']))
            choice = ask(CHOICES, read)
            if choice == 'q':
                return done
            if choice == 'u':
                screen.publish_ready()
                clean = screen.clean(row['topic'], row['text'])
                state = 'published' if clean else 'refused'
                if clean:
                    node.append_own(db, 'lesson', {'topic': row['topic'], 'text': clean})
                with store.transaction(db):
                    db.execute('UPDATE outgoing SET state=?, decided_at=? WHERE id=?', (state, time.time(), row['id']))
                done[state] += 1
            elif choice == 'd':
                with store.transaction(db):
                    db.execute("UPDATE outgoing SET state='refused', decided_at=? WHERE id=?", (time.time(), row['id']))
                done['refused'] += 1
        for row in db.execute("SELECT author, seq, hash, reason FROM entries WHERE kind='lesson' AND hidden=1 AND "
                              "author<>? AND hash NOT IN (SELECT hash FROM decisions) ORDER BY received_at, author, seq",
                              (node.name,)).fetchall():
            write('\nHidden lesson from %s (entry %d): refused by the screen (%s); its text is not kept.'
                  % (row['author'], row['seq'], row['reason'] or 'unknown'))
            with store.transaction(db):
                db.execute("INSERT OR REPLACE INTO decisions(hash, choice, decided_at) VALUES(?, 'hidden', ?)",
                           (row['hash'], time.time()))
        follow = set(node.config.get('follow') or [])
        incoming = db.execute("SELECT * FROM entries WHERE kind='lesson' AND hidden=0 AND body IS NOT NULL AND author<>? "
                              "AND hash NOT IN (SELECT hash FROM decisions) ORDER BY received_at, author, seq",
                              (node.name,)).fetchall()
        for row in incoming:
            body = json.loads(row['body'])
            if follow and body['topic'] not in follow:
                continue
            write('\nIncoming lesson from %s [%s]\n  %s' % (row['author'], body['topic'], body['text']))
            choice = ask(CHOICES, read)
            if choice == 'q':
                return done
            if choice == 's':
                continue
            if choice == 'u':
                clean = screen.clean(body['topic'], body['text'])
                if clean != body['text']:
                    write('  Refused by the screen; not used.')
                    choice = 'd'
                else:
                    use(node, row['author'], row['hash'], body['text'])
            with store.transaction(db):
                db.execute('INSERT OR REPLACE INTO decisions(hash, choice, decided_at) VALUES(?,?,?)',
                           (row['hash'], 'use' if choice == 'u' else 'skip', time.time()))
            done['used' if choice == 'u' else 'skipped'] += 1
        for row in db.execute("SELECT author FROM authors WHERE state='forked'").fetchall():
            write('\n%s shows two different histories (a fork).' % row['author'])
            if read('Reset its cached entries and fetch again? [y/N]: ').strip().lower() == 'y':
                with store.transaction(db):
                    db.execute('DELETE FROM entries WHERE author=?', (row['author'],))
                    db.execute("UPDATE authors SET state='ok' WHERE author=?", (row['author'],))
                done['reset'] += 1
    return done


def use(node, author, digest, text):
    """Append the lesson to the owner's learning file named in config.json."""
    target = node.config.get('learning_file')
    if not target:
        raise PeerError('Set learning_file in config.json to the learning file that Use appends to.')
    line = '%s | peer:%s:%s | %s\n' % (time.strftime('%Y-%m-%d'), author, digest, text)
    with Path(target).expanduser().open('a', encoding='utf-8') as stream:
        stream.write(line)
