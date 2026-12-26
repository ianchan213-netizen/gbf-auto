# -*- coding: utf-8 -*-
"""Offline regression tests for gbf_auto logic. No real window or input is used."""
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import gbf_auto as g  # noqa: E402
from PIL import Image  # noqa: E402


class TurnSimilarityTests(unittest.TestCase):
    def test_template_self_match(self):
        img = Image.new('L', (598, 1004), 0)
        ref = Image.open(os.path.join(ROOT, 'ref_turn1.png')).convert('L')
        img.paste(ref, (150, 118))
        self.assertGreater(g.turn_sim(img), 0.999)


class CandidateTests(unittest.TestCase):
    def test_missing_hp_or_ym_is_rejected(self):
        self.assertFalse(g.ok_cand({'hp': 55, 'count': 2, 'ym': None}))
        self.assertFalse(g.ok_cand({'hp': None, 'count': 2, 'ym': 555}))
        self.assertFalse(g.ok_cand({'hp': 55, 'count': 2}))

    def test_full_party_is_rejected_even_with_high_hp(self):
        self.assertFalse(g.ok_cand({'hp': 92.0, 'count': 6, 'ym': 555}))

    def test_hp_thresholds(self):
        self.assertTrue(g.ok_cand({'hp': 50, 'count': 2, 'ym': 555}))
        self.assertFalse(g.ok_cand({'hp': 49.9, 'count': 2, 'ym': 555}))
        self.assertTrue(g.ok_cand({'hp': 70, 'count': 4, 'ym': 555}))
        self.assertFalse(g.ok_cand({'hp': 69.9, 'count': 4, 'ym': 555}))
        self.assertTrue(g.ok_cand({'hp': 90, 'count': 5, 'ym': 555}))
        self.assertFalse(g.ok_cand({'hp': 89.9, 'count': 5, 'ym': 555}))


