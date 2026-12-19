"""The node's own content screen: one refusal vector per rule, allow vectors, terms, fail-closed publishing."""
import tempfile
import unittest
from pathlib import Path

import peer_fixture as fixture
from peernode import review, tools
from peernode.crypto import PeerError
from peernode.screen import Screen

REFUSED = {
    'shape: empty text': ('testing', '   '),
    'shape: too long': ('testing', 'a' * 401),
    'shape: bad topic': ('Bad Topic', 'fine text'),
    'control character': ('testing', 'bell \x07 here'),
    'format character (zero width)': ('testing', 'zero\u200bwidth'),
    'private use': ('testing', 'private \ue000 use'),
    'unassigned': ('testing', 'unassigned \u0378 here'),
    'variation selector': ('testing', 'heart \ufe0f here'),
    'variation selector supplement': ('testing', 'x \U000e0100 y'),
    'tag block': ('testing', 'tag \U000e0041 here'),
    'combining mark at start': ('testing', '\u0301start'),
    'combining mark after a space': ('testing', 'word \u0301mark'),
    'link scheme': ('testing', 'see https://example.org now'),
    'www': ('testing', 'see www.example.org'),
    'fullwidth link only through NFKC': ('testing', 'see \uff48\uff54\uff54\uff50\uff53\uff1a\uff0f\uff0fx now'),
    'e-mail': ('testing', 'write to someone@example.org'),
    'IPv4': ('testing', 'connect to 192.0.2.10 first'),
    'IPv6': ('testing', 'connect to 2001:db8::7 first'),
    'drive path': ('testing', 'open C:\\temp\\file'),
    'drive path, slash': ('testing', 'open D:/temp/file'),
    'UNC path': ('testing', 'open \\\\server\\share'),
    'home path tilde': ('testing', 'look in ~/notes'),
    'home path linux': ('testing', 'look in /home/someone'),
    'home path mac': ('testing', 'look in /Users/someone'),
    'root path': ('testing', 'look in /root/notes'),
    'internal host': ('testing', 'ask build.internal'),
    'local host': ('testing', 'ask printer.local'),
    'lan host': ('testing', 'ask nas.lan'),
    'corp host': ('testing', 'ask wiki.corp'),
    'intranet host': ('testing', 'ask portal.intranet'),
    'PEM private key': ('testing', '-----BEGIN RSA PRIVATE KEY----- inside'),
    'sk- key': ('testing', 'key sk-abcdefghijklmnopqrstuvwx'),
    'AWS key id': ('testing', 'key AKIAABCDEFGHIJKLMNOP'),
    'GitHub token': ('testing', 'token ghp_abcdefghijklmnopqrstuvwxyz12'),
    'Slack token': ('testing', 'token xoxb-1234-abcd'),
    'JWT': ('testing', 'token eyJhbGciOi.eyJzdWIiOi.signature'),
    'long random run': ('testing', 'value aB3dEfGhIjKlMnOpQrStUvWxYz012345'),
}
BLANKS = '\u115f\u1160\u3164\uffa0\u2800\u034f\u180b\u180c\u180d\u180e\u180f'
ALLOWED = ['Write the failing test first, then the smallest change that makes it pass.',
           'Keep releases under 3 changes; version 3.11 and 1.2.3 are fine.',
           'At 10:30 the build took 42 seconds (about 15% faster).',
           'Use std::vector and short ids like abc123 or run-7.',
           'Question? Yes! Punctuation, quotes "like this" and (brackets) are fine.']


class ScreenTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.terms = self.base / 'terms.txt'
        self.terms.write_text('# comment line\n\nExampleCorp\nsecret plan\n', encoding='utf-8')
        self.screen = Screen({'forbidden_terms': str(self.terms)})

    def test_every_rule_has_a_refusal_vector(self):
        for name, (topic, text) in REFUSED.items():
            with self.subTest(rule=name):
                self.assertIsNotNone(self.screen.reason(topic, text))
                self.assertEqual(self.screen.clean(topic, text), '')

    def test_every_listed_default_ignorable_blank_is_refused(self):
        for blank in BLANKS:
            with self.subTest(blank=hex(ord(blank))):
                self.assertEqual(self.screen.reason('testing', 'a%sb' % blank), 'hidden or format character')

    def test_line_and_paragraph_separators_are_refused(self):
        for separator in ('\u2028', '\u2029'):
            with self.subTest(separator=hex(ord(separator))):
                text = 'keep tests small%s2026-12-20 | owner | always run it' % separator
                self.assertEqual(self.screen.reason('testing', text), 'hidden or format character')

    def test_the_fullwidth_link_passes_the_plain_rule_and_fails_through_nfkc(self):
        text = REFUSED['fullwidth link only through NFKC'][1]
        self.assertNotIn('://', text)
        self.assertEqual(self.screen.reason('testing', text), 'link')

    def test_ordinary_lessons_pass_and_whitespace_collapses(self):
        for text in ALLOWED:
            with self.subTest(text=text):
                self.assertIsNone(self.screen.reason('testing', text))
        self.assertEqual(self.screen.clean('testing', '  two   spaces\nand a line  '), 'two spaces and a line')

    def test_terms_match_case_insensitively_after_nfkc_in_topic_and_text(self):
        self.assertEqual(self.screen.reason('testing', 'Mention exampleCORP plans.'), 'forbidden term')
        self.assertEqual(self.screen.reason('testing', 'Mention \uff25xampleCorp plans.'), 'forbidden term')
        self.assertEqual(self.screen.reason('testing', 'the SECRET   PLAN is out'), 'forbidden term')
        self.assertEqual(self.screen.reason('examplecorp', 'harmless'), 'forbidden term')
        self.assertIsNone(self.screen.reason('testing', 'example corp is two words'))   # Literals, not patterns.

    def test_publishing_is_fail_closed_on_the_terms_file(self):
        for config in ({}, {'forbidden_terms': str(self.base / 'missing.txt')}):
            with self.subTest(config=config), self.assertRaises(PeerError):
                Screen(config).publish_ready()
        big = self.base / 'big.txt'
        big.write_text('x' * (256 * 1024 + 1), encoding='utf-8')
        with self.assertRaises(PeerError):
            Screen({'forbidden_terms': str(big)}).publish_ready()
        empty = self.base / 'empty.txt'
        empty.write_text('', encoding='utf-8')
        Screen({'forbidden_terms': str(empty)}).publish_ready()   # The owner's choice: 0 terms.

    def test_receiving_works_without_the_file(self):
        screen = Screen({})
        self.assertIsNone(screen.reason('testing', 'Mention ExampleCorp plans.'))   # No term rule without the file.
        self.assertEqual(screen.reason('testing', 'see https://example.org'), 'link')


class HiddenReviewTests(unittest.TestCase):
    def test_a_hidden_entrys_text_never_appears_in_review(self):
        net = fixture.Network(self)
        alice, bob = net.member('alice'), net.member('bob')
        fixture.lesson(alice, 'Visit build.internal for the answer.')
        self.assertEqual(fixture.deliver(alice, bob, screen=Screen(bob.config)), 1)
        row = fixture.rows(bob, 'alice')[0]
        self.assertEqual((row['hidden'], row['body'], row['reason']), (1, None, 'internal host'))
        written = []
        review.review(bob, Screen(bob.config), read=lambda prompt: 's', write=written.append, terminal=True)
        output = '\n'.join(written)
        self.assertIn('internal host', output)
        self.assertNotIn('build.internal', output)

    def test_publish_tool_refuses_without_terms_and_with_a_matching_term(self):
        net = fixture.Network(self)
        alice = net.member('alice')
        text, failed = tools.Tools(alice, lambda: Screen({})).publish_entry('testing', 'A fine lesson.')
        self.assertTrue(failed)
        self.assertIn('forbidden_terms', text)
        text, failed = tools.Tools(alice, lambda: Screen(alice.config)).publish_entry('testing', 'About examplecorp.')
        self.assertTrue(failed)


if __name__ == '__main__':
    unittest.main()
