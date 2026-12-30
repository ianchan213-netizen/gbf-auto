"""Two-panel Finder tests with an offline CDP tab and deterministic DOM snapshots."""
import unittest
from unittest.mock import Mock, patch

from cdp_engine import battle, dual, panel, session
from cdp_engine.dual import HEXA, ZERO
from cdp_engine.page import ASSIST, CancelSelection, TargetChanged
from desk_rules import protection_rules, run_rules
from raid_vision import Unsafe, VerificationRequired
from test_cdp_desk import BATTLE, row, state, stub_page
from test_current_panel import screen


CONFIG = session.Config(panel.Current(dual=True), maximum=2, skip_cutin=False)
ENTRY = ASSIST.split("#")[0] + "#quest/supporter_raid/123/900/1/2/0/7"
SWITCHES = {"3": [240, 300], "4": [350, 300]}


def finder(boss=ZERO, hp=15, **changes):
    card = row(name=boss.name, capacity=6, key="123", count=5, hp=hp)
    return screen(boss.name, 6, slot=boss.slot, cards=[card], switches=SWITCHES) | changes


def salute(lang="en", **changes):
    return state(dialog=True, salute={"lang": lang, "point": [332, 642]},
                 ok=[332, 642]) | changes


def clicks(page):
    return [(p["x"], p["y"]) for (method, p), _ in page.tab.send.call_args_list
            if method == "Input.dispatchMouseEvent" and p["type"] == "mouseReleased"]