class TextMappingTests(unittest.TestCase):
    def test_max3_dialog_is_recognised(self):
        self.assertTrue(g.is_max3_dialog('マルチバトル\n救援できるマルチバトルは最大3つまでです。\nOK'))
        self.assertTrue(g.is_max3_dialog('救援できるマルチバトルは最大３つまでです。'))
        self.assertFalse(g.is_max3_dialog('救援依頼一覧\n新着マルチ\n救援検索'))
        self.assertFalse(g.is_max3_dialog(''))

    def test_max3_dialog_stops_and_rests_before_returning_to_list(self):
        order = []
        txt = 'マルチバトル\n救援できるマルチバトルは最大3つまでです。\nOK'
        with mock.patch.object(g, 'log'), \
             mock.patch.object(g, 'click', side_effect=lambda *a: order.append(('click',) + a)) as click, \
             mock.patch.object(g.time, 'sleep', side_effect=lambda s: order.append(('sleep', s))) as sleep, \
             mock.patch.object(g, 'return_to_list', side_effect=lambda *a: order.append(('bookmark',) + a)) as back:
            self.assertTrue(g.dismiss_max3_dialog(123, txt))
        click.assert_called_once_with(123, *g.CFG['dialog_max3_ok'])
        back.assert_called_once_with(123)
        lo, hi = g.CFG['max3_rest']
        self.assertTrue(lo <= sleep.call_args.args[0] <= hi)
        self.assertEqual(order[0][0], 'click')       # 先點擊 OK
        self.assertEqual(order[1][0], 'sleep')       # 然後休息
        self.assertEqual(order[2][0], 'bookmark')    # 最後返回列表

    def test_max3_dialog_ignores_unrelated_text(self):
        with mock.patch.object(g, 'click') as click, \
             mock.patch.object(g.time, 'sleep') as sleep, \
             mock.patch.object(g, 'return_to_list') as back:
            self.assertFalse(g.dismiss_max3_dialog(123, '救援依頼一覧\n新着マルチ\n救援検索'))
        click.assert_not_called()
        sleep.assert_not_called()
        back.assert_not_called()

    def test_parse_cards_keeps_original_slot_index(self):
        txt = (
            'シエテＨＬ\n1/6\n00:30:00\nalphaからの救援依頼\n'
            'シエテＨＬ\ncountdown missing\n'
            'シエテＨＬ\n3/6\n00:20:00\ngammaからの救援依頼\n'
        )
        cards = g.parse_cards(txt)
        self.assertEqual(len(cards), 3)
        self.assertEqual(cards[0]['name'], 'alpha')
        self.assertIsNone(cards[1])
        self.assertEqual(cards[2]['name'], 'gamma')

        bands = [(555, 11.0), (669, 22.0), (785, 33.0), (901, 44.0)]
        # countdown Top (screen px) = HP centre + hp_bar_offset(8) + window top(16)
        layout = [(579, '00:30:00'), (809, '00:20:00')]
        with mock.patch.object(g, 'hp_bands', return_value=bands):
            view = g.build_view(txt, object(), layout, 16)
        self.assertEqual([v['i'] for v in view], [0, 2])
        self.assertEqual(view[0]['ym'], 555)
        self.assertEqual(view[1]['ym'], 785)   # NOT 669: broken row 1 keeps its slot
        self.assertEqual(view[1]['hp'], 33.0)

    def test_priority_1_of_6_90hp_wins_over_normal_candidate_across_scrolls(self):
        top_view = [{'i': 0, 'count': 2, 'time': '00:30:00', 'name': 'normal',
                     'hp': 60.0, 'ym': 551}]
        lower_view = [{'i': 4, 'count': 1, 'time': '00:20:00', 'name': 'priority',
                       'hp': 90.0, 'ym': 244}]
        layout1 = [(575, '00:30:00'), (691, '00:29:00'), (807, '00:28:00')]
        layout2 = [(150, '00:20:00'), (266, '00:19:00')]
        with mock.patch.object(g, 'ctrl_home', return_value=True) as home, \
             mock.patch.object(g, 'grab_rect', return_value=object()), \
             mock.patch.object(g, 'get_rect', return_value=SimpleNamespace(top=16)), \
             mock.patch.object(g, 'read_layout', side_effect=[layout1, layout2]), \
             mock.patch.object(g, 'build_view', side_effect=[top_view, lower_view]), \
             mock.patch.object(g, 'press_page_down', return_value=True) as pgdn, \
             mock.patch.object(g, 'log'), \
             mock.patch.object(g.time, 'sleep'):
            cand = g.find_candidate_on_list(123, 'txt', max_scrolls=3)
        self.assertEqual(cand['i'], 4)
        self.assertEqual(cand['ym'], 244)
        pgdn.assert_called_once_with(123)
        home.assert_not_called()   # caller already did Ctrl+Home; scan must not repeat it

    def test_normal_candidate_is_reused_after_scanning_for_priority(self):
        normal = {'i': 0, 'count': 2, 'time': '00:30:00', 'name': 'normal',
                  'hp': 60.0, 'ym': 551}
        none_view = [{'i': 4, 'count': 5, 'time': '00:20:00', 'name': 'skip',
                      'hp': 5.0, 'ym': 244}]
        layout1 = [(575, '00:30:00')]
        layout2 = [(150, '00:20:00')]
        with mock.patch.object(g, 'ctrl_home', return_value=True) as home, \
             mock.patch.object(g, 'grab_rect', return_value=object()), \
             mock.patch.object(g, 'get_rect', return_value=SimpleNamespace(top=16)), \
             mock.patch.object(g, 'read_layout', side_effect=[layout1, layout2, layout2]), \
             mock.patch.object(g, 'build_view', side_effect=[[normal], none_view, none_view]), \
             mock.patch.object(g, 'press_page_down', return_value=True) as pgdn, \
             mock.patch.object(g, 'log'), \
             mock.patch.object(g.time, 'sleep'):
            cand = g.find_candidate_on_list(123, 'txt', max_scrolls=5)
        self.assertEqual(cand['i'], 0)
        self.assertEqual(cand['ym'], 551)
        home.assert_called_once_with(123)
        self.assertEqual(pgdn.call_count, 2)   # down to bottom, then back to step 0

    def test_priority_rule(self):
        self.assertTrue(g.is_priority_candidate({'count': 1, 'hp': 90.0}))
        self.assertFalse(g.is_priority_candidate({'count': 1, 'hp': 89.9}))
        self.assertFalse(g.is_priority_candidate({'count': 2, 'hp': 99.0}))
        self.assertFalse(g.is_priority_candidate({'count': 1, 'hp': None}))

    def test_result_page_is_not_a_list_screen(self):
        result = 'QUEST RESULT\nバトルに勝利\n救援依頼一覧へ\n'
        self.assertFalse(g.is_list_screen(result))
        listing = '救援依頼一覧\n新着マルチ\n救援検索\nシエテＨＬ\n'
        self.assertTrue(g.is_list_screen(listing))


