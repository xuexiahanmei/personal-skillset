"""Unit tests for wechat_uia - no WeChat needed.

    python -m unittest discover -s wechat-bridge/tests -v

Class names and separators follow WeChat 4.2.1 (Traditional Chinese UI). Names
and texts are made up.
"""
import os
import sys
import tempfile
import unittest
import zlib
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'scripts'))
import wechat_uia as W  # noqa: E402

T, P = W.TEXT_ITEM, W.PLAIN_ITEM


def items(*names, first_id=1, top=0, h=70):
    """Message items stacked from `top`; a name may be (cls, name)."""
    out = []
    for i, n in enumerate(names):
        cls, name = n if isinstance(n, tuple) else (T, n)
        out.append(W.Item((42, first_id + i), cls, name, top + i * h, top + (i + 1) * h))
    return out


class ParseItem(unittest.TestCase):
    def test_sides(self):
        self.assertEqual(W.parse_item(T, '在嗎', 'in', '王小明'),
                         {'kind': 'message', 'dir': 'in', 'sender': '王小明', 'text': '在嗎'})
        self.assertEqual(W.parse_item(T, '在', 'out', '王小明')['sender'], 'me')

    def test_unknown_side_has_no_sender(self):
        m = W.parse_item(T, '在', 'unknown', '王小明')
        self.assertEqual((m['dir'], m['sender']), ('unknown', None))
        self.assertEqual(W.parse_item(T, '在', None, '王小明')['dir'], 'unknown')

    def test_group_member_is_not_named(self):
        m = W.parse_item(T, '在', 'in', '讀書會', group=True)
        self.assertEqual((m['dir'], m['sender']), ('in', None))

    def test_separators_and_system_notes(self):
        for t in ('23:33', '昨天 09:05', '星期一 上午 9:05', '2026年12月1日 21:00', 'Yesterday 9:05 PM'):
            self.assertEqual(W.parse_item(P, t, None, 'x')['kind'], 'time', t)
        self.assertEqual(W.parse_item(P, '你撤回了一則訊息', None, 'x')['kind'], 'system')

    def test_a_message_that_looks_like_a_time_is_a_message(self):
        self.assertEqual(W.parse_item(T, '23:33', 'in', 'x')['kind'], 'message')

    def test_other_item_classes_are_named(self):
        self.assertEqual(W.parse_item('mmui::SomethingItemView', '', 'in', 'x')['class'], 'SomethingItemView')

    def test_times_are_carried(self):
        msgs = W.with_times([W.parse_item(T, 'a', 'in', 'x'), W.parse_item(P, '23:33', None, 'x'),
                             W.parse_item(T, 'b', 'in', 'x')])
        self.assertNotIn('time', msgs[0])
        self.assertEqual(msgs[2]['time'], '23:33')


class ParseRow(unittest.TestCase):
    def test_plain(self):
        self.assertEqual(W.parse_row('王小明', '王小明\n晚點說\n23:33\n'),
                         {'name': '王小明', 'preview': '晚點說', 'time': '23:33'})

    def test_multi_line_preview(self):
        self.assertEqual(W.parse_row('王小明', '王小明\n第一行\n第二行\n昨天\n')['preview'], '第一行\n第二行')

    def test_no_messages(self):
        self.assertEqual(W.parse_row('王小明', '王小明\n\n\n'), {'name': '王小明'})

    def test_unread(self):
        r = W.parse_row('官方賬號', '官方賬號\n[10則] 某號: 標題\n22:02\n')
        self.assertEqual((r['unread'], r['preview']), (10, '某號: 標題'))


class HeaderKind(unittest.TestCase):
    def test_kinds(self):
        single, room = 'mmui::ChatTitleBarChatSingleView', 'mmui::ChatTitleBarChatRoomView'
        self.assertEqual(W.header_kind('王小明', single, '王小明'), {'group': False})
        self.assertEqual(W.header_kind('讀書會', room, '讀書會'), {'group': True})
        self.assertEqual(W.header_kind('讀書會(12)', single, '讀書會'), {'group': True, 'members': 12})

    def test_another_chat_is_refused(self):
        self.assertIsNone(W.header_kind('王小明2', 'mmui::ChatTitleBarChatSingleView', '王小明'))
        self.assertIsNone(W.header_kind('', '', '王小明'))

    def test_a_name_that_ends_in_a_number(self):
        self.assertEqual(W.header_kind('讀書會(2)', 'mmui::ChatTitleBarChatSingleView', '讀書會(2)'), {'group': False})


