"""Settings view, who answers (section 22.3): the model row changes nothing, another choice asks before the stored key
goes, the key is in no /api answer, and the page says what the assistant can do and where a chat goes."""
import json
import re
import unittest
from unittest.mock import patch

import api_fixture as af
import peer_fixture as fixture
from settings_fixture import Page, no_service
from peernode import settings_page, setup

HOSTED, LOCAL = 'https://%s/v1' % af.HOST, 'http://127.0.0.1:11434/v1'
PINNED = {'kind': 'claude', 'path': 'claude', 'version': '2.1.281'}


class AssistantSettingsTests(unittest.TestCase):
    def page(self, url=None, key=True, **config):
        """(page, folder) of a machine whose assistant is the model server at url, with its key stored."""
        node = af.light_node(self, **({'assistant': af.entry(url)} if url else {}), **config)
        no_service(self, node.folder)
        if url and key:
            af.store_key(node.folder, url)
        return Page(self, node.folder), node.folder

    def test_saving_the_model_row_changes_nothing(self):
        page, folder = self.page(HOSTED, accept={'on': True, 'daily': 5})
        before = {path.name: path.read_bytes() for path in folder.iterdir() if path.suffix in ('.json', '.PRIVATE')}
        self.assertEqual(len(before), 2)
        with patch.object(setup, 'set_assistant', side_effect=AssertionError('called')):
            for body in ({'kind': 'api'}, {'kind': 'api', 'confirm': True}):
                status, answer = page.post('assistant', body)
                self.assertEqual((status, answer['lines'], 'confirm' in answer), (200, [], False))
                self.assertIn('Nothing was changed', answer['text'])
        self.assertEqual({name: (folder / name).read_bytes() for name in before}, before)

    def test_the_page_cannot_choose_or_describe_a_model_server(self):
        page, folder = self.page()
        before = fixture.config_of(folder)
        self.assertIn('no longer set', page.post('assistant', {'kind': 'api'})[1]['error'])
        for body in ({}, {'kind': None}, {'kind': 'other'}, {'kind': ['none']}, {'kind': 'none', 'url': LOCAL},
                     {'kind': 'api', 'model': 'm'}, {'kind': 'api', 'key': af.KEY}):
            with self.subTest(body=body):
                self.assertEqual(page.post('assistant', body)[0], 400)
        self.assertEqual(fixture.config_of(folder), before)

    def test_another_choice_asks_before_the_stored_key_goes(self):
        for url, host in ((HOSTED, af.HOST), (LOCAL, '127.0.0.1')):
            for chosen in ('claude', 'none'):
                with self.subTest(host=host, chosen=chosen):
                    page, folder = self.page(url)
                    with patch.object(setup, 'set_assistant', return_value=['done']) as change:
                        for refused in ({}, {'confirm': False}, {'confirm': 'true'}, {'confirm': 1}):
                            status, answer = page.post('assistant', {'kind': chosen, **refused})
                            self.assertEqual((status, answer), (200, {'confirm': [
                                'The stored key for %s will be deleted. To use this provider again you type it again in '
                                'the terminal.' % host]}))
                        change.assert_not_called()
                        self.assertEqual(page.post('assistant', {'kind': chosen, 'confirm': True}),
                                         (200, {'lines': ['done']}))
                        change.assert_called_once_with(folder, chosen)

    def test_the_confirmed_choice_really_deletes_the_key_file(self):
        for chosen, entry in (('claude', PINNED), ('none', {'kind': 'none'})):
            page, folder = self.page(HOSTED, accept={'on': True, 'daily': 5})
            key, before = folder / 'api.key.PRIVATE', fixture.config_of(folder)
            with self.subTest(chosen=chosen), patch.object(setup.assistant, 'pin', return_value=dict(PINNED)):
                self.assertIn('confirm', page.post('assistant', {'kind': chosen})[1])
                self.assertEqual((key.is_file(), fixture.config_of(folder)), (True, before))
                status, answer = page.post('assistant', {'kind': chosen, 'confirm': True})
                self.assertEqual((status, key.exists()), (200, False), answer)
                self.assertIn(setup.KEY_DELETED, answer['lines'])
                self.assertEqual((fixture.config_of(folder)['assistant'], fixture.config_of(folder)['accept']['on']),
                                 (entry, False))

    def test_no_key_no_question_and_a_left_over_key_still_asks(self):
        page, folder = self.page(LOCAL, key=False)
        self.assertNotIn('confirm', page.post('assistant', {'kind': 'none'})[1])
        self.assertEqual(fixture.config_of(folder)['assistant'], {'kind': 'none'})
        af.store_key(folder, HOSTED)   # Left by a change that stopped half-way: its host is not known here.
        with patch.object(setup.assistant, 'pin', return_value=PINNED):
            answer = page.post('assistant', {'kind': 'claude'})[1]
            self.assertTrue(answer['confirm'][0].startswith('The stored key will be deleted.'))
            self.assertEqual(page.post('assistant', {'kind': 'claude', 'confirm': True})[0], 200)
        self.assertEqual(fixture.config_of(folder)['assistant'], PINNED)

    def test_the_stored_key_is_in_no_answer_of_the_page(self):
        for url in (HOSTED, LOCAL):
            page, folder = self.page(url)
            found = [page.request(path)[1] for path in ('/api/settings', '/api/state', '/api/sessions')]
            for path in settings_page.ROUTES:
                for body in ({'kind': 'api'}, {'kind': 'none'}, {'state': 'on', 'daily': 5}, {'name': 'alice'}):
                    found.append(page.request(path, body)[1])
            self.assertTrue((folder / 'api.key.PRIVATE').is_file())
            for data in found:
                self.assertNotIn(af.KEY.encode(), data)

    def test_the_page_says_what_answers_and_where_a_chat_goes(self):
        machine = self.page(HOSTED)[0].state()['machine']
        words = ' '.join([*machine['choices']['api'], machine['reads'], machine['asked']])
        self.assertEqual((machine['assistant'], machine['assistantLabel'], machine['apiCommand']),
                         ('api', 'test-model at ' + af.HOST, ''))
        self.assertIn('It can search shared lessons and see the network; it cannot use files, commands or your browser.', words)
        self.assertIn('Each chat goes to ' + af.HOST, words)
        self.assertNotIn('never leave', words)
        for url in (LOCAL, 'http://localhost:11434/v1', 'http://[::1]:11434/v1', 'https://127.0.0.1/v1'):
            machine = self.page(url)[0].state()['machine']
            words = ' '.join([*machine['choices']['api'], machine['reads'], machine['asked']])
            self.assertIn('your own chats never leave it', words)
            self.assertEqual((machine['reads'], 'online model' in words), ('', True))
        page, folder = self.page()
        for entry, kind in (({'kind': 'none'}, 'none'), (PINNED, 'claude'),
                            (af.entry('http://models.example.test/v1'), 'damaged'),
                            (af.entry(HOSTED, model='a b'), 'damaged'), (af.entry(HOSTED, effort='most'), 'damaged')):
            config = dict(fixture.config_of(folder), assistant=entry)
            settings_page.nodes.write_config(folder, config)
            machine = page.state()['machine']
            self.assertEqual((machine['assistant'], machine['assistantLabel']), (kind, ''))
            self.assertEqual(machine['apiCommand'], setup.command(folder, 'assistant', 'api', '--url', 'ADDRESS',
                                                                  '--model', 'MODEL'))
        for lines in (*settings_page.ABOUT.values(), *settings_page.CHOICES.values(), settings_page.READS.values(),
                      settings_page.ASKED.values()):   # Plain words: no option, file or design code.
            self.assertIsNone(re.search(r'--|\bR\d|\bapi\b|config|loopback|PRIVATE|22\.', ' '.join(lines)))

    def test_the_script_asks_with_its_own_title_and_names_what_browser_steps_need(self):
        script = ''.join((fixture.ROOT / 'peernode' / 'web' / name).read_text(encoding='utf-8')
                         for name in ('settings.js', 'settings-cards.js'))
        for words in ("'Delete the stored key?', 'Delete key and save', true", 'Browser steps need Claude Code on this machine.',
                      "'Let other machines send prompts to this one?', 'Turn on')"):
            self.assertIn(words, script)
        self.assertEqual(script.count('confirm: true'), 1)   # Sent only by saveAsked, after the owner's yes.

    def test_the_message_box_says_whether_a_chat_leaves_this_computer(self):
        page, folder = self.page()
        for entry, stays in ((af.entry(LOCAL), True), (af.entry(HOSTED), False), (PINNED, False), ({'kind': 'none'}, False),
                             (af.entry('http://192.168.1.5/v1'), True)):
            settings_page.nodes.write_config(folder, dict(fixture.config_of(folder), assistant=entry))
            with self.subTest(entry=entry):
                self.assertIs(json.loads(page.request('/api/state')[1])['staysHere'], stays)
        web = fixture.ROOT / 'peernode' / 'web'
        script = (web / 'chat.js').read_text(encoding='utf-8')
        self.assertIn("'This chat stays on this computer. If the model does not answer, it is not sent to another machine.'",
                      script)
        self.assertIn("window.addEventListener('focus', ", script)   # A change made in the terminal shows on return.
        self.assertIn('await readState();', (web / 'settings.js').read_text(encoding='utf-8'))
        self.assertIn('id="where"', (web / 'chat.html').read_text(encoding='utf-8'))

    def test_the_sidebar_says_where_chats_are_saved_not_where_they_go(self):
        html = (fixture.ROOT / 'peernode' / 'web' / 'chat.html').read_text(encoding='utf-8')
        self.assertIn('Chats are saved on this computer (', html)
        self.assertNotIn('Chats stay', html)


if __name__ == '__main__':
    unittest.main()
