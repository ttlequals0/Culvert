"""The static page behind GET /add. The inline script and style are hashed here, so the CSP cannot drift."""

import base64
import hashlib

STYLE = """
:root{color-scheme:light dark;--bg:hsl(210 16.7% 97.6%);--fg:hsl(210 5.2% 24.5%);--card:hsl(0 0% 100%);--muted:hsl(215.2 13.1% 34.2%);--primary:hsl(35 89.3% 30.7%);--on-primary:hsl(210 16.7% 100%);--secondary:hsl(210 14.3% 91.8%);--line:hsl(213.3 14.8% 88%);--ring:hsl(35 89.3% 30.7%)}
@media (prefers-color-scheme:dark){:root{--bg:hsl(222 27.8% 7.1%);--fg:hsl(46.7 6.6% 75.6%);--card:hsl(221.5 24.5% 10.4%);--muted:hsl(222 14.3% 66.2%);--primary:hsl(40 75% 60.8%);--on-primary:hsl(222 15% 7.1%);--secondary:hsl(222.9 20.6% 13.3%);--line:hsl(222.9 20.6% 13.3%);--ring:hsl(40 75% 60.8%)}}
*{box-sizing:border-box}
[hidden]{display:none!important}
body{margin:0;background:var(--bg);color:var(--fg);font:1rem/1.5 Roboto,ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif;-webkit-text-size-adjust:100%}
main{max-width:34rem;margin:0 auto;padding:1.5rem 1rem 2.5rem}
.sprite{position:absolute;width:0;height:0;overflow:hidden}
.brand{margin:0 0 .25rem;color:var(--muted);font-size:.875rem;font-weight:500}
h1{font-size:1.5rem;line-height:1.25;margin:0 0 1.5rem}
h2{font-size:1.1rem;margin:2rem 0 .75rem}
ul{list-style:none;margin:0;padding:0;display:grid;gap:.75rem}
.card{background:var(--card);border:1px solid var(--line);border-radius:8px}
.btn,.row{font:inherit;text-decoration:none;cursor:pointer}
.btn{display:flex;align-items:center;justify-content:center;width:100%;min-height:44px;padding:.6rem 1rem;border:0;border-radius:4px;background:var(--primary);color:var(--on-primary);font-weight:500}
.row{display:flex;align-items:center;gap:.75rem;width:100%;min-height:56px;padding:.5rem .75rem;border:0;border-radius:8px;background:transparent;color:var(--fg);text-align:left}
.btn:focus-visible,.row:focus-visible,input:focus-visible{outline:2px solid var(--ring);outline-offset:2px}
.tile{flex:none;display:flex;align-items:center;justify-content:center;width:40px;height:40px;border-radius:8px;background:#fff;border:1px solid var(--line)}
.tile svg{width:28px;height:28px;fill:currentColor}
.generic{background:var(--secondary);color:var(--fg)}
.t-applepodcasts{color:#9933cc}.t-overcast{color:#fc7e0f}.t-castro{color:#00b265}.t-pocketcasts{color:#f43e37}.t-antennapod{color:#364ff3}.t-podcastaddict{color:#f4842d}
.name{flex:1 1 auto;min-width:0;overflow-wrap:anywhere;font-weight:500}
.aff{flex:none;display:flex;align-items:center;gap:.25rem;color:var(--muted);font-size:.875rem}
.aff svg{width:16px;height:16px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
.aff.pill{padding:.25rem .625rem;border-radius:4px;background:var(--secondary);color:var(--fg)}
input{display:block;width:100%;min-height:44px;margin:.75rem 0 0;padding:.6rem;border:1px solid var(--line);border-radius:4px;background:var(--card);color:var(--fg);font:inherit}
.steps,.note{margin:0;color:var(--muted);font-size:.9rem}
.steps{padding:0 .75rem .75rem}
.note{margin-top:1.5rem}
@media (prefers-reduced-motion:no-preference){.btn,.row,.aff{transition:background-color .15s,color .15s}}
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
      { icon: 'applepodcasts', name: 'Apple Podcasts', platforms: ['ios'], href: null },
      { icon: 'overcast', name: 'Overcast', platforms: ['ios'], href: 'overcast://x-callback-url/add?url=' + encoded },
      { icon: 'castro', name: 'Castro', platforms: ['ios'], href: null },
      { icon: 'pocketcasts', name: 'Pocket Casts', platforms: ['ios', 'android'], href: 'https://pocketcasts.com/follow/' + encoded },
      { icon: 'antennapod', name: 'AntennaPod', platforms: ['android'], href: 'https://antennapod.org/deeplink/subscribe?url=' + encoded },
      { icon: 'podcastaddict', name: 'Podcast Addict', platforms: ['android'], href: null },
      { icon: 'generic', name: 'Other podcast app', platforms: ['android'], href: 'pcast://' + address }
    ];
  }

  function el(tag, text, attrs) {
    var node = document.createElement(tag);
    if (text) { node.textContent = text; }
    Object.keys(attrs || {}).forEach(function (key) { node.setAttribute(key, attrs[key]); });
    return node;
  }

  function icon(id, box) {
    var svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    var use = document.createElementNS('http://www.w3.org/2000/svg', 'use');
    svg.setAttribute('viewBox', box);
    svg.setAttribute('aria-hidden', 'true');
    use.setAttribute('href', '#' + id);
    svg.appendChild(use);
    return svg;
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

    function showField() {
      field.hidden = false;
      field.focus();
      field.select();
      field.setSelectionRange(0, address.length);
    }

    var main = el('button', 'Copy link', { type: 'button', 'class': 'btn', 'aria-live': 'polite' });
    main.addEventListener('click', function () {
      copy(address).then(function (ok) {
        if (!ok) { showField(); return; }
        main.textContent = 'Copied';
        setTimeout(function () { main.textContent = 'Copy link'; }, 2000);
      });
    });
    app.appendChild(main);
    app.appendChild(field);

    app.appendChild(el('h2', 'Podcast apps'));
    var list = el('ul');
    var mine = platform(userAgent);
    links(address).forEach(function (row) {
      if (mine !== 'other' && row.platforms.indexOf(mine) < 0) { return; }
      var item = el('li', '', { 'class': 'card' });
      var tile = el('span', '', { 'class': 'tile t-' + row.icon + (row.icon === 'generic' ? ' generic' : ''), 'aria-hidden': 'true' });
      tile.appendChild(icon('i-' + row.icon, '0 0 24 24'));
      var name = el('span', row.name, { 'class': 'name' });
      if (row.href) {
        var link = el('a', '', { 'class': 'row', rel: 'noopener noreferrer' });
        link.setAttribute('href', row.href);
        var open = el('span', '', { 'class': 'aff', 'aria-hidden': 'true' });
        open.appendChild(el('span', 'Open'));
        open.appendChild(icon('i-chev', '0 0 24 24'));
        link.appendChild(tile);
        link.appendChild(name);
        link.appendChild(open);
        item.appendChild(link);
      } else {
        var button = el('button', '', { type: 'button', 'class': 'row' });
        var aff = el('span', 'Copy', { 'class': 'aff pill', 'aria-live': 'polite' });
        var steps = el('p', COPY_STEPS[row.name], { 'class': 'steps' });
        steps.hidden = true;
        button.addEventListener('click', function () {
          copy(address).then(function (ok) {
            if (!ok) { showField(); return; }
            aff.textContent = 'Copied';
            setTimeout(function () { aff.textContent = 'Copy'; steps.hidden = false; }, 2000);
          });
        });
        button.appendChild(tile);
        button.appendChild(name);
        button.appendChild(aff);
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

# Brand marks in the sprite are from Simple Icons (simpleicons.org), CC0 1.0; colours are the brands' own.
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
<svg class="sprite" aria-hidden="true" focusable="false">
<symbol id="i-applepodcasts" viewBox="0 0 24 24"><path d="M5.34 0A5.328 5.328 0 000 5.34v13.32A5.328 5.328 0 005.34 24h13.32A5.328 5.328 0 0024 18.66V5.34A5.328 5.328 0 0018.66 0zm6.525 2.568c2.336 0 4.448.902 6.056 2.587 1.224 1.272 1.912 2.619 2.264 4.392.12.59.12 2.2.007 2.864a8.506 8.506 0 01-3.24 5.296c-.608.46-2.096 1.261-2.336 1.261-.088 0-.096-.091-.056-.46.072-.592.144-.715.48-.856.536-.224 1.448-.874 2.008-1.435a7.644 7.644 0 002.008-3.536c.208-.824.184-2.656-.048-3.504-.728-2.696-2.928-4.792-5.624-5.352-.784-.16-2.208-.16-3 0-2.728.56-4.984 2.76-5.672 5.528-.184.752-.184 2.584 0 3.336.456 1.832 1.64 3.512 3.192 4.512.304.2.672.408.824.472.336.144.408.264.472.856.04.36.03.464-.056.464-.056 0-.464-.176-.896-.384l-.04-.03c-2.472-1.216-4.056-3.274-4.632-6.012-.144-.706-.168-2.392-.03-3.04.36-1.74 1.048-3.1 2.192-4.304 1.648-1.737 3.768-2.656 6.128-2.656zm.134 2.81c.409.004.803.04 1.106.106 2.784.62 4.76 3.408 4.376 6.174-.152 1.114-.536 2.03-1.216 2.88-.336.43-1.152 1.15-1.296 1.15-.023 0-.048-.272-.048-.603v-.605l.416-.496c1.568-1.878 1.456-4.502-.256-6.224-.664-.67-1.432-1.064-2.424-1.246-.64-.118-.776-.118-1.448-.008-1.02.167-1.81.562-2.512 1.256-1.72 1.704-1.832 4.342-.264 6.222l.413.496v.608c0 .336-.027.608-.06.608-.03 0-.264-.16-.512-.36l-.034-.011c-.832-.664-1.568-1.842-1.872-2.997-.184-.698-.184-2.024.008-2.72.504-1.878 1.888-3.335 3.808-4.019.41-.145 1.133-.22 1.814-.211zm-.13 2.99c.31 0 .62.06.844.178.488.253.888.745 1.04 1.259.464 1.578-1.208 2.96-2.72 2.254h-.015c-.712-.331-1.096-.956-1.104-1.77 0-.733.408-1.371 1.112-1.745.224-.117.534-.176.844-.176zm-.011 4.728c.988-.004 1.706.349 1.97.97.198.464.124 1.932-.218 4.302-.232 1.656-.36 2.074-.68 2.356-.44.39-1.064.498-1.656.288h-.003c-.716-.257-.87-.605-1.164-2.644-.341-2.37-.416-3.838-.218-4.302.262-.616.974-.966 1.97-.97z"/></symbol>
<symbol id="i-overcast" viewBox="0 0 24 24"><path d="M12 24C5.389 24.018.017 18.671 0 12.061V12C0 5.35 5.351 0 12 0s12 5.35 12 12c0 6.649-5.351 12-12 12zm0-4.751l.9-.899-.9-3.45-.9 3.45.9.899zm-1.15-.05L10.4 20.9l1.05-1.052-.6-.649zm2.3 0l-.6.601 1.05 1.051-.45-1.652zm.85 3.102L12 20.3l-2 2.001c.65.1 1.3.199 2 .199s1.35-.05 2-.199zM12 1.5C6.201 1.5 1.5 6.201 1.5 12c-.008 4.468 2.825 8.446 7.051 9.899l2.25-8.35c-.511-.372-.809-.968-.801-1.6 0-1.101.9-2.001 2-2.001s2 .9 2 2.001c0 .649-.301 1.2-.801 1.6l2.25 8.35c4.227-1.453 7.06-5.432 7.051-9.899 0-5.799-4.701-10.5-10.5-10.5zm6.85 15.7c-.255.319-.714.385-1.049.15-.313-.207-.4-.628-.194-.941.014-.021.028-.04.044-.06 0 0 1.35-1.799 1.35-4.35s-1.35-4.35-1.35-4.35c-.239-.289-.198-.719.091-.957.02-.016.039-.031.06-.044.335-.235.794-.169 1.049.15.1.101 1.65 2.15 1.65 5.2S18.949 17.1 18.85 17.2zm-3.651-1.95c-.3-.3-.249-.85.051-1.15 0 0 .75-.799.75-2.1s-.75-2.051-.75-2.1c-.3-.301-.3-.801-.051-1.15.232-.303.666-.357.969-.125.029.022.056.047.082.074C16.301 8.75 17.5 10 17.5 12s-1.199 3.25-1.25 3.301c-.301.299-.75.25-1.051-.051zm-6.398 0c-.301.301-.75.35-1.051.051C7.699 15.199 6.5 14 6.5 12s1.199-3.199 1.25-3.301c.301-.299.801-.299 1.051.051.3.3.249.85-.051 1.15 0 .049-.75.799-.75 2.1s.75 2.1.75 2.1c.3.3.351.799.051 1.15zm-2.602 2.101c-.335.234-.794.169-1.05-.15C5.051 17.1 3.5 15.05 3.5 12s1.551-5.1 1.649-5.2c.256-.319.715-.386 1.05-.15.313.206.4.628.194.941-.013.02-.028.04-.043.059C6.35 7.65 5 9.449 5 12s1.35 4.35 1.35 4.35c.25.3.15.75-.151 1.001z"/></symbol>
<symbol id="i-castro" viewBox="0 0 24 24"><path d="M12 0C5.372 0 0 5.373 0 12s5.372 12 12 12c6.627 0 12-5.373 12-12S18.627 0 12 0zm-.002 13.991a2.052 2.052 0 1 1 0-4.105 2.052 2.052 0 0 1 0 4.105zm4.995 4.853l-2.012-2.791a5.084 5.084 0 1 0-5.982.012l-2.014 2.793A8.526 8.526 0 0 1 11.979 3.42a8.526 8.526 0 0 1 8.526 8.526 8.511 8.511 0 0 1-3.512 6.898z"/></symbol>
<symbol id="i-pocketcasts" viewBox="0 0 24 24"><path d="M12,0C5.372,0,0,5.372,0,12c0,6.628,5.372,12,12,12c6.628,0,12-5.372,12-12 C24,5.372,18.628,0,12,0z M15.564,12c0-1.968-1.596-3.564-3.564-3.564c-1.968,0-3.564,1.595-3.564,3.564 c0,1.968,1.595,3.564,3.564,3.564V17.6c-3.093,0-5.6-2.507-5.6-5.6c0-3.093,2.507-5.6,5.6-5.6c3.093,0,5.6,2.507,5.6,5.6H15.564z M19,12c0-3.866-3.134-7-7-7c-3.866,0-7,3.134-7,7c0,3.866,3.134,7,7,7v2.333c-5.155,0-9.333-4.179-9.333-9.333 c0-5.155,4.179-9.333,9.333-9.333c5.155,0,9.333,4.179,9.333,9.333H19z"/></symbol>
<symbol id="i-antennapod" viewBox="0 0 24 24"><path d="M12 0A12 12 0 0 0 0 12a12 12 0 0 0 7.188 10.98l3.339-9.459a2.118 2.118 0 1 1 2.946 0l3.339 9.46A12 12 0 0 0 24 12 12 12 0 0 0 12 0m0 2.824a9.177 9.177 0 0 1 4.969 16.892l-.486-1.376a7.765 7.765 0 1 0-8.967 0l-.485 1.376A9.177 9.177 0 0 1 12 2.824m0 3.529a5.647 5.647 0 0 1 3.739 9.879l-.521-1.478a4.235 4.235 0 1 0-6.436 0l-.522 1.478A5.647 5.647 0 0 1 12 6.353m0 8.298-1.618 4.584a7.4 7.4 0 0 0 3.236 0zm-2.21 6.258-.937 2.656A12 12 0 0 0 12 24a12 12 0 0 0 3.146-.435l-.937-2.656a9.2 9.2 0 0 1-2.209.267 9.2 9.2 0 0 1-2.21-.267"/></symbol>
<symbol id="i-podcastaddict" viewBox="0 0 24 24"><path d="M5.36.037C2.41.037 0 2.447 0 5.397v13.207c0 2.95 2.41 5.36 5.36 5.36h13.28c2.945 0 5.36-2.41 5.36-5.36V5.396c0-2.95-2.415-5.36-5.36-5.36zm6.585 4.285a7.72 7.72 0 017.717 7.544l.005 7.896h-3.39v-1.326a7.68 7.68 0 01-4.327 1.326 7.777 7.777 0 01-2.384-.378v-4.63a3.647 3.647 0 002.416.91 3.666 3.666 0 003.599-2.97h-1.284a2.416 2.416 0 01-4.73-.66v-.031c0-1.095.728-2.023 1.728-2.316V8.403a3.67 3.67 0 00-2.975 3.6v6.852a7.72 7.72 0 013.625-14.533zm.031 1.87V7.43h.006a4.575 4.575 0 014.573 4.574v.01h1.237v-.01a5.81 5.81 0 00-5.81-5.81zm0 2.149v1.246h.006a2.413 2.413 0 012.415 2.416v.01h1.247v-.01a3.662 3.662 0 00-3.662-3.662zm0 2.252c-.78 0-1.409.629-1.409 1.41 0 .78.629 1.409 1.41 1.409.78 0 1.409-.629 1.409-1.41 0-.78-.629-1.409-1.41-1.409z"/></symbol>
<symbol id="i-generic" viewBox="0 0 24 24"><circle cx="12" cy="10" r="2.5"/><path d="M12 14l-2 7h4z"/><path d="M7.5 6.2a6.4 6.4 0 000 7.6M16.5 6.2a6.4 6.4 0 010 7.6" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></symbol>
<symbol id="i-chev" viewBox="0 0 24 24"><path d="M9 5l7 7-7 7"/></symbol>
</svg>
<main>
<p class="brand">MinusPod</p>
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
