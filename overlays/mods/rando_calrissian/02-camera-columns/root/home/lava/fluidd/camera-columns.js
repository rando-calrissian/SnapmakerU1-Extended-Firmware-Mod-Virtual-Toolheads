/* Fluidd dashboard: limit how many cameras sit side by side.
 *
 * Fluidd lays the cameras of the dashboard card out 2 across for two cameras
 * and 3 across for three or more, which makes each view small. This adds a
 * button to the camera card header to choose the maximum number of columns
 * (1 to 4, default 2); extra cameras wrap onto the next row. The choice is
 * kept in this browser (localStorage). Below the sm breakpoint (600 px)
 * Fluidd's own single column is left alone.
 */
(function () {
  'use strict';

  var KEY = 'camera-columns';
  var DEFAULT = 2;
  var CHOICES = [1, 2, 3, 4];

  function load() {
    try {
      var v = parseInt(window.localStorage.getItem(KEY), 10);
      if (CHOICES.indexOf(v) >= 0) return v;
    } catch (e) { /* storage may be unavailable */ }
    return DEFAULT;
  }

  function save(v) {
    try { window.localStorage.setItem(KEY, String(v)); } catch (e) { /* ignore */ }
  }

  var max = load();

  var css = document.createElement('style');
  css.textContent =
    '@media (min-width: 600px) {' +
    '.vtcc-grid > [class*="col-"] {' +
    ' flex: 0 0 calc(100% / var(--vtcc-cols, 3)) !important;' +
    ' max-width: calc(100% / var(--vtcc-cols, 3)) !important; } }' +
    '.vtcc-btn { display: inline-flex; align-items: center; gap: 4px;' +
    ' margin: 0 4px; padding: 4px 8px; border-radius: 4px; border: 0;' +
    ' background: transparent; color: inherit; cursor: pointer;' +
    ' font: inherit; font-size: 13px; opacity: .8; }' +
    '.vtcc-btn:hover { opacity: 1; background: rgba(128,128,128,.25); }' +
    '.vtcc-menu { position: fixed; z-index: 1000; min-width: 130px;' +
    ' padding: 4px 0; border-radius: 4px;' +
    ' background: var(--v-drawer-base, #28282B); color: inherit;' +
    ' box-shadow: 0 4px 16px rgba(0,0,0,.5); }' +
    '.vtcc-menu button { display: block; width: 100%; padding: 8px 16px;' +
    ' border: 0; background: transparent; color: inherit; text-align: left;' +
    ' cursor: pointer; font: inherit; font-size: 14px; }' +
    '.vtcc-menu button:hover { background: rgba(128,128,128,.25); }' +
    '.vtcc-menu button.vtcc-on { font-weight: 600; }';
  (document.head || document.documentElement).appendChild(css);

  var menu = null;

  function closeMenu() {
    if (menu) { menu.remove(); menu = null; }
  }

  function setMax(v) {
    max = v;
    save(v);
    closeMenu();
    apply();
  }

  function openMenu(btn) {
    closeMenu();
    menu = document.createElement('div');
    menu.className = 'vtcc-menu';
    CHOICES.forEach(function (n) {
      var b = document.createElement('button');
      b.type = 'button';
      b.className = 'vtcc-opt' + (n === max ? ' vtcc-on' : '');
      b.setAttribute('data-cols', String(n));
      b.textContent = (n === max ? '✓ ' : '') + n + (n === 1 ? ' column' : ' columns');
      b.addEventListener('click', function (ev) { ev.stopPropagation(); setMax(n); });
      menu.appendChild(b);
    });
    (document.querySelector('.v-application') || document.body).appendChild(menu);
    var r = btn.getBoundingClientRect();
    menu.style.top = (r.bottom + 4) + 'px';
    menu.style.left = Math.max(4, Math.min(r.left, window.innerWidth - 150)) + 'px';
  }

  document.addEventListener('click', function (ev) {
    if (menu && !menu.contains(ev.target) && !(ev.target.closest && ev.target.closest('.vtcc-btn'))) {
      closeMenu();
    }
  });
  document.addEventListener('keydown', function (ev) {
    if (ev.key === 'Escape') closeMenu();
  });

  // Fluidd's card heading is  .v-card__title > .row > [title col][menu col][collapse col].
  // Our button gets a col of its own between the menu and the collapse button.
  function button(card) {
    var btn = card.querySelector('.vtcc-btn');
    if (!btn) {
      btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'vtcc-btn';
      btn.title = 'Camera columns';
      btn.addEventListener('click', function (ev) {
        ev.stopPropagation();
        if (menu) closeMenu(); else openMenu(btn);
      });
    }
    btn.textContent = '\u25A6 ' + max;

    var head = card.querySelector('.collapsable-card-title, .v-card__title');
    var hrow = head && head.querySelector(':scope > .row');
    if (hrow) {
      var cell = btn.parentNode && btn.parentNode.classList && btn.parentNode.classList.contains('vtcc-col')
        ? btn.parentNode : null;
      if (!cell) {
        cell = document.createElement('div');
        cell.className = 'col col-auto vtcc-col';
        cell.style.alignSelf = 'center';
        cell.appendChild(btn);
      }
      var last = null;
      for (var k = hrow.children.length - 1; k >= 0; k--) {
        if (hrow.children[k] !== cell) { last = hrow.children[k]; break; }
      }
      // before the collapse col (the one holding a button); after it if there is none
      var before = last && last.querySelector('button') ? last : null;
      if (cell.parentNode !== hrow || cell.nextElementSibling !== before) {
        hrow.insertBefore(cell, before);
      }
      return;
    }
    // no recognisable heading: top of the card
    if (btn.parentNode !== card) card.insertBefore(btn, card.firstChild);
  }

  function apply() {
    var rows = document.querySelectorAll('.row');
    var seen = [];
    var grids = [];
    for (var i = 0; i < rows.length; i++) {
      var row = rows[i];
      // the camera grid: 2+ columns that each hold exactly one camera. (The
      // page's own columns hold whole cards, so they never qualify.)
      var kids = row.querySelectorAll(':scope > [class*="col-"]');
      if (kids.length < 2) continue;
      var ok = true;
      for (var q = 0; q < kids.length; q++) {
        if (kids[q].querySelectorAll('.camera-container').length !== 1) { ok = false; break; }
      }
      if (!ok) continue;
      grids.push(row);
      row.classList.add('vtcc-grid');
      row.style.setProperty('--vtcc-cols', String(Math.min(max, kids.length)));
      var card = row.closest('.v-card');
      if (card && seen.indexOf(card) < 0) { seen.push(card); button(card); }
    }
    var old = document.querySelectorAll('.vtcc-grid');
    for (var g = 0; g < old.length; g++) {
      if (grids.indexOf(old[g]) < 0) {
        old[g].classList.remove('vtcc-grid');
        old[g].style.removeProperty('--vtcc-cols');
      }
    }
    // a card that shows a single camera has nothing to lay out: drop our button
    var btns = document.querySelectorAll('.vtcc-btn');
    for (var j = 0; j < btns.length; j++) {
      if (seen.indexOf(btns[j].closest('.v-card')) < 0 && btns[j].parentNode) {
        var holder = btns[j].parentNode.classList.contains('vtcc-col') ? btns[j].parentNode : btns[j];
        holder.remove();
      }
    }
  }

  var queued = false;
  function schedule() {
    if (queued) return;
    queued = true;
    window.requestAnimationFrame(function () { queued = false; apply(); });
  }

  new MutationObserver(function (muts) {
    for (var i = 0; i < muts.length; i++) {
      var t = muts[i].target;
      if (t && t.closest && (t.closest('.vtcc-menu') || t.classList.contains('vtcc-btn'))) continue;
      schedule();
      return;
    }
  }).observe(document.documentElement, { childList: true, subtree: true });

  schedule();
})();
