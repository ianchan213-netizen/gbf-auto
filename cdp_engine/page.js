// List, turn and cut-in fields adapted from gbf-cdp 87d7af8.
// Called as a function. No state is stored on the game page.
(request) => {
  const rules = null/*__VERIFICATION__*/;
  const challenge = new RegExp(rules.url, 'i');
  if (challenge.test(location.href)) return {verification:true};
  if (location.origin !== 'https://game.granbluefantasy.jp') return {outside: true};
  const one = (selector, root = document) => root.querySelector(selector);
  const all = (selector, root = document) => Array.from(root.querySelectorAll(selector));
  if (rules.selectors.some(s => one(s)) || all('iframe').some(f => challenge.test(f.src))) {
    return {verification:true};
  }
  const text = document.body?.innerText || '';
  const normalized = text.normalize('NFKC').toLowerCase().replace(/\s+/g,' ');
  if (rules.markers.some(m => normalized.includes(m))) return {verification:true};
  /*__TARGET_CHECKS__*/
  const visible = __displayed;
  if ((null/*__FORM_JS__*/)(visible)) return {verification:true};
  const center = __hitPoint;
  const uniquePoint = (selector) => {
    const pts = all(selector).map(center).filter(Boolean);
    return pts.length === 1 ? pts[0] : null;
  };
  const control = (selector, ...labels) => {
    let matches = all(selector).filter(visible);
    if (!matches.length) {
      matches = all('button,a,[role="button"],[class*="btn-"],[data-buton-name],[data-button-name]').filter(el =>
        [el.textContent.trim(), el.getAttribute('data-buton-name'), el.getAttribute('data-button-name')]
          .some(value => labels.includes(value)) && visible(el)
      );
    }
    // A label nested in a button can expose its parent's exact same click target.
    const pts = matches.map(center).filter(Boolean).filter(([x,y],i,points) =>
      points.findIndex(([u,v]) => Math.abs(u-x) < 1 && Math.abs(v-y) < 1) === i
    );
    return {point: pts.length === 1 ? pts[0] : null, blocked: matches.length > 0 && pts.length !== 1};
  };
  const ok = control('.btn-usual-ok', 'OK');
  const popupSelector = '.pop-show,.prt-popup,.pop-usual,[role="dialog"]';
  // A supporter page can have an entry OK behind a second, unrelated OK.
  // Only expose the topmost hit's own single-action dialog for dismissal.
  const popup = ok.point && document.elementFromPoint(...ok.point)?.closest(popupSelector);
  const singleOK = popup && visible(popup) &&
    !all('.btn-usual-cancel,button,a,[role="button"],[class*="btn-"]',popup).some(el => {
      const p = center(el);
      return p && (Math.abs(p[0]-ok.point[0])>1 || Math.abs(p[1]-ok.point[1])>1);
    });
  const digits = all('#js-turn-num-count > div').map(e => /num-info(\d)/.exec(e.className)?.[1] || '').join('');
  const fullButtons = all('.btn-auto').filter(visible);
  const full = fullButtons.length === 1 ? fullButtons[0] : null;
  const salute = __salute();
  const result = {
    url: location.href, epoch: performance.timeOrigin, text,
    width: innerWidth, height: innerHeight, turn: Number(digits) || null,
    full: center(full),
    attack: uniquePoint('.btn-attack-start'),
    active: !!full && full.matches('[aria-pressed="true"],.active,.on,.is-active,.btn-auto-on'),
    fullOff: !!full && full.matches('[aria-pressed="false"],.off,.is-off,.btn-auto-off'),
    cutin: all('.txt-cutin-party,.prt-cutin').filter(e =>
      visible(e) && !one('.txt-cutin-party',e)
    ).map(e => e.innerText.trim()).join(' ').slice(0,300),
    ok: ok.point,
    salute,
    dialog: !!salute || all(popupSelector).some(visible),
    okDialog: singleOK ? (popup.innerText || '').trim() : null,
    refresh: uniquePoint('.btn-search-refresh'),
  };
  const resultRoots = all('.cnt-result').filter(visible);
  if (resultRoots.length === 1) {
    const root = resultRoots[0];
    result.resultView = true;
    result.resultLinks = {};
    for (const [name, path] of [['pending', 'quest/assist/unclaimed'], ['finder', 'quest/assist']]) {
      const links = all('.prt-button-area .location-href[data-location-href]', root)
        .filter(el => visible(el) && el.getAttribute('data-location-href')?.replace(/^#/, '') === path);
      if (links.length === 1) {
        result.resultLinks[name] = center(links[0]);
      } else if (name === 'finder' && links.length === 2) {
        // The result page can show the same Finder link above and below rewards.
        result.resultLinks.finder = center(links[0]) || center(links[1]);
      } else if (name === 'finder' && links.length === 0 && /^#result_multi\/\d+\/?$/.test(location.hash)) {
        // The Japanese rewards view uses the same named action in two button rows.
        const finderButton = '.btn-control[data-status="ok"][data-buton-name="救援依頼一覧へ"]:not([data-location-href]):not([href])';
        const upper = all(`.prt-button-area.upper > ${finderButton}`, root).filter(visible);
        const middle = all(`.prt-button-area.middle > ${finderButton}`, root).filter(visible);
        if (upper.length === 1 && middle.length === 1) {
          result.resultLinks.finder = center(upper[0]) || center(middle[0]);
        }
      }
    }
    result.goldBricks = (null/*__GOLD_BRICKS__*/)(root, visible);
  }
  if (/^#raid(?:_multi)?\/\d+\/?$/.test(location.hash) && ok.point && !result.dialog) {
    const hit = document.elementFromPoint(...ok.point);
    if (hit?.closest('.pop-deck.supporter_raid .prt-btn-deck .btn-usual-ok.se-quest-start')) {
      result.staleEntryOk = true;
    }
  }
  if (/^#quest\/supporter(?:_raid)?\//.test(location.hash)) {
    const cancel = control('.btn-usual-cancel', 'Cancel', 'キャンセル');
    result.cancel = cancel.point;
    result.controlsBlocked = ok.blocked || cancel.blocked;
    // Some layouts put the entire party panel in a popup. An unrelated
    // confirmation over the party must never inherit the background EP text.
    const pairedPopup = popup && cancel.point && !singleOK &&
      document.elementFromPoint(...cancel.point)?.closest(popupSelector) === popup;
    const partyText = ((pairedPopup ? popup.innerText : !result.dialog ? text : '') || '').normalize('NFKC');
    const japaneseParty = /アイテム情報|ドロップアイテム|おまかせ編成|自動選択/.test(partyText);
    // The Japanese raid deck has sprite labels, so its buttons can have no text.
    const start = ok.point && document.elementFromPoint(...ok.point)?.closest('.btn-usual-ok.se-quest-start');
    const buttons = start?.closest('.pop-deck.supporter_raid > .prt-btn-deck');
    const back = cancel.point && document.elementFromPoint(...cancel.point)?.closest('.btn-usual-cancel');
    if (buttons && !result.dialog && location.hash.startsWith('#quest/supporter_raid/')) {
      result.raidDeck = true;
    }
    result.partyDialog = !!(pairedPopup &&
      /(?:EP|BP)\s*:?\s*\d+\s*(?:>>|→|»)/i.test(partyText) &&
      (japaneseParty || /Drop Items|Auto Select/i.test(partyText)));
    const confirmedDeck = result.raidDeck ? back?.parentElement === buttons : japaneseParty;
    if (confirmedDeck && ok.point && cancel.point && !result.controlsBlocked) {
      const costs = [...partyText.matchAll(/\bBP\s*:?\s*(\d+)\s*(?:>>|→|»)\s*(\d+)/gi)];
      if (costs.length === 1) result.partyBp = costs[0].slice(1).map(Number);
    }
  }
  const cards = all('div.btn-multi-raid');
  const field = (el, sel) => (one(sel,el)?.textContent || '').trim();
  let box = cards[0]?.parentElement;
  while (box && box !== document.documentElement &&
      (!/scroll|auto/.test(getComputedStyle(box).overflowY) || box.scrollHeight <= box.clientHeight+5)) box = box.parentElement;
  if (!box || box === document.documentElement) box = document.scrollingElement;
  const region = box && box !== document.scrollingElement ? box.getBoundingClientRect() : {top:0,bottom:innerHeight};
  result.cards = [];
  if (['recent','recentTop','recentMore'].includes(request)) {
    // The two tab labels exist on both views. Use visible controls and the
    // contents of the selected view, not merely the presence of "Recent".
    const clean = t => (t || '').normalize('NFKC').trim().replace(/\s+/g,' ');
    // An internal action name is not necessarily the displayed tab label.
    const label = el => clean(el.innerText || el.textContent) ||
      clean(el.getAttribute('aria-label') || el.getAttribute('data-button-name') ||
        el.getAttribute('data-buton-name'));
    const ui = all('button,a,[role="tab"],[role="button"],div,li,span').filter(el =>
      !el.closest('.btn-multi-raid') && visible(el));
    const tab = re => {
      const matches = ui.filter(el => re.test(label(el)) && el.getBoundingClientRect().height < 150);
      const active = matches.some(el => el.getAttribute('aria-selected') === 'true' ||
        /(^|[\s_-])(active|selected|current|on)(?=$|[\s_-])/i.test(el.className || ''));
      const points = matches.map(center).filter(Boolean).filter(([x,y],i,list) =>
        list.findIndex(([u,v]) => Math.abs(u-x)<2 && Math.abs(v-y)<2) === i);
      return {active,point:points.length===1 ? points[0] : null,exists:matches.length>0};
    };
    const recent = tab(/^(?:Recent|新着マルチ)$/i);
    const finder = tab(/^(?:Finder|救援検索)$/i);
    const presets = all('.btn-search-switch').some(visible);
    const filters = ui.some(el => /^(?:Raids|マルチバトル|通常)$/i.test(label(el))) &&
      ui.some(el => /^(?:Events?|イベント)$/i.test(label(el)));
    const atRecent = !presets && !finder.active && (recent.active || filters);
    const atFinder = !recent.active && (presets || finder.active);
    const assist = location.hash === '#quest/assist' && /Backup\s+Requests|救援依頼一覧/i.test(text);
    // Some reloads render the selected Finder tab as an image. A populated
    // preset panel and a unique, actionable Recent tab can only lead to
    // reopening Recent. Never infer a free slot from Finder cards.
    const finderPanel = presets && !filters && !recent.active && recent.point &&
      result.refresh && cards.some(c => visible(c) && field(c,'.txt-raid-name'));
    result.view = assist && recent.exists && (finder.exists || finderPanel) && atRecent !== atFinder ?
      (atRecent ? 'recent' : 'finder') : null;
    result.recentTab = recent.point;
    result.finderTab = finder.point;
    result.busy = all('.prt-loading,.loading,[aria-busy="true"]').some(visible);
    result.emptyList = /(?:no (?:raid )?(?:battles|backup requests|raids)(?: (?:are )?(?:available|found))?|参戦できるマルチバトルはありません|救援依頼はありません)[.。!]?(\s|$)/i.test(text);
    result.recentRows = [];
    if (result.view !== 'recent') return result;
    const rows = cards.filter(visible);
    // Exclude hidden Finder cards. The Recent list can use a different scroller.
    let scroll = rows[0]?.parentElement;
    while (scroll && scroll !== document.documentElement &&
      (!/scroll|auto/.test(getComputedStyle(scroll).overflowY) || scroll.scrollHeight <= scroll.clientHeight+5))
      scroll = scroll.parentElement;
    if (!scroll || scroll === document.documentElement) scroll = document.scrollingElement;
    const bounds = scroll && scroll !== document.scrollingElement ? scroll.getBoundingClientRect() :
      {top:0,bottom:innerHeight};
    result.scroll = Math.round(scroll?.scrollTop || 0);
    result.more = !!scroll && scroll.scrollHeight-scroll.clientHeight > scroll.scrollTop+2;
    result.viewport = [Math.max(0, bounds.top),Math.min(innerHeight,bounds.bottom)];
    const marker = /^(?:Joined|参戦中|参戦済み?|参加中|参加済み?)$/i;
    rows.forEach((row,i) => {
      const r = row.getBoundingClientRect();
      const fields = row.querySelectorAll ? all('div,span,img,i,em,b,strong', row) : [];
      const joined = /(^|[\s_-])joined(?=$|[\s_-])/i.test(row.className || '') ||
        fields.some(el => visible(el) &&
          !el.closest('.txt-request,.txt-raid-name,.prt-request') &&
          (/(^|[\s_-])(?:joined|participating)(?=$|[\s_-])/i.test(el.className || '') ||
           [el.innerText,el.getAttribute('aria-label'),el.getAttribute('title'),el.getAttribute('alt')]
             .some(t=>marker.test(clean(t)))));
      const id = row.dataset.raidId || row.dataset.battleId;
      const name = clean(field(row,'.txt-raid-name'));
      result.recentRows.push({name, key:id ? 'raid:'+id : 'row:'+i+':'+name+':'+field(row,'.txt-request'),
        joined, rect:[r.left,r.top,r.width,r.height].map(Math.round)});
    });
    if (request !== 'recent' && scroll && !result.busy && !result.ok && !result.dialog &&
        !/認証|captcha|verification|最大[3３]つ|only provide backup|ログイン/i.test(text)) {
      scroll.scrollTop = request === 'recentTop' ? 0 :
        scroll.scrollTop + Math.max(1, Math.round(.72 * Math.min(innerHeight,scroll.clientHeight)));
    }
    return result;
  }
  const dual = request === 'dual';
  const panel = request === 'panel' || dual;
  if (panel) {
    const tabs = all('.btn-search-switch').filter(visible);
    const selected = tabs.filter(el => {
      const current = el.getAttribute('aria-current');
      return /(^|[\s_-])(active|selected|current|checked|on)(?=$|[\s_-])/i.test(el.className || '') ||
        el.getAttribute('aria-selected') === 'true' || el.getAttribute('aria-pressed') === 'true' ||
        (current && current !== 'false');
    });
    // Some versions show no active marker. The visible raid names must still agree.
    result.panelVisible = tabs.length > 0;
    result.atListTop = !!box && box.scrollTop === 0 &&
      (!document.scrollingElement || document.scrollingElement.scrollTop === 0);
    result.slot = selected.length > 1 ? -1 : selected.length ?
      Number(/(?:^|\s)slot([1-4])(?:\s|$)/.exec(selected[0].className)?.[1]) || null : null;
    result.capacities = [];
    if (dual) {
      result.switches = {};
      for (const slot of [3,4]) {
        const matches = tabs.filter(el => el.matches('.slot'+slot) && !el.matches('.disabled,.disable'));
        result.switches[slot] = matches.length === 1 ? center(matches[0]) : null;
      }
      result.busy = all('.prt-loading,.loading,[aria-busy="true"]').some(visible);
      result.below = [];
    }
  }
  if (request === 'list' || panel) {
    result.targets = [];
    cards.forEach((c,index) => {
      const name = field(c,'.txt-raid-name').normalize('NFKC').replace(/\s+/g,' ').replace(/^Lv(?:l)?\.?\s*[0-9]+\s+/i,'');
      if (!visible(c) || !name) return;
      if (!panel && !['シエテHL','Seofon (Impossible)','Wings of Terror (Impossible)'].includes(name)) return;
      result.targets.push(name);
      const countText = field(c,'.prt-flees-in').normalize('NFKC');
      const count = /(?:^|[^0-9])([0-9]{1,2})\s*\/\s*([0-9]{1,2})(?![0-9])/.exec(countText);
      const parsed = count && !/\b(?:EP|BP)\b/i.test(countText) ? Number(count[2]) : null;
      const capacity = panel ? parsed : name === 'Wings of Terror (Impossible)' ? 30 : 6;
      if (panel && parsed) result.capacities.push(parsed);
      const n = count && parsed && parsed===capacity && Number(count[1])<=capacity ? Number(count[1]) : null;
      const hp = /^(\d+(?:\.\d+)?)%$/.exec(one('.prt-raid-gauge-inner', c)?.style.width || '');
      const rect = c.getBoundingClientRect();
      const point = center(c);
      if (rect.height < 30) return;
      const card = {i:index, name, count:n, capacity, time:field(c,'.prt-remaining-time'), hp:hp ? Number(hp[1]) : null,
        key: c.dataset.raidId || c.dataset.battleId || field(c,'.txt-request'), point};
      if (dual) {
        card.joined = c.matches('.disabled,.disable') || /(^|[\s_-])joined(?=$|[\s_-])/i.test(c.className || '') ||
          all('.ico-joined,.prt-joined,[class*="joined"],span,div,img',c).some(el =>
            !el.closest('.txt-request,.prt-request') && ((/(^|[\s_-])joined(?=$|[\s_-])/i.test(el.className || '')) ||
              /^(Joined|参戦中|参戦済み?|参加中|参加済み?)$/i.test((el.textContent || el.getAttribute('alt') || '').trim())) &&
            visible(el));
        if (rect.top + rect.height/2 >= Math.min(region.bottom,innerHeight)) result.below.push(card);
      }
      if (!point || point[1] < region.top || point[1] > region.bottom) return;
      result.cards.push(card);
    });
    result.scroll = box ? Math.round(box.scrollTop) : 0;
    if (dual && document.scrollingElement !== box) result.scroll += Math.round(document.scrollingElement?.scrollTop || 0);
    result.more = !!box && box.scrollHeight - box.clientHeight > box.scrollTop+2;
  }
  if (location.hash === '#quest/assist/unclaimed') {
    const entries = all('.btn-multi-raid.lis-raid').filter(visible);
    result.pending = entries.map(center).find(Boolean) || null;
    result.pendingReady = !!result.pending || (!entries.length &&
      /^(?:未確認バトル|Unclaimed Battles)\s*$/im.test(text));
  }
  if ((request === 'top' || request === 'next') && box && location.hash === '#quest/assist' &&
      ((/救援依頼一覧/.test(text) && /救援検索/.test(text)) ||
       (/Backup Requests/i.test(text) && /Finder/i.test(text))) && !result.ok &&
      !/認証|captcha|verification|最大[3３]つ|only provide backup|ログイン/i.test(text)) {
    box.scrollTop = request === 'top' ? 0 : box.scrollTop + Math.round(.85*box.clientHeight);
    if (request === 'top' && document.scrollingElement) document.scrollingElement.scrollTop = 0;
  }
  return result;
}