class AvatarSide(unittest.TestCase):
    W_, H_ = 500, 60

    def buf(self, *boxes, bg=(250, 250, 250)):
        b = bytearray(bytes(bg + (255,)) * (self.W_ * self.H_))
        for x0, x1, colour in boxes:
            for y in range(4, 56):
                for x in range(x0, x1):
                    b[(y * self.W_ + x) * 4:(y * self.W_ + x) * 4 + 3] = bytes(colour)
        return bytes(b)

    def side(self, b, y0=10, y1=42):
        return W.avatar_side(b, self.W_, 0, self.W_, y0, y1, 1.0)

    def test_sides(self):
        for bg in ((250, 250, 250), (25, 25, 25)):                      # light, dark
            left, right = (22, 58, (90, 60, 30)), (442, 478, (90, 60, 30))
            self.assertEqual(self.side(self.buf(left, (66, 300, (255, 255, 255)), bg=bg)), 'in')
            self.assertEqual(self.side(self.buf(right, (120, 434, (150, 240, 160)), bg=bg)), 'out')

    def test_unclear(self):
        both = self.buf((22, 58, (90, 60, 30)), (442, 478, (90, 60, 30)))
        self.assertEqual(self.side(both), 'unknown')                    # a picture as background
        self.assertEqual(self.side(self.buf()), 'unknown')              # nothing drawn
        self.assertEqual(self.side(both, 10, 14), 'unknown')            # avatar row off screen
        self.assertEqual(self.side(both[:2000]), 'unknown')             # window shrunk meanwhile

    def test_scroll_bar_at_the_edge(self):
        bar = (494, 500, (120, 120, 120))
        self.assertEqual(self.side(self.buf((22, 58, (90, 60, 30)), bar)), 'in')
        self.assertEqual(self.side(self.buf((442, 478, (90, 60, 30)), bar)), 'out')


def msgs(text):
    return [(T, c) for c in text]


class NewMessages(unittest.TestCase):
    """new_on_screen by ids; after_tail by texts."""

    def up(self, its, by):
        return [i._replace(top=i.top - by, bottom=i.bottom - by) for i in its]

    def test_repeated_text_is_new(self):
        old = items('1', '1', '1')
        now = self.up(old, 70)[1:] + items('1', first_id=1, top=140)      # with the id of the one that left
        self.assertEqual(W.new_on_screen(old, now), now[2:])

    def test_nothing_new(self):
        old = items('a', 'b')
        self.assertEqual(W.new_on_screen(old, old), [])

    def test_older_message_with_the_last_ones_id_and_text(self):
        # Scrolled up: an older "好" now has the id the last "好" had.
        old = items('x', 'y', 'z', '好')
        self.assertIsNone(W.new_on_screen(old, items('p', '好', 'q', 'r', first_id=3)))
        self.assertIsNone(W.new_on_screen(old, items('好', 'q', 'r', 's', first_id=4)))

    def test_scrolled_up_a_little(self):
        old = items('x', 'y', 'z')
        self.assertIsNone(W.new_on_screen(old, self.up(items('w', first_id=9), 0) + self.up(old, -70)))

    def test_unsent_goes_by_texts(self):
        old = items('a', 'b', 'c')
        self.assertIsNone(W.new_on_screen(old, old[:2] + items((P, '對方撤回了一則訊息'), first_id=9, top=140)))

    def test_relabelled_separator(self):
        old = items((P, '23:50'), 'a', 'b')
        now = [old[0]._replace(name='昨天 23:50')] + old[1:] + items('c', first_id=9, top=210)
        self.assertEqual([i.name for i in W.new_on_screen(old, now)], ['c'])

    def test_after_tail(self):
        self.assertEqual(W.after_tail(msgs('abcdef'), msgs('xxabcdefgh')), 8)
        self.assertEqual(W.after_tail(msgs('abcdef'), msgs('cdefgh')), 4)          # its start not read yet
        self.assertIsNone(W.after_tail(msgs('abcdef'), msgs('fghijk')))            # one match is not enough

    def test_after_tail_with_messages_unsent(self):
        self.assertEqual(W.after_tail(msgs('abcdef'), msgs('abcdfgh')), 5)         # f is not new
        self.assertEqual(W.after_tail(msgs('abcdef'), msgs('abcdxy')), 4)
        self.assertIsNone(W.after_tail(msgs('abcdef'), msgs('abcxyz')))

    def test_after_tail_with_a_repeat_in_the_burst(self):
        self.assertEqual(W.after_tail(msgs('uvabc好'), msgs('uvabc好p好q')), 6)

    def test_after_tail_that_was_the_whole_chat(self):
        self.assertEqual(W.after_tail(msgs('a'), msgs('aba')), 1)
        self.assertEqual(W.after_tail([], msgs('ab')), 0)


