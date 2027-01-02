// Offline checks only. No browser, account or network.
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const assert = require('node:assert/strict');
const assets = name => fs.readFileSync(path.join(__dirname, '../cdp_engine', name), 'utf8');
const checks = assets('targets.js').trim();
const source = assets('page.js').replace('/*__TARGET_CHECKS__*/', () => checks)
  .replace('null/*__GOLD_BRICKS__*/', () => assets('drops.js').trim())
  .replace('null/*__FORM_JS__*/', () => assets('verification_form.js').trim())
  .replace('null/*__VERIFICATION__*/', () => assets('verification.json'));
const origin = 'https://game.granbluefantasy.jp';
const objects = new Map();
const hits = new Map();
const box = {scrollHeight: 2400, clientHeight: 900, scrollTop: 0};
const document = {
  body: {innerText: '救援依頼一覧 新着マルチ 救援検索 シエテＨＬ'},
  scrollingElement: box,
  querySelector: selector => objects.get(selector)?.[0] || null,
  querySelectorAll: selector => objects.get(selector) || [],
  elementFromPoint: (x,y) => hits.get(x+','+y),
};
const location = {origin, hash:'#quest/assist', href:origin+'/#quest/assist'};
const context = {
  document, location, performance:{timeOrigin:100}, innerWidth:590, innerHeight:900,
  getComputedStyle:e=>({display:'block',visibility:'visible',opacity:e.hidden?'0':'1',pointerEvents:e.noPointer?'none':'auto'})
};
const probe = vm.runInNewContext('('+source+')', context);
const goldDrops = vm.runInNewContext('('+assets('drops.js')+')', context);
const goldRow = (key, from) => ({
  getAttribute: name => ({'data-key':key,'data-from':from})[name],
  querySelector: selector => selector.includes('.txt-count') ? {textContent:'x2'} : null,
});
const goldRoot = {querySelectorAll: () => [goldRow('17_20004'), goldRow('10_20004', 'contents')]};
location.hash = '#result_multi/detail/47703141639/2/1/0';
assert.equal(goldDrops(goldRoot, () => true).quantity, 2);
location.hash = '#result_multi/47703141639';
assert.equal(goldDrops(goldRoot, () => true).quantity, 0);
const englishLoot = (name, key) => ({
  getAttribute: attr => ({'data-item-name':name, 'data-key':key, 'data-from':'contents'})[attr],
  querySelector: () => null,
});
const englishRoot = {querySelectorAll: () => [
  englishLoot('Gold Brick', '17_20004'),
  englishLoot('Gold Brick', undefined),
  englishLoot('Gold Nugget', undefined),
  englishLoot('Gold Brick', '10_20004'),
]};
assert.equal(goldDrops(englishRoot, () => true).quantity, 2);
location.hash = '#quest/assist';
const canHit = vm.runInNewContext('(() => {'+checks+';return __interactable;})()', context);
function element(x,y, text) {
  const el = {
    nodeType:1, hasAttribute:()=>false, dataset:{}, textContent:text, innerText:text,
    closest:()=>null, contains:hit=>hit===el, matches:()=>false, querySelector:()=>null, getAttribute:()=>null,
    getBoundingClientRect:()=>({left:x-40,top:y-25,width:80,height:50}),
  };
  hits.set(x+','+y,el);
  return el;
}
// Test the exact code inlined by both clients, with an overlay and a nested action.
const parent = element(210,60,'');
parent.className='box btn-multi-raid';
const gauge = element(105,60,'');
gauge.parentElement=parent;
const cover = element(105,60,'');
cover.parentElement=parent;
assert.equal(canHit(gauge),true);
cover.tagName='BUTTON';
assert.equal(canHit(gauge),false);
cover.tagName='DIV';
cover.parentElement=element(300,90,'');
assert.equal(canHit(gauge),false);
cover.parentElement=parent;
gauge.noPointer=true;
assert.equal(canHit(gauge),false);
gauge.noPointer=false;
parent.hasAttribute=k=>k==='inert';
assert.equal(canHit(gauge),false);
parent.hasAttribute=()=>false;
gauge.closest=selector=>selector.includes('disabled') ? gauge : null;
assert.equal(canHit(gauge),false);
gauge.closest=()=>null;
hits.delete('105,60');
assert.equal(canHit(gauge),false);
const lookup = document.elementFromPoint;
document.elementFromPoint=()=>{throw new Error('document changed');};
assert.equal(canHit(gauge),false);
document.elementFromPoint=lookup;
const card = element(230,445,'');
card.className='btn-multi-raid';
const fields = {
  '.txt-raid-name':{textContent:'シエテＨＬ'},
  '.txt-request':{textContent:'room'},
  '.prt-flees-in':{textContent:'参戦者 １ / ６人'},
  '.prt-raid-gauge-inner':{style:{width:'92.5%'}},
};
card.querySelector = s=>fields[s];
objects.set('div.btn-multi-raid',[card]);
const visible = probe('list');
assert.equal(visible.cards.length,1);
assert.equal(visible.cards[0].count,1);
assert.equal(visible.cards[0].hp,92.5);
assert.equal(visible.cards[0].key,'room');
assert.equal(visible.cards[0].name,'シエテHL');
assert.equal(box.scrollTop,0);
fields['.prt-flees-in'].textContent='11/6';
assert.equal(probe('list').cards[0].count,null);
fields['.txt-raid-name'].textContent='Wings of Terror (Impossible)';
fields['.prt-flees-in'].textContent='12/30';
document.body.innerText='Backup Requests Finder Wings of Terror (Impossible)';
assert.equal(probe('list').cards[0].count,12);
assert.equal(probe('list').cards[0].capacity,30);
fields['.prt-flees-in'].textContent='1/6';
assert.equal(probe('list').cards[0].count,null);
fields['.txt-raid-name'].textContent='Seofon (Impossible)';
assert.equal(probe('list').cards[0].count,1);
assert.equal(probe('list').cards[0].capacity,6);
fields['.txt-raid-name'].textContent='Wings of Terror';
assert.equal(probe('list').cards.length,0);
// Dynamic selection reads the visible game preset without switching tabs.
const tab = element(310,240,'');
tab.className='btn-search-switch slot3 active';
objects.set('.btn-search-switch',[tab]);
fields['.txt-raid-name'].textContent='Lv. 200   別のボスＨＬ';
fields['.prt-flees-in'].textContent='３ / １８';
assert.equal(probe('panel').panelVisible,true);
assert.equal(probe('panel').slot,3);
assert.equal(probe('panel').cards[0].name,'別のボスHL');
assert.equal(probe('panel').cards[0].capacity,18);
assert.equal(probe('panel').cards[0].count,3);
assert.equal(probe('panel').atListTop,true);
box.scrollTop = 70;
assert.equal(probe('panel').atListTop,false);
box.scrollTop = 0;
tab.className='btn-search-switch slot3';
assert.equal(probe('panel').slot,null);
tab.getAttribute=key=>key==='aria-selected'?'true':null;
assert.equal(probe('panel').slot,3);
fields['.prt-flees-in'].textContent='EP 1/2';
assert.equal(probe('panel').cards[0].count,null);
assert.equal(probe('panel').capacities.length,0);
fields['.prt-flees-in'].textContent='1/6';
fields['.txt-raid-name'].textContent='シエテＨＬ';
element(230,445,'overlay');
assert.equal(probe('list').cards.length,0);
probe('next');
assert.equal(box.scrollTop,765);
probe('top');
assert.equal(box.scrollTop,0);
document.body.innerText='Backup Requests Finder You can only provide backup in up to three raid battles at once.';
probe('next');
assert.equal(box.scrollTop,0);
document.body.innerText='救援依頼一覧 新着マルチ 救援検索 シエテＨＬ';
probe('next');
assert.equal(box.scrollTop,765);
probe('top');
for (const src of ['https://example.invalid/captcha', 'https://example.invalid/_sec/cp_challenge/',
                   'https://example.invalid/cdn-cgi/l/chk_123', 'https://challenges.cloudflare.com/']) {
  objects.set('iframe',[{src}]);
  assert.equal(probe('next').verification,true);
  assert.equal(box.scrollTop,0);
}
objects.delete('iframe');
objects.set('#challenge-form',[{}]);
assert.equal(probe('next').verification,true);
objects.delete('#challenge-form');
const priorText=document.body.innerText;
for (const label of ['Just a Moment', 'Checking your browser', 'ロボットではありません', '請完成驗證']) {
  document.body.innerText=priorText+' '+label;
  assert.equal(probe('next').verification,true);
  assert.equal(box.scrollTop,0);
}
document.body.innerText=priorText;
objects.set('iframe',[{src:'https://example.invalid/captcha'}]);
assert.equal(probe('next').verification,true);
assert.equal(box.scrollTop,0);
objects.clear();
location.hash='#quest/supporter_raid/50/305411/1/2/0/7';
location.href=origin+'/'+location.hash;
document.body.innerText='EP: 2 >> 0\nDrop Items';
const cancel=element(182,755,'Cancel');
const ok=element(416,755,'OK');
objects.set('.btn-usual-cancel',[cancel]);
objects.set('.btn-usual-ok',[ok]);
assert.deepEqual([...probe('state').cancel],[182,755]);
assert.deepEqual([...probe('state').ok],[416,755]);
assert.equal(probe('state').controlsBlocked,false);
assert.equal(probe('state').okDialog,null);
// A compact raid entry can be a popup. Its own cost and button pair matter.
const compact=element(241,590,"Auto Select\nEP: 10 >> 8\nDrop Items\nCancel OK");
compact.querySelectorAll=()=>[ok,cancel];
objects.set('.pop-show,.prt-popup,.pop-usual,[role="dialog"]',[compact]);
ok.closest=cancel.closest=s=>s.includes('.pop-show')?compact:null;
assert.equal(probe('state').partyDialog,true);
compact.innerText='おまかせ編成\nBP：２ → ０\nアイテム情報\nキャンセル OK';
assert.equal(probe('state').partyDialog,true);
assert.deepEqual([...probe('state').partyBp],[2,0]);
document.body.innerText='サポーター\nBP: 2 → 0\nアイテム情報';
compact.innerText='別の確認\nキャンセル OK';
assert.equal(probe('state').partyBp,undefined);
compact.innerText='Refill EP? Cancel OK';
assert.equal(probe('state').partyDialog,false);
ok.closest=cancel.closest=()=>null;
objects.delete('.pop-show,.prt-popup,.pop-usual,[role="dialog"]');
assert.deepEqual([...probe('state').partyBp],[2,0]);
document.body.innerText='サポーター\ncb\nBP: 2 → 0\nこのクエストではエリクシールは使用できません';
const deckButtons = {className:'prt-btn-deck'};
ok.closest = s => s === '.btn-usual-ok.se-quest-start' ? ok :
  s === '.pop-deck.supporter_raid > .prt-btn-deck' ? deckButtons :
  s === '.pop-deck.supporter_raid .prt-btn-deck .btn-usual-ok.se-quest-start' ? ok : null;