class DualFinderTests(unittest.TestCase):
    def test_bilingual_aliases_and_exact_limits(self):
        for boss, names in (
            (ZERO, ("Dark Rapture Zero", "Dark Rupture Zero", "ダーク・ラプチャー・ゼロ")),
            (HEXA, ("Hexachromatic Hierarch", "天元たる六色の理")),
        ):
            card = finder(boss)["cards"][0]
            for name in names:
                self.assertTrue(boss.eligible(card | dict(name=name, hp=boss.maximum_hp)))
            self.assertTrue(boss.eligible(card | dict(count=1, hp=.01)))
            for bad in [dict(hp=boss.maximum_hp+.001), dict(hp=None), dict(hp=0),
                        dict(hp=True), dict(hp=-2), dict(hp=float("nan")), dict(joined=True),
                        dict(name=boss.name+" Extra"), dict(count=0), dict(count=None),
                        dict(count=6), dict(capacity=18), dict(key=""), dict(time="00:00:00")]:
                self.assertFalse(boss.eligible(card | bad), bad)

    def test_mixed_stale_and_wrong_panels_are_never_joined(self):
        snapshot = finder()
        for changes in [dict(slot=3), dict(slot=-1), dict(panelVisible=False), dict(busy=True),
                        dict(url=BATTLE), dict(dialog=True), dict(ok=[2, 3]),
                        dict(targets=[ZERO.name, HEXA.name]), dict(capacities=[6, 18])]:
            self.assertIsNone(dual.candidate(snapshot | changes, ZERO), changes)
        self.assertIsNotNone(dual.candidate(snapshot | dict(slot=None), ZERO))

    def test_fresh_check_does_not_lose_still_eligible_5_of_6(self):
        old = finder()
        selected = old["cards"][0] | dict(count=3, hp=19)
        check = lambda fresh: dual.recheck(fresh, ZERO, selected)
        page = stub_page(siete=True)
        for bad in [dict(count=6), dict(hp=0), dict(hp=20.01), dict(joined=True),
                    dict(key="other"), dict(point=[241, 430]), dict(i=4)]:
            page.tab.evaluate.return_value = old | dict(cards=[selected | bad])
            with self.assertRaises(TargetChanged):
                page.finder_choice(old, check)
        page.tab.evaluate.return_value = old | dict(cards=[selected, selected])
        with self.assertRaises(TargetChanged):
            page.finder_choice(old, check)
        page.tab.send.assert_not_called()
        page.tab.evaluate.return_value = old
        page.finder_choice(old, check)
        self.assertEqual(clicks(page), [(240, 430)])

    def test_readonly_verification_and_safe_stop_cancel_inputs(self):
        page = stub_page(siete=True, readonly=True)
        shot = finder()
        page.tab.evaluate.return_value = shot
        dual.preview(page.state("dual"), Mock())
        with self.assertRaises(Unsafe):
            page.finder_choice(shot, lambda _: [240, 430])
        page.readonly = False
        page.tab.evaluate.return_value = {"verification": True}
        with self.assertRaises(VerificationRequired):
            page.finder_choice(shot, lambda _: [240, 430])
        page.tab.evaluate.return_value = shot
        page.runtime = Mock(stop_requested=True)
        with self.assertRaises(CancelSelection):
            page.finder_choice(shot, lambda _: [240, 430])
        page.tab.send.assert_not_called()

    def test_empty_unmarked_panels_rotate_and_a_late_match_cancels_switch(self):
        page = stub_page(siete=True)
        script = dual.DualFinder(page, CONFIG, Mock())
        page.tab.evaluate.return_value = finder(slot=None, cards=[], capacities=[], targets=[])
        for _ in range(3):
            self.assertFalse(script.one())
        self.assertEqual(clicks(page), [(350, 300), (240, 300), (350, 300)])
        page.tab.evaluate.side_effect = [finder(hp=21), finder(hp=19)]
        self.assertFalse(script.one())
        self.assertEqual(len(clicks(page)), 3)
        self.assertLess(max(c.args[0] for c in page.sleep.call_args_list), .5)

    def test_only_scroll_if_eligible_card_below_the_fold(self):
        page = stub_page(siete=True)
        script = dual.DualFinder(page, CONFIG, Mock())
        shown = finder(HEXA, 40)
        hidden = shown["cards"][0] | dict(point=None)
        page.tab.evaluate.side_effect = [finder(HEXA, 95, more=True, below=[hidden]),
                                         shown, shown, shown]
        with patch.object(script, "_enter", return_value=True) as enter:
            self.assertTrue(script.one())
            enter.assert_called_once_with(shown, HEXA, shown["cards"][0])
        self.assertIn('("next")', page.tab.evaluate.call_args_list[2].args[0])

    def test_real_controller_two_raids_from_rotation_to_return(self):
        page = stub_page(siete=True)
        page._capture = Mock()
        log = []
        party = state(url=ENTRY, full=None, turn=None, text="EP: 10 >> 5 OK Cancel",
                      cancel=[100, 700], ok=[350, 700], partyDialog=True, dialog=True)
        scenes = [
            finder(hp=21), finder(HEXA, 40), party, state(turn=None, full=None),
            salute("ja", epoch=2, turn=4), state(epoch=2, turn=4),
            finder(HEXA, 41, epoch=3), finder(hp=20, epoch=3), party, state(),
            state(turn=2, active=True),
        ]
        index = 0
        stale = [False]
        actions = []

        def read(*args, **kwargs):
            if stale[0] and index == 7 and '"dual"' in args[0]:
                stale[0] = False
                return finder(HEXA, 15, slot=4, epoch=3)
            return scenes[index]

        def send(method, params, **kwargs):
            nonlocal index
            if method == "Input.dispatchMouseEvent":
                if params["type"] == "mousePressed":
                    return {}
                actions.append((params["x"], params["y"]))
            else:
                actions.append(method)
            index += 1
            stale[0] = index == 7
            return {}

        page.tab.evaluate.side_effect = read
        page.tab.send.side_effect = send
        controller = session.Controller(page, CONFIG, log.append)
        controller.run()
        self.assertEqual(actions, [(240, 300), (240, 430), (350, 700), "Page.reload",
                                   (332, 642), "Page.navigate", (350, 300),
                                   (240, 430), (350, 700), (120, 415)])
        self.assertEqual(controller.count, 2)
        self.assertFalse(page.pending_entry)
        self.assertEqual(page._capture.call_count, 2)
        self.assertTrue(any("応援する" in m for m in log))
        self.assertTrue(any("TURN 2" in m for m in log))
        self.assertEqual(sum("达标到点房" in m for m in log), 2)

    def test_expired_or_full_raid_single_ok_then_continue_without_a_reload(self):
        from cdp_engine.limits import RoomFull, handle_full
        for text in ("Battle\nThis raid battle has ended. You can't participate.\nOK",
                     "バトル\n参戦人数が上限に達しました。\nOK", "終了しているマルチバトルです。"):
            page = stub_page(siete=True)
            page.pending_entry = True
            closed = finder(dialog=True, ok=[202, 425], text=text, okDialog=text)
            page.tab.evaluate.side_effect = [closed, closed, closed, finder()]
            with self.assertRaises(RoomFull) as err:
                page.state("dual")
            handle_full(page, err.exception.state, Mock())
            self.assertEqual(clicks(page), [(202, 425)])
            self.assertFalse(page.pending_entry)
            self.assertEqual(page.tab.send.call_count, 2)

    def test_rules_reflect_this_mode_and_ordinary_mode_still_available(self):
        opts = dict(minutes=45, backend="cdp")
        rules = dict(run_rules("join", CONFIG, **opts))
        self.assertEqual(rules["人數／HP 門檻"], dual.RULE)
        protect = dict(protection_rules("join", CONFIG, **opts))
        self.assertIn("應援優先", protect)
        self.assertNotIn("全局戰鬥刷新", protect)
        self.assertIn("全局戰鬥刷新", dict(protection_rules("join", panel.Current(), **opts)))