class MergeUp(unittest.TestCase):
    def test_overlap(self):
        a, b, c, d = items('1', '1', '1', '2')
        before = [[c._replace(top=0), 'out'], [d._replace(top=70), 'unknown']]
        acc = list(before)
        self.assertEqual(140, W.merge_up(acc, [[a, 'in'], [b, 'in'], [c, 'out'], [d, 'out']]))
        self.assertEqual([(r[0].rid[1], r[1]) for r in acc], [(1, 'in'), (2, 'in'), (3, 'out'), (4, 'out')])

    def test_id_reused_at_the_top_for_the_same_text(self):
        # On screen: ids 1, 2, 3. After scrolling up by one: id 3 came back at the top.
        acc = [[W.Item((42, n), T, '1', i * 70, (i + 1) * 70), 'out'] for i, n in enumerate((1, 2, 3))]
        cur = [[W.Item((42, n), T, '1', i * 70, (i + 1) * 70), 'out'] for i, n in enumerate((3, 1, 2))]
        self.assertEqual(W.merge_up(acc, cur), 70)
        self.assertEqual(len(acc), 4)

    def test_heights_changed(self):
        prev = [[i, 'in'] for i in items('a', 'b', 'c')]
        cur = [[i, 'in'] for i in items('x', 'a', first_id=20)] + [[i, 'in'] for i in items('b', first_id=30, top=300)]
        self.assertIsNotNone(W.merge_up(prev, cur))
        self.assertEqual([r[0].name for r in prev], ['x', 'a', 'b', 'c'])
        same = [[i, 'in'] for i in items('1', '1', '1')]
        self.assertIsNone(W.merge_up(same, [[i, 'in'] for i in items('1', '1', '1', h=95)]))    # ambiguous

    def test_gap(self):
        acc = [[items('x')[0], 'in']]
        self.assertIsNone(W.merge_up(acc, [[items('y', first_id=7)[0], 'in']]))
        self.assertEqual(len(acc), 1)


class FakeClock:
    """Stands in for the time module: sleeping only moves the clock."""

    def __init__(self):
        self.now = 1000.0

    def time(self):
        self.now += 0.001
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class FakeChat:
    """A message list of which `size` items are on screen, with ids reused as WeChat reuses them."""

    def __init__(self, names, size=5):
        self.names, self.size, self.pos = list(names), size, 0        # pos: items below the screen
        self.late = []                                                # arrive during the next wheel up
        self.jump = False
        self.aligned = False                                          # items end at the view's end anywhere
        self.fail = None                                              # raised by the next snapshot
        self.blank = False
        self.page = 0                                                 # items loaded at a time (0: all)
        self.loaded = self.salt = 0

    def add(self, *names):
        self.names += names

    def screen(self, *_):
        if self.blank:
            return []
        end = len(self.names) - self.pos
        start = max(0, end - self.size)
        off = 10 if self.pos and not self.aligned else 0                                   # not aligned unless at the bottom
        out = []
        for i in range(start, end):
            cls, name = self.names[i] if isinstance(self.names[i], tuple) else (T, self.names[i])
            top = (i - start) * 70 + off
            out.append(W.Item((42, (i + self.salt) % (self.size + 2)), cls, name, top, top + 70))
        return out

    def wheel(self, _win, _lst, notches, gap=0):
        if notches > 0 and self.late:
            self.add(*self.late)
            self.pos = 0 if self.jump else self.pos + len(self.late)  # one's own message: to the bottom
            self.late = []
            if self.jump:
                return
        self.pos = min(max(self.pos + notches, 0), max(0, len(self.names) - self.size))
        if self.page and self.pos + self.size > self.loaded:
            self.loaded += self.page                                  # older messages: all ids change
            self.salt += 3

    def snapshot(self, win, lst):
        if self.fail:
            error, self.fail = self.fail, None
            raise error
        return self.screen(), {W.key(i): 'in' for i in self.screen()}

    def patches(self):
        view = SimpleNamespace(bottom=self.size * 70, top=0)
        lst = SimpleNamespace(BoundingRectangle=view)
        return [mock.patch.object(W, 'time', FakeClock()),
                mock.patch.object(W, 'message_list', lambda win: lst),
                mock.patch.object(W, 'read_items', self.screen),
                mock.patch.object(W, 'post_wheel', self.wheel),
                mock.patch.object(W, 'settle', lambda *a, **k: self.screen()),
                mock.patch.object(W, 'shown', mock.MagicMock()),
                mock.patch.object(W, 'snapshot', self.snapshot)]


class PoolChat(FakeChat):
    """A FakeChat whose freed ids go straight to the next items that come in."""

    def __init__(self, names, size=8):
        super().__init__(names, size)
        self.ids, self.free = {}, list(range(size + 4))

    def screen(self, *_):
        its = super().screen()
        start = len(self.names) - self.pos - len(its)
        shown = range(start, start + len(its))
        for i in [i for i in self.ids if i not in shown]:
            self.free.append(self.ids.pop(i))
        for i in shown:
            if i not in self.ids:
                self.ids[i] = self.free.pop()
        return [it._replace(rid=(42, self.ids[i])) for i, it in zip(shown, its)]


def texts(rows):
    return [r[0].name for r in rows]


