"""Fixture-only coverage for the desktop single round and repeat modes."""

import json
import shutil
import subprocess
import unittest
from unittest.mock import patch

import gbf_cdp as g

TARGET = g.ONE_CYCLE_URL
POINT = {"x": 321, "y": 633, "epoch": 9}


class CycleEntryTests(unittest.TestCase):
    def setUp(self):
        self.t = 0
        self.enterContext(patch.object(g.time, "monotonic", lambda: self.t))
        self.enterContext(patch.object(g, "sleep_i", self.sleep))
        self.enterContext(patch.object(g, "rnd", return_value=0.5))
        self.enterContext(patch.object(g, "check_stop"))
        self.enterContext(patch.object(g, "note"))
        self.log = self.enterContext(patch.object(g, "log"))
        self.url = self.enterContext(patch.object(g, "page_url", return_value=TARGET))
        self.text = self.enterContext(patch.object(g, "read_text", return_value="サポーター召喚石選択\n自動選択"))
        self.read = self.enterContext(patch.object(g, "evaluate", return_value=None))
        self.click = self.enterContext(patch.object(g, "click_viewport"))
        self.nav = self.enterContext(patch.object(g, "cdp_call"))

    def sleep(self, seconds):
        self.t += seconds

    def test_wait_for_ok_even_when_english_heading_disappears(self):
        self.text.side_effect = ["Select a Support Summon\nAuto Select", "Select a Summon", "Cancel OK"]
        self.read.side_effect = [None, None, POINT]
        self.assertEqual(g._wait_one_cycle_supporter(TARGET), POINT)
        self.assertEqual(self.t, 1)
        self.assertEqual(self.log.call_count, 1)
        self.nav.assert_not_called()
        self.click.assert_not_called()

    def test_japanese_entry_and_label_free_confirmation(self):
        self.url.return_value = TARGET + "/"
        for text in ("サポーター選択", ""):
            self.text.return_value = text
            self.read.return_value = POINT
            self.assertEqual(g._wait_one_cycle_supporter(TARGET), POINT)
        self.click.assert_not_called()

    def test_summon_list_alone_does_not_select_or_reload(self):
        reason = g._run_one_cycle_round(TARGET)
        self.assertIn("已到助戰頁", reason)
        self.assertIn("45 秒", reason)
        self.assertEqual(self.t, 45)
        self.nav.assert_called_once_with("Page.navigate", {"url": TARGET}, timeout=30)
        self.click.assert_not_called()

    def test_wrong_quest_does_not_probe_or_select(self):
        self.url.return_value = TARGET.replace("104061", "104062")
        self.assertIsNone(g._wait_one_cycle_supporter(TARGET, timeout=2))
        self.read.assert_not_called()
        self.nav.assert_not_called()
        self.click.assert_not_called()

    def test_login_and_access_verification_stop_the_wait(self):
        self.text.return_value = "Select an account to log in"
        with self.assertRaises(g.NeedsLogin):
            g._wait_one_cycle_supporter(TARGET)
        self.text.side_effect = g.CaptchaDetected()
        with self.assertRaises(g.CaptchaDetected):
            g._wait_one_cycle_supporter(TARGET)
        self.click.assert_not_called()

    def test_last_instant_change_cancels_confirmation(self):
        self.click.side_effect = lambda x, y, **kw: kw["guard"](x, y)
        for new in (None, dict(POINT, x=555), dict(POINT, epoch=10), POINT):
            self.read.side_effect = [POINT, new]
            self.assertEqual(g.click_one_cycle_supporter_ok(TARGET), new == POINT)
        self.assertEqual(self.click.call_count, 4)


