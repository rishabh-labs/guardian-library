/* Manager views bridge: gives the page the window.claude calls it was written
   for on claude.ai (spec Appendix C), backed by the Guardian Library.

   On the portal (python app.py) the data lives in the library's database and
   Claude runs through Claude Code on this PC. In the published copy
   (window.GL_STATIC, set by export_static.py) the page reads a snapshot,
   data.json, and changes nothing. Paths are relative so the same file works
   at /views/ on the portal and /guardian-library/views/ on GitHub Pages. */
(() => {
  'use strict';
  const STATIC = !!window.GL_STATIC;
  if (STATIC) {
    window.claudeStatic = true;
    document.documentElement.classList.add('static');
  }

  async function api(path, opts) {
    let r;
    try { r = await fetch(path, opts); }
    catch (e) {
      if (e && e.name === 'AbortError') throw { code: 'cancelled' };
      throw { code: 'offline' };
    }
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw Object.assign({ code: 'unavailable', message: r.statusText }, j.error || {});
    return j;
  }
  const clone = v => v === undefined ? undefined : JSON.parse(JSON.stringify(v));
  const enc = encodeURIComponent;

  const status = STATIC
    ? Promise.resolve({ apiKey: false, transcripts: false, static: true })
    : api('api/status').catch(() => ({ apiKey: false, transcripts: false, offline: true }));

  /* ---- database ---- */
  let snapshot = null;
  const loadSnapshot = () => snapshot || (snapshot = api('data.json').then(j => j.collections || {}));
  const cols = {};
  const colState = c => cols[c] || (cols[c] = { rev: -1, docs: {}, subs: new Set(), timer: null, inflight: null });
  const colSnap = c => {
    const docs = Object.entries(colState(c).docs).map(([id, d]) => ({ id, exists: true, data: () => clone(d) }));
    return { docs, size: docs.length, empty: !docs.length, metadata: { fromCache: false, hasPendingWrites: false } };
  };
  const docSnap = (c, id) => {
    const d = colState(c).docs[id];
    return { id, exists: d !== undefined, data: () => clone(d), metadata: { fromCache: false, hasPendingWrites: false } };
  };
  function emit(c, only) {
    for (const s of (only ? [only] : colState(c).subs)) {
      try { s.next(s.id === undefined ? colSnap(c) : docSnap(c, s.id)); } catch (e) { console.error(e); }
    }
  }
  async function refresh(c, force) {
    const st = colState(c);
    if (!st.subs.size) return;
    if (st.inflight) {
      if (!force) return st.inflight;
      await st.inflight.catch(() => {});
    }
    const got = STATIC
      ? loadSnapshot().then(all => ({ rev: 1, docs: all[c] || {}, unchanged: st.rev === 1 }))
      : api(`api/db/${enc(c)}?rev=${st.rev}`);
    st.inflight = got.then(j => {
      st.inflight = null;
      if (!j.unchanged && j.rev !== undefined) { st.rev = j.rev; st.docs = j.docs || {}; emit(c); }
    }, e => {
      st.inflight = null;
      st.subs.forEach(s => { if (s.err) try { s.err(e); } catch (x) {} });
    });
    return st.inflight;
  }
  function subscribe(c, sub) {
    const st = colState(c);
    st.subs.add(sub);
    if (st.rev >= 0) setTimeout(() => { if (st.subs.has(sub)) emit(c, sub); }, 0);
    refresh(c);
    // The published copy never changes under the reader, so it is read once.
    if (!st.timer && !STATIC) st.timer = setInterval(() => refresh(c), 3000);
    return () => {
      st.subs.delete(sub);
      if (!st.subs.size && st.timer) { clearInterval(st.timer); st.timer = null; }
    };
  }
  async function write(c, id, op, data) {
    if (STATIC) throw { code: 'read_only' };
    if (op === 'delete') await api(`api/db/${enc(c)}/${enc(id)}`, { method: 'DELETE' });
    else await api(`api/db/${enc(c)}/${enc(id)}`, {
      method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ op, data: clone(data) || {} })
    });
    await refresh(c, true);
  }
  function docRef(c, id) {
    return {
      id,
      get: async () => {
        if (STATIC) { const all = await loadSnapshot(); const d = (all[c] || {})[id]; return { id, exists: d !== undefined, data: () => clone(d) }; }
        const j = await api(`api/db/${enc(c)}/${enc(id)}`);
        return { id, exists: !!j.exists, data: () => clone(j.data) };
      },
      set: d => write(c, id, 'set', d),
      update: d => write(c, id, 'update', d),
      delete: () => write(c, id, 'delete'),
      onSnapshot: (next, err) => subscribe(c, { id, next, err })
    };
  }
  const db = {
    collection: c => ({ doc: id => docRef(c, id), onSnapshot: (next, err) => subscribe(c, { next, err }) }),
    doc: path => { const [c, id] = String(path).split('/'); return docRef(c, id); }
  };

  /* ---- Claude ---- */
  const toB64 = b => new Promise((res, rej) => {
    const r = new FileReader();
    r.onload = () => res(String(r.result).split(',')[1] || '');
    r.onerror = () => rej({ code: 'invalid_request', message: 'An image couldn’t be read.' });
    r.readAsDataURL(b);
  });
  function parseJson(text) {
    let t = String(text || '').trim().replace(/^```(?:json)?\s*/i, '').replace(/```\s*$/, '').trim();
    try { return JSON.parse(t); } catch (e) {}
    const a = t.indexOf('{'), b = t.lastIndexOf('}');
    if (a >= 0 && b > a) { try { return JSON.parse(t.slice(a, b + 1)); } catch (e) {} }
    return undefined;
  }
  async function call(input, options, asJson) {
    options = options || {};
    const signal = options.signal;
    if (signal && signal.aborted) throw { code: 'cancelled' };
    const st = await status;
    if (!st.apiKey) throw { code: 'no_api_key' };
    let images = [];
    if (options.images) {
      const list = options.images instanceof Blob ? [options.images] : Array.from(options.images);
      images = await Promise.all(list.map(async b => ({ media_type: b.type || 'image/jpeg', data: await toB64(b) })));
    }
    const j = await api('api/claude', {
      method: 'POST', headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ input, images, modelTier: options.modelTier || '' }), signal
    });
    if (signal && signal.aborted) throw { code: 'cancelled', text: j.text };
    if (asJson) {
      const v = parseJson(j.text);
      if (v === undefined) throw { code: 'invalid_json', text: j.text };
      return v;
    }
    if (typeof options.onText === 'function') { try { options.onText({ text: j.text, delta: j.text }); } catch (e) {} }
    return { text: j.text, truncated: !!j.truncated };
  }
  const sample = Object.assign((input, options) => call(input, options, false), {
    json: (input, options) => call(input, options, true),
    limits: async () => ({ maxInputBytes: 2500000, modelTiers: ['quick', 'default'], images: { maxCount: 8, maxBytes: 5 * 1024 * 1024, mediaTypes: ['image/jpeg', 'image/png', 'image/webp', 'image/gif'] } })
  });

  window.claude = {
    // No Claude in the published copy: the page then shows its read-only notice.
    use: async name => { await status; return name === 'db' ? db : (name === 'sample' && !STATIC) ? sample : null; }
  };
  if (STATIC) return;
  window.claudeLocal = {
    status: null,
    ready: status.then(s => { window.claudeLocal.status = s; return s; }),
    transcript: id => api('api/transcript?v=' + enc(id)),
    fetchFile: async url => {
      let r;
      try { r = await fetch('api/fetch?url=' + enc(url)); }
      catch (e) { throw { code: 'offline' }; }
      if (!r.ok) { const j = await r.json().catch(() => ({})); throw Object.assign({ code: 'fetch_failed' }, j.error || {}); }
      return r.blob();
    }
  };
})();