cancel.closest = s => s === '.btn-usual-cancel' ? cancel : null;
cancel.parentElement = deckButtons;
assert.equal(probe('state').raidDeck,true);
assert.deepEqual([...probe('state').partyBp],[2,0]);
cancel.parentElement = null;
assert.equal(probe('state').raidDeck,true);
assert.equal(probe('state').partyBp,undefined);
const supporterHash = location.hash;
location.hash = '#raid_multi/50';
location.href = origin + '/' + location.hash;
assert.equal(probe('state').staleEntryOk,true);
ok.closest = cancel.closest = () => null;
assert.equal(probe('state').staleEntryOk,undefined);
location.hash = supporterHash;
location.href = origin + '/' + location.hash;
const fullMessage = "Battle\nThis raid battle is full. You can't participate.\nOK";
const popup = element(300,520,fullMessage);
const topOK = element(300,621,'OK');
popup.querySelectorAll=()=>[topOK];
topOK.closest=s=>s.includes('.pop-show') ? popup : null;
objects.set('.pop-show,.prt-popup,.pop-usual,[role="dialog"]',[popup]);
objects.set('.btn-usual-ok',[ok,topOK]);
assert.equal(probe('state').okDialog,null);
hits.delete('416,755');
hits.delete('182,755');
assert.equal(probe('state').okDialog,fullMessage);
assert.deepEqual([...probe('state').ok],[300,621]);
const secondary = element(110,620,'Cancel');
popup.querySelectorAll=()=>[topOK,secondary];
assert.equal(probe('state').okDialog,null);
objects.delete('.pop-show,.prt-popup,.pop-usual,[role="dialog"]');
hits.set('416,755',ok);
hits.set('182,755',cancel);
objects.set('.btn-usual-ok',[ok,element(400,420,'OK')]);
assert.equal(probe('state').controlsBlocked,true);
objects.clear();
cancel.textContent='';
cancel.getAttribute=key=>key==='data-buton-name'?'Cancel':null;
objects.set('button,a,[role="button"],[class*="btn-"],[data-buton-name],[data-button-name]',[cancel,ok]);
assert.deepEqual([...probe('state').cancel],[182,755]);
assert.deepEqual([...probe('state').ok],[416,755]);
cancel.getAttribute=key=>key==='data-buton-name'?'キャンセル':null;
assert.deepEqual([...probe('state').cancel],[182,755]);
element(416,755,'cover');
assert.equal(probe('state').controlsBlocked,true);
assert.equal(probe('state').ok,null);
objects.clear();
location.hash='#raid_multi/42';
location.href=origin+'/'+location.hash;
document.body.innerText='Koenig Dekret';
objects.set('#js-turn-num-count > div',[{className:'num-info1'},{className:'num-info2'}]);
const full=element(120,420,'FULL');
full.matches=s=>s.includes('aria-pressed="true"');
objects.set('.btn-auto',[full]);
assert.equal(probe('state').turn,12);
assert.equal(probe('state').active,true);
assert.equal(probe('state').fullOff,false);
full.matches=s=>s.includes('.btn-auto-off');
assert.equal(probe('state').fullOff,true);
assert.equal(probe('state').active,false);
objects.set('.btn-auto',[full,element(188,420,'FULL')]);
assert.equal(probe('state').full,null);
objects.set('.btn-auto',[full]);
full.matches=s=>s.includes('aria-pressed="true"');
assert.equal(probe('state').cutin,'');
const skill=element(290,250,'ケーニヒ・ベシュテレン');
const container=element(281,245,skill.textContent);
container.querySelector=()=>skill;
objects.set('.txt-cutin-party,.prt-cutin',[container,skill]);
assert.equal(probe('state').cutin,skill.textContent);
skill.noPointer=true;
assert.equal(probe('state').cutin,skill.textContent);
skill.hidden=true;
assert.equal(probe('state').cutin,'');
location.origin='https://example.invalid';
assert.equal(probe('state').outside,true);
console.log('CDP list, scroll, challenge stop, FULL, turn and visible cut-in checks passed.');

