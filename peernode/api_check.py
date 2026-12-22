"""The set-up check of `assistant api` (section 22.3): one real streamed request before anything is saved, with only the
key just typed. A refusal is told by its status and its plain code words, never by the server's text."""
import http.client
import json
import re

from . import api_run, api_wire, assistant
from .crypto import PeerError

QUESTION = 'Use ask_peers to search the shared lessons for the word testing, then answer in one short sentence.'
TOKENS = 1024   # A model that thinks first needs room before it calls the tool.
ERROR_WORD = re.compile(r'[a-z0-9_]{1,60}')
PIECE = 8
EFFORT_HINT = ' Some models need --effort none, others do not take tools on this API.'
SILENT = 'The server could not be reached (no connection, an unknown name or a TLS failure).'
ERROR = 'The server accepted the request and then reported an error.'
SHAPE = 'The server did not answer as a Chat Completions stream, or not in time.'
NOTHING_SAVED = ' Nothing was saved.'


def uses_search(provider, key):
    """Whether the model called the search tool in the check (None: it was cut before that could be seen); PeerError when
    the server did not answer it properly."""
    return _Check(None, provider, QUESTION).ask(key)


class _Check(api_run.ApiRun):
    """The one request of the set-up check, sent as a delegated run sends it: the search tool offered, no call run."""
    words = None   # What a refused request said: code and type, only when they are plain identifiers.

    def ask(self, key):
        """As uses_search; the text of its PeerError is fixed."""
        self.end, self.key = self.clock() + self.deadline, key
        try:
            _, reason, calls = self._turn(self._body([{'role': 'system', 'content': assistant.SYSTEM_PROMPT},
                                                 {'role': 'user', 'content': self.prompt}]), key)
        except api_wire.Refused as refused:
            if self.words is None:
                text = SILENT if refused.status == 'off' else ERROR
            else:
                text = 'The server refused the check: HTTP %d%s.%s' % (
                    refused.http, ' (%s)' % ', '.join(self.words) if self.words else '',
                    EFFORT_HINT if refused.http == 400 else '')
        except Exception:   # Its text may hold what the server or http.client wrote.
            text = SHAPE
        else:
            used = any(call['function'].get('name') == 'ask_peers' for call in calls)
            return None if reason == 'length' and not used else used
        raise PeerError(text + NOTHING_SAVED)

    def _body(self, messages):
        request = json.loads(super()._body(messages))
        return json.dumps(dict(request, max_completion_tokens=TOKENS)).encode()

    def _refusal(self, response):
        try:
            body = response.read(api_run.MAX_ERROR)
        except (OSError, http.client.HTTPException):
            body = b''   # The status alone is told.
        self.words = ['%s %s' % (label, word) for label, word in zip(('code', 'type'), api_wire.error_fields(body))
                      if isinstance(word, str) and ERROR_WORD.fullmatch(word) and not self._holds_key(word)]
        return api_wire.Refused('failed', None, response.status)

    def _holds_key(self, word):
        """Any PIECE characters of the key in a row, in any case."""
        key = (self.key or '').lower()
        return any(key[start:start + PIECE] in word for start in range(len(key) - PIECE + 1))