class DualBattleTests(unittest.TestCase):
    def test_when_already_visible_salute_precedes_full_turn_and_refresh(self):
        for lang, boss in [("en", ZERO), ("ja", HEXA), ("en", HEXA)]:
            page = stub_page(siete=True)
            prompt = salute(lang, turn=2)
            page.tab.evaluate.side_effect = [prompt, prompt, prompt, state(turn=2)]
            dual.engage(page, boss, ENTRY, Mock())
            self.assertEqual(clicks(page), [(332, 642)])
            self.assertEqual(page.tab.send.call_count, 2)

    def test_hexa_no_salute_reload_once_then_full_to_turn_two(self):
        page = stub_page(siete=True)
        page.pending_entry = True
        after = state(epoch=2)
        page.tab.evaluate.side_effect = [state(), state(), state(), after, after, after,
                                         *[state(turn=2, epoch=2)]*4]
        dual.engage(page, HEXA, ENTRY, Mock())
        self.assertEqual(clicks(page), [(120, 415)])
        self.assertEqual(page.tab.send.call_args_list[0].args[0], "Page.reload")
        self.assertEqual(page.tab.send.call_count, 3)

    def test_salute_on_last_check_before_reload_and_after_full(self):
        for boss, start in [(HEXA, [state()]), (ZERO, [state()]*3)]:
            page = stub_page(siete=True)
            page.pending_entry = True
            page.tab.evaluate.side_effect = [*start, salute(), salute(), salute(), state()]
            dual.engage(page, boss, ENTRY, Mock())
            want = [(120, 415)] if boss == ZERO else []
            self.assertEqual(clicks(page), want + [(332, 642)])
            self.assertEqual(page.tab.send.call_count, 2*(len(want)+1))

    def test_salute_stuck_only_pressed_once(self):
        page = stub_page(siete=True)
        page.tab.evaluate.return_value = salute()
        with self.assertRaisesRegex(Unsafe, "未重复"):
            dual.engage(page, ZERO, ENTRY, Mock())
        self.assertEqual(clicks(page), [(332, 642)])

    def test_no_blind_click_on_unavailable_or_changed_dialog_or_wrong_battle(self):
        for scene in (state(url=BATTLE+"9"), salute(salute={"lang":"en","point":None}),
                      {"verification":True}):
            page = stub_page(siete=True)
            page.tab.evaluate.return_value = scene
            with self.assertRaises((Unsafe, VerificationRequired)):
                dual.engage(page, ZERO, ENTRY, Mock())
            page.tab.send.assert_not_called()
        page = stub_page(siete=True)
        page.tab.evaluate.return_value = state(dialog=True, ok=[332, 642])
        self.assertFalse(page.press_salute(salute()))
        page.tab.send.assert_not_called()

    def test_normal_finder_handles_the_same_wipe_dialog(self):
        for function in (battle.water_turn, battle.full_turn):
            page = stub_page(siete=True)
            page.tab.evaluate.side_effect = [salute(), salute(), state()]
            function(page, Mock(), **({"skip_cutin": False} if function == battle.full_turn else {}))
            self.assertEqual(clicks(page), [(332, 642)])

    def test_japanese_reward_explanation_is_not_a_victory(self):
        from cdp_engine import policy
        text = ("参戦メンバーの応援\nこのマルチバトルの参戦メンバーを応援することで、"
                "残りのメンバーに以下の強化効果が得られます。\nダブルアタック確率UP\n"
                "※自分が全滅した場合でも残りのメンバーが\nバトルに勝利することで\n"
                "自分も報酬と経験値を得られます。\nキャンセル 応援する")
        self.assertFalse(policy.is_result(text, BATTLE))
        self.assertTrue(policy.is_result("バトルに勝利しました", BATTLE))
        page = stub_page(siete=True)
        prompt = salute("ja", text=text)
        page.tab.evaluate.side_effect = [prompt, prompt, state()]
        dual.engage(page, HEXA, ENTRY, Mock())
        self.assertEqual(clicks(page), [(332, 642)])

    def test_late_salute_before_navigating_back(self):
        page = stub_page(siete=True)
        page.control_notice = Mock()
        page.tab.evaluate.side_effect = [salute(), salute(), state(), state()]
        page.navigate(ASSIST)
        self.assertEqual(clicks(page), [(332, 642)])
        self.assertEqual(page.tab.send.call_args_list[-1].args[0], "Page.navigate")

    def test_preset_wait_and_confirmation_share_the_same_raid_guard(self):
        import gbf_cdp as g
        snapshot = salute("ja")
        with (patch.object(g, "battle_state", return_value=snapshot),
              patch.object(g, "check_stop"), patch.object(g, "stop_requested", return_value=False),
              patch.object(g, "sleep_i"), patch.object(g, "set_phase"),
              patch.object(g, "_battle_state_raw", side_effect=[snapshot, snapshot, state()]),
              patch.object(g, "log"), patch.object(g, "return_to_list") as back,
              patch.object(g, "click_viewport", side_effect=lambda x,y,**kw: kw["guard"](x,y)) as click):
            ready = g.wait_battle_ready(1)
            self.assertTrue(g._finish_raid_salute(ready, BATTLE))
            click.assert_called_once()
            self.assertEqual(click.call_args.args, (332, 642))
            back.assert_called_once()
            with self.assertRaises(g.salute.SaluteError):
                g._finish_raid_salute(snapshot, BATTLE+"2")
            with self.assertRaises(g.CaptchaDetected):
                g._finish_raid_salute(snapshot | {"verification_form": True}, BATTLE)
            click.assert_called_once()
