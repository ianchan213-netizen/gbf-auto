// A verification challenge may be drawn on a canvas with no accessible heading.
// Match the visible form only. Never inspect field values or the image.
(visible) => {
  const controls = Array.from(document.querySelectorAll('input, textarea, button, [role="button"]')).filter(visible);
  const fields = controls.filter(el => el.tagName === 'TEXTAREA' ||
    (el.tagName === 'INPUT' && !/^(hidden|submit|reset|button|image|radio|checkbox)$/i.test(el.type)));
  const marked = fields.some(el => ['placeholder','aria-label','name','title','autocomplete']
    .some(k => /verification|captcha|認証/i.test(el.getAttribute(k) || '')));
  if (marked) return true;
  const hasText = fields.some(el => el.tagName === 'TEXTAREA' || !el.type || el.type === 'text');
  if (!hasText) return false;
  return controls.some(el => {
    const input = el.tagName === 'INPUT';
    if ((input && !/^(submit|button)$/i.test(el.type)) || el.tagName === 'TEXTAREA') return false;
    const label = [input ? el.getAttribute('value') : el.textContent,
      el.getAttribute('aria-label'),el.getAttribute('title')].join(' ').trim();
    return /(^|\s)(send|submit)(\s|$)|送信/i.test(label);
  });
}