@unittest.skipUnless(shutil.which("node"), "Node.js needed for DOM checks")
class CycleControlsTests(unittest.TestCase):
    def test_exact_quest_button_only_in_both_languages(self):
        with patch.object(g, "evaluate", side_effect=lambda script: script):
            entry = g._supporter_ok_point(TARGET)
            retreat = g.retreat_confirm_point()
        script = r"""
        const assert = require('node:assert/strict');
        const [entry, retreat, target] = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
        global.location = {href: target};
        global.performance = {timeOrigin: 9};
        global.innerWidth = 1070;
        global.innerHeight = 1190;
        global.getComputedStyle = el => ({display: el.visible ? 'block':'none',
            pointerEvents:'auto', opacity:'1',visibility:'visible'});
        const ok = {tagName:'BUTTON', className:'btn-usual-ok', nodeType:1, visible:true,
            disabled:false, quest:104061, type:3, parentElement:null,
            contains: other => other === ok,
            getBoundingClientRect: () => ({width:190, height:48,left:226,top:609}),
            matches: sel => sel === '.btn-usual-ok' ||
              sel === '.btn-usual-ok[data-quest-id="'+ok.quest+'"][data-type-id="'+ok.type+'"]',
            closest: () => ok.disabled ? ok : null, getAttribute: () => null, hasAttribute: () => false};
        const popup={visible:true,nodeType:1,classList:{contains:()=>false},
            matches:()=>false, querySelectorAll:()=>buttons,
            innerText:'Retreat Confirmation\nOK',querySelector:()=>ok, contains:()=>false,
            getBoundingClientRect:ok.getBoundingClientRect,getAttribute:()=>null,hasAttribute:()=>false};
        let buttons=[ok], dialogs=[], hit=ok;
        global.document={elementFromPoint:()=>hit,
            querySelectorAll:sel=>sel==='.btn-usual-ok'?buttons:dialogs};
        assert.deepEqual(eval(entry), {x:321,y:633,epoch:9});
        ok.quest++; assert.equal(eval(entry), null); ok.quest--;
        ok.type++; assert.equal(eval(entry), null); ok.type--;
        ok.visible=false; assert.equal(eval(entry), null); ok.visible=true;
        ok.disabled=true; assert.equal(eval(entry), null); ok.disabled=false;
        buttons.push(ok); assert.equal(eval(entry), null); buttons.pop();
        hit=null; assert.equal(eval(entry), null); hit=ok;
        location.href=target+'2'; assert.equal(eval(entry), null); location.href=target;
        dialogs=[popup]; assert.equal(eval(entry),null);
        assert.equal(eval(retreat),null);
        location.hash='#raid/1234567890';
        location.href='https://game.granbluefantasy.jp/'+location.hash;
        document.querySelectorAll=s=>s.includes('.pop-result-withdraw')?dialogs:
            s.startsWith('#js-turn')?[{className:'num-info3'}]:[];
        for (const text of ['Retreat Confirmation', 'Are you sure you want to retreat?', '撤退確認']) {
            popup.innerText=text+'\nOK';
            assert.deepEqual(eval(retreat),{x:321,y:633,epoch:9,url:location.href,
                turn:'3',label:'OK',message:text+' OK'});
        }
        for (const text of ['OK','Cannot retreat now','Use an item?','Restore AP?']) {
            popup.innerText=text; assert.equal(eval(retreat),null);
        }
        // The screenshot has Cancel and Retreat. The latter need not have the OK class.
        const warning = 'Retreat\nLoot Collected\n0 0 0 0 0\nIf you retreat, the items, rupies, and EXP that\n' +
                        'you collected will be lost.\nCancel\nRetreat';
        popup.innerText=warning;
        const retreatButton = {...ok,innerText:'Retreat',className:'btn-red-m',matches:()=>false,
           closest:()=>null,getBoundingClientRect:()=>({width:190,height:44,left:315,top:331})};
        ok.innerText='Cancel';
        buttons=[ok,retreatButton];
        document.elementFromPoint=(x,y)=>x===410?retreatButton:ok;
        const action=eval(retreat);
        assert.equal(action.label,'Retreat');
        assert.deepEqual([action.x,action.y],[410,353]);
        ok.innerText='OK';
        assert.equal(eval(retreat),null);
        ok.innerText='Cancel';
        retreatButton.visible=false; assert.equal(eval(retreat),null); retreatButton.visible=true;
        document.elementFromPoint=()=>ok; assert.equal(eval(retreat),null);
        document.elementFromPoint=()=>retreatButton;
        popup.innerText='Retreat\nLoot Collected\nUse an item?\nCancel\nRetreat';
        assert.equal(eval(retreat),null);
        """
        subprocess.run(["node", "-e", script], check=True, encoding="utf-8",
                       input=json.dumps([entry, retreat, TARGET]))