// Recent can contain several copies of one raid. A name, the player's
// display name and a 6/6 label must not be treated as Joined badges.
location.origin=origin;
objects.clear();
location.href=origin+'/#quest/assist';
location.hash='#quest/assist';
document.body.innerText="Backup Requests Recent Finder Raids Event";
const recentButton=element(107,220,"Recent");
const finderButton=element(347,220,"Finder");
const uiSelector='button,a,[role="tab"],[role="button"],div,li,span';
const filters=[element(120,299,"Raids"),element(348,299,"Event")];
objects.set(uiSelector,[recentButton,finderButton,...filters]);
const cost=element(371,450,"6/6");
const badge=element(371,580,"Joined");
const hidden=element(371,600,"Joined");
hidden.hidden=true;
const icon=element(371,710,"");
icon.className="ico-joined";
const host=element(371,840,"Joined");
host.closest=sel=>sel.includes('.txt-request')?{}:null;
const shown=[cost,badge,icon,host,hidden].map((marker,i)=>{
 const row=element(221,450+i*130,"Seofon");
 row.querySelector=s=>s==='.txt-raid-name'?{textContent:"Seofon (Impossible)"}:null;
 row.querySelectorAll=()=>[marker];
 row.dataset.raidId=String(100+i);
 return row;
});
objects.set('div.btn-multi-raid',shown);
const recentView=probe('recent');
assert.equal(recentView.view,"recent");
assert.deepEqual([...recentView.finderTab],[347,220]);
assert.deepEqual([...recentView.recentRows].map(x=>x.joined),[false,true,true,false,false]);
objects.set(uiSelector,[recentButton,finderButton]);
assert.equal(probe('recent').view,null);
objects.set('.btn-search-switch',[element(224,330,"1st")]);
assert.equal(probe('recent').view,"finder");
assert.equal(probe('recent').recentRows.length,0);
// Post-reload Finder can show only the inactive Recent tab as text.
// Names of internal actions do not override visible labels.
recentButton.getAttribute=k=>k==='data-button-name'?'assist-recent':null;
objects.set(uiSelector,[recentButton]);
assert.equal(probe('recent').view,null);
objects.set('.btn-search-refresh',[element(424,294,'')]);
document.body.innerText='Backup\n Requests Recent Settings Battles Seofon (Impossible)';
const restored=probe('recent');
assert.equal(restored.view,'finder');
assert.deepEqual([...restored.recentTab],[107,220]);
assert.equal(restored.recentRows.length,0);
objects.set(uiSelector,[recentButton,...filters]);
assert.equal(probe('recent').view,null);
objects.set(uiSelector,[recentButton,element(211,220,'Recent')]);
assert.equal(probe('recent').view,null);
objects.set(uiSelector,[recentButton,finderButton]);
objects.delete('.btn-search-refresh');
recentButton.getAttribute=()=>null;
objects.delete('.btn-search-switch');
recentButton.innerText="新着マルチ";
finderButton.innerText="救援検索";
recentButton.className="tab active";
document.body.innerText="救援依頼一覧 新着マルチ 救援検索";
badge.innerText="参戦中";
assert.equal(probe('recent').recentRows[1].joined,true);
document.body.innerText+=" CAPTCHA";
box.scrollTop=0;
assert.equal(probe('recentMore').verification,true);
assert.equal(box.scrollTop,0);
console.log('Recent tab detection and Joined markers OK.');
objects.clear();
document.body.innerText='Backup Requests Recent Finder';
const promptField=element(200,530,'');
promptField.tagName='INPUT';
promptField.type='text';
Object.defineProperty(promptField, 'value', {get:()=>{throw Error('field must not be read');}});
const sendButton=element(352,530,'Send');
sendButton.tagName='BUTTON';
const formSelector='input, textarea, button, [role="button"]';
objects.set(formSelector,[promptField, sendButton]);
assert.equal(probe('state').verification,true);
assert.equal(probe('next').verification,true);
assert.equal(box.scrollTop,0);
sendButton.textContent='送信';
assert.equal(probe('recent').verification,true);
sendButton.hidden=true;
assert.equal(probe('state').verification,undefined);
promptField.getAttribute=k=>k==='placeholder'?'Enter verification here':null;
assert.equal(probe('state').verification,true);
objects.clear();
for(const text of ['Players who have continuously accessed the game', 'Required to verify access', '画像認証', '認証文字を入力してください']) {
  document.body.innerText=text;
  assert.equal(probe('state').verification,true);
}
console.log('Verification form and partial text checks OK.');

