// Shared by the console's inline expressions and the Raid Desk page probe.
// A visible animation or notice can legitimately have pointer-events: none.
const __displayed = function (el) {
  if (!el || el.nodeType !== 1) return false;
  const r = el.getBoundingClientRect();
  if (r.width < 2 || r.height < 2) return false;
  if (el.checkVisibility && !el.checkVisibility({opacityProperty:true,visibilityProperty:true})) return false;
  const st = getComputedStyle(el);
  if (st.display === 'none' || st.visibility === 'hidden' || st.visibility === 'collapse') return false;
  if (parseFloat(st.opacity === '' ? '1' : st.opacity) <= 0.1) return false;
  for (let p = el; p && p.nodeType === 1; p = p.parentElement) {
    if (p.getAttribute('aria-hidden') === 'true' || p.hasAttribute('inert')) return false;
  }
  return true;
};
const __visible = function (el) {
  if (!__displayed(el)) return false;
  const st = getComputedStyle(el);
  if (st.pointerEvents === 'none') return false;
  return !el.closest('[disabled],[aria-disabled="true"]');
};
const __owner = function (el) {
  for (let p = el; p && p.nodeType === 1; p = p.parentElement) {
    if (p === document.body || p === document.documentElement) break;
    if (['A','BUTTON','INPUT','LABEL'].includes(p.tagName) || p.getAttribute('role') === 'button') return p;
    if (typeof p.className === 'string' && /(^|\s)btn(-|\s|$)/.test(p.className)) return p;
  }
  return null;
};
const __hitPoint = function (el) {
  if (!__visible(el)) return null;
  const r = el.getBoundingClientRect();
  const x = Math.round(r.left + r.width / 2);
  const y = Math.round(r.top + r.height / 2);
  if (!(x > 0 && y > 0 && x < innerWidth && y < innerHeight)) return null;
  let hit;
  try { hit = document.elementFromPoint(x, y); } catch (_) { return null; }
  if (!hit || hit.closest('[disabled],[aria-disabled="true"],[inert],[aria-hidden="true"]')) return null;
  // A gauge and its separate cover may belong to the same card.
  // A nested, independently clickable button must never qualify as that card.
  const owner = __owner(el);
  const hitOwner = __owner(hit);
  if (owner === hitOwner && (owner || hit === el || el.contains(hit))) return [x,y];
  // Older desktop layout has the cover next to the only card in a wrapper.
  const parent = el.parentElement;
  if (!hitOwner && parent && hit.parentElement === parent && hit.matches('.prt-button-cover') &&
      el.matches('div.btn-multi-raid') && parent.querySelectorAll('div.btn-multi-raid').length === 1) return [x,y];
  return null;
};
const __interactable = function (el) { return __hitPoint(el) !== null; };
