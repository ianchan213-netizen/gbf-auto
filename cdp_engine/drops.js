(root, visible) => {
  if (!/^#result_multi\/\d+\/?$/.test(location.hash)) return null;
  const pathMatches = source => /\/assets\/(?:item\/article|treasure)\/(?:[^/?#]+\/)*20004\.(?:jpg|png|webp)(?:[?#"'\s)]|$)/i.test(source);
  const items = [...root.querySelectorAll('.prt-item-list .lis-treasure[data-from="contents"]')].filter(visible);
  let quantity = 0;
  for (const item of items) {
    const icon = item.querySelector('.img-treasure-item');
    const key = item.getAttribute('data-key');
    if (key ? key !== '10_20004' : !icon || !(
      pathMatches(icon.currentSrc || icon.getAttribute('src') || icon.getAttribute('data-src') || '') ||
      pathMatches(getComputedStyle(icon).backgroundImage || '')
    )) continue;
    const label = item.querySelector('.txt-count,.txt-item-count,.txt-quantity,.num-item')?.textContent;
    const count = label ? /^(?:[×x]\s*)?(\d+)$/.exec(label.normalize('NFKC').trim())
      : /[×x]\s*(\d+)\s*$/.exec((item.innerText || '').normalize('NFKC').trim());
    quantity += count ? Number(count[1]) : 1;
  }
  return {quantity, ready: items.length > 0};
}