class FakeUser32:
    def __init__(self, fg=123):
        self.fg = fg
        self.events = []

    def GetForegroundWindow(self):
        return self.fg

    def GetSystemMetrics(self, idx):
        return {76: 0, 77: 0, 78: 1920, 79: 1080}.get(idx, 0)

    def mouse_event(self, *a):
        self.events.append(a)


class InputGuardTests(unittest.TestCase):
    def test_input_allowed_requires_same_fg_and_target_cursor(self):
        fake = FakeUser32()
        with mock.patch.object(g, 'user32', fake), \
             mock.patch.object(g, 'is_gbf_window', return_value=True), \
             mock.patch.object(g, 'cursor_pos', return_value=(102, 203)), \
             mock.patch.object(g, 'read_text', return_value=''):
            self.assertTrue(g.input_allowed(123, (100, 200)))
            self.assertFalse(g.input_allowed(123, (150, 200)))
            self.assertFalse(g.input_allowed(999, (100, 200)))
            fake.fg = 999
            self.assertFalse(g.input_allowed(123, (100, 200)))

    def test_input_allowed_rejects_non_gbf_window(self):
        fake = FakeUser32()
        with mock.patch.object(g, 'user32', fake), \
             mock.patch.object(g, 'is_gbf_window', return_value=False):
            self.assertFalse(g.input_allowed(123, (100, 200)))
            self.assertFalse(g.input_allowed(123))

    def _run_click(self, cursor):
        fake = FakeUser32()
        rect = SimpleNamespace(left=0, top=0, right=1920, bottom=1080)
        with mock.patch.object(g, 'user32', fake), \
             mock.patch.object(g, 'is_window', return_value=True), \
             mock.patch.object(g, 'is_gbf_window', return_value=True), \
             mock.patch.object(g, 'ensure_fg', return_value=True), \
             mock.patch.object(g, 'get_rect', return_value=rect), \
             mock.patch.object(g, 'page_bounds', return_value=(0, 0, 1920, 1080)), \
             mock.patch.object(g, 'human_move'), \
             mock.patch.object(g, 'cursor_pos', return_value=cursor), \
             mock.patch.object(g, 'read_text', return_value=''), \
             mock.patch.object(g, 'log'), \
             mock.patch.object(g.time, 'sleep'), \
             mock.patch.object(g.random, 'randint', return_value=0):
            return g.click(123, 100, 200), fake.events

    def test_click_aborts_when_mouse_moved_after_move(self):
        ok, events = self._run_click(cursor=(500, 500))
        self.assertFalse(ok)
        self.assertEqual(events, [])   # no mouse down / up at all

    def test_click_still_works_when_cursor_is_on_target(self):
        ok, events = self._run_click(cursor=(100, 200))
        self.assertTrue(ok)
        self.assertEqual([e[0] for e in events], [0x0002, 0x0004])


class HumanMoveTests(unittest.TestCase):
    def test_human_move_uses_absolute_position_when_relative_moves_undershoot(self):
        class FakeMoveUser32:
            def __init__(self):
                self.x, self.y = 100, 100
                self.set_calls = 0

            def mouse_event(self, *a):
                # simulate pointer acceleration / lost relative delta: only half arrives
                self.x += a[1] // 2
                self.y += a[2] // 2

            def SetCursorPos(self, x, y):
                self.x, self.y = x, y
                self.set_calls += 1

        fake = FakeMoveUser32()
        with mock.patch.object(g, 'user32', fake), \
             mock.patch.object(g, 'cursor_pos', side_effect=lambda: (fake.x, fake.y)), \
             mock.patch.object(g.time, 'sleep'), \
             mock.patch.object(g.random, 'random', return_value=1.0), \
             mock.patch.object(g.random, 'uniform', side_effect=lambda a, b: a):
            g.human_move(300, 400, 123, (0, 0, 1000, 1000))
        self.assertLessEqual(abs(fake.x - 300), 4)
        self.assertLessEqual(abs(fake.y - 400), 4)
        self.assertGreaterEqual(fake.set_calls, 1)


