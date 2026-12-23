"""The monitoring page: figures only for a machine that is in a network, plain words first, the chat page's colours."""
import re
import unittest

import peer_fixture as fixture
from peernode import status

WEB = fixture.ROOT / 'peernode' / 'web'


def asset(name):
    return (WEB / name).read_text(encoding='utf-8')


def tokens(name):
    """[light, dark] colour tokens of a page's style sheet."""
    sheet = asset(name)
    return [dict(re.findall(r'(--[a-z-]+):(#[0-9a-f]{3,8})', part))
            for part in (sheet[:sheet.index('@media')], sheet[sheet.index('@media'):sheet.index('*{box-sizing')])]


def contrast(one, two):
    def light(colour):
        parts = [int(colour[at:at + 2], 16) / 255 for at in (1, 3, 5)]
        parts = [part / 12.92 if part <= 0.03928 else ((part + 0.055) / 1.055) ** 2.4 for part in parts]
        return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]
    high, low = sorted((light(one), light(two)), reverse=True)
    return (high + 0.05) / (low + 0.05)


class MonitoringTests(unittest.TestCase):
    def test_a_machine_in_no_network_gets_words_and_no_figures(self):
        page, script, sheet = asset('status.html'), asset('status.js'), asset('status.css')
        self.assertRegex(page, r'<section id="net-alone"[^>]* hidden>')
        self.assertIn('This machine is not in a network yet', page)
        self.assertIn('(!report.configured || !report.machine.joined);', script)
        self.assertRegex(sheet, r':is\(\.is-unread,\.is-alone,\.is-locked\)>:is\(section,\.net-grid\):not\(#net-locked,#net-alone\)')
        self.assertIn('.is-locked>#net-alone{display:none}', sheet)   # Without a key the page tells nothing.

    def test_a_joined_machine_whose_files_cannot_be_read_is_never_called_not_joined(self):
        network = fixture.Network(self)
        member, waiting = network.member('bob'), network.member('carol', join=False)
        for name, spoil in (('config.json', lambda path: path.write_text('{', encoding='utf-8')),
                            ('peer.sqlite3', lambda path: path.unlink())):
            path = member.folder / name
            whole = path.read_bytes()
            spoil(path)
            with self.subTest(name=name):
                report = status.report(member.folder)
                self.assertEqual(report, {'configured': False, 'joined': True})
                self.assertIn('is in a network', status.as_text(report))
            path.write_bytes(whole)
        self.assertTrue(status.report(member.folder)['configured'])
        (waiting / 'config.json').write_text('{', encoding='utf-8')
        report = status.report(waiting)
        self.assertEqual(report, {'configured': False})
        self.assertIn('run init', status.as_text(report))

    def test_the_page_says_that_a_joined_machine_could_not_be_read(self):
        script = asset('status.js')
        self.assertIn('const unread = !report.configured && report.joined === true;', script)
        self.assertIn('const alone = !unread && (', script)
        self.assertIn('classList.toggle("is-unread", unread);', script)
        self.assertLess(script.index('if (unread) throw'), script.index('note || "Updated at "'))   # load() then says so.

    def test_the_way_to_settings_is_a_link_only_beside_the_chat_page(self):
        script = asset('status.js')
        self.assertIn('for (const id of ["net-alone-link", "net-settings"]) $(id).hidden = !HOSTED;', script)
        self.assertIn('$("net-alone-words").hidden = HOSTED;', script)
        self.assertIn('"/#k=" + key + "&settings"', script)
        self.assertIn(r'/(?:^#|&)settings$/.test(location.hash)', asset('chat.js'))
        self.assertIn("if (wantsSettings) $('open-settings').click();", asset('chat.js'))

    def test_a_machine_that_only_connects_outward_has_no_warning(self):
        script = asset('status.js')
        self.assertNotIn('No listener', script)
        self.assertIn('if (self.sharing || self.serveRunning) {', script)
        self.assertIn('offline: "Listener stopped"', script)

    def test_no_member_no_map_and_no_claim_about_members(self):
        self.assertIn('card.hidden = !report.members.length;', asset('network-map.js'))
        self.assertIn('!list.length ? "none known yet"', asset('status.js'))

    def test_the_technical_values_are_folded(self):
        folded = re.search(r'<details[^>]*>(.*?)</details>', asset('status.html'), re.S).group(1)
        self.assertIn('<summary>Technical details</summary>', folded)
        self.assertIn('id="net-machine-facts"', folded)
        for words in ('Own head', 'Network chain head', 'Network fingerprint', 'Forbidden terms'):
            self.assertIn('["%s", ' % words, asset('status.js'))
        self.assertNotIn(' · network chain head ', asset('status.js'))

    def test_both_pages_have_the_same_colours(self):
        for chat_page, status_page in zip(tokens('chat.css'), tokens('status.css')):
            shared = set(status_page) - {'--ok'}   # The chat page has no "all is well" colour.
            self.assertGreaterEqual(len(shared), 11)
            self.assertEqual({name: status_page[name] for name in shared}, {name: chat_page.get(name) for name in shared})

    def test_text_and_state_colours_can_be_read(self):
        for colours in tokens('status.css'):
            for ink in ('--ink', '--muted', '--ok', '--warn', '--bad', '--link'):
                for ground in ('--page', '--side'):
                    with self.subTest(ink=ink, ground=colours[ground]):
                        self.assertGreaterEqual(contrast(colours[ink], colours[ground]), 4.5)


if __name__ == '__main__':
    unittest.main()