// Rotating Finder panels, nested Joined markers, and lower rows.
objects.clear();
document.body.innerText = 'Backup Requests Recent Finder';
location.hash='#quest/assist';
location.href=origin+'/'+location.hash;
const dualTab = slot => {
  const tab = element(110*slot,275,'');
  tab.className='btn-search-switch slot'+slot+(slot===4?' active':'');
  tab.matches = s => s==='.slot'+slot;
  return tab;
};
objects.set('.btn-search-switch', [dualTab(3),dualTab(4)]);
const dualRows=[410,516,622,980].map((y,i)=>{
  const el=element(260,y,'Dark Rapture Zero');
  el.className='btn-multi-raid';
  el.dataset.raidId=String(4141+i);
  el.querySelectorAll=()=> i===1?[icon]:i===2?[host]:[];
  el.querySelector=s=>({
    '.txt-raid-name':{textContent:'Dark Rapture Zero'},
    '.prt-flees-in':{textContent:'5/6'},
    '.prt-raid-gauge-inner':{style:{width:i===0?'19.9%':'20%'}},
    '.prt-remaining-time':{textContent:'00:09:30'}
  })[s]||null;
  return el;
});
objects.set('div.btn-multi-raid', dualRows);
const dualView=probe('dual');
assert.equal(dualView.slot,4);
assert.deepEqual([...dualView.switches[3]],[330,275]);
assert.equal(dualView.cards[0].hp,19.9);
assert.equal(dualView.cards[0].count,5);
assert.equal(dualView.cards[0].capacity,6);
assert.deepEqual([...dualView.cards].map(r=>r.joined),[false,true,false]);
assert.equal(dualView.below[0].key,'4144');
assert.equal(dualView.below[0].point,null);
objects.set('.prt-loading,.loading,[aria-busy="true"]',[element(99,99,'Loading')]);
assert.equal(probe('dual').busy,true);
objects.clear();
console.log('Dual Finder slots, card status and offscreen HP checks OK.');

