"""Unit tests for line_uia - parsing, new-message detection, output; no LINE needed.

    python -m unittest discover -s line-bridge/tests -v

The fixture strings follow accessible names read from LINE 26.6 (English UI).
The chats are test chats; group members' names are made up.
"""
import os
import sys
import tempfile
import unittest
import zlib
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'scripts'))
import line_uia as L  # noqa: E402

CHAT = '蕭炎'


class ParseItem(unittest.TestCase):
    def p(self, raw):
        m = L.parse_item(raw, CHAT)
        m.pop('raw')
        return m

    def test_incoming(self):
        self.assertEqual(self.p('蕭炎, 你在讀訊息的時候會搶滑鼠嗎, 10:16 PM'),
                         {'kind': 'message', 'time': '10:16 PM', 'dir': 'in', 'sender': '蕭炎',
                          'text': '你在讀訊息的時候會搶滑鼠嗎'})

    def test_outgoing_read(self):
        m = self.p('早安～今天也順利, 9:34 AM, Read')
        self.assertEqual((m['dir'], m['text'], m['read']), ('out', '早安～今天也順利', 'Read'))

    def test_outgoing_unread(self):
        m = L.parse_item('1, 9:47 AM', 'HY')
        self.assertEqual((m['dir'], m['text'], m.get('read')), ('out', '1', None))

    def test_text_with_commas(self):
        raw = 'CMN_FLOW_MAIN (CDE_CASE_NO) INCLUDE (WBS_ID, IS_DELETED), 9:54 AM'
        self.assertEqual(L.parse_item(raw, 'HY')['text'], 'CMN_FLOW_MAIN (CDE_CASE_NO) INCLUDE (WBS_ID, IS_DELETED)')

    def test_incoming_text_with_commas(self):
        self.assertEqual(self.p('蕭炎, 好, 那就這樣, 10:00 PM')['text'], '好, 那就這樣')

    def test_reply_unread_has_trailing_separator(self):
        m = self.p("A reply to 蕭炎's message. 蕭炎's original message: 你在讀訊息的時候會搶滑鼠嗎. "
                   "Reply: 我回對方., 10:23 PM, ")
        self.assertEqual(m['dir'], 'out')
        self.assertEqual(m['text'], '我回對方')
        self.assertEqual(m['reply_to'], {'sender': '蕭炎', 'text': '你在讀訊息的時候會搶滑鼠嗎'})

    def test_reply_to_own_message(self):
        # The user's own display name appears in the quote, not "you".
        m = self.p("A reply to 王小明's message. 王小明's original message: 不會喔～讀訊息只讀無障礙介面. "
                   "Reply: 我回我自己., 10:23 PM, ")
        self.assertEqual((m['reply_to']['sender'], m['text']), ('王小明', '我回我自己'))

    def test_incoming_reply_forms(self):
        # Seen in a 1:1 chat: "A reply from <contact> to ...", as in groups. The
        # "<contact>, A reply to ..." shape is handled too, in case LINE changes.
        for raw in ("A reply from 蕭炎 to 王小明's message. 王小明's original message: 在嗎. Reply: 在., 10:40 PM",
                    "蕭炎, A reply to 王小明's message. 王小明's original message: 在嗎. Reply: 在., 10:40 PM"):
            m = self.p(raw)
            self.assertEqual((m['dir'], m['sender'], m['text'], m['reply_to']['text']),
                             ('in', '蕭炎', '在', '在嗎'))

    def test_photo(self):
        m = self.p('蕭炎, Photos, 10:31 PM')
        self.assertEqual((m['dir'], m['media']), ('in', 'photo'))

    def test_sticker_outgoing(self):
        m = L.parse_item(', 10:24 PM', 'HY')
        self.assertEqual((m['dir'], m['text'], m['media']), ('out', '', 'sticker'))

    def test_calls_have_no_direction(self):
        # A missed call from the contact had no sender field: who called is unknown.
        for raw, text in (('Missed call, 12:49 AM', 'Missed call'), ('Canceled, 12:37 AM', 'Canceled')):
            m = self.p(raw)
            self.assertEqual((m['dir'], m['sender'], m['text'], m['media']), ('unknown', None, text, 'call'))
        self.assertNotIn('media', self.p('蕭炎, Canceled, 12:37 AM, '))

    def test_markdown_call(self):
        md = L.to_markdown(CHAT, [self.p('Missed call, 12:49 AM')])
        self.assertIn('| 12:49 AM | ？ | *（通話：Missed call）* |  |', md)

    def test_date_and_system(self):
        self.assertEqual(self.p('December 4, 2026')['kind'], 'date')
        self.assertEqual(self.p('Message unsent. How to unsend discreetly')['kind'], 'system')
        self.assertEqual(self.p('Unread messages below')['kind'], 'system')

    def test_name_prefix_of_other_contact_is_outgoing(self):
        # Only the chat's own name marks an incoming message.
        self.assertEqual(self.p('蕭炎炎, hi, 10:15 PM')['dir'], 'out')