class Scrolling(unittest.TestCase):
    CHAT = FakeChat

    def setUp(self):
        self.chat = self.CHAT([f'm{i}' for i in range(40)])
        for p in self.chat.patches():
            p.start()
            self.addCleanup(p.stop)

    def watched(self, tail=None):
        w = W.Watched('c', tail)
        self.assertEqual(w.start(None)[1], None)
        return w

    def assertNew(self, watched, *names):
        """The next poll reports exactly `names`, the one after it nothing."""
        rows, event = watched.poll(None)
        self.assertEqual((texts(rows), event), (list(names), None))
        self.assertEqual(watched.poll(None), ([], None))

    def test_collect_all(self):
        rows, complete = W.collect(None)
        self.assertEqual(texts(rows), self.chat.names)
        self.assertTrue(complete)
        self.assertEqual(self.chat.pos, 0)                             # back at the bottom

    def test_collect_some_with_repeats(self):
        self.chat.names = ['1'] * 40
        rows, complete = W.collect(None, want=12)
        self.assertGreaterEqual(len(rows), 12)
        self.assertLess(len(rows), 12 + self.chat.size)
        self.assertFalse(complete)

    def test_collect_while_pages_load(self):
        for names in ([f'm{i}' for i in range(40)], ['1'] * 40, ['好', 'ok', '好'] * 13):
            self.chat.names, self.chat.page, self.chat.loaded = names, 9, 9
            rows, complete = W.collect(None)
            self.assertEqual((texts(rows), complete), (names, True))

    def test_collect_wants_the_side_of_the_top_item(self):
        real = self.chat.snapshot

        def cut(win, lst):                                             # the top item is cut off
            its, sides = real(win, lst)
            return its, {**sides, W.key(its[0]): 'unknown'}
        with mock.patch.object(W, 'snapshot', cut):
            rows, _ = W.collect(None, want=5)
        self.assertEqual({r[1] for r in rows[-5:]}, {'in'})

    def test_collect_scrolls_back_after_an_error(self):
        self.chat.pos = 9
        self.chat.fail = W.WeChatError('x')
        with self.assertRaises(W.WeChatError):
            W.collect(None)
        self.assertEqual(self.chat.pos, 0)

    def test_batches(self):
        w = self.watched()
        self.assertEqual(w.poll(None), ([], None))
        for n in (1, 3, 5, 12):
            new = [f'n{n}-{i}' for i in range(n)]
            self.chat.add(*new)
            self.assertNew(w, *new)

    def test_repeated_texts(self):
        self.chat.names = ['好'] * 9
        w = self.watched()
        for n in (1, 2, 3):
            self.chat.add(*['好'] * n)
            self.assertNew(w, *['好'] * n)
        self.chat.add('p', '好', 'q', 'r', '好', 's', '好')
        self.assertNew(w, 'p', '好', 'q', 'r', '好', 's', '好')

    def test_the_user_scrolls_up_past_the_same_text(self):
        # Every seventh message is "好", so each older one gets the id of the last one.
        self.chat.names = ['好' if i % 7 == 4 else f'm{i}' for i in range(40)]
        w = self.watched()
        for pos in range(1, 36):
            self.chat.pos = pos
            self.assertEqual(w.poll(None)[0], [], pos)
        self.chat.add('new')
        self.chat.pos = 0
        self.assertNew(w, 'new')

    def test_scrolled_is_said_once(self):
        w = self.watched()
        self.chat.pos = 20
        self.assertEqual([w.poll(None)[1] for _ in range(4)], [None, 'scrolled', None, None])

    def test_restart(self):
        tail = self.watched().tail
        self.assertEqual(self.watched(tail).tail, tail)
        self.chat.add(*[f'n{i}' for i in range(9)])
        w = W.Watched('c', tail)
        self.assertEqual(texts(w.start(None)[0]), [f'n{i}' for i in range(9)])
        self.assertEqual(w.poll(None), ([], None))

    def test_unsent_while_no_watch_ran(self):
        tail = self.watched().tail
        self.chat.names[-2] = (P, '對方撤回了一則訊息')
        self.chat.add('g')
        self.assertEqual(texts(W.Watched('c', tail).start(None)[0]), ['g'])

    def test_unsent_during_a_watch(self):
        w = self.watched()
        self.chat.names[-1] = (P, '對方撤回了一則訊息')
        self.assertEqual([r[0].cls for r in w.poll(None)[0]], [P])
        self.chat.add('m39')                                           # and sent again
        self.assertNew(w, 'm39')

    def test_messages_during_a_catch_up(self):
        for jump in (False, True):
            for n in (1, 4, 11):
                w, self.chat.jump = self.watched(), jump
                a, b = [[f'{c}{n}-{jump}-{i}' for i in range(k)] for c, k in (('a', 9), ('b', n))]
                self.chat.add(*a)
                self.chat.late = b
                self.assertEqual([t for _ in range(4) for t in texts(w.poll(None)[0])], a + b)

    def test_a_reply_during_a_catch_up_with_the_text_of_an_older_one(self):
        # The reply can get the id of the same reply higher up. The other text of the
        # chat must come out once, in order, and nothing that was there before.
        for at in range(1, 12):
            for n in range(3, 14):
                self.chat.names, self.chat.pos = [f'p{i}' for i in range(20)], 0
                self.chat.names[-at] = 'R'
                w = self.watched()
                new = [f'n{i}' for i in range(n)]
                self.chat.add(*new)
                self.chat.late, self.chat.jump = ['R'], True
                polls = [w.poll(None) for _ in range(4)]
                seen = [t for rows, _ in polls for t in texts(rows)]
                sent = [] if self.chat.late else ['R']                 # no scrolling, no reply
                self.assertEqual(seen, new + sent, (at, n, polls))
                self.chat.late = []

    def test_items_that_end_where_the_view_does(self):
        self.chat.aligned = True
        rows, complete = W.collect(None)
        self.assertEqual((texts(rows), complete), (self.chat.names, True))

    def test_error_right_after_a_catch_up(self):
        w = self.watched()
        self.chat.add(*[f'n{i}' for i in range(12)])
        with mock.patch.object(w, '_screen', side_effect=[w._screen(W.message_list(None)), W.WeChatError('busy')]):
            rows, event = w.poll(None)
        self.assertEqual((texts(rows), event), ([f'n{i}' for i in range(12)], None))
        self.assertNew(w)

    def test_part_of_the_tail_repeated_in_the_new_messages(self):
        for old, new in (('Rabc RR', 'xRaRRe'), ('好好a好好b', '好好好好x')):
            old = old.replace(' ', '')
            self.chat.names = [f'm{i}' for i in range(20)] + list(old)
            tail = self.watched().tail
            self.assertEqual(tail, msgs(old))
            self.chat.add(*new)
            self.assertEqual(texts(W.Watched('c', tail).start(None)[0]), list(new))

    def test_message_below_the_screen_before_the_first_poll(self):
        w = W.Watched('c')
        w.start(None, 'c\nm39\n')
        with mock.patch.object(w, '_sync', return_value=(['found'], None)):
            self.assertEqual(w.poll(None, 'c\nnew\n'), (['found'], None))

    def test_screens_that_never_join(self):
        w = self.watched()
        self.chat.add(*[f'n{i}' for i in range(12)])
        with mock.patch.object(W, 'merge_up', lambda *a: None):
            self.assertEqual(w.poll(None), ([], 'resync'))             # nothing old comes out as new
            rows, _ = W.collect(None, want=12)
        self.assertIn('gap', [r[0].cls for r in rows])

    def test_error_during_a_catch_up(self):
        w = self.watched()
        self.chat.add(*[f'n{i}' for i in range(9)])
        self.chat.fail = W.WeChatError('minimized')
        with self.assertRaises(W.WeChatError):
            w.poll(None)
        self.chat.pos = 12                                             # and the list stayed scrolled up
        self.assertNew(w, *[f'n{i}' for i in range(9)])

    def test_error_while_reading_the_side(self):
        w = self.watched()
        self.chat.add('new')
        self.chat.fail = W.WeChatError('minimized')
        with self.assertRaises(W.WeChatError):
            w.poll(None)
        self.assertNew(w, 'new')

    def test_blank_reads(self):
        w = self.watched()
        self.chat.blank = True
        self.assertEqual(w.poll(None), ([], None))
        self.chat.blank = False
        self.assertEqual(w.poll(None), ([], None))
        self.chat.blank = True                                         # blank from the start
        w = self.watched()
        self.assertIsNone(w.tail)
        self.chat.blank = False
        self.assertEqual(w.poll(None), ([], 'resync'))                 # not 5 "new" messages
        self.chat.add('new')
        self.assertNew(w, 'new')

    def test_chat_with_only_a_note(self):
        self.chat.names = [(P, '你已添加了對方')]
        w = self.watched()
        self.assertEqual(w.poll(None), ([], None))
        self.chat.add('hi')
        self.assertNew(w, 'hi')

    def test_message_below_the_screen(self):
        # The list did not follow a new message down; only the chat list shows it.
        w = self.watched()
        self.assertEqual(w.poll(None, 'c\nm39\n'), ([], None))
        real, stuck = self.chat.screen, self.chat.screen()
        self.chat.add('new')
        with mock.patch.object(W, 'read_items', lambda lst: stuck):
            self.assertEqual(w.poll(None, 'c\nm39\n'), ([], None))

        def wheel(*a, **k):                                            # scrolling shows it
            W.read_items = real
        with mock.patch.object(W, 'read_items', lambda lst: stuck), mock.patch.object(W, 'post_wheel', wheel):
            self.assertEqual(texts(w.poll(None, 'c\nnew\n')[0]), ['new'])

    def test_known_messages_gone(self):
        with mock.patch.object(W, 'CATCHUP', 20):
            w = W.Watched('c', [(T, f'gone{i}') for i in range(6)])
            self.assertEqual(w.start(None), ([], 'resync'))
        self.chat.add('new')
        self.assertNew(w, 'new')

    def test_new_rows_around_a_gap(self):
        gap = [W.Item(None, 'gap', '', 0, 0), None]
        rows = [[i, 'in'] for i in items(*'abcdefg')] + [gap] + [[i, 'in'] for i in items('h', 'i')]
        self.assertEqual(texts(W.rows_after(msgs('abcdef'), rows)), ['g', '', 'h', 'i'])