const supportSelector='.pop-show,.pop-usual,.prt-popup,[role="dialog"]';
for (const [lang,title,copy,no,yes] of [
  ['en','Salute Participants','Salute to activate\nthis status buff for all remaining players.','Cancel','Salute'],
  ['ja','参戦メンバーの応援','このマルチバトルの参戦メンバーを\n応援することで、残りのメンバーに以下の強化効果が得られます。','キャンセル','応援する']
]) {
  objects.clear();
  location.hash='#raid_multi/123';
  location.href=origin+'/'+location.hash;
  const modal=element(244,206,[title,copy,no,yes].join('\n'));
  const negative=element(110,420,no);
  const positive=element(340,420,yes);
  const buttons=[negative,positive];
  modal.querySelectorAll=()=>buttons;
  negative.matches=s=>s.includes('.btn-usual-cancel');
  positive.matches=s=>s==='.btn-usual-ok';
  document.body.innerText=modal.innerText;
  objects.set(supportSelector,[modal]);
  assert.equal(probe('state').salute.lang,lang);
  assert.deepEqual([...probe('state').salute.point],[340,420]);
  positive.innerText='';
  assert.deepEqual([...probe('state').salute.point],[340,420]);
  positive.innerText=yes;
  positive.noPointer=true;
  assert.equal(probe('state').salute.point,null);
  positive.noPointer=false;
  const duplicate=element(320,525,yes);
  buttons.push(duplicate);
  assert.equal(probe('state').salute.point,null);
  buttons.pop();
  modal.innerText='Restore EP? '+no+' '+yes;
  assert.equal(probe('state').salute,null);
  modal.innerText=[title,copy,no,yes].join('\n');
  location.hash='#quest/assist';
  location.href=origin+'/'+location.hash;
  assert.equal(probe('state').salute,null);
}
console.log('Salute and 応援する dialog checks OK.');