class GroupItems(unittest.TestCase):
    """Shapes seen in an OpenChat (names and texts made up)."""

    def g(self, raw):
        m = L.parse_item(raw, '研究群', group=True)
        m.pop('raw')
        return m

    def test_member_message(self):
        m = self.g('Alice_在家, 我也用 Docker 一樣跑得動, 4:53 PM')
        self.assertEqual((m['dir'], m['sender'], m['text']), ('in', 'Alice_在家', '我也用 Docker 一樣跑得動'))

    def test_member_text_with_commas(self):
        self.assertEqual(self.g('Bob*5, 好, 那就這樣, 5:00 PM')['text'], '好, 那就這樣')

    def test_reply_names_its_sender(self):
        m = self.g("A reply from Bob*5 to Alice_在家's message. Alice_在家's original message: "
                   "你們都用什麼部署. Reply: 我用 Docker., 4:53 PM")
        self.assertEqual((m['dir'], m['sender'], m['text']), ('in', 'Bob*5', '我用 Docker'))
        self.assertEqual(m['reply_to'], {'sender': 'Alice_在家', 'text': '你們都用什麼部署'})

    def test_reply_quoting_multiline_text(self):
        m = self.g("A reply from Cat to Bob's message. Bob's original message: 第一行先寫這裡\n\n"
                   "第二行在空行後面. Reply: 懂了., 5:53 PM")
        self.assertEqual((m['sender'], m['text'], m['reply_to']['text']),
                         ('Cat', '懂了', '第一行先寫這裡\n\n第二行在空行後面'))

    def test_quote_of_unsent_message(self):
        m = self.g("A reply from Cat to Bob's message. Bob's original message: . Reply: 收到了., 6:00 PM")
        self.assertEqual((m['reply_to']['text'], m['text']), ('', '收到了'))

    def test_member_sticker_and_photo(self):
        self.assertEqual(self.g('dan9090, , 5:30 PM')['media'], 'sticker')
        m = self.g('Frank*5, Photos, 5:45 PM')
        self.assertEqual((m['sender'], m['media']), ('Frank*5', 'photo'))

    def test_line_emoji_placeholder_kept(self):
        self.assertEqual(self.g('Cat, 這裡有表情￼, 5:30 PM')['text'], '這裡有表情￼')

    def test_system_items(self):
        for raw in ('Cat unsent a message.', 'Gina ⠀ joined the chat.',
                    'Eve was banned from the OpenChat by Hank.'):
            self.assertEqual(self.g(raw)['kind'], 'system')

    def test_own_reply_in_group(self):
        # Seen: the user's own reply in a group says "A reply to", with no sender.
        m = self.g("A reply to Frank's message. Frank's original message: . Reply: ?., 12:44 AM, ")
        self.assertEqual((m['dir'], m['text'], m['reply_to']), ('out', '?', {'sender': 'Frank', 'text': ''}))

    def test_call_in_group(self):
        self.assertEqual(self.g('Missed call, 9:00 PM')['media'], 'call')

    def test_no_sender_field_is_taken_as_outgoing(self):
        self.assertEqual(self.g('收到, 6:10 PM')['dir'], 'out')

    def test_own_message_read_by_count(self):
        m = self.g('週末見, 7:51 PM, Read 2')
        self.assertEqual((m['dir'], m['text'], m['read']), ('out', '週末見', 'Read 2'))
        m = self.g(', 7:57 PM, Read 2')
        self.assertEqual((m['dir'], m['media'], m['read']), ('out', 'sticker', 'Read 2'))
        self.assertEqual(L.norm_key('週末見, 7:51 PM, Read 2'), '週末見, 7:51 PM')

    def test_markdown_read_count(self):
        md = L.to_markdown('研究群', [self.g('週末見, 7:51 PM, Read 2'), self.g('Photos, 11:09 PM')])
        self.assertIn('| 7:51 PM | 我 | 週末見 | 2 人已讀 |', md)
        self.assertIn('| 11:09 PM | 我 | *（照片）* | 未讀 |', md)


