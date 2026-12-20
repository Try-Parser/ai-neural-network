"""Chat page Markdown (chat-md.js): DOM nodes from fixed tag names and text only, links checked before href is set."""
from pathlib import Path
import re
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


if __name__ == '__main__':
    unittest.main()