// The same result-page destination can appear above and below the rewards.
objects.clear();
location.hash = '#result_multi/123';
location.href = origin + '/' + location.hash;
document.body.innerText = 'QUEST RESULT';
const resultRoot = element(280, 440, 'QUEST RESULT');
const resultLink = (y, destination) => {
  const link = element(420, y, '救援依頼一覧へ');
  link.parentElement = resultRoot;
  link.getAttribute = name => name === 'data-location-href' ? destination : null;
  return link;
};
const upperFinder = resultLink(350, '#quest/assist');
const lowerFinder = resultLink(660, 'quest/assist');
const upperPending = resultLink(390, 'quest/assist/unclaimed');
const lowerPending = resultLink(700, '#quest/assist/unclaimed');
const thirdFinder = resultLink(800, 'quest/assist');
let resultButtons = [upperFinder, lowerFinder, upperPending, lowerPending];
resultRoot.querySelectorAll = selector =>
  selector === '.prt-button-area .location-href[data-location-href]' ? resultButtons : [];
objects.set('.cnt-result', [resultRoot]);
assert.deepEqual([...probe('state').resultLinks.finder], [420, 350]);
assert.equal(probe('state').resultLinks.pending, undefined);
upperFinder.noPointer = true;
assert.deepEqual([...probe('state').resultLinks.finder], [420, 660]);
lowerFinder.noPointer = true;
assert.equal(probe('state').resultLinks.finder, null);
upperFinder.noPointer = false;
lowerFinder.noPointer = false;
resultButtons = [upperFinder, lowerFinder, thirdFinder];
assert.equal(probe('state').resultLinks.finder, undefined);
resultButtons = [upperFinder, upperPending];
assert.deepEqual([...probe('state').resultLinks.finder], [420, 350]);
assert.deepEqual([...probe('state').resultLinks.pending], [420, 390]);

// The live Japanese reward layout uses named DIV controls without links.
const japaneseFinder = '.btn-control[data-status="ok"][data-buton-name="救援依頼一覧へ"]:not([data-location-href]):not([href])';
const namedUpper = element(410, 446, '');
const namedMiddle = element(410, 775, '');
let middleButtons = [namedMiddle];
resultButtons = [];
resultRoot.querySelectorAll = selector => ({
  '.prt-button-area .location-href[data-location-href]': resultButtons,
  [`.prt-button-area.upper > ${japaneseFinder}`]: [namedUpper],
  [`.prt-button-area.middle > ${japaneseFinder}`]: middleButtons
})[selector] || [];
assert.deepEqual([...probe('state').resultLinks.finder], [410, 446]);
namedUpper.noPointer = true;
assert.deepEqual([...probe('state').resultLinks.finder], [410, 775]);
namedMiddle.noPointer = true;
assert.equal(probe('state').resultLinks.finder, null);
namedUpper.noPointer = false;
namedMiddle.noPointer = false;
middleButtons = [];
assert.equal(probe('state').resultLinks.finder, undefined);
middleButtons = [namedMiddle];
resultButtons = [upperFinder];
assert.deepEqual([...probe('state').resultLinks.finder], [420, 350]);
resultButtons = [];
location.hash = '#quest/assist';
location.href = origin + '/' + location.hash;
assert.equal(probe('state').resultLinks.finder, undefined);