class OwnSentTexts(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.saved = L.SENT_LOG
        L.SENT_LOG = os.path.join(self.dir.name, 'sent.json')

    def tearDown(self):
        L.SENT_LOG = self.saved
        self.dir.cleanup()

    def test_own_comma_text_in_group_is_outgoing_again(self):
        L.log_sent('食', '測試, 含逗號的群組訊息')
        m = L.parse_item('測試, 含逗號的群組訊息, 12:00 AM', '食', group=True)
        self.assertEqual(m['dir'], 'in')                      # what the name alone says
        L.mark_own(m, L.recently_sent('食'))
        self.assertEqual((m['dir'], m['sender'], m['text']), ('out', 'me', '測試, 含逗號的群組訊息'))

    def test_own_text_starting_with_contact_name_in_1to1(self):
        L.log_sent('蕭炎', '蕭炎, 你看這個')
        m = L.mark_own(L.parse_item('蕭炎, 你看這個, 9:00 PM', '蕭炎'), L.recently_sent('蕭炎'))
        self.assertEqual((m['dir'], m['text']), ('out', '蕭炎, 你看這個'))

    def test_other_chats_and_other_texts_untouched(self):
        L.log_sent('食', 'a, b')
        m = L.mark_own(L.parse_item('a, b, 9:00 PM', '別的群', group=True), L.recently_sent('別的群'))
        self.assertEqual(m['dir'], 'in')
        m = L.mark_own(L.parse_item('a, c, 9:00 PM', '食', group=True), L.recently_sent('食'))
        self.assertEqual(m['dir'], 'in')

    def test_old_entries_expire(self):
        L.log_sent('食', 'a, b')
        with open(L.SENT_LOG, encoding='utf-8') as f:
            entries = __import__('json').load(f)
        entries[0]['t'] -= L.SENT_TTL + 1
        with open(L.SENT_LOG, 'w', encoding='utf-8') as f:
            __import__('json').dump(entries, f)
        self.assertEqual(L.recently_sent('食'), set())


class Keys(unittest.TestCase):
    def test_body_strips_status_and_time(self):
        self.assertEqual(L._body('好, 那就這樣, 10:41 PM, Read'), '好, 那就這樣')
        self.assertEqual(L._body('reply., 10:23 PM, '), 'reply.')
        self.assertIsNone(L._body('December 4, 2026'))

    def test_norm_key_drops_read_status(self):
        self.assertEqual(L.norm_key('hi, 9:34 AM, Read'), 'hi, 9:34 AM')
        self.assertEqual(L.norm_key('hi, 9:34 AM, Read by 3'), 'hi, 9:34 AM')
        self.assertEqual(L.norm_key('reply., 10:23 PM, '), 'reply., 10:23 PM')
        self.assertEqual(L.norm_key('蕭炎, hi, 10:15 PM'), '蕭炎, hi, 10:15 PM')

    def test_new_since_appended(self):
        old = [L.norm_key(n) for n in ['a, 1:00 PM', 'b, 1:01 PM, Read']]
        self.assertEqual(L.new_since(old, ['a, 1:00 PM', 'b, 1:01 PM', '蕭炎, c, 1:02 PM']),
                         ['蕭炎, c, 1:02 PM'])

    def test_new_since_survives_read_status_change(self):
        old = ['x, 1:00 PM', 'mine, 1:01 PM']
        self.assertEqual(L.new_since(old, ['x, 1:00 PM', 'mine, 1:01 PM, Read']), [])

    def test_new_since_repeated_text_uses_longer_anchor(self):
        old = ['蕭炎, 早安, 9:42 AM', 'ok, 9:43 AM', '蕭炎, 早安, 9:42 AM']
        names = old + ['蕭炎, new, 9:50 AM']
        self.assertEqual(L.new_since(old, names), ['蕭炎, new, 9:50 AM'])

    def test_new_since_history_loaded_above(self):
        old = ['a, 1:00 PM', 'b, 1:01 PM']
        self.assertEqual(L.new_since(old, ['older, 9:00 AM', 'a, 1:00 PM', 'b, 1:01 PM']), [])

    def test_new_since_no_anchor(self):
        self.assertIsNone(L.new_since(['gone, 1:00 PM'], ['other, 2:00 PM']))

    def test_new_since_empty_baseline(self):
        self.assertEqual(L.new_since([], ['a, 1:00 PM']), ['a, 1:00 PM'])


class TailPolling(unittest.TestCase):
    """added_since reads the last TAIL items, and the whole list only when it must."""

    def poll(self, full, old_keys):
        full_reads = []

        def read_names(win):
            full_reads.append(1)
            return list(full)

        with mock.patch.object(L, 'read_tail', lambda win: full[-L.TAIL:]), \
                mock.patch.object(L, 'read_names', read_names):
            added, names = L.added_since(None, old_keys)
        return added, len(names), len(full_reads)

    def items(self, n, start=0):
        return [f'm{i}, 1:00 PM' for i in range(start, start + n)]

    def test_few_new_items_read_from_the_tail(self):
        full = self.items(1000) + ['Bob, hi, 1:01 PM']
        added, read, full_reads = self.poll(full, self.items(5, 995))
        self.assertEqual((added, read, full_reads), (['Bob, hi, 1:01 PM'], L.TAIL, 0))

    def test_burst_beyond_the_tail_reads_everything(self):
        full = self.items(1000) + self.items(40, 2000)
        added, read, full_reads = self.poll(full, self.items(5, 995))
        self.assertEqual((added, read, full_reads), (self.items(40, 2000), 1040, 1))

    def test_anchor_gone(self):
        full = self.items(100)
        added, _, full_reads = self.poll(full, ['unsent, 1:00 PM'])
        self.assertEqual((added, full_reads), (None, 1))

    def test_short_list_is_never_read_twice(self):
        added, read, full_reads = self.poll(self.items(3), ['unsent, 1:00 PM'])
        self.assertEqual((added, read, full_reads), (None, 3, 0))

    def test_empty_baseline_reads_everything(self):
        added, _, full_reads = self.poll(self.items(50), [])
        self.assertEqual((len(added), full_reads), (50, 1))


class Header(unittest.TestCase):
    def test_one_to_one(self):
        self.assertEqual(L.header_kind('王小明', '王小明'), {'name': '王小明', 'group': False})

    def test_group_member_counts(self):
        self.assertEqual(L.header_kind('讀書會, 4 people', '讀書會')['members'], 4)
        self.assertEqual(L.header_kind('讀書會, 1 person', '讀書會')['members'], 1)
        self.assertEqual(L.header_kind('Big Room, 1,234 people', 'Big Room')['members'], 1234)

    def test_other_names_do_not_match(self):
        self.assertIsNone(L.header_kind('讀書會2, 4 people', '讀書會'))
        self.assertIsNone(L.header_kind('Mute chat', '讀書會'))
        self.assertIsNone(L.header_kind('王小明', '王'))

    def test_name_with_regex_characters(self):
        self.assertTrue(L.header_kind('A+B (2) [*], 3 people', 'A+B (2) [*]')['group'])


class Output(unittest.TestCase):
    def test_with_dates(self):
        msgs = L.with_dates([L.parse_item(n, CHAT) for n in
                             ['October 1, 2026', '蕭炎, 早安, 9:34 AM', 'December 4, 2026', 'hi, 10:08 PM']])
        self.assertEqual([m.get('date') for m in msgs],
                         [None, 'October 1, 2026', None, 'December 4, 2026'])

    def test_markdown_escapes_and_labels(self):
        msgs = L.with_dates([L.parse_item(n, CHAT) for n in
                             ['December 4, 2026', '蕭炎, a|b, 10:00 PM', '蕭炎, Photos, 10:31 PM',
                              'ok, 10:32 PM, Read']])
        md = L.to_markdown(CHAT, msgs)
        self.assertIn('| 10:00 PM | 蕭炎 | a\\|b |  |', md)
        self.assertIn('*（照片）*', md)
        self.assertIn('| 10:32 PM | 我 | ok | 已讀 |', md)

    def test_markdown_group_escapes_names_and_html(self):
        msgs = [L.parse_item(n, '研究群', group=True) for n in
                ['Frank*5, <b>hi</b> `x`, 5:53 PM',
                 "A reply from Cat to Frank*5's message. Frank*5's original message: . Reply: ok., 6:17 PM"]]
        md = L.to_markdown('研究群', msgs)
        self.assertIn('| 5:53 PM | Frank\\*5 | &lt;b&gt;hi&lt;/b&gt; \\`x\\` |  |', md)
        self.assertIn('↩ 回覆 Frank\\*5「*（照片、貼圖或已收回）*」<br>ok', md)

    def test_quoted_line_emoji_becomes_its_alt_text(self):
        raw = ("A reply from Bob to Cat's message. Cat's original message: 今天天氣不錯。"
               '<img src="sticon://https://stickershop.line-scdn.net/x/013_key.png?v=3" width="18" '
               'height="18" alt="(funny Moon)" pid="670e" sid="013" animated="0"></img>. Reply: 對啊., 6:19 PM')
        m = L.parse_item(raw, '研究群', group=True)
        self.assertEqual(m['reply_to']['text'], '今天天氣不錯。(funny Moon)')
        self.assertEqual(m['text'], '對啊')

    def test_write_png(self):
        w, h = 3, 2
        bgra = bytes([0, 0, 255, 255]) * (w * h)              # red pixels
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'x.png')
            L.write_png(path, bgra, w, (1, 0, 3, 2))
            with open(path, 'rb') as f:
                data = f.read()
        self.assertTrue(data.startswith(b'\x89PNG\r\n\x1a\n'))
        idat = data[data.index(b'IDAT') + 4:data.index(b'IEND') - 8]
        self.assertEqual(zlib.decompress(idat), (b'\x00' + b'\xff\x00\x00' * 2) * 2)


