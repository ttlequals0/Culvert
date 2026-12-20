"""The static page behind GET /add. The inline script and style are hashed here, so the CSP cannot drift."""

import base64
import hashlib

STYLE = """
:root{color-scheme:light dark;--bg:#fafaf8;--fg:#1c1c1a;--muted:#5c5c57;--line:#c9c9c2;--accent:#1d4f91;--on-accent:#fff}
@media (prefers-color-scheme:dark){:root{--bg:#161615;--fg:#ececea;--muted:#a3a39c;--line:#44443f;--accent:#8ab4f0;--on-accent:#10161f}}
*{box-sizing:border-box}
[hidden]{display:none!important}
body{margin:0;background:var(--bg);color:var(--fg);font:1rem/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
main{max-width:28rem;margin:0 auto;padding:2rem 1rem 3rem}
h1{font-size:1.5rem;margin:0 0 1.5rem}
h2{font-size:1.1rem;margin:2rem 0 .75rem}
ul{list-style:none;margin:0;padding:0}
li{margin:0 0 .75rem}
.btn{display:flex;align-items:center;justify-content:center;width:100%;min-height:44px;padding:.6rem 1rem;border:1px solid var(--line);border-radius:.5rem;background:transparent;color:var(--fg);font:inherit;text-align:center;text-decoration:none;cursor:pointer}
.primary{background:var(--accent);border-color:var(--accent);color:var(--on-accent)}
.btn:focus-visible,input:focus-visible{outline:3px solid var(--accent);outline-offset:2px}
input{display:block;width:100%;min-height:44px;margin:0 0 .75rem;padding:.6rem;border:1px solid var(--line);border-radius:.5rem;background:transparent;color:var(--fg);font:inherit}
.steps,.note{margin:.5rem 0 0;color:var(--muted);font-size:.9rem}
.note{margin-top:1.5rem}
"""

SCRIPT = """
(function () {
  'use strict';

  var COPY_STEPS = {
    'Apple Podcasts': 'Open Apple Podcasts, go to Library, tap the menu (three dots), choose Follow a Show by URL and paste.',
    'Castro': 'Open the app, choose add by URL and paste.',
    'Podcast Addict': 'Open the app, choose add by URL and paste.'
  };

  function validate(address, origin) {
    var url;
    try { url = new URL(address); } catch (e) { return null; }
    if (url.protocol !== 'https:' || url.origin !== origin) { return null; }
    if (url.username !== '' || url.password !== '') { return null; }
    if (!/^\\/r\\/[0-9a-f]{64}\\/[^/]/.test(url.pathname)) { return null; }
    return url.href;
  }

  function platform(userAgent) {
    if (/iPhone|iPad|iPod/.test(userAgent)) { return 'ios'; }
    if (/Android/.test(userAgent)) { return 'android'; }
    return 'other';
  }

  function links(address) {
    var encoded = encodeURIComponent(address);
    return [
      { name: 'Apple Podcasts', platforms: ['ios'], href: null },
      { name: 'Overcast', platforms: ['ios'], href: 'overcast://x-callback-url/add?url=' + encoded },
      { name: 'Castro', platforms: ['ios'], href: null },
      { name: 'Pocket Casts', platforms: ['ios', 'android'], href: 'https://pocketcasts.com/follow/' + encoded },
      { name: 'AntennaPod', platforms: ['android'], href: 'https://antennapod.org/deeplink/subscribe?url=' + encoded },
      { name: 'Podcast Addict', platforms: ['android'], href: null },
      { name: 'Other podcast app', platforms: ['android'], href: 'pcast://' + address }
    ];
  }

  function el(tag, text, attrs) {
    var node = document.createElement(tag);
    if (text) { node.textContent = text; }
    Object.keys(attrs || {}).forEach(function (key) { node.setAttribute(key, attrs[key]); });
    return node;
  }

  function copy(text) {
    if (!navigator.clipboard || !navigator.clipboard.writeText) { return Promise.resolve(false); }
    return navigator.clipboard.writeText(text).then(function () { return true; }, function () { return false; });
  }

  function render(address, userAgent) {
    var app = document.getElementById('app');
    var field = el('input', '', { type: 'text', readonly: 'readonly', 'aria-label': 'Podcast feed link' });
    field.hidden = true;
    field.value = address;

    function copied(button, label, done) {
      copy(address).then(function (ok) {
        if (!ok) {
          field.hidden = false;
          field.focus();
          field.select();
          field.setSelectionRange(0, address.length);
          return;
        }
        button.textContent = 'Copied';
        setTimeout(function () { button.textContent = label; }, 2000);
        if (done) { done(); }
      });
    }

    var main = el('button', 'Copy link', { type: 'button', 'class': 'btn primary', 'aria-live': 'polite' });
    main.addEventListener('click', function () { copied(main, 'Copy link'); });
    app.appendChild(main);
    app.appendChild(field);

    app.appendChild(el('h2', 'Podcast apps'));
    var list = el('ul');
    var mine = platform(userAgent);
    links(address).forEach(function (row) {
      if (mine !== 'other' && row.platforms.indexOf(mine) < 0) { return; }
      var item = el('li');
      if (row.href) {
        var link = el('a', row.name, { 'class': 'btn', rel: 'noopener noreferrer' });
        link.setAttribute('href', row.href);
        item.appendChild(link);
      } else {
        var button = el('button', row.name, { type: 'button', 'class': 'btn', 'aria-live': 'polite' });
        var steps = el('p', COPY_STEPS[row.name], { 'class': 'steps' });
        steps.hidden = true;
        button.addEventListener('click', function () {
          copied(button, row.name, function () { steps.hidden = false; });
        });
        item.appendChild(button);
        item.appendChild(steps);
      }
      list.appendChild(item);
    });
    app.appendChild(list);
    app.appendChild(el('p', "Pocket Casts and AntennaPod buttons pass the link to that app's website. The link contains your feed key.", { 'class': 'note' }));
  }

  function start() {
    var app = document.getElementById('app');
    var address = validate(location.hash.slice(1), location.origin);
    if (address === null) {
      app.appendChild(el('p', 'Open this page from the QR code in MinusPod.'));
      return;
    }
    history.replaceState(null, '', location.pathname);
    render(address, navigator.userAgent);
  }

  start();
}());
"""

TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>Add this podcast</title>
<style>@@STYLE@@</style>
</head>
<body>
<main>
<h1>Add this podcast</h1>
<div id="app"></div>
<noscript><p>This page needs JavaScript.</p></noscript>
</main>
<script>@@SCRIPT@@</script>
</body>
</html>
"""


def sha256_source(text: str) -> str:
    return (
        "'sha256-" + base64.b64encode(hashlib.sha256(text.encode("utf-8")).digest()).decode() + "'"
    )


ADD_HTML = TEMPLATE.replace("@@STYLE@@", STYLE).replace("@@SCRIPT@@", SCRIPT)

ADD_HEADERS = {
    "Content-Type": "text/html; charset=utf-8",
    "Content-Security-Policy": (
        f"default-src 'none'; script-src {sha256_source(SCRIPT)}; style-src {sha256_source(STYLE)}; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store",
    "X-Robots-Tag": "noindex, nofollow",
}
