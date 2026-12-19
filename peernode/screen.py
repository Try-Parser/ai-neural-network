"""The node's own content screen for lessons (docs/README.md "Content safety"); no outside modules.

A lesson is refused when any rule matches. Every rule runs on the text after ordinary whitespace collapses to single
spaces; the term rule and the pattern rules run on the topic and the text, the pattern rules on both that form and
its NFKC form. Publishing needs a readable forbidden-terms file; receiving never does.
"""
import ipaddress
from pathlib import Path
import re
import unicodedata

from .crypto import PeerError

TOPIC = re.compile(r'[a-z0-9-]{1,40}')
MAX_TEXT = 400
MAX_TERMS_FILE = 256 * 1024
SPACES = re.compile(r'[ \t\r\n]+')
HIDDEN_CATEGORIES = ('Cc', 'Cf', 'Co', 'Cs', 'Cn', 'Zl', 'Zp')   # Zl, Zp: line and paragraph separators.
BLANKS = frozenset('ᅟᅠㅤﾠ⠀͏᠋᠌᠍᠎᠏')
PATTERNS = (
    ('link', re.compile(r'[a-z][a-z0-9+.-]*://|\bwww\.', re.I)),
    ('e-mail address', re.compile(r'[^\s@]+@[^\s@]+\.[^\s@]+')),
    ('path', re.compile(r'(?<![A-Za-z0-9])[A-Za-z]:[\\/]|\\\\|~/|/home/|/Users/|/root/')),
    ('internal host', re.compile(r'\b[a-z0-9-]+(\.[a-z0-9-]+)*\.(internal|local|lan|corp|intranet)\b', re.I)),
    ('private key', re.compile(r'-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----')),
    ('secret', re.compile(r'sk-[A-Za-z0-9_-]{20,}|AKIA[A-Z0-9]{16}|gh[pousr]_[A-Za-z0-9]{24,}|xox[abprs]-[A-Za-z0-9-]+'
                          r'|eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.')),
)
RUN = re.compile(r'[A-Za-z0-9+/=_-]{32,}')
IPV4 = re.compile(r'(?<![0-9.])\d{1,3}(?:\.\d{1,3}){3}(?![0-9])')
IPV6 = re.compile(r'(?<![\w:.])[0-9A-Fa-f:.]*:[0-9A-Fa-f:.]*:[0-9A-Fa-f:.]*(?![\w:])')


def collapse(text):
    return SPACES.sub(' ', text).strip()


def fold(text):
    return unicodedata.normalize('NFKC', text).casefold()


def hidden_character(text):
    for index, char in enumerate(text):
        if (unicodedata.category(char) in HIDDEN_CATEGORIES or char in BLANKS or 0xFE00 <= ord(char) <= 0xFE0F
                or 0xE0000 <= ord(char) <= 0xE01EF):
            return True
        if unicodedata.category(char).startswith('M') and (index == 0 or text[index - 1] == ' '):
            return True
    return False


def ip_literal(text):
    for token in IPV4.findall(text):
        try:
            ipaddress.IPv4Address(token)
            return True
        except ValueError:
            continue
    for token in IPV6.findall(text):
        token = token.rstrip('.')
        if not re.search(r'[0-9]', token):
            continue
        try:
            ipaddress.IPv6Address(token)
            return True
        except ValueError:
            continue
    return False


def pattern_reason(text):
    for name, pattern in PATTERNS:
        if pattern.search(text):
            return name
    if ip_literal(text):
        return 'IP address'
    for run in RUN.findall(text):
        if re.search(r'[0-9]', run) and re.search(r'[A-Za-z]', run):
            return 'long random run'
    return None


def load_terms(location):
    """The folded term list, or None when the file is not set, unreadable or over 256 KiB."""
    if not location:
        return None
    try:
        path = Path(location).expanduser()
        if path.stat().st_size > MAX_TERMS_FILE:
            return None
        lines = path.read_text(encoding='utf-8').splitlines()
    except (OSError, ValueError):
        return None
    return [fold(line.strip()) for line in lines if line.strip() and not line.strip().startswith('#')]


class Screen:
    def __init__(self, config):
        self.terms = load_terms(config.get('forbidden_terms'))

    def publish_ready(self):
        if self.terms is None:
            raise PeerError('Publishing is off: forbidden_terms in config.json is not set, not readable or over '
                            '256 KiB.')

    def reason(self, topic, text):
        """The name of the first rule that refuses this lesson, or None."""
        if not isinstance(topic, str) or not TOPIC.fullmatch(topic) or not isinstance(text, str):
            return 'shape'
        text = collapse(text)
        if not 0 < len(text) <= MAX_TEXT:
            return 'shape'
        if hidden_character(text):
            return 'hidden or format character'
        for form in (topic + ' ' + text, unicodedata.normalize('NFKC', topic + ' ' + text)):
            found = pattern_reason(form)
            if found:
                return found
        folded = fold(topic + ' ' + text)
        if self.terms and any(term in folded for term in self.terms):
            return 'forbidden term'
        return None

    def clean(self, topic, text):
        """The collapsed text when every rule passes, else ''."""
        return collapse(text) if self.reason(topic, text) is None else ''