COM_ERR = L.COMError(-2147220991, '事件無法啟動任何訂閱者', (None, None, None, 0, None))


class LineNotAnswering(unittest.TestCase):
    """What happens when a UIA call fails because LINE does not answer (seen 2026-12-09)."""

    def test_uia_timeouts_on(self):
        self.assertTrue(L.UIA_TIMEOUTS)          # CUIAutomation8 is on every supported Windows

    def test_com_error_explained(self):
        why = L.describe_error(COM_ERR)
        self.assertIn('-2147220991', why)
        self.assertIn('did not answer', why)
        self.assertEqual(L.describe_error(L.LineError('x')), 'x')

    def run_main(self, argv, fn):
        out = []
        with mock.patch.object(L, 'emit', out.append), mock.patch.object(L, 'RETRY_WAIT', 0), \
                mock.patch.object(L, 'cmd_read', fn), mock.patch('sys.stderr'):
            try:
                L.main(argv)
                code = 0
            except SystemExit as e:
                code = e.code
        return code, out

    def test_read_retried(self):
        calls = []

        def flaky(args):
            calls.append(1)
            if len(calls) < 3:
                raise COM_ERR
            L.emit({'ok': 1})
        code, out = self.run_main(['read', CHAT], flaky)
        self.assertEqual((code, out, len(calls)), (0, [{'ok': 1}], 3))

    def test_read_gives_up(self):
        calls = []

        def broken(args):
            calls.append(1)
            raise COM_ERR
        code, out = self.run_main(['read', CHAT], broken)
        self.assertEqual((code, len(calls)), (1, L.RETRIES + 1))
        self.assertIn('did not answer', out[0]['error'])

    def test_read_with_load_not_retried(self):
        calls = []

        def broken(args):
            calls.append(1)
            raise COM_ERR
        code, _ = self.run_main(['read', CHAT, '--load'], broken)
        self.assertEqual((code, len(calls)), (1, 1))

    def test_commit_error_after_enter_is_unconfirmed(self):
        """Enter was pressed: a COM error must read as "maybe sent", never as a plain error."""
        class Box:
            reads = 0

            @property
            def Value(self):
                Box.reads += 1
                if Box.reads == 1:
                    return 'hi'          # the staged-text check before Enter
                raise COM_ERR

        edit = mock.Mock()
        edit.GetValuePattern.return_value = Box()
        with mock.patch.object(L, 'chat_window', lambda *a, **k: mock.Mock()), \
                mock.patch.object(L, '_check_header', lambda *a: None), \
                mock.patch.object(L, 'message_box', lambda win: edit), \
                mock.patch.object(L, 'read_tail', lambda win: []), \
                mock.patch.object(L, 'post_click', lambda *a: None), \
                mock.patch.object(L, 'post_key', lambda *a: None), \
                mock.patch.object(L, 'log_sent', lambda *a: None), \
                mock.patch.object(L.time, 'sleep', lambda s: None):
            result = L.commit(CHAT, 'hi', timeout=0.05)
        self.assertEqual((result['ok'], result['unconfirmed'], result['box']), (False, True, None))
        self.assertIn('may have been sent', result['why'])


if __name__ == '__main__':
    unittest.main()
