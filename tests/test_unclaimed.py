import unittest
from unittest.mock import Mock, patch

from cdp_engine import panel, session, siete, unclaimed
from cdp_engine.page import ASSIST, PENDING
from raid_vision import Unsafe, VerificationRequired
from test_cdp_desk import listing, state, stub_page
from test_current_panel import screen


MESSAGE = "未確認バトルを確認して下さい。"
MODAL = "マルチバトル\n" + MESSAGE
CLICK = ["Input.dispatchMouseEvent"] * 2


def refusal(**overrides):
    return listing(text=MODAL, okDialog=MODAL, ok=[304, 518], dialog=True) | overrides


class Game:
    """Simulate the DOM states after real Page input and navigation calls."""

    def __init__(self, start, *, auto_open=True, remaining=3, repeat=False):
        self.view = start
        self.auto_open = auto_open
        self.remaining = remaining
        self.repeat = repeat
        self.loading_reads = 0
        self.inputs = []
        self.page = stub_page(siete=True)
        self.page.tab.evaluate.side_effect = self.evaluate
        self.page.tab.send.side_effect = self.send

    def evaluate(self, *args, **kwargs):
        if self.view == "refusal":
            return refusal()
        if self.view == "pending":
            if self.loading_reads:
                self.loading_reads -= 1
                return state(url=PENDING, text="読み込み中", pendingReady=False)
            return state(
                url=PENDING,
                text="未確認バトル",
                pending=[240, 240] if self.remaining else None,
                pendingReady=True,
            )
        if self.view == "result":
            return state(
                url=f"{ASSIST.split('#')[0]}#result_multi/{1000 + self.remaining}",
                resultView=True,
            )
        return screen(english=False)

    def send(self, name, params, **kwargs):
        self.inputs.append(name)
        if name == "Page.navigate":
            self.view = "pending" if params["url"] == PENDING else "finder"
            self.loading_reads = 2
        elif params["type"] == "mouseReleased":
            if self.view == "refusal":
                self.view = "pending" if self.auto_open else "finder"
                self.loading_reads = 2
            elif self.view == "pending":
                self.remaining -= 1
                self.view = "result"
        return {}

    def run(self, *, maximum=20):
        def one(script):
            script.target.require(self.page.state("panel"))
            if self.remaining or self.repeat:
                self.page.pending_entry = True
                self.view = "refusal"
                self.page.state()
            return True

        ctrl = session.Controller(
            self.page, session.Config(panel.Current(), maximum=1, unclaimed_max=maximum), Mock()
        )
        with patch.object(siete.CurrentFinder, "one", one):
            ctrl.run()
        return ctrl.count


class UnclaimedTests(unittest.TestCase):
    def test_recovers_mid_entry_and_on_restart(self):
        for start, auto_open in [("finder", True), ("refusal", False), ("pending", True)]:
            with self.subTest(start=start, auto_open=auto_open):
                game = Game(start, auto_open=auto_open)
                self.assertEqual(game.run(), 1)
                self.assertEqual(game.remaining, 0)
                self.assertFalse(game.page.pending_entry)
                self.assertEqual(game.inputs.count(CLICK[0]), 2 * (3 + (start != "pending")))
                self.assertEqual(game.view, "finder")

    def test_respects_item_cap_and_stops_on_repeated_refusal(self):
        game = Game("refusal")
        with self.assertRaisesRegex(Unsafe, "结算后仍提示"):
            game.run(maximum=2)
        self.assertEqual(game.remaining, 1)
        self.assertEqual(game.inputs.count(CLICK[0]), 6)

    def test_underlying_text_does_not_authorize_a_different_ok(self):
        page = stub_page(siete=True)
        page.tab.evaluate.return_value = refusal(okDialog="別の確認")
        result = page.state()
        self.assertFalse(page.dismiss_unclaimed(result))
        page.tab.send.assert_not_called()

    def test_refusal_may_be_detected_before_ok_but_waits_for_scoped_button(self):
        page = stub_page(siete=True)
        page.tab.evaluate.return_value = refusal(ok=None, okDialog=None)
        with self.assertRaises(unclaimed.UnclaimedLimit):
            page.state()
        page.tab.send.assert_not_called()

    def test_last_read_checks_verification_before_dismissing(self):
        page = stub_page(siete=True)
        page.tab.evaluate.side_effect = [refusal(), {"verification": True}]
        first = page.state(allow_unclaimed=True)
        with self.assertRaises(VerificationRequired):
            page.dismiss_unclaimed(first)
        page.tab.send.assert_not_called()