class ScrollingWithPooledIds(Scrolling):
    CHAT = PoolChat


class WatchCommand(unittest.TestCase):
    """cmd_watch with stand-in chats: what it prints, and what it keeps in the state file."""

    def run_watch(self, plan, state=None, names=('A', 'B'), **flags):
        """`plan`: {chat: [result of start, results of poll...]}; an exception is raised."""
        out = []

        class Fake(W.Watched):
            def _next(self):
                r = plan[self.name].pop(0) if plan[self.name] else ([], None)
                if isinstance(r, Exception):
                    raise r
                self.tail = (self.tail or []) + [(T, i[0].name) for i in r[0]]
                return r

            def start(self, win, row=None):
                r = self._next()
                self.started = True
                return r

            def poll(self, win, row=None):
                return self._next()
        clock = FakeClock()
        args = SimpleNamespace(names=list(names), state=state, minutes=flags.pop('minutes', 0.1), interval=1.5,
                               all=False, no_open=False, reopen=False, **flags)
        with mock.patch.multiple(W, Watched=Fake, emit=out.append, chat_window=mock.Mock(), time=clock,
                                 _require_header=lambda w, n: {'group': False},
                                 main_window=mock.Mock(side_effect=W.WeChatError('tray')),
                                 recently_sent=lambda chat, text: text == 'mine?'):
            try:
                W.cmd_watch(args)
            except W.WeChatError as e:
                out.append(e)
        return out

    def row(self, name, side='in', cls=T):
        return [W.Item((1,), cls, name, 0, 70), side]

    def test_only_incoming_is_reported(self):
        out = self.run_watch({'A': [([], None), ([self.row('mine', 'out'), self.row('hi'), self.row('?', 'unknown'),
                                                  self.row('mine?', 'unknown'), self.row('23:50', None, P)], None)]},
                             names=['A'])
        got = [(e['text'], e['dir'], e.get('maybe_own')) for e in out if e['event'] == 'message']
        self.assertEqual(got, [('hi', 'in', None), ('?', 'unknown', None), ('mine?', 'unknown', True)])
        self.assertEqual(out[-1], {'event': 'stopped'})

    def test_a_chat_that_fails_to_start(self):
        with tempfile.TemporaryDirectory() as d:
            state = os.path.join(d, 's.json')
            W._write_json(state, {'B': [[T, 'old']], 'C': [[T, 'other']]})
            bad = W.WeChatError('did not open')
            out = self.run_watch({'A': [([self.row('new1')], None)], 'B': [bad, bad, ([self.row('b')], None)]}, state)
            self.assertEqual([(e['event'], e['chat']) for e in out[:-1]],
                             [('watching', 'A'), ('message', 'A'), ('error', 'B'), ('watching', 'B'), ('message', 'B')])
            self.assertTrue(out[1]['catchup'] and out[4]['catchup'])
            saved = W._load_state(state)
        self.assertEqual(saved, {'A': [(T, 'new1')], 'B': [(T, 'old'), (T, 'b')], 'C': [(T, 'other')]})

    def test_no_chat_at_all(self):
        out = self.run_watch({'A': [W.WeChatError('x')]}, names=['A'])
        self.assertIsInstance(out[-1], W.WeChatError)

    def test_error_then_back(self):
        bad = W.WeChatError('closed')
        out = self.run_watch({'A': [([], None), bad, bad, ([self.row('hi')], None)]}, names=['A'])
        self.assertEqual([e['event'] for e in out], ['watching', 'error', 'back', 'message', 'stopped'])

    def test_malformed_state(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 's.json')
            for text in ('', '[]', '{"A": 3}', '{"A": [["x"]]}'):
                with open(path, 'w') as f:
                    f.write(text)
                self.assertEqual(W._load_state(path), {}, text)

    def test_write_failure_does_not_raise(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(W.os, 'replace', side_effect=PermissionError), \
                mock.patch.object(W.sys, 'stderr'), mock.patch.object(W, 'time', FakeClock()):
            self.assertFalse(W._write_json(os.path.join(d, 's.json'), {}))
            self.assertEqual(os.listdir(d), [])


class ChatList(unittest.TestCase):
    """walk_rows and open_chat on a chat list that shows five rows at a time."""

    def open(self, names, name, bump=None, timeout=60):
        """What open_chat double-clicks, or its error. `bump`: a row that moves to the top meanwhile."""
        opened, top, bump = [], [0], [bump]
        names = list(names)

        def rows(lst):
            return [W.Row((42, i % 6), 'row', n, n + '\n\n\n', (i - top[0]) * 80, (i - top[0] + 1) * 80, i)
                    for i, n in enumerate(names) if top[0] <= i < top[0] + 5]

        def wheel(win, lst, notches, gap=0):
            notches = max(min(notches, 7), -7)                         # most of a long burst is lost
            if notches < 0 and bump[0] is not None and top[0] >= 4 and scan[0]:
                names.insert(0, names.pop(bump[0]))
                bump[0] = None
            top[0] = min(max(top[0] - notches, 0), max(0, len(names) - 5))
        scan = [False]
        lst = SimpleNamespace(BoundingRectangle=SimpleNamespace(top=0, bottom=400))
        with mock.patch.multiple(W, walk_rows=W.walk_rows, main_window=mock.Mock(), session_list=lambda m: lst, read_rows=rows,
                                 post_wheel=wheel, shown=mock.MagicMock(), time=FakeClock(),
                                 _double_click=lambda m, ctrl: opened.append(ctrl),
                                 find_windows=lambda *a: ['win'], chat_header=lambda *a: {'group': False}):
            read, ended = W.walk_rows(None, lst)
            self.assertEqual(([r.name for r in read], ended), (names, True))
            top[0], scan[0] = 0, True
            walk = W.walk_rows
            W.walk_rows = lambda m, l: walk(m, l, timeout=timeout)
            try:
                W.open_chat(name)
            except W.WeChatError as e:
                return str(e)
            finally:
                self.assertEqual(top[0], 0)
        return opened

    def test_open(self):
        names = [f'c{i}' for i in range(23)]
        self.assertEqual(self.open(names, 'c0'), [0])
        self.assertEqual(self.open(names, 'c17'), [17])
        self.assertIn('no chat named', self.open(names, 'c'))

    def test_two_chats_with_one_name(self):
        names = [f'c{i}' for i in range(23)]
        names[2] = names[20] = '王小明'                                 # far apart, and with the same id
        self.assertIn('2 chats are called', self.open(names, '王小明'))
        for lower in range(8, 23):                                      # the lower one moves up during the scan
            names = [f'c{i}' for i in range(23)]
            names[2] = names[lower] = '王小明'
            self.assertIn('2 chats are called', self.open(names, '王小明', bump=lower), lower)

    def test_a_list_too_long_to_check(self):
        names = [f'c{i}' for i in range(200)]
        self.assertIn('too long', self.open(names, 'c1', timeout=3))


class FakeBox:
    """A message box that takes posted input; `on_read` may change it like a user would."""

    def __init__(self, value='', drop='', on_read=None):
        self.text, self.drop, self.on_read, self.enters = value, drop, on_read, 0
        self.reads = 0

    @property
    def Value(self):
        self.reads += 1
        if self.on_read:
            self.on_read(self)
        return self.text

    def GetValuePattern(self):
        return self

    def type(self, _win, text):
        self.text += ''.join(c for c in text if c not in self.drop)

    def key(self, _win, vk):
        if vk == W.VK_BACK:
            self.text = self.text[:-1]
        elif vk == W.VK_RETURN:
            self.enters += 1
            self.sent, self.text = self.text, ''


class Sending(unittest.TestCase):
    def test_text_checks(self):
        self.assertEqual(W.check_text('a\r\nb'), 'a\nb')
        self.assertEqual(W.check_text('❤️ [微笑]'), '❤️ [微笑]')
        for bad in ('', '  \n', 'hi 😀', 'a\tb', 'a\x1bb'):
            with self.assertRaises(W.WeChatError):
                W.check_text(bad)

    def test_find_sent(self):
        before = items('a', 'b')
        self.assertIsNone(W.find_sent(before, before, 'b'))               # it was already there
        now = before + items('b', first_id=9, top=140)
        self.assertEqual(W.find_sent(before, now, 'b'), 2)
        self.assertEqual(W.find_sent(before, now + items((P, '對方拒收'), first_id=20), 'b'), 2)
        self.assertIsNone(W.find_sent(before, before + items('c', first_id=9), 'b'))

    def test_find_sent_with_a_reused_id(self):
        before = items('ok', 'x', 'y')
        now = items('x', 'y', first_id=2) + items('ok', first_id=1, top=140)
        self.assertEqual(W.find_sent(before, now, 'ok'), 2)

    def patched(self, box, header=True, rows=(), reads=None, enter=None):
        def key(win, vk):
            box.key(win, vk)
            if enter and vk == W.VK_RETURN:
                enter()
        return mock.patch.multiple(
            W, time=FakeClock(), chat_window=mock.Mock(), message_box=lambda w: box, message_list=mock.Mock(),
            chat_header=lambda w, n: {'group': False} if header else None, post_text=box.type, post_key=key,
            post_click=mock.Mock(), read_items=reads or (lambda lst: items('a')), log_sent=mock.Mock(),
            session_list=mock.Mock(), main_window=mock.Mock(),
            read_rows=lambda lst: [SimpleNamespace(name=n) for n in rows])

    def test_stage(self):
        box = FakeBox()
        with self.patched(box):
            self.assertEqual(W.stage('c', 'hi\r\nyou'), 'hi\nyou')
        self.assertEqual((box.text, box.enters), ('hi\nyou', 0))

    def test_stage_and_commit_refuse(self):
        for kwargs in ({'header': False}, {'rows': ['c', 'x', 'c']}):
            for fn, box in ((W.stage, FakeBox()), (W.commit, FakeBox('hi'))):
                before = box.text
                with self.patched(box, **kwargs), self.assertRaises(W.WeChatError):
                    fn('c', 'hi')
                self.assertEqual((box.text, box.enters), (before, 0))
        box = FakeBox('draft')
        with self.patched(box), self.assertRaises(W.WeChatError):
            W.stage('c', 'hi')
        with self.patched(box), self.assertRaises(W.WeChatError):
            W.commit('c', 'hi')
        self.assertEqual((box.text, box.enters), ('draft', 0))

    def test_stage_erases_only_its_own_text(self):
        box = FakeBox(drop='x')
        with self.patched(box), self.assertRaisesRegex(W.WeChatError, 'nothing was sent$'):
            W.stage('c', 'axb')
        self.assertEqual(box.text, '')

        def user(b):
            if b.text == 'hello':
                b.text += ' and my own words'
        box = FakeBox(on_read=user)
        with self.patched(box), self.assertRaisesRegex(W.WeChatError, 'still holds'):
            W.stage('c', 'hello')
        self.assertEqual(box.text, 'hello and my own words')

    def test_stage_says_when_a_draft_may_be_left(self):
        def broken(b):
            if len(b.text) > 1:
                raise W.WeChatError('gone')
        with self.patched(FakeBox(on_read=broken)), self.assertRaisesRegex(W.WeChatError, 'may still hold'):
            W.stage('c', 'hello')

    def test_commit_reads_the_box_last(self):
        def user(b):
            if b.reads == 2:                                   # typed after the first look at the box
                b.text += ' wait'
        box = FakeBox('hi', on_read=user)
        with self.patched(box), self.assertRaises(W.WeChatError):
            W.commit('c', 'hi')
        self.assertEqual(box.enters, 0)

    def commit(self, now, keep=False, error=None):
        """Commit 'b' in a chat that shows 'a'; after Enter it shows `now`."""
        box, state = FakeBox('b'), {'now': items('a')}

        def enter():
            state['now'] = now
            if keep:
                box.text = 'b'

        def reads(lst):
            if box.enters and error:
                raise error
            return state['now']
        with self.patched(box, reads=reads, enter=enter):
            r = W.commit('c', 'b')
        self.assertEqual(box.enters, 1)
        return r

    def test_commit_sent(self):
        r = self.commit(items('a', 'b'))
        self.assertEqual((r['ok'], r.get('notes')), (True, None))
        self.assertEqual(self.commit(items('a', 'b', (P, '對方拒收了你的訊息')))['notes'], ['對方拒收了你的訊息'])

    def test_commit_not_sent(self):
        r = self.commit(items('a'), keep=True)
        self.assertEqual((r['ok'], r['unconfirmed']), (False, False))

    def test_commit_unclear(self):
        cases = [self.commit(items('a')),                                    # box empty, no bubble
                 self.commit(items('a', 'b'), keep=True),                    # bubble, but the box looks full
                 self.commit(items('a'), error=W.WeChatError('hung')),
                 self.commit(items('a'), error=RuntimeError('anything'))]    # never "nothing sent"
        for r in cases:
            self.assertEqual((r['ok'], r['unconfirmed']), (False, True), r)

    def test_enter_that_only_breaks_the_line(self):
        for now in (items('a'), items('a', 'b')):                       # also when the contact writes the same
            box = FakeBox('b')
            reads = lambda lst: now if box.enters else items('a')      # noqa: E731

            def enter():
                box.text = 'b\n'
            with self.patched(box, reads=reads, enter=enter):
                r = W.commit('c', 'b')
            self.assertFalse(r['ok'])
        self.assertTrue(r['unconfirmed'])

    def test_send_says_when_a_draft_is_left(self):
        args = SimpleNamespace(name='c', text='hello', stage=False)
        with mock.patch.multiple(W, stage=lambda n, t: t, commit=mock.Mock(side_effect=W.WeChatError('busy'))), \
                self.assertRaisesRegex(W.WeChatError, 'may still hold the text'):
            W.cmd_send(args)

    def test_sent_log(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(W, 'SENT_LOG', os.path.join(d, 's.json')):
            W.log_sent('A', '秘密')
            self.assertEqual((W.recently_sent('A', '秘密'), W.recently_sent('B', '秘密')), (True, False))
            with open(W.SENT_LOG, encoding='utf-8') as f:
                self.assertNotIn('秘密', f.read().encode().decode('unicode_escape'))


class Output(unittest.TestCase):
    def test_markdown(self):
        md = W.to_markdown('王小明', [{'kind': 'time', 'text': '23:33'},
                                   {'kind': 'message', 'dir': 'in', 'sender': '王小明', 'text': 'a|b\nc'},
                                   {'kind': 'message', 'dir': 'in', 'sender': None, 'text': '', 'class': 'XItemView'}])
        self.assertIn('| | **23:33** |', md)
        self.assertIn('| 王小明 | a\\|b<br>c |', md)
        self.assertIn('| （群組成員） | *（XItemView）*', md)

    def test_png(self):
        bgra = bytes([1, 2, 3, 255]) * 12
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'x.png')
            W.write_png(path, bgra, 4, (1, 1, 3, 3))
            with open(path, 'rb') as f:
                data = f.read()
        i = data.index(b'IDAT')
        size = int.from_bytes(data[i - 4:i], 'big')
        self.assertEqual(zlib.decompress(data[i + 4:i + 4 + size]), (b'\x00' + bytes([3, 2, 1]) * 2) * 2)


if __name__ == '__main__':
    unittest.main()