class UiaTests(unittest.TestCase):
    def test_bookmark_passes_hwnd_as_named_parameter(self):
        fake = SimpleNamespace(returncode=0, stdout=b'BOOKMARK_INVOKED', stderr=b'')
        with mock.patch.object(g.subprocess, 'run', return_value=fake) as run:
            self.assertTrue(g.do_bookmark(131462))
        args = run.call_args.args[0]
        self.assertEqual(args[args.index('-Action') + 1], 'bookmark')
        self.assertEqual(args[args.index('-Hwnd') + 1], '131462')
        self.assertEqual(args[-2:], ['-Hwnd', '131462'])

    def test_bookmark_failure_returns_false(self):
        fake = SimpleNamespace(returncode=1, stdout=b'BOOKMARK_NOT_FOUND', stderr=b'boom')
        with mock.patch.object(g.subprocess, 'run', return_value=fake), \
             mock.patch.object(g, 'log'):
            self.assertFalse(g.do_bookmark(131462))

    def test_read_text_does_not_return_stale_tmp_on_failure(self):
        old_tmp = g.TMP
        with tempfile.TemporaryDirectory() as td:
            g.TMP = os.path.join(td, '_text.tmp')
            try:
                with open(g.TMP, 'w', encoding='utf-8') as f:
                    f.write('STALE OLD TEXT')
                fake = SimpleNamespace(returncode=1, stderr=b'parse error')
                with mock.patch.object(g.subprocess, 'run', return_value=fake), \
                     mock.patch.object(g, 'log'):
                    self.assertEqual(g.read_text(), '')
                self.assertFalse(os.path.exists(g.TMP))
            finally:
                g.TMP = old_tmp

    def test_uia_script_has_utf8_bom_for_powershell_51(self):
        with open(g.UIA, 'rb') as f:
            self.assertEqual(f.read(3), b'\xef\xbb\xbf')

    def test_read_layout_parses_sorted_rows(self):
        old_layout = g.LAYOUT
        with tempfile.TemporaryDirectory() as td:
            g.LAYOUT = os.path.join(td, '_layout.tmp')
            try:
                def fake_run(args, **kw):
                    self.assertEqual(args[args.index('-Action') + 1], 'layout')
                    with open(g.LAYOUT, 'w', encoding='utf-8') as f:
                        f.write('691\t00:20:00\n575\t00:30:00\n')
                    return SimpleNamespace(returncode=0, stderr=b'')
                with mock.patch.object(g.subprocess, 'run', side_effect=fake_run):
                    rows = g.read_layout(123)
                self.assertEqual(rows, [(575, '00:30:00'), (691, '00:20:00')])
            finally:
                g.LAYOUT = old_layout

    def test_read_text_raises_captcha_detected(self):
        fake = SimpleNamespace(returncode=0, stderr=b'',
                               stdout=b'Access Verification\nEnter the verification below.\n')
        with mock.patch.object(g.subprocess, 'run', return_value=fake), \
             mock.patch.object(g.os, 'remove'):
            with self.assertRaises(g.CaptchaDetected):
                g.read_text()

    def test_captcha_markers(self):
        self.assertTrue(g.captcha_present('Access Verification\nEnter the verification below.'))
        self.assertFalse(g.captcha_present('救援依頼一覧\n新着マルチ\n救援検索'))

    def test_bat_uses_relative_paths(self):
        with open(os.path.join(ROOT, 'GBF.bat'), 'r', encoding='utf-8') as f:
            bat = f.read()
        self.assertIn('%~dp0', bat)
        self.assertNotIn('aRSir', bat)


if __name__ == '__main__':
    unittest.main(verbosity=2)
