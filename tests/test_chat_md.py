"""Chat page Markdown (chat-md.js): DOM nodes from fixed tag names and text only, links checked before href is set."""
from pathlib import Path
import re
import time
import unittest

import peer_fixture  # noqa: F401  (puts the project on sys.path)
from peernode import chat

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / 'peernode' / 'web'
TAGS = {'a', 'br', 'code', 'em', 'strong', 'p', 'pre', 'h4', 'h5', 'h6', 'hr', 'blockquote', 'ul', 'ol', 'li',
        'div', 'table', 'thead', 'tbody', 'tr', 'th', 'td'}


def code_only(text):   # The script without its comments and string contents, so words in comments do not count.
    text = re.sub(r'//[^\n]*', '', text)
    return re.sub(r"'(?:\\.|[^'\\\n])*'", "''", text)


class MarkdownScriptTests(unittest.TestCase):
    def setUp(self):
        self.text = (WEB / 'chat-md.js').read_text(encoding='utf-8')
        self.code = code_only(self.text)

    def test_no_markup_parsing_or_code_evaluation(self):
        for word in ('innerHTML', 'outerHTML', 'insertAdjacentHTML', 'document.write', 'eval(', 'new Function',
                     'Function(', 'DOMParser', 'createContextualFragment', 'srcdoc', 'setAttributeNS', 'setTimeout',
                     'setInterval', '.style', 'import('):
            with self.subTest(word=word):
                self.assertNotIn(word, self.text)
        self.assertLess(len(self.text.splitlines()), 500)

    def test_only_href_rel_and_target_are_set_and_href_only_after_the_web_address_check(self):
        names = re.findall(r"setAttribute\(\s*'([^']*)'", self.text)
        self.assertEqual(sorted(set(names)), ['href', 'rel', 'target'])
        self.assertEqual(self.text.count('setAttribute('), 3)
        self.assertIsNone(re.search(r'\.(href|src|action|formAction|className|id|on\w+)\s*=[^=]', self.code))
        safe = self.text[self.text.index('function safeLink'):self.text.index('function trimUrl')]
        for check in ("!WEB_ADDRESS.test(address)", "parsed.protocol !== 'https:' && parsed.protocol !== 'http:'"):
            self.assertLess(safe.index(check), safe.index("setAttribute('href'"))
        self.assertIn("const WEB_ADDRESS = /^https?:\\/\\/", self.text)
        self.assertIn("setAttribute('rel', 'noopener noreferrer')", self.text)
        # The one other value set: an ordered list's first number, a parsed integer (a list resumed after code).
        self.assertEqual(re.findall(r'\.start\s*=[^=][^;]*', self.code),
                         [".start = Number.parseInt(first[2], 10)"])

    def test_elements_come_from_literal_tag_names_only(self):
        self.assertEqual(self.text.count('document.createElement('), 1)   # Inside make(), the one helper.
        self.assertIn('document.createElement(name)', self.text)
        calls = re.findall(r"\bmake\(\s*([^,)]*)", self.text)
        self.assertTrue(calls)
        for argument in calls:
            with self.subTest(argument=argument):
                literals = re.findall(r"'([^']*)'", argument)
                self.assertTrue(literals, 'make() is called only with literal tag names: ' + argument)
                self.assertLessEqual(set(literals), TAGS)
                self.assertNotIn('img', literals)
        heading = re.search(r"make\(level === 1 \? 'h4' : level === 2 \? 'h5' : 'h6'\)", self.text)
        self.assertIsNotNone(heading)
        self.assertNotIn('createElementNS', self.text)

    def test_served_and_loaded_before_the_page_scripts_that_use_it(self):
        self.assertEqual(chat.FILES['/chat-md.js'], ('chat-md.js', 'text/javascript; charset=utf-8'))
        page = (WEB / 'chat.html').read_text(encoding='utf-8')
        self.assertLess(page.index('src="chat-md.js"'), page.index('src="chat-render.js"'))
        render = (WEB / 'chat-render.js').read_text(encoding='utf-8')
        self.assertIn('renderMarkdown(text, message.text)', render)
        user = render[render.index("if (message.role === 'user')"):render.index("node.className = 'msg msg-user'")]
        self.assertIn('text.textContent = message.text', user)   # What you typed stays plain text.
        script = (WEB / 'chat.js').read_text(encoding='utf-8')
        self.assertIn('requestAnimationFrame(draw)', script)
        self.assertNotIn('textBox.textContent = answer.text', script)
        for name in ('chat-md.js', 'chat-render.js', 'chat.js'):
            text = (WEB / name).read_text(encoding='utf-8')
            for markup in ('innerHTML', 'outerHTML', 'insertAdjacentHTML', 'document.write'):
                self.assertNotIn(markup, text)

    def test_answer_text_cannot_make_the_block_patterns_backtrack(self):
        # Lines as render() makes them; the block patterns run here with Python re, which backtracks the same way.
        normalized = 'replace(/\\r\\n?|[\\u2028\\u2029]/g, \'\\n\')'
        self.assertIn(normalized, self.text)
        self.assertNotIn('TABLE_RULE', self.text)
        patterns = {name: re.compile(re.search(r'const %s = /(.*)/;' % name, self.text).group(1))
                    for name in ('FENCE', 'HEADING', 'RULE', 'QUOTE', 'ITEM')}
        self.assertEqual(patterns['HEADING'].pattern, r'^ {0,3}(#{1,3})[ \t]+(.*)$')
        size = 65536
        vectors = ['# ' + ' ' * 4000 + '\u2028', '# a' + ' ' * (size - 4) + 'b', 'a|b\n-' + ' ' * (size - 7) + 'x',
                   '- ' + '\t' * (size - 4) + '\u2028', '```' + '`' * (size - 5) + '\u2028',
                   '> ' + ' ' * (size - 3) + '\u2029', '- ' + ' -' * (size // 2 - 2) + 'x']
        for vector in vectors:
            lines = re.sub('\r\n?|[\u2028\u2029]', '\n', vector).split('\n')
            for name, pattern in patterns.items():
                with self.subTest(vector=vector[:12], pattern=name):
                    started = time.perf_counter()
                    for line in lines:
                        pattern.match(line)
                    self.assertLess(time.perf_counter() - started, 0.1)

    def test_tables_links_and_emphasis_have_bounded_work(self):
        rule = "const isTableRule = (line) => line.includes('-') && cells(line).every((cell) => /^:?-+:?$/.test(cell));"
        self.assertIn(rule, self.text)
        self.assertIn('const MAX_TABLE_COLUMNS = 64;', self.text)
        self.assertIn('const MAX_TABLE_CELLS = 10000;', self.text)
        self.assertIn('cells(lines[at]).length <= MAX_TABLE_COLUMNS', self.text)
        self.assertIn('rows * head.length <= MAX_TABLE_CELLS', self.text)
        trim = self.text[self.text.index('function trimUrl'):self.text.index('function appendText')]
        self.assertNotIn('.match(', trim)   # One count of the brackets, not one per removed character.
        append = self.text[self.text.index('function appendText'):self.text.index('const isSpace')]
        self.assertLess(append.index('match[0].length > URL_REACH'), append.index('trimUrl('))
        self.assertIn('scanLeft = SCAN_BUDGET;', self.text[self.text.index('return function render'):])
        closer = self.text[self.text.index('function closer'):self.text.index('function linkParts')]
        self.assertIn('if (scanLeft < 0) return -1;', closer)

    def test_links_with_a_user_name_or_backslash_are_not_links(self):
        safe = self.text[self.text.index('function safeLink'):self.text.index('function trimUrl')]
        check = "if (parsed.username || parsed.password || address.includes('\\\\')) return null;"
        self.assertIn(check, safe)
        self.assertLess(safe.index(check), safe.index("setAttribute('href'"))


if __name__ == '__main__':
    unittest.main()
