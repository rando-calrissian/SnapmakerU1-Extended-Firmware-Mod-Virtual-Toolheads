/* Spool Tags card for Fluidd (v0.1).
 * When a tag the printer cannot match to a Spoolman spool is on a head, offers
 * a Spoolman spool to write onto it (RFID_WRITE_SPOOL, from the Spool Tags
 * Writer) and to link it with (SET_SPOOL_ID, from SpoolLink). Opens its own
 * Moonraker websocket. Shows nothing unless Spool Tags is enabled and Spoolman
 * is connected. Safe to load twice. */
(function () {
  'use strict';

  /* ---------- pure helpers (also exported for the tests) ---------- */
  function uidHex(raw) {
    if (!raw || !raw.length || typeof raw === 'string') return '';
    var out = '', any = false;
    for (var i = 0; i < raw.length; i++) {
      var b = raw[i] | 0;
      if (b) any = true;
      out += ('0' + (b & 255).toString(16)).slice(-2);
    }
    return any ? out.toUpperCase() : '';
  }
  /* A tag is worth a prompt when it is on a head, is not an official
   * Snapmaker tag, and SpoolLink has not tied it to a spool. `stale` is true
   * when the head still has a spool but the tag on it belongs to none. */
  function needsPrompt(ch, info, ptc, printing, stale) {
    if (printing) return false;
    var i = info && info[ch];
    if (!i || !uidHex(i.CARD_UID)) return false;
    if (i.OFFICIAL) return false;
    var ids = (ptc && ptc.filament_spool_id) || [];
    return !(ids[ch] > 0) || !!stale;
  }
  /* Whether a Spoolman spool lists this tag, in either of SpoolLink's stores. */
  function tagLinked(spools, uid) {
    return (spools || []).some(function (s) {
      return unquote((s.extra && s.extra.card_uids) || '').toUpperCase().split(',').some(function (u) { return u.trim() === uid; }) ||
        (s.tags || []).some(function (t) { return String((t && t.uid) || '').toUpperCase() === uid; });
    });
  }
  /* RFID_REWRITE raises a request by bumping `stamp` and setting `slot`
   * (1..4). Returns the channel to offer, or -1 when nothing new was asked.
   * `prev` is the stamp seen before (null on the first look, which never asks). */
  function rewriteRequest(prev, m) {
    if (!m || m.stamp == null || prev == null || m.stamp === prev) return -1;
    var n = +m.slot;
    return n >= 1 && n <= 4 ? n - 1 : -1;
  }
  function tagHasData(i) {
    var t = i && i.MAIN_TYPE;
    return !!t && String(t).toUpperCase() !== 'NONE' && String(t).toUpperCase() !== 'RESERVED';
  }
  function clean(s, max) {
    s = String(s == null ? '' : s).replace(/[\u0000-\u001f"\\]/g, ' ').replace(/\s+/g, ' ').trim();
    return s.slice(0, max || 31);
  }
  function unquote(s) {
    s = String(s == null ? '' : s).trim();
    return (s.length >= 2 && s[0] === '"' && s[s.length - 1] === '"') ? s.slice(1, -1) : s;
  }
  function spoolColor(f) {
    var multi = String((f && f.multi_color_hexes) || '').split(',')[0].trim();
    var c = (multi || (f && f.color_hex) || '').replace(/^#/, '').toUpperCase();
    return /^([0-9A-F]{6}|[0-9A-F]{8})$/.test(c) ? c : '';
  }
  function spoolLabel(s) {
    var f = (s && s.filament) || {};
    var v = (f.vendor && f.vendor.name) || '';
    var left = s.remaining_weight != null ? ', ' + Math.round(s.remaining_weight) + ' g left' : '';
    return '#' + s.id + ' ' + [v, f.name || f.material].filter(Boolean).join(' ') +
      (f.material && f.name && f.name.indexOf(f.material) < 0 ? ' (' + f.material + ')' : '') + left;
  }
  function filterSpools(list, q) {
    q = String(q || '').trim().toLowerCase();
    var words = q ? q.split(/\s+/) : [];
    return (list || []).filter(function (s) {
      if (s.archived) return false;
      var hay = (spoolLabel(s) + ' ' + ((s.filament && s.filament.material) || '') + ' ' +
        ((s.filament && s.filament.color_hex) || '')).toLowerCase();
      return words.every(function (w) { return hay.indexOf(w) >= 0; });
    }).sort(function (a, b) { return a.id - b.id; });
  }
  /* The RFID_WRITE_SPOOL line for a Spoolman spool. Returns null when the
   * spool has no material to write. */
  function writeCommand(ch, spool, uid, overwrite) {
    var f = (spool && spool.filament) || {};
    var material = clean(f.material, 15);
    if (!material) return null;
    var parts = ['RFID_WRITE_SPOOL', 'CHANNEL=' + ch,
      'BRAND="' + (clean((f.vendor && f.vendor.name) || 'Generic', 31) || 'Generic') + '"',
      'TYPE=' + material.replace(/\s+/g, '')];
    var sub = clean(unquote((f.extra && f.extra.variant) || ''), 31);
    if (sub) parts.push('SUBTYPE="' + sub + '"');
    var col = spoolColor(f);
    if (col) parts.push('COLOR=' + col);
    var t = Math.round(f.settings_extruder_temp || 0), b = Math.round(f.settings_bed_temp || 0);
    if (t > 0 && t <= 350) parts.push('TEMP=' + t);
    if (b > 0 && b <= 120) parts.push('BED=' + b);
    var w = Math.round(f.weight || 0);
    if (w > 0 && w <= 10000) parts.push('WEIGHT=' + w);
    if (uid) parts.push('UID=' + uid);
    if (overwrite) parts.push('OVERWRITE=1');
    return parts.join(' ');
  }
  function linkCommand(ch, spoolId) {
    return 'SET_SPOOL_ID CHANNEL=' + (ch | 0) + ' SPOOL_ID=' + (spoolId | 0);
  }
  /* Moonraker's spoolman proxy answers with the Spoolman JSON itself, or with
   * { response, response_headers, error } when use_v2_response is set. Accept
   * both, so the card works whichever Moonraker is on the printer. */
  function unwrap(r) {
    if (r && typeof r === 'object' && !Array.isArray(r) && 'response' in r &&
        ('response_headers' in r || 'error' in r)) {
      if (r.error) throw new Error((r.error && r.error.message) || String(r.error));
      return r.response;
    }
    return r;
  }
  var DENSITY = [['PETG', 1.27], ['PLA', 1.24], ['ABS', 1.04], ['ASA', 1.07], ['TPU', 1.21], ['PC', 1.2],
                 ['PA', 1.14], ['NYLON', 1.14], ['PVA', 1.23], ['HIPS', 1.04]];
  function densityFor(material) {
    var k = String(material || '').toUpperCase().replace(/[^A-Z]/g, '');
    for (var i = 0; i < DENSITY.length; i++) if (k.indexOf(DENSITY[i][0]) === 0) return DENSITY[i][1];
    return 1.24;
  }
  function sameText(a, b) { return String(a || '').trim().toLowerCase() === String(b || '').trim().toLowerCase(); }
  function findVendor(list, name) {
    return (list || []).filter(function (v) { return sameText(v.name, name); })[0] || null;
  }
  function findFilament(list, vendorId, name, material) {
    return (list || []).filter(function (f) {
      return f.vendor && f.vendor.id === vendorId && sameText(f.name, name) && sameText(f.material, material);
    })[0] || null;
  }
  /* The Spoolman filament for the "New spool" form. */
  function filamentBody(form, vendorId) {
    var b = { vendor_id: vendorId, material: String(form.material).trim(),
              density: densityFor(form.material), diameter: 1.75 };
    var name = String(form.name || '').trim(); if (name) b.name = name;
    var col = String(form.color || '').replace(/^#/, '').toUpperCase();
    if (/^[0-9A-F]{6}$/.test(col)) b.color_hex = col;
    var t = +form.temp, bt = +form.bed, w = +form.weight;
    if (t > 0 && t <= 350) b.settings_extruder_temp = Math.round(t);
    if (bt > 0 && bt <= 150) b.settings_bed_temp = Math.round(bt);
    if (w > 0 && w <= 10000) b.weight = w;
    return b;
  }
  function hex(c) {
    c = String(c || '').replace(/^#/, '').toUpperCase();
    return /^([0-9A-F]{6}|[0-9A-F]{8})$/.test(c) ? c : '';
  }
  function filamentLabel(f) {
    var v = (f.vendor && f.vendor.name) || '';
    return [v, f.name || f.material].filter(Boolean).join(' ') +
      (f.material && f.name && f.name.indexOf(f.material) < 0 ? ' (' + f.material + ')' : '');
  }
  /* SpoolmanDB entries, as Spoolman serves them at /v1/external/filament. */
  function extVendor(e) { return String(e.manufacturer || (e.vendor && e.vendor.name) || '').trim(); }
  function externalLabel(e) {
    return [extVendor(e), e.name].filter(Boolean).join(' ') +
      (e.material && String(e.name || '').indexOf(e.material) < 0 ? ' (' + e.material + ')' : '');
  }
  function findByExternalId(list, id) {
    return (id && (list || []).filter(function (f) { return f.external_id === id; })[0]) || null;
  }
  /* Search the person's own filaments and SpoolmanDB together. Entries of
   * SpoolmanDB that are already in the person's Spoolman are left out. */
  function catalogSearch(filaments, external, q, limit) {
    var words = String(q || '').trim().toLowerCase().split(/\s+/).filter(Boolean);
    limit = limit || 30;
    if (!words.length) return { mine: [], db: [] };
    var owned = {};
    function key(v, n, m) { return [v, n, m].map(function (x) { return String(x || '').trim().toLowerCase(); }).join('|'); }
    (filaments || []).forEach(function (f) {
      if (f.external_id) owned[f.external_id] = 1;
      owned[key(f.vendor && f.vendor.name, f.name, f.material)] = 1;
    });
    function hit(h) { return words.every(function (w) { return h.indexOf(w) >= 0; }); }
    return {
      mine: (filaments || []).filter(function (f) { return hit(filamentLabel(f).toLowerCase() + ' ' + (f.color_hex || '').toLowerCase()); }).slice(0, limit),
      db: (external || []).filter(function (e) { return !owned[e.id] && !owned[key(extVendor(e), e.name, e.material)] && hit(externalLabel(e).toLowerCase()); }).slice(0, limit)
    };
  }
  function firstNum(a, b, key) {
    if (+a > 0) return +a;
    return (b && b[0] && +b[0][key] > 0) ? +b[0][key] : 0;
  }
  /* The Spoolman filament for a SpoolmanDB entry. Keeps external_id, as
   * Spoolman's own import does, so the entry is recognised as owned later. */
  function filamentBodyFromExternal(e, vendorId) {
    var b = { vendor_id: vendorId, name: String(e.name || '').trim(), material: String(e.material || '').trim(),
              density: +e.density > 0 ? +e.density : densityFor(e.material),
              diameter: firstNum(e.diameter, (e.diameters || []).map(function (d) { return { v: d }; }), 'v') || 1.75,
              external_id: e.id };
    if (!b.name) delete b.name;
    var w = firstNum(e.weight, e.weights, 'weight'); if (w) b.weight = w;
    var sw = firstNum(e.spool_weight, e.weights, 'spool_weight'); if (sw) b.spool_weight = sw;
    var multi = Array.isArray(e.color_hexes) ? e.color_hexes : String(e.color_hexes || '').split(',');
    multi = multi.map(hex).filter(Boolean);
    if (multi.length > 1 && e.multi_color_direction) {
      b.multi_color_hexes = multi.join(','); b.multi_color_direction = e.multi_color_direction;
    } else {
      var c = hex(e.color_hex) || multi[0] || ''; if (c) b.color_hex = c;
    }
    if (+e.extruder_temp > 0) b.settings_extruder_temp = Math.round(+e.extruder_temp);
    if (+e.bed_temp > 0) b.settings_bed_temp = Math.round(+e.bed_temp);
    return b;
  }
  function formProblem(form) {
    if (form.pick) return '';
    if (!String(form.vendor || '').trim()) return 'Enter a vendor.';
    if (!String(form.material || '').trim()) return 'Enter a material, for example PLA.';
    return '';
  }

  /* ---------- ACE 2 Pro slots (multiACE) ---------- */
  /* An ACE slot's tag is worth a prompt when its unit runs ACE2-Open, the slot
   * holds an NTAG-sized card that is not MIFARE, and multiACE has no spool
   * bound to the slot. `ace` is multiACE's status object. Returns the slots
   * to offer, as { idx, slot, uid }. */
  function aceUid(s) { return String((s && s.uid) || '').replace(/[^0-9a-fA-F]/g, '').toUpperCase(); }
  function aceSlots(ace) {
    var out = [];
    if (!ace || !Array.isArray(ace.aces)) return out;
    if (['spoollink', 'spoolman'].indexOf(String(ace.spool_mode || '')) < 0) return out;
    ace.aces.forEach(function (u, i) {
      if (!u || !u.connected || u.community_fw !== 'ace2_open') return;
      var idx = u.idx != null ? u.idx | 0 : i;
      (u.slots || []).forEach(function (sl, j) {
        var uid = aceUid(sl);
        if (uid.length !== 14 || String(sl.tag_format || '') === 'mifare') return;
        var key = idx + '_' + (sl.index != null ? sl.index | 0 : j);
        if (ace.spool_binding && ace.spool_binding[key]) return;
        out.push({ idx: idx, slot: sl.index != null ? sl.index | 0 : j, uid: uid });
      });
    });
    return out;
  }
  function aceSlotInfo(ace, idx, slot) {
    var u = ((ace && ace.aces) || []).filter(function (x, i) { return (x.idx != null ? x.idx | 0 : i) === idx; })[0];
    var sl = u && (u.slots || []).filter(function (x, j) { return (x.index != null ? x.index | 0 : j) === slot; })[0];
    return sl || null;
  }
  function aceLabel(idx, slot) { return 'MMU ' + ((idx | 0) + 1) + ', slot ' + ((slot | 0) + 1); }
  function aceTagHasData(sl) {
    return !!sl && ['openspool', 'anycubic'].indexOf(String(sl.tag_format || '')) >= 0;
  }
  /* The RFID_WRITE_ACE line for a Spoolman spool, or null with no material. */
  function aceWriteCommand(idx, slot, spool) {
    var f = (spool && spool.filament) || {};
    var material = clean(f.material, 15);
    if (!material) return null;
    var parts = ['RFID_WRITE_ACE', 'ACE=' + (idx | 0), 'SLOT=' + (slot | 0),
      'MATERIAL=' + material.replace(/\s+/g, ''),
      'BRAND="' + (clean((f.vendor && f.vendor.name) || 'Generic', 31) || 'Generic') + '"'];
    var col = spoolColor(f);
    if (col) parts.push('COLOR=' + col.slice(0, 6));
    var sub = clean(unquote((f.extra && f.extra.variant) || ''), 31);
    if (sub) parts.push('SUBTYPE="' + sub + '"');
    var t = Math.round(f.settings_extruder_temp || 0), b = Math.round(f.settings_bed_temp || 0);
    if (t > 0 && t <= 350) parts.push('MINTEMP=' + t, 'MAXTEMP=' + Math.min(350, t + 20));
    if (b > 0 && b <= 120) parts.push('BED=' + b);
    var w = Math.round(f.weight || 0);
    if (w > 0 && w <= 10000) parts.push('WEIGHT=' + w);
    return parts.join(' ');
  }
  /* The card_uids extra for a Spoolman spool with `uid` added, as the PATCH
   * body, or null when it is there already. Spoolman keeps extra values as
   * JSON text, so the list is stored as a JSON string. */
  function cardUidsPatch(spool, uid) {
    var extra = Object.assign({}, (spool && spool.extra) || {});
    var have = unquote(extra.card_uids || '').split(',').map(function (x) {
      return x.replace(/[^0-9a-fA-F]/g, '').toUpperCase();
    }).filter(Boolean);
    if (have.indexOf(uid) >= 0) return null;
    have.push(uid);
    extra.card_uids = JSON.stringify(have.join(','));
    return { extra: extra };
  }
  /* Where the slot stands for a Spoolman spool: 'bound' (to that spool),
   * 'other' (to another one), or 'none'. */
  function aceBinding(ace, idx, slot, spoolmanId) {
    var tid = ace && ace.spool_binding && ace.spool_binding[idx + '_' + slot];
    if (!tid) return 'none';
    var sp = ace.spools && ace.spools[tid];
    return sp && String(sp.spoolman_id) === String(spoolmanId) ? 'bound' : 'other';
  }
  /* The multiACE table id of the entry that came from this Spoolman spool, or null. */
  function aceTableId(ace, spoolmanId) {
    var sp = (ace && ace.spools) || {};
    var ids = Object.keys(sp).filter(function (k) { return String(sp[k].spoolman_id) === String(spoolmanId); });
    return ids.length ? ids[0] : null;
  }
  /* The command that ties the slot to the spool when multiACE has not done it
   * itself: assign the table entry it has, or add one. */
  function aceBindCommand(ace, idx, slot, spool) {
    var tid = aceTableId(ace, spool.id);
    if (tid != null) return 'ACE_SPOOL_ASSIGN ACE=' + (idx | 0) + ' SLOT=' + (slot | 0) + ' ID=' + tid;
    var f = spool.filament || {};
    var parts = ['ACE_SPOOL_ADD', 'MATERIAL=' + (clean(f.material, 15).replace(/\s+/g, '') || 'PLA'),
      'VENDOR="' + (clean((f.vendor && f.vendor.name) || 'Generic', 31) || 'Generic') + '"',
      'SPOOLMAN_ID=' + (spool.id | 0), 'ACE=' + (idx | 0), 'SLOT=' + (slot | 0)];
    var col = spoolColor(f); if (col) parts.push('COLOR=' + col.slice(0, 6));
    var sub = clean(unquote((f.extra && f.extra.variant) || ''), 31); if (sub) parts.push('SUBTYPE="' + sub + '"');
    var w = Math.round(f.weight || 0); if (w > 0 && w <= 10000) parts.push('WEIGHT=' + w);
    return parts.join(' ');
  }
  var api = { aceSlots: aceSlots, aceLabel: aceLabel, aceWriteCommand: aceWriteCommand, cardUidsPatch: cardUidsPatch, aceBinding: aceBinding,
    aceTableId: aceTableId, aceBindCommand: aceBindCommand, aceTagHasData: aceTagHasData, rewriteRequest: rewriteRequest, catalogSearch: catalogSearch, filamentBodyFromExternal: filamentBodyFromExternal, filamentLabel: filamentLabel,
    externalLabel: externalLabel, findByExternalId: findByExternalId, unwrap: unwrap, densityFor: densityFor, findVendor: findVendor, findFilament: findFilament,
    filamentBody: filamentBody, formProblem: formProblem, uidHex: uidHex, needsPrompt: needsPrompt, tagLinked: tagLinked, tagHasData: tagHasData, spoolLabel: spoolLabel,
    filterSpools: filterSpools, writeCommand: writeCommand, linkCommand: linkCommand, spoolColor: spoolColor };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  if (typeof window === 'undefined' || !window.document) return;
  if (window.__stCard) return;
  window.__stCard = true;

  /* ---------- state ---------- */
  var FORCE_WAIT_MS = 20000;           /* how long RFID_REWRITE waits for the tag to be read */
  var PROMPT_DELAY_MS = 4000;          /* SpoolLink needs a moment to match a tag */
  var LOOKUP_RETRY_MS = 30000;         /* after Spoolman did not answer */
  var DISMISS_KEY = 'st-dismissed';
  var OFF_KEY = 'st-prompts-off';
  var S = {
    ready: false, hasWriter: false, hasLink: false, spoolman: false,
    info: [], ptc: null, printing: false,
    seen: {},                 /* channel -> { uid, since } while it qualifies */
    links: {},                /* channel -> { key, since, state } for a tag on a head that has a spool */
    open: null,               /* { ch, uid, spools, q, sel, busy, msg, err, confirm, form, vendors } */
    note: '',
    rw: { stamp: null, slot: 0 }, force: null,   /* RFID_REWRITE: last stamp seen; { ch, until } while waiting */
    notice: '',
    ace: null, aceOn: false    /* multiACE status; true when Spool Tags ACE is hooked in */
  };
  var ws = null, nextId = 1, pending = {}, backoff = 1000, timer = null;

  function lsGet(k) { try { return localStorage.getItem(k); } catch (e) { return null; } }
  function lsSet(k, v) { try { localStorage.setItem(k, v); } catch (e) {} }
  function dismissed() { try { return JSON.parse(sessionStorage.getItem(DISMISS_KEY) || '[]'); } catch (e) { return []; } }
  function dismiss(uid) {
    var d = dismissed(); if (d.indexOf(uid) < 0) d.push(uid);
    try { sessionStorage.setItem(DISMISS_KEY, JSON.stringify(d)); } catch (e) {}
  }
  function promptsOff() { return lsGet(OFF_KEY) === '1'; }

  /* ---------- websocket ---------- */
  function rpc(method, params) {
    return new Promise(function (resolve, reject) {
      if (!ws || ws.readyState !== 1) return reject(new Error('Not connected'));
      var id = nextId++;
      pending[id] = { resolve: resolve, reject: reject };
      ws.send(JSON.stringify({ jsonrpc: '2.0', method: method, params: params || {}, id: id }));
    });
  }
  function script(s) { return rpc('printer.gcode.script', { script: s }); }
  function connect() {
    var proto = location.protocol === 'https:' ? 'wss://' : 'ws://';
    try { ws = new WebSocket(proto + location.host + '/websocket'); } catch (e) { return retry(); }
    ws.onopen = function () { backoff = 1000; subscribe(); };
    ws.onmessage = function (ev) {
      var m; try { m = JSON.parse(ev.data); } catch (e) { return; }
      if (m.id != null && pending[m.id]) {
        var p = pending[m.id]; delete pending[m.id];
        if (m.error) p.reject(new Error(m.error.message || 'error')); else p.resolve(m.result);
      } else if (m.method === 'notify_status_update') {
        merge(m.params && m.params[0]); tick();
      } else if (m.method === 'notify_gcode_response') {
        var line = m.params && m.params[0];
        if (S.open && S.open.busy && typeof line === 'string' && /^(\/\/ )?Head \d|NOT WRITTEN|SPOOL TAG WRITTEN/.test(line))
          S.open.log = line.replace(/^\/\/ /, '');
      } else if (m.method === 'notify_klippy_ready') {
        subscribe();
      } else if (m.method === 'notify_klippy_disconnected' || m.method === 'notify_klippy_shutdown') {
        S.ready = false; tick();
      }
    };
    ws.onclose = function () { ws = null; pending = {}; S.ready = false; tick(); retry(); };
    ws.onerror = function () { try { ws.close(); } catch (e) {} };
  }
  function retry() { setTimeout(connect, backoff); backoff = Math.min(backoff * 2, 15000); }

  function subscribe() {
    rpc('printer.objects.list').then(function (r) {
      var objs = r.objects || [];
      S.hasWriter = objs.indexOf('spool_tags_writer') >= 0;
      S.hasLink = objs.indexOf('gcode_macro SET_SPOOL_ID') >= 0;
      if (!S.hasWriter) { S.ready = false; tick(); return; }
      var want = { filament_detect: null, print_task_config: null, print_stats: ['state'] };
      if (objs.indexOf('gcode_macro RFID_REWRITE') >= 0) want['gcode_macro RFID_REWRITE'] = null;
      if (objs.indexOf('ace') >= 0 && objs.indexOf('spool_tags_ace') >= 0) { want.ace = null; want.spool_tags_ace = null; }
      return rpc('printer.objects.subscribe', { objects: want })
        .then(function (res) { merge(res.status); S.ready = true; })
        .then(spoolmanStatus).then(tick);
    }).catch(function () { S.ready = false; tick(); });
  }
  function spoolmanStatus() {
    return rpc('server.spoolman.status').then(function (r) { S.spoolman = !!(r && r.spoolman_connected); })
      .catch(function () { S.spoolman = false; });
  }
  function merge(st) {
    if (!st) return;
    if (st.filament_detect && st.filament_detect.info) S.info = st.filament_detect.info;
    if (st.print_task_config) S.ptc = Object.assign({}, S.ptc || {}, st.print_task_config);
    if (st.ace) S.ace = Object.assign({}, S.ace || {}, st.ace);
    if (st.spool_tags_ace) S.aceOn = !!st.spool_tags_ace.installed;
    var rw = st['gcode_macro RFID_REWRITE'];
    if (rw) {
      if (rw.slot != null) S.rw.slot = rw.slot;
      if (rw.stamp != null) {
        var ch = rewriteRequest(S.rw.stamp, { stamp: rw.stamp, slot: S.rw.slot });
        S.rw.stamp = rw.stamp;
        if (ch >= 0 && !S.printing) { S.force = { ch: ch, until: Date.now() + FORCE_WAIT_MS }; S.notice = ''; }
      }
    }
    if (st.print_stats && st.print_stats.state != null)
      S.printing = ['printing', 'paused'].indexOf(st.print_stats.state) >= 0;
  }

  /* ---------- which tag to offer ---------- */
  /* A tag asked for with RFID_REWRITE: it skips the link, dismissed and delay
   * checks, since the person asked. Waits for the tag to be read. */
  function forcedTag() {
    var f = S.force;
    if (!f) return null;
    if (S.printing) { S.force = null; return null; }
    if (!S.ready || !S.spoolman || !S.hasLink) {
      if (Date.now() > f.until) {
        S.force = null;
        S.notice = 'Spool Tags cannot choose a spool: ' + (!S.spoolman ? 'Spoolman is not connected.' : 'SpoolLink is not available.');
      }
      return null;
    }
    var i = S.info[f.ch], uid = i && uidHex(i.CARD_UID);
    if (uid && i.OFFICIAL) {
      S.force = null; S.notice = 'The tag on head ' + (f.ch + 1) + ' is an official Snapmaker tag and cannot be rewritten.'; return null;
    }
    if (uid) return { ch: f.ch, uid: uid, forced: true };
    if (Date.now() > f.until) { S.force = null; S.notice = 'No tag was read on head ' + (f.ch + 1) + '. Check the spool and try again.'; }
    return null;
  }
  /* The printer keeps the old spool on a head when it reads a tag it does not
   * know. Ask Spoolman once per read whether the tag belongs to any spool. */
  function staleSpool(ch) {
    var i = S.info[ch], uid = i && uidHex(i.CARD_UID), id = ((S.ptc && S.ptc.filament_spool_id) || [])[ch];
    if (!uid || i.OFFICIAL || !(id > 0) || S.printing || S.open) { if (!S.open) delete S.links[ch]; return false; }
    var key = uid + '/' + id + '/' + i.CARD_EVENT_TIME, l = S.links[ch], now = Date.now();
    if (!l || l.key !== key) l = S.links[ch] = { key: key, since: now, state: 'wait' };
    if (l.state === 'wait' && now - l.since >= PROMPT_DELAY_MS) {
      l.state = 'busy';
      proxy('GET', '/v1/spool', null, 'limit=1000').then(function (list) {
        if (!Array.isArray(list)) throw new Error('unexpected answer');
        l.state = tagLinked(list, uid) ? 'linked' : 'stale';
      }).catch(function () { l.state = 'wait'; l.since = Date.now() + LOOKUP_RETRY_MS; }).then(tick);
    }
    return l.state === 'stale';
  }
  function pendingTag() {
    var forced = forcedTag();
    if (forced) return forced;
    if (!S.ready || !S.spoolman || promptsOff()) return null;
    var now = Date.now(), off = dismissed(), found = null;
    for (var ch = 0; ch < 4; ch++) {
      var stale = S.hasLink && staleSpool(ch);
      if (!S.hasLink || !needsPrompt(ch, S.info, S.ptc, S.printing, stale)) { delete S.seen[ch]; continue; }
      var uid = uidHex(S.info[ch].CARD_UID);
      if (!S.seen[ch] || S.seen[ch].uid !== uid) S.seen[ch] = { uid: uid, since: now };
      if (off.indexOf(uid) >= 0) continue;
      if ((stale || now - S.seen[ch].since >= PROMPT_DELAY_MS) && !found) found = { ch: ch, uid: uid, old: stale ? S.ptc.filament_spool_id[ch] : 0 };
    }
    if (!found && S.aceOn && !S.printing) {
      var live = {};
      aceSlots(S.ace).forEach(function (a) {
        var k = 'a' + a.idx + '_' + a.slot; live[k] = 1;
        if (!S.seen[k] || S.seen[k].uid !== a.uid) S.seen[k] = { uid: a.uid, since: now };
        if (off.indexOf(a.uid) >= 0 || found) return;
        if (now - S.seen[k].since >= PROMPT_DELAY_MS && !(S.ace.tag_op && S.ace.tag_op.busy)) found = { ch: -1, uid: a.uid, ace: { idx: a.idx, slot: a.slot } };
      });
      Object.keys(S.seen).forEach(function (k) { if (k.charAt(0) === 'a' && !live[k]) delete S.seen[k]; });
    }
    return found;
  }
  function tick() {
    render();
    clearTimeout(timer);
    /* a tag that has not waited long enough yet needs another look */
    var waiting = Object.keys(S.links).some(function (k) { return S.links[k].state === 'wait'; });
    if (S.ready && (S.force || waiting || Object.keys(S.seen).length)) timer = setTimeout(tick, 1000);
  }

  /* ---------- actions ---------- */
  function openDialog(tag) {
    S.force = null; S.notice = '';
    S.open = { ch: tag.ch, uid: tag.uid, ace: tag.ace || null, spools: null, q: '', sel: null, busy: false, msg: '', err: '', confirm: false, log: '' };
    render();
    proxy('GET', '/v1/spool', null, 'allow_archived=false&limit=1000')
      .then(function (list) {
        if (!S.open) return;
        if (!Array.isArray(list)) throw new Error('unexpected answer from Spoolman');
        S.open.spools = list;
      }).catch(function (e) { if (S.open) { S.open.spools = []; S.open.err = 'Could not load spools: ' + e.message; } })
      .then(render);
  }
  /* Spoolman call through Moonraker. Resolves with the Spoolman JSON. */
  function proxy(method, path, body, query) {
    var p = { request_method: method, path: path };
    if (query) p.query = query;
    if (body) p.body = body;
    return rpc('server.spoolman.proxy', p).then(unwrap);
  }
  function openForm() {
    var o = S.open; if (!o) return;
    o.form = { vendor: '', name: '', material: '', color: '#808080', temp: '', bed: '', weight: '1000', q: '', pick: null };
    o.err = ''; o.msg = '';
    render();
    var c = o.cat = o.cat || { filaments: null, external: null, extErr: '' };
    function done() { if (S.open === o) render(); }
    if (!c.filaments) proxy('GET', '/v1/filament').then(function (l) { c.filaments = Array.isArray(l) ? l : []; })
      .catch(function () { c.filaments = []; }).then(done);
    if (!c.external) proxy('GET', '/v1/external/filament').then(function (l) { c.external = Array.isArray(l) ? l : []; })
      .catch(function (e) { c.external = []; c.extErr = e.message; }).then(done);
    if (!o.vendors) proxy('GET', '/v1/vendor').then(function (v) { o.vendors = Array.isArray(v) ? v : []; })
      .catch(function () { o.vendors = []; }).then(done);
  }
  /* The Spoolman filament for what was picked or typed, creating the vendor
   * and filament only when they are not there yet. */
  function resolveFilament(f, vendors, filaments) {
    var pick = f.pick;
    if (pick && pick.kind === 'filament') return Promise.resolve(pick.item);
    var ext = pick && pick.kind === 'external' ? pick.item : null;
    var vname = ext ? extVendor(ext) : String(f.vendor).trim();
    if (!vname) return Promise.reject(new Error('that entry has no manufacturer'));
    var vendor = findVendor(vendors, vname);
    var vp = vendor ? Promise.resolve(vendor) : proxy('POST', '/v1/vendor', { name: vname });
    return vp.then(function (v) {
      var fil = ext ? (findByExternalId(filaments, ext.id) || findFilament(filaments, v.id, ext.name, ext.material))
                    : findFilament(filaments, v.id, f.name, f.material);
      return fil || proxy('POST', '/v1/filament', ext ? filamentBodyFromExternal(ext, v.id) : filamentBody(f, v.id));
    });
  }
  function createSpool() {
    var o = S.open, f = o && o.form; if (!f || o.busy) return;
    var bad = formProblem(f); if (bad) { o.err = bad; return render(); }
    o.busy = true; o.err = ''; o.msg = 'Creating the spool in Spoolman...'; render();
    Promise.all([proxy('GET', '/v1/vendor'), proxy('GET', '/v1/filament')]).then(function (r) {
      return resolveFilament(f, r[0], r[1]);
    }).then(function (fil) {
      return proxy('POST', '/v1/spool', { filament_id: fil.id });
    }).then(function (spool) {
      o.spools = (o.spools || []).concat([spool]);
      o.sel = spool; o.form = null; o.q = ''; o.busy = false; o.confirm = false; o.cat = null;
      o.msg = 'Created spool #' + spool.id + '. Now write the tag.'; render();
    }).catch(function (e) {
      o.busy = false; o.msg = ''; o.err = 'Could not create the spool: ' + e.message; render();
    });
  }
  function closeDialog() { S.open = null; render(); }
  function sleep(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }
  /* The writer blanks the head and reads the tag back after a write; wait
   * until the same tag is reported again before linking it. */
  function waitForTag(ch, uid, ms) {
    var end = Date.now() + ms;
    return (function loop() {
      if (uidHex((S.info[ch] || {}).CARD_UID) === uid) return Promise.resolve(true);
      if (Date.now() > end) return Promise.resolve(false);
      return sleep(500).then(loop);
    })();
  }
  function run(write) {
    var o = S.open; if (!o || !o.sel || o.busy) return;
    if (o.ace) return runAce(write);
    var spool = o.sel, ch = o.ch, uid = o.uid;
    var cur = S.info[ch];
    if (uidHex(cur && cur.CARD_UID) !== uid) { o.err = 'The tag on head ' + (ch + 1) + ' changed. Close this and try again.'; return render(); }
    var hasData = tagHasData(cur);
    if (write && hasData && !o.confirm) { o.confirm = true; return render(); }
    var cmd = write ? writeCommand(ch, spool, uid, hasData) : null;
    if (write && !cmd) { o.err = 'That spool has no material to write.'; return render(); }
    o.busy = true; o.err = ''; o.msg = write ? 'Writing the tag. Keep the spool still...' : 'Linking...'; o.log = ''; render();
    var step = write ? script(cmd).then(function () { o.msg = 'Tag written. Reading it back...'; render(); return waitForTag(ch, uid, 20000); })
      : Promise.resolve(true);
    step.then(function (ok) {
      if (!ok) throw new Error('The tag was not read back after writing. Check the spool and try Link only.');
      o.msg = 'Linking to spool #' + spool.id + '...'; render();
      return script(linkCommand(ch, spool.id));
    }).then(function () {
      delete S.links[ch];
      o.busy = false; o.done = true; o.msg = (write ? 'Tag written and linked to ' : 'Linked to ') + spoolLabel(spool) + '.'; render();
      setTimeout(function () { if (S.open === o) closeDialog(); }, 3500);
    }).catch(function (e) {
      o.busy = false; o.confirm = false; o.err = (o.log ? o.log + ' ' : '') + e.message; render();
    });
  }

  /* An ACE slot: RFID_WRITE_ACE hands the write to multiACE (it turns the lane
   * to find the tag), then the spool is tied to the tag and to the slot. */
  function waitAceWrite(seq0, ms) {
    var end = Date.now() + ms, stopped = 0;
    return (function loop() {
      var t = (S.ace && S.ace.tag_op) || {};
      if (t.result && (t.result.seq | 0) > seq0) return Promise.resolve(t.result);
      if ((t.seq | 0) > seq0 && !t.busy) {
        if (!stopped) stopped = Date.now();
        if (Date.now() - stopped > 3000) return Promise.resolve({ ok: false, msg: 'multiACE stopped without a result. See the console.' });
      }
      if (Date.now() > end) return Promise.resolve(null);
      return sleep(500).then(loop);
    })();
  }
  function waitAceBound(a, spool, ms) {
    var end = Date.now() + ms;
    return (function loop() {
      var st = aceBinding(S.ace, a.idx, a.slot, spool.id);
      if (st === 'bound' || Date.now() > end) return Promise.resolve(st);
      return sleep(1000).then(loop);
    })();
  }
  function runAce(write) {
    var o = S.open, spool = o.sel, a = o.ace, where = aceLabel(a.idx, a.slot);
    var sl = aceSlotInfo(S.ace, a.idx, a.slot);
    if (!sl || aceUid(sl) !== o.uid) { o.err = 'The tag in ' + where + ' changed. Close this and try again.'; return render(); }
    if (write && aceTagHasData(sl) && !o.confirm) { o.confirm = true; return render(); }
    var cmd = write ? aceWriteCommand(a.idx, a.slot, spool) : null;
    if (write && !cmd) { o.err = 'That spool has no material to write.'; return render(); }
    if (write && S.ace && S.ace.tag_op && S.ace.tag_op.busy) { o.err = 'multiACE is busy with another tag job. Try again in a moment.'; return render(); }
    var seq0 = ((S.ace && S.ace.tag_op && S.ace.tag_op.seq) | 0);
    o.busy = true; o.err = ''; o.note = ''; o.msg = write ? 'Writing the tag. multiACE turns the spool to find it, keep clear...' : 'Linking...'; render();
    var step = write ? script(cmd).then(function () { return waitAceWrite(seq0, 240000); }).then(function (res) {
      if (!res) throw new Error('multiACE did not report the write finished. Check the printer console.');
      if (!res.ok) throw new Error(res.msg || 'multiACE could not write the tag.');
    }) : Promise.resolve();
    step.then(function () {
      o.msg = 'Adding the tag to spool #' + spool.id + ' in Spoolman...'; render();
      var body = cardUidsPatch(spool, o.uid);
      return body ? proxy('PATCH', '/v1/spool/' + spool.id, body).catch(function (e) {
        o.note = 'The tag could not be added to the spool in Spoolman (' + e.message + '); linking the slot directly.';
      }) : null;
    }).then(function () {
      o.msg = 'Waiting for ' + where + ' to be linked...'; render();
      return waitAceBound(a, spool, 75000);
    }).then(function (st) {
      if (st === 'bound') return null;
      o.msg = 'Linking ' + where + ' to spool #' + spool.id + '...'; render();
      return script(aceBindCommand(S.ace, a.idx, a.slot, spool));
    }).then(function () {
      o.busy = false; o.done = true; o.msg = (write ? 'Tag written and linked to ' : 'Linked to ') + spoolLabel(spool) + '.'; render();
      setTimeout(function () { if (S.open === o) closeDialog(); }, 3500);
    }).catch(function (e) {
      o.busy = false; o.confirm = false; o.err = e.message; render();
    });
  }

  /* ---------- rendering ---------- */
  var ID = 'st-card';
  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }
  function button(text, cls, fn, disabled) {
    var b = el('button', 'st-btn ' + (cls || ''), text);
    b.type = 'button'; b.disabled = !!disabled;
    b.addEventListener('click', fn);
    return b;
  }
  function css() {
    if (document.getElementById('st-style')) return;
    var s = document.createElement('style'); s.id = 'st-style';
    s.textContent =
      '#st-card{position:fixed;right:16px;bottom:16px;z-index:300;max-width:calc(100vw - 32px);font:14px/1.4 Roboto,sans-serif;color:#222}' +
      '.theme--dark #st-card,.v-application.theme--dark #st-card{color:#eee}' +
      '.st-banner,.st-dialog{background:#fff;border-radius:6px;box-shadow:0 4px 18px rgba(0,0,0,.35);padding:12px 14px}' +
      '.theme--dark .st-banner,.theme--dark .st-dialog{background:#2b2b2b}' +
      '.st-banner{display:flex;gap:10px;align-items:center;flex-wrap:wrap}' +
      '.st-dialog{width:420px;max-width:100%;max-height:80vh;display:flex;flex-direction:column;gap:8px}' +
      '.st-title{font-weight:500;font-size:15px}' +
      '.st-btn{border:0;border-radius:4px;padding:6px 12px;cursor:pointer;background:#e0e0e0;color:#222;font:inherit}' +
      '.theme--dark .st-btn{background:#444;color:#eee}' +
      '.st-btn.st-primary{background:#1976d2;color:#fff}.st-btn:disabled{opacity:.5;cursor:default}' +
      '.st-search,.st-input{padding:6px 8px;border:1px solid #888;border-radius:4px;background:transparent;color:inherit;font:inherit}' +
      '.st-list{overflow:auto;border:1px solid rgba(128,128,128,.4);border-radius:4px;min-height:120px;max-height:36vh}' +
      '.st-row{display:flex;gap:8px;align-items:center;padding:6px 8px;cursor:pointer}' +
      '.st-row:hover{background:rgba(128,128,128,.18)}.st-row.st-sel{background:rgba(25,118,210,.28)}' +
      '.st-dot{width:14px;height:14px;border-radius:50%;border:1px solid rgba(128,128,128,.7);flex:none}' +
      '.st-group{font-size:11px;opacity:.7;padding:4px 8px;text-transform:uppercase}' +
      '.st-field{display:flex;flex-direction:column;gap:2px}.st-input[type=color]{padding:0;height:32px}' +
      '.st-form{display:flex;flex-direction:column;gap:8px;overflow:auto}' +
      '.st-msg{font-size:13px}.st-err{color:#d32f2f}.st-actions{display:flex;gap:8px;flex-wrap:wrap}.st-dim{opacity:.7;font-size:12px}';
    document.head.appendChild(s);
  }
  function render() {
    css();
    var old = document.getElementById(ID);
    var tag = pendingTag();
    if (!S.open && tag && tag.forced) { openDialog(tag); return; }
    if (!S.open && !tag && !S.notice) { if (old) old.remove(); return; }
    var box = el('div'); box.id = ID;
    if (S.open) box.appendChild(dialog()); else if (tag) box.appendChild(banner(tag)); else box.appendChild(noticeBanner());
    var ae = document.activeElement;
    var fk = ae && ae.getAttribute && old && old.contains(ae) ? ae.getAttribute('data-k') : null;
    var oldList = old && old.querySelector('.st-list'), scroll = oldList ? oldList.scrollTop : 0;
    if (old) old.remove();
    document.body.appendChild(box);
    var newList = box.querySelector('.st-list'); if (newList) newList.scrollTop = scroll;
    if (fk) {
      var i = box.querySelector('[data-k="' + fk + '"]');
      if (i) { i.focus(); try { var n = i.value.length; i.setSelectionRange(n, n); } catch (e) {} }
    }
  }
  function noticeBanner() {
    var b = el('div', 'st-banner');
    b.appendChild(el('span', null, S.notice));
    b.appendChild(button('OK', '', function () { S.notice = ''; render(); }));
    return b;
  }
  function banner(tag) {
    var b = el('div', 'st-banner');
    b.appendChild(el('span', null, 'The tag ' + (tag.ace ? 'in ' + aceLabel(tag.ace.idx, tag.ace.slot) : 'on head ' + (tag.ch + 1)) + ' is not linked to a Spoolman spool.' +
      (tag.old ? ' The printer still has spool #' + tag.old + ' on this head.' : '')));
    b.appendChild(button('Choose spool', 'st-primary', function () { openDialog(tag); }));
    b.appendChild(button('Not now', '', function () { dismiss(tag.uid); render(); }));
    b.appendChild(button('Stop asking', '', function () { lsSet(OFF_KEY, '1'); render(); }));
    return b;
  }
  function dialog() {
    var o = S.open, d = el('div', 'st-dialog');
    d.appendChild(el('div', 'st-title', (o.ace ? 'Tag in ' + aceLabel(o.ace.idx, o.ace.slot) : 'Tag on head ' + (o.ch + 1)) + ' (' + o.uid + ')'));
    var cur = o.ace ? aceSlotInfo(S.ace, o.ace.idx, o.ace.slot) : S.info[o.ch];
    var hadData = o.ace ? aceTagHasData(cur) : tagHasData(cur);
    if (hadData) d.appendChild(el('div', 'st-dim', 'This tag already holds data: ' + (o.ace ? [cur.brand, cur.material].filter(Boolean).join(' ') : [cur.VENDOR, cur.MAIN_TYPE].filter(Boolean).join(' ')) + '. Writing replaces it.'));
    if (o.form) return formView(d, o);
    var search = el('input', 'st-search'); search.type = 'search'; search.placeholder = 'Search spools (vendor, name, material, colour)';
    search.value = o.q; search.disabled = o.busy; search.setAttribute('data-k', 'q');
    search.addEventListener('input', function () { o.q = search.value; render(); });
    d.appendChild(search);
    var list = el('div', 'st-list');
    if (o.spools == null) list.appendChild(el('div', 'st-row', 'Loading spools...'));
    else {
      var shown = filterSpools(o.spools, o.q);
      if (!shown.length) list.appendChild(el('div', 'st-row', 'No spools match (' + o.spools.length + ' in Spoolman). Use New spool to add one.'));
      shown.slice(0, 200).forEach(function (s) {
        var row = el('div', 'st-row' + (o.sel && o.sel.id === s.id ? ' st-sel' : ''));
        var dot = el('span', 'st-dot'); var c = spoolColor(s.filament); if (c) dot.style.background = '#' + c.slice(0, 6);
        row.appendChild(dot); row.appendChild(el('span', null, spoolLabel(s)));
        row.addEventListener('click', function () { if (!o.busy) { o.sel = s; o.confirm = false; o.err = ''; render(); } });
        list.appendChild(row);
      });
    }
    d.appendChild(list);
    var hasData = hadData;
    var acts = el('div', 'st-actions');
    acts.appendChild(button(o.confirm ? 'Yes, overwrite and link' : (hasData ? 'Overwrite tag and link' : 'Write tag and link'), 'st-primary',
      function () { run(true); }, !o.sel || o.busy || o.done));
    acts.appendChild(button('Link only', '', function () { run(false); }, !o.sel || o.busy || o.done));
    acts.appendChild(button('New spool...', '', openForm, o.busy || o.done));
    acts.appendChild(button(o.done ? 'Close' : 'Cancel', '', closeDialog, o.busy));
    d.appendChild(acts);
    if (o.msg) d.appendChild(el('div', 'st-msg', o.msg));
    if (o.err) d.appendChild(el('div', 'st-msg st-err', o.err));
    if (o.note) d.appendChild(el('div', 'st-dim', o.note));
    d.appendChild(el('div', 'st-dim', o.ace ? 'Writing needs the printer idle: multiACE turns the spool to find the tag. Link only keeps the tag as it is.' : 'Writing needs the spool on the head. Link only keeps the tag as it is.'));
    return d;
  }

  function field(o, label, key, opts) {
    opts = opts || {};
    var w = el('label', 'st-field'); w.appendChild(el('span', 'st-dim', label));
    var i = el('input', 'st-input'); i.type = opts.type || 'text'; i.value = o.form[key];
    i.setAttribute('data-k', 'f-' + key); i.disabled = o.busy;
    if (opts.list) i.setAttribute('list', opts.list);
    if (opts.ph) i.placeholder = opts.ph;
    i.addEventListener('input', function () { o.form[key] = i.value; });
    w.appendChild(i); return w;
  }
  function resultRow(o, kind, item, label, colorHex) {
    var row = el('div', 'st-row');
    var dot = el('span', 'st-dot'); var c = hex(colorHex); if (c) dot.style.background = '#' + c.slice(0, 6);
    row.appendChild(dot); row.appendChild(el('span', null, label));
    row.addEventListener('click', function () { if (!o.busy) { o.form.pick = { kind: kind, item: item, label: label }; o.err = ''; render(); } });
    return row;
  }
  function formView(d, o) {
    var f = el('div', 'st-form'), form = o.form, c = o.cat || {};
    if (form.pick) {
      var pr = el('div', 'st-row st-sel');
      pr.appendChild(el('span', null, (form.pick.kind === 'filament' ? 'Your filament: ' : 'SpoolmanDB: ') + form.pick.label));
      f.appendChild(pr);
      f.appendChild(el('div', 'st-dim', 'Creates a new spool of this filament.'));
      d.appendChild(f);
    } else {
      var q = el('input', 'st-search'); q.type = 'search'; q.setAttribute('data-k', 'f-q'); q.disabled = o.busy;
      q.placeholder = 'Search your filaments and SpoolmanDB'; q.value = form.q;
      q.addEventListener('input', function () { form.q = q.value; render(); });
      f.appendChild(q);
      if (c.filaments == null || c.external == null) f.appendChild(el('div', 'st-dim', 'Loading catalogs...'));
      else if (c.extErr) f.appendChild(el('div', 'st-dim', 'SpoolmanDB is not available from this Spoolman (' + c.extErr + '). Your own filaments can still be searched.'));
      if (form.q.trim().length >= 2 && c.filaments) {
        var r = catalogSearch(c.filaments, c.external, form.q, 30);
        var list = el('div', 'st-list');
        if (r.mine.length) list.appendChild(el('div', 'st-group', 'In your Spoolman'));
        r.mine.forEach(function (x) { list.appendChild(resultRow(o, 'filament', x, filamentLabel(x), x.color_hex)); });
        if (r.db.length) list.appendChild(el('div', 'st-group', 'SpoolmanDB'));
        r.db.forEach(function (x) { list.appendChild(resultRow(o, 'external', x, externalLabel(x), x.color_hex)); });
        if (!r.mine.length && !r.db.length) list.appendChild(el('div', 'st-row', 'Nothing found. Enter it by hand below.'));
        f.appendChild(list);
      }
      var vl = el('datalist'); vl.id = 'st-vendors';
      (o.vendors || []).forEach(function (v) { var op = el('option'); op.value = v.name; vl.appendChild(op); });
      var ml = el('datalist'); ml.id = 'st-materials';
      ['PLA', 'PETG', 'ABS', 'ASA', 'TPU', 'PC', 'PA', 'PVA'].forEach(function (m) { var op = el('option'); op.value = m; ml.appendChild(op); });
      f.appendChild(vl); f.appendChild(ml);
      f.appendChild(el('div', 'st-dim', 'Or enter it by hand. An existing vendor and filament with the same names are reused.'));
      f.appendChild(field(o, 'Vendor', 'vendor', { list: 'st-vendors' }));
      f.appendChild(field(o, 'Filament name (optional)', 'name', { ph: 'Matte Black' }));
      f.appendChild(field(o, 'Material', 'material', { list: 'st-materials', ph: 'PLA' }));
      f.appendChild(field(o, 'Colour', 'color', { type: 'color' }));
      f.appendChild(field(o, 'Nozzle temperature, C (optional)', 'temp', { type: 'number' }));
      f.appendChild(field(o, 'Bed temperature, C (optional)', 'bed', { type: 'number' }));
      f.appendChild(field(o, 'Filament weight, g', 'weight', { type: 'number' }));
      d.appendChild(f);
    }
    var acts = el('div', 'st-actions');
    acts.appendChild(button('Create spool', 'st-primary', createSpool, o.busy));
    if (form.pick) acts.appendChild(button('Choose another', '', function () { form.pick = null; render(); }, o.busy));
    acts.appendChild(button('Back', '', function () { o.form = null; o.err = ''; o.msg = ''; render(); }, o.busy));
    d.appendChild(acts);
    if (o.msg) d.appendChild(el('div', 'st-msg', o.msg));
    if (o.err) d.appendChild(el('div', 'st-msg st-err', o.err));
    return d;
  }

  function start() { connect(); }
  if (document.body) start(); else document.addEventListener('DOMContentLoaded', start);
})();
