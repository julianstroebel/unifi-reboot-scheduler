'use strict';

/* =================================================================== helpers */
const $ = (sel, el = document) => el.querySelector(sel);
const $$ = (sel, el = document) => [...el.querySelectorAll(sel)];
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) =>
  ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

async function api(method, path, body) {
  const opts = { method, headers: { 'X-Requested-With': 'fetch' } };
  if (body !== undefined) {
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(body);
  }
  const r = await fetch(path, opts);
  if (r.status === 401 && path !== '/api/login') {
    location.href = '/login';
    throw new Error('Nicht angemeldet');
  }
  const data = (r.headers.get('content-type') || '').includes('json') ? await r.json() : null;
  if (!r.ok) {
    let msg = data && data.detail;
    if (Array.isArray(msg)) msg = msg.map((d) => `${(d.loc || []).slice(1).join('.')}: ${d.msg}`).join('; ');
    const err = new Error(msg || `HTTP ${r.status}`);
    err.status = r.status;
    throw err;
  }
  return data;
}

function toast(msg, kind = '') {
  const el = document.createElement('div');
  el.className = `toast ${kind}`;
  el.textContent = msg;
  $('#toasts').append(el);
  setTimeout(() => el.remove(), kind === 'err' ? 6000 : 3500);
}

const fmtDate = (iso) => iso ? new Date(iso).toLocaleString('de-DE', { dateStyle: 'medium', timeStyle: 'short' }) : '–';
function fmtRel(iso) {
  if (!iso) return '';
  const diff = (new Date(iso) - Date.now()) / 1000;
  const abs = Math.abs(diff);
  const rtf = new Intl.RelativeTimeFormat('de', { numeric: 'auto' });
  if (abs < 60) return rtf.format(Math.round(diff), 'second');
  if (abs < 3600) return rtf.format(Math.round(diff / 60), 'minute');
  if (abs < 86400 * 2) return rtf.format(Math.round(diff / 3600), 'hour');
  return rtf.format(Math.round(diff / 86400), 'day');
}
function fmtDuration(start, end) {
  if (!start) return '–';
  const s = Math.max(0, Math.round(((end ? new Date(end) : new Date()) - new Date(start)) / 1000));
  if (s < 60) return `${s} s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m} min ${s % 60} s`;
  return `${Math.floor(m / 60)} h ${m % 60} min`;
}

const RUN_STATUS = {
  running: ['läuft', 'info run'],
  success: ['erfolgreich', 'ok'],
  partial: ['mit Fehlern', 'warn'],
  failed: ['fehlgeschlagen', 'err'],
  cancelled: ['abgebrochen', 'warn'],
  aborted: ['unterbrochen', 'err'],
};
const runBadge = (s) => {
  const [label, cls] = RUN_STATUS[s] || [s, ''];
  return `<span class="badge ${cls}">${esc(label)}</span>`;
};
const DEV_STATE = {
  ONLINE: ['online', 'ok'], OFFLINE: ['offline', 'err'], UPDATING: ['Update', 'info'],
  GETTING_READY: ['startet', 'info'], ADOPTING: ['Adoption', 'info'], PENDING_ADOPTION: ['nicht adoptiert', 'warn'],
  CONNECTION_INTERRUPTED: ['Verbindung unterbrochen', 'warn'], ISOLATED: ['isoliert', 'warn'], DELETING: ['wird entfernt', 'warn'],
};
const devBadge = (s) => {
  const [label, cls] = DEV_STATE[s] || [s || 'unbekannt', 'warn'];
  return `<span class="badge ${cls}">${esc(label)}</span>`;
};

const WEEKDAYS = ['Mo', 'Di', 'Mi', 'Do', 'Fr', 'Sa', 'So'];
function describeSchedule(s) {
  if (!s) return '–';
  switch (s.type) {
    case 'daily': return `Täglich um ${s.time}`;
    case 'weekly': {
      const days = (s.days || []).slice().sort();
      const label = days.length === 7 ? 'Täglich' : days.join() === '0,1,2,3,4' ? 'Mo–Fr' :
        days.join() === '5,6' ? 'Sa+So' : days.map((d) => WEEKDAYS[d]).join(', ');
      return `${label} um ${s.time}`;
    }
    case 'monthly': return `Monatlich am ${s.day === 'last' ? 'letzten Tag' : `${s.day}.`} um ${s.time}`;
    case 'once': return `Einmalig am ${fmtDate(s.datetime)}`;
    case 'cron': return `Cron: ${s.expr}`;
    case 'manual': return 'Nur manuell';
    default: return '?';
  }
}

const devKey = (d) => `${d.console_id}|${d.site_id}|${d.device_id}`;

/* =================================================================== shared state */
const store = { inventory: null, invPromise: null };

async function loadInventory(refresh = false) {
  if (store.inventory && !refresh) return store.inventory;
  if (!store.invPromise || refresh) {
    store.invPromise = api('GET', `/api/devices${refresh ? '?refresh=1' : ''}`)
      .then((d) => (store.inventory = d))
      .finally(() => { store.invPromise = null; });
  }
  return store.invPromise;
}
function flatDevices(inv) {
  const out = [];
  for (const c of inv || []) {
    for (const s of c.sites) {
      for (const d of s.devices) {
        out.push({ ...d, console_id: c.console_id, console_name: c.console_name,
          site_id: s.site_id, site_ref: s.site_ref, site_name: s.site_name });
      }
    }
  }
  return out;
}

/* =================================================================== modal */
function openModal({ title, body, foot = '', wide = false, onClose }) {
  const bg = document.createElement('div');
  bg.className = 'modal-bg';
  bg.innerHTML = `
    <div class="modal ${wide ? 'wide' : ''}" role="dialog" aria-modal="true">
      <div class="modal-head"><h2>${title}</h2><button class="ghost icon" data-close aria-label="Schließen">✕</button></div>
      <div class="modal-body">${body}</div>
      ${foot ? `<div class="modal-foot">${foot}</div>` : ''}
    </div>`;
  let closed = false;
  const close = () => {
    if (closed) return;
    closed = true;
    bg.remove();
    document.removeEventListener('keydown', onKey);
    onClose && onClose();
  };
  const onKey = (e) => { if (e.key === 'Escape') close(); };
  bg.addEventListener('mousedown', (e) => { if (e.target === bg) close(); });
  bg.addEventListener('click', (e) => { if (e.target.closest('[data-close]')) close(); });
  document.addEventListener('keydown', onKey);
  document.body.append(bg);
  return { el: bg, close, isClosed: () => closed };
}

function confirmDialog(text, { ok = 'OK', danger = false, title = 'Bitte bestätigen' } = {}) {
  return new Promise((resolve) => {
    let result = false;
    const m = openModal({
      title: esc(title),
      body: `<p style="margin:0">${text}</p>`,
      foot: `<button data-close>Abbrechen</button><button class="${danger ? 'primary danger-bg' : 'primary'}" data-ok>${esc(ok)}</button>`,
      onClose: () => resolve(result),
    });
    const okBtn = $('[data-ok]', m.el);
    if (danger) okBtn.style.cssText = 'background:var(--err);border-color:var(--err)';
    okBtn.focus();
    okBtn.addEventListener('click', () => { result = true; m.close(); });
  });
}

function bindActions(root, handlers) {
  root.onclick = (e) => {
    const el = e.target.closest('[data-act]');
    if (!el || !root.contains(el)) return;
    const fn = handlers[el.dataset.act];
    if (fn) { e.preventDefault(); fn(el.dataset, el, e); }
  };
}

/* =================================================================== router */
const view = $('#view');
let pollTimer = null;
function setPoll(fn, ms) {
  clearInterval(pollTimer);
  pollTimer = fn ? setInterval(fn, ms) : null;
}

const routes = { dashboard: viewDashboard, jobs: viewJobs, devices: viewDevices,
  consoles: viewConsoles, history: viewHistory, settings: viewSettings };

async function render() {
  const route = (location.hash.replace(/^#\/?/, '') || 'dashboard').split('?')[0];
  const fn = routes[route] || viewDashboard;
  $$('.nav a').forEach((a) => a.classList.toggle('active', a.dataset.route === (routes[route] ? route : 'dashboard')));
  setPoll(null);
  view.onclick = null;
  try {
    await fn();
  } catch (e) {
    view.innerHTML = `<div class="alert err">${esc(e.message)}</div>`;
  }
}
window.addEventListener('hashchange', render);

$('#logout').addEventListener('click', async () => {
  await api('POST', '/api/logout').catch(() => {});
  location.href = '/login';
});

/* =================================================================== dashboard */
async function viewDashboard() {
  view.innerHTML = `
    <div class="page-head"><div><h1>Übersicht</h1><p>Geplante Neustarts und Firmware-Updates deiner UniFi-Geräte</p></div>
      <div class="row"><a class="btn primary" href="#/jobs" data-act="newjob">+ Neuer Zeitplan</a></div></div>
    <div class="stats" id="stats"></div>
    <div class="grid-2">
      <div class="card"><div class="card-head"><h2>Anstehende Läufe</h2><a href="#/jobs" class="small">Alle Zeitpläne →</a></div><div id="upcoming"></div></div>
      <div class="card"><div class="card-head"><h2>Letzte Läufe</h2><a href="#/history" class="small">Verlauf →</a></div><div id="recent"></div></div>
    </div>`;
  bindActions(view, {
    newjob: () => { location.hash = '#/jobs?new'; },
    run: (d) => openRunModal(+d.id),
  });

  const draw = async () => {
    const [jobs, runs, consoles] = await Promise.all([
      api('GET', '/api/jobs'), api('GET', '/api/runs?limit=8'), api('GET', '/api/consoles')]);
    const active = jobs.filter((j) => j.enabled);
    const next = jobs.filter((j) => j.next_run).sort((a, b) => a.next_run.localeCompare(b.next_run));
    const running = runs.filter((r) => r.status === 'running').length;
    const inv = store.inventory;
    const devs = inv ? flatDevices(inv) : null;
    $('#stats').innerHTML = `
      <div class="card stat"><div class="label">Konsolen</div><div class="value">${consoles.length}</div></div>
      <div class="card stat"><div class="label">Geräte online</div><div class="value">${devs ? `${devs.filter((d) => d.state === 'ONLINE').length}<span class="muted" style="font-size:16px"> / ${devs.length}</span>` : '…'}</div></div>
      <div class="card stat"><div class="label">Aktive Zeitpläne</div><div class="value">${active.length}<span class="muted" style="font-size:16px"> / ${jobs.length}</span></div></div>
      <div class="card stat"><div class="label">Nächster Lauf</div><div class="value" style="font-size:17px;margin-top:8px">${next[0] ? `${esc(fmtDate(next[0].next_run))}<div class="small muted">${esc(next[0].name)}</div>` : '–'}</div></div>
      ${devs && devs.some((d) => d.update_available) ? `<a class="card stat" href="#/devices" style="color:inherit"><div class="label">Updates verfügbar</div><div class="value" style="color:var(--accent)">⬆ ${devs.filter((d) => d.update_available).length}</div></a>` : ''}
      ${running ? `<div class="card stat"><div class="label">Laufende Ketten</div><div class="value">${running}</div></div>` : ''}`;
    $('#upcoming').innerHTML = next.length ? `<table><tbody>${next.slice(0, 6).map((j) => `
      <tr><td><b>${esc(j.name)}</b> ${kindBadge(j.kind)}<div class="small muted">${esc(describeSchedule(j.schedule))}</div></td>
      <td class="actions"><div>${esc(fmtDate(j.next_run))}</div><div class="small muted">${esc(fmtRel(j.next_run))}</div></td></tr>`).join('')}</tbody></table>`
      : `<div class="empty">${consoles.length ? 'Keine geplanten Neustarts.' : 'Füge zuerst unter „Konsolen“ eine UniFi-Konsole hinzu.'}</div>`;
    $('#recent').innerHTML = runs.length ? `<table><tbody>${runs.map((r) => `
      <tr style="cursor:pointer" data-act="run" data-id="${r.id}"><td><b>${esc(r.job_name)}</b><div class="small muted">${esc(fmtDate(r.started_at))} · ${r.trigger === 'manual' ? 'manuell' : 'Zeitplan'}</div></td>
      <td class="actions">${runBadge(r.status)}</td></tr>`).join('')}</tbody></table>`
      : '<div class="empty">Noch keine Läufe.</div>';
  };
  await draw();
  if (!store.inventory) loadInventory().then(() => { if ($('#stats')) draw().catch(() => {}); }).catch(() => {});
  setPoll(() => draw().catch(() => {}), 5000);
}

/* =================================================================== consoles */
async function viewConsoles() {
  view.innerHTML = `
    <div class="page-head"><div><h1>Konsolen</h1><p>UniFi-Konsolen (UDM, UCG, Cloud Key, UX, selbst gehostete Network App) per API-Key</p></div>
      <button class="primary" data-act="add">+ Konsole hinzufügen</button></div>
    <div class="card"><div class="table-wrap" id="list"><div class="empty">Lade…</div></div></div>`;

  const draw = async (refresh = false) => {
    const consoles = await api('GET', '/api/consoles');
    if (!consoles.length) {
      $('#list').innerHTML = `<div class="empty">Noch keine Konsole eingerichtet.<br><br><button class="primary" data-act="add">+ Konsole hinzufügen</button></div>`;
      return;
    }
    const inv = await loadInventory(refresh).catch(() => null);
    const byId = Object.fromEntries((inv || []).map((c) => [c.console_id, c]));
    $('#list').innerHTML = `<table><thead><tr><th>Name</th><th>URL</th><th>API-Key</th><th>Status</th><th></th></tr></thead><tbody>
      ${consoles.map((c) => {
        const i = byId[c.id];
        let status = '<span class="muted">…</span>';
        if (c.key_error) status = `<span class="badge err" title="${esc(c.key_error)}">Key ungültig</span>`;
        else if (i && i.error) status = `<span class="badge err" title="${esc(i.error)}">Fehler</span><div class="small muted">${esc(i.error)}</div>`;
        else if (i) {
          const n = i.sites.reduce((a, s) => a + s.devices.length, 0);
          status = `<span class="badge ok">verbunden</span> <span class="small muted">${i.sites.length} Site(s), ${n} Geräte</span>`;
        }
        return `<tr><td><b>${esc(c.name)}</b></td><td class="mono">${esc(c.url)}${c.verify_ssl ? '' : ' <span class="badge plain" title="SSL-Zertifikat wird nicht geprüft">ohne SSL-Prüfung</span>'}</td>
          <td class="mono">${esc(c.key_hint || '–')}</td><td>${status}</td>
          <td class="actions"><button class="sm" data-act="test" data-id="${c.id}">Testen</button>
          <button class="sm" data-act="edit" data-id="${c.id}">Bearbeiten</button>
          <button class="sm danger" data-act="del" data-id="${c.id}">Löschen</button></td></tr>`;
      }).join('')}</tbody></table>`;
    view._consoles = consoles;
  };

  bindActions(view, {
    add: () => openConsoleEditor(null, () => draw(true)),
    edit: (d) => openConsoleEditor(view._consoles.find((c) => c.id === +d.id), () => draw(true)),
    test: async (d, el) => {
      const c = view._consoles.find((x) => x.id === +d.id);
      el.disabled = true;
      try {
        const r = await api('POST', '/api/consoles/test', { url: c.url, api_key: '', verify_ssl: c.verify_ssl, console_id: c.id });
        toast(`${c.name}: OK – Network ${r.version || '?'}, ${r.sites} Site(s), ${r.devices} Geräte`);
      } catch (e) { toast(`${c.name}: ${e.message}`, 'err'); } finally { el.disabled = false; }
    },
    del: async (d) => {
      const c = view._consoles.find((x) => x.id === +d.id);
      const jobs = await api('GET', '/api/jobs');
      const used = jobs.filter((j) => j.steps.some((s) => s.devices.some((x) => x.console_id === c.id)));
      const extra = used.length ? `<br><br><b>Achtung:</b> Geräte dieser Konsole werden in ${used.length} Zeitplan/Zeitplänen verwendet (${used.map((j) => esc(j.name)).join(', ')}). Diese Schritte schlagen danach fehl.` : '';
      if (!await confirmDialog(`Konsole <b>${esc(c.name)}</b> wirklich löschen?${extra}`, { ok: 'Löschen', danger: true })) return;
      await api('DELETE', `/api/consoles/${c.id}`);
      store.inventory = null;
      toast('Konsole gelöscht');
      draw(true);
    },
  });
  await draw();
}

function openConsoleEditor(c, onSaved) {
  const isNew = !c;
  const m = openModal({
    title: isNew ? 'Konsole hinzufügen' : 'Konsole bearbeiten',
    body: `
      <form id="cf" class="stack" autocomplete="off">
        <label class="field"><span>Name</span><input type="text" name="name" required maxlength="100" placeholder="z. B. Zuhause UDM Pro" value="${esc(c?.name)}"></label>
        <label class="field"><span>URL der Konsole</span><input type="text" name="url" required placeholder="https://192.168.1.1" value="${esc(c?.url)}">
          <small>IP oder Hostname der Konsole. Bei selbst gehosteter Network App inkl. Port, z. B. https://10.0.0.5:8443</small></label>
        <label class="field"><span>API-Key</span><input type="password" name="api_key" ${isNew ? 'required' : ''} placeholder="${isNew ? '' : 'leer lassen = unverändert'}" autocomplete="new-password">
          <small>Erstellen unter <i>UniFi Network → Einstellungen → Control Plane → Integrationen → API-Key erstellen</i>. Der Key wird verschlüsselt gespeichert.</small></label>
        <label class="check"><input type="checkbox" name="verify_ssl" ${c?.verify_ssl ? 'checked' : ''}> SSL-Zertifikat prüfen <span class="muted small">(aus lassen bei selbstsigniertem Zertifikat)</span></label>
        <div id="cmsg"></div>
      </form>`,
    foot: `<button data-act="test" type="button" class="ghost" style="margin-right:auto">Verbindung testen</button>
           <button data-close type="button">Abbrechen</button>
           <button class="primary" data-act="save" type="button">Speichern</button>`,
  });
  const f = $('#cf', m.el);
  const msg = $('#cmsg', m.el);
  const values = () => ({ name: f.name.value.trim(), url: f.url.value.trim(), api_key: f.api_key.value.trim(), verify_ssl: f.verify_ssl.checked });
  const setMsg = (html, cls) => { msg.innerHTML = html ? `<div class="alert ${cls}">${html}</div>` : ''; };

  const save = async (force = false) => {
    if (!f.reportValidity()) return;
    setMsg('Verbinde und speichere…', 'info');
    try {
      await api(isNew ? 'POST' : 'PUT', `/api/consoles${isNew ? '' : `/${c.id}`}${force ? '?force=1' : ''}`, values());
      store.inventory = null;
      m.close();
      toast(isNew ? 'Konsole hinzugefügt' : 'Konsole gespeichert');
      onSaved && onSaved();
    } catch (e) {
      setMsg(`${esc(e.message)}<div style="margin-top:8px"><button type="button" class="sm" data-act="force">Trotzdem speichern</button></div>`, 'err');
    }
  };
  bindActions(m.el.querySelector('.modal'), {
    save: () => save(false),
    force: () => save(true),
    test: async (_d, el) => {
      const v = values();
      if (!v.url) { f.url.reportValidity(); return; }
      el.disabled = true;
      setMsg('Teste Verbindung…', 'info');
      try {
        const r = await api('POST', '/api/consoles/test', { url: v.url, api_key: v.api_key, verify_ssl: v.verify_ssl, console_id: c?.id ?? null });
        setMsg(`✓ Verbindung OK – UniFi Network ${esc(r.version || '?')}, ${r.sites} Site(s), ${r.devices} Geräte`, 'ok');
      } catch (e) { setMsg(esc(e.message), 'err'); } finally { el.disabled = false; }
    },
  });
  f.addEventListener('submit', (e) => { e.preventDefault(); save(false); });
  f.name.focus();
}

/* =================================================================== devices */
async function viewDevices() {
  view.innerHTML = `
    <div class="page-head"><div><h1>Geräte</h1><p>Alle Geräte aller Konsolen – einzeln sofort neu starten oder aktualisieren</p></div>
      <div class="row"><label class="check small"><input type="checkbox" id="onlyupd"> nur mit Update</label>
        <input type="text" id="q" placeholder="Suchen…" style="width:220px"><button data-act="refresh">↻ Aktualisieren</button></div></div>
    <div id="errs"></div>
    <div id="list"><div class="card"><div class="empty">Lade Geräte…</div></div></div>`;

  let inv = [];
  const draw = () => {
    const q = $('#q').value.trim().toLowerCase();
    const onlyUpd = $('#onlyupd').checked;
    $('#errs').innerHTML = inv.filter((c) => c.error).map((c) => `<div class="alert err" style="margin-bottom:12px"><b>${esc(c.console_name)}:</b> ${esc(c.error)}</div>`).join('');
    if (!inv.length) {
      $('#list').innerHTML = `<div class="card"><div class="empty">Keine Konsolen eingerichtet. <a href="#/consoles">Konsole hinzufügen →</a></div></div>`;
      return;
    }
    const blocks = [];
    for (const c of inv) {
      for (const s of c.sites) {
        const devs = s.devices.filter((d) => (!q || [d.name, d.model, d.ip, d.mac].some((x) => (x || '').toLowerCase().includes(q)))
          && (!onlyUpd || d.update_available));
        if (!devs.length) continue;
        blocks.push(`<div class="card"><div class="card-head"><h2>${esc(c.console_name)} <span class="muted" style="font-weight:500">· ${esc(s.site_name)}</span></h2><span class="small muted">${devs.length} Geräte</span></div>
          <div class="table-wrap"><table><thead><tr><th>Name</th><th>Modell</th><th>IP</th><th>MAC</th><th>Firmware</th><th>Status</th><th></th></tr></thead><tbody>
          ${devs.map((d) => `<tr><td><b>${esc(d.name)}</b></td><td>${esc(d.model)}</td><td class="mono">${esc(d.ip)}</td><td class="mono">${esc(d.mac)}</td>
            <td>${fwCell(d)}</td><td>${devBadge(d.state)}</td>
            <td class="actions">${d.update_available ? `<button class="sm" data-act="update" data-key="${esc(`${c.console_id}|${s.site_id}|${d.device_id}`)}">⬆ Update</button> ` : ''}<button class="sm" data-act="reboot" data-key="${esc(`${c.console_id}|${s.site_id}|${d.device_id}`)}">⟳ Neustart</button></td></tr>`).join('')}
          </tbody></table></div></div>`);
      }
    }
    $('#list').innerHTML = blocks.length ? `<div class="stack">${blocks.join('')}</div>` : `<div class="card"><div class="empty">Keine Geräte gefunden.</div></div>`;
  };
  const load = async (refresh) => {
    inv = await loadInventory(refresh);
    draw();
  };
  $('#q').addEventListener('input', draw);
  $('#onlyupd').addEventListener('change', draw);
  bindActions(view, {
    refresh: async (_d, el) => { el.disabled = true; try { await load(true); } finally { el.disabled = false; } },
    update: async (d) => {
      const dev = flatDevices(inv).find((x) => devKey(x) === d.key);
      if (!dev) return;
      const to = dev.update_to ? ` auf <b>${esc(dev.update_to)}</b>` : '';
      if (!await confirmDialog(`Firmware von <b>${esc(dev.name)}</b> (${esc(dev.model)}) jetzt von ${esc(dev.firmware || '?')}${to} aktualisieren? Das Gerät startet dabei neu.`, { ok: 'Jetzt aktualisieren', danger: true })) return;
      try {
        const r = await api('POST', '/api/devices/update', { device: pickRef(dev), wait_online: true });
        store.inventory = null;
        openRunModal(r.run_id);
      } catch (e) { toast(e.message, 'err'); }
    },
    reboot: async (d) => {
      const dev = flatDevices(inv).find((x) => devKey(x) === d.key);
      if (!dev) return;
      if (!await confirmDialog(`<b>${esc(dev.name)}</b> (${esc(dev.model)}, ${esc(dev.ip || dev.mac)}) jetzt neu starten?`, { ok: 'Jetzt neu starten', danger: true })) return;
      try {
        const r = await api('POST', '/api/devices/reboot', { device: pickRef(dev), wait_online: true });
        openRunModal(r.run_id);
      } catch (e) { toast(e.message, 'err'); }
    },
  });
  await load(false);
}

function fwCell(d) {
  const ver = `<span class="mono">${esc(d.firmware || '–')}</span>`;
  if (!d.update_available) return ver;
  return `${ver} <span class="badge info" title="Update verfügbar">⬆ ${esc(d.update_to || 'Update')}</span>`;
}

const fwChip = (d) => (d.update_available
  ? `<span class="badge info" title="Update verfügbar">⬆ ${esc(d.update_to || 'Update')}</span>`
  : d.update_available === false ? '<span class="badge plain" title="Firmware aktuell">aktuell</span>' : '');

const kindBadge = (kind) => (kind === 'update'
  ? '<span class="badge info plain">⬆ Update</span>'
  : '<span class="badge plain">⟳ Neustart</span>');

const pickRef = (d) => ({ console_id: d.console_id, site_id: d.site_id, site_ref: d.site_ref || '', device_id: d.device_id,
  name: d.name || '', mac: d.mac || '', model: d.model || '' });

/* =================================================================== jobs */
async function viewJobs() {
  view.innerHTML = `
    <div class="page-head"><div><h1>Zeitpläne</h1><p>Zeitgesteuerte Neustart- und Update-Ketten: Schritte laufen nacheinander, Geräte innerhalb eines Schritts gleichzeitig</p></div>
      <button class="primary" data-act="add">+ Neuer Zeitplan</button></div>
    <div class="card"><div class="table-wrap" id="list"><div class="empty">Lade…</div></div></div>`;

  let jobs = [];
  const draw = async () => {
    jobs = await api('GET', '/api/jobs');
    if (!jobs.length) {
      $('#list').innerHTML = `<div class="empty">Noch keine Zeitpläne.<br><br><button class="primary" data-act="add">+ Neuer Zeitplan</button></div>`;
      return;
    }
    $('#list').innerHTML = `<table><thead><tr><th style="width:50px">Aktiv</th><th>Name</th><th>Kette</th><th>Nächster Lauf</th><th>Letzter Lauf</th><th></th></tr></thead><tbody>
      ${jobs.map((j) => {
        const devCount = j.steps.reduce((a, s) => a + s.devices.length, 0);
        const chain = j.steps.map((s) => s.devices.map((d) => esc(d.name)).join(' + ') || '–').join(' <span class="muted">→</span> ');
        const last = j.running_run_id
          ? `<a href="#" data-act="run" data-id="${j.running_run_id}"><span class="badge info run">läuft</span></a>`
          : j.last_run ? `<a href="#" data-act="run" data-id="${j.last_run.id}">${runBadge(j.last_run.status)}</a><div class="small muted">${esc(fmtDate(j.last_run.started_at))}</div>` : '<span class="muted">–</span>';
        return `<tr>
          <td><label class="switch"><input type="checkbox" data-toggle="${j.id}" ${j.enabled ? 'checked' : ''}><span class="slider"></span></label></td>
          <td><b>${esc(j.name)}</b> ${kindBadge(j.kind)}<div class="small muted">${esc(describeSchedule(j.schedule))}</div></td>
          <td><div class="small">${chain}</div><div class="small muted">${j.steps.length} Schritt(e), ${devCount} Gerät(e)</div></td>
          <td>${j.next_run ? `${esc(fmtDate(j.next_run))}<div class="small muted">${esc(fmtRel(j.next_run))}</div>` : `<span class="muted">${j.enabled ? '–' : 'deaktiviert'}</span>`}</td>
          <td>${last}</td>
          <td class="actions">
            <button class="sm" data-act="runnow" data-id="${j.id}" ${j.running_run_id ? 'disabled' : ''}>▶ Jetzt</button>
            <button class="sm" data-act="edit" data-id="${j.id}">Bearbeiten</button>
            <button class="sm ghost" data-act="dup" data-id="${j.id}" title="Duplizieren">⧉</button>
            <button class="sm danger" data-act="del" data-id="${j.id}">Löschen</button></td></tr>`;
      }).join('')}</tbody></table>`;
  };

  bindActions(view, {
    add: () => openJobEditor(null, draw),
    edit: (d) => openJobEditor(jobs.find((j) => j.id === +d.id), draw),
    dup: (d) => {
      const j = jobs.find((x) => x.id === +d.id);
      openJobEditor({ ...structuredClone(j), id: null, name: `${j.name} (Kopie)`, enabled: false }, draw);
    },
    run: (d) => openRunModal(+d.id),
    runnow: async (d) => {
      const j = jobs.find((x) => x.id === +d.id);
      const what = j.kind === 'update'
        ? 'Alle enthaltenen Geräte mit verfügbarem Update werden aktualisiert und starten dabei neu.'
        : 'Alle enthaltenen Geräte werden neu gestartet.';
      if (!await confirmDialog(`Kette <b>${esc(j.name)}</b> jetzt ausführen? ${what}`, { ok: 'Jetzt ausführen', danger: true })) return;
      try {
        const r = await api('POST', `/api/jobs/${j.id}/run`);
        draw();
        openRunModal(r.run_id);
      } catch (e) { toast(e.message, 'err'); }
    },
    del: async (d) => {
      const j = jobs.find((x) => x.id === +d.id);
      if (!await confirmDialog(`Zeitplan <b>${esc(j.name)}</b> löschen?`, { ok: 'Löschen', danger: true })) return;
      await api('DELETE', `/api/jobs/${j.id}`);
      toast('Zeitplan gelöscht');
      draw();
    },
  });
  view.onchange = async (e) => {
    const id = e.target.dataset.toggle;
    if (!id) return;
    try {
      await api('POST', `/api/jobs/${id}/enabled`, { enabled: e.target.checked });
      toast(e.target.checked ? 'Zeitplan aktiviert' : 'Zeitplan deaktiviert');
    } catch (err) { toast(err.message, 'err'); }
    draw();
  };
  await draw();
  setPoll(() => { if (!document.querySelector('.modal-bg')) draw().catch(() => {}); }, 10000);
  if (location.hash.includes('?new')) { history.replaceState(null, '', '#/jobs'); openJobEditor(null, draw); }
}

async function openJobEditor(job, onSaved) {
  const settings = await api('GET', '/api/settings');
  const isNew = !job || !job.id;
  const defTimeout = (kind) => (kind === 'update' ? settings.default_update_timeout : settings.default_timeout);
  const presetKind = job?.kind || 'reboot';
  const newStep = () => ({ devices: [], wait_online: true, timeout: defTimeout(draft.kind), delay: settings.default_delay, on_error: 'stop' });
  const draft = job ? structuredClone({ name: job.name, kind: presetKind, enabled: job.enabled, schedule: job.schedule, steps: job.steps })
    : { name: '', kind: presetKind, enabled: true, schedule: { type: 'weekly', days: [6], time: '04:00' }, steps: [] };
  if (!draft.steps.length) draft.steps.push(newStep());
  const sch = { type: 'daily', time: '04:00', days: [6], day: '1', datetime: '', expr: '0 4 * * 0', ...draft.schedule };

  const m = openModal({
    title: isNew ? 'Neuer Zeitplan' : 'Zeitplan bearbeiten',
    wide: true,
    body: `
      <div class="stack">
        <div class="form-grid">
          <label class="field full"><span>Name</span><input type="text" id="jname" maxlength="100" placeholder="z. B. Wöchentlicher Neustart Netzwerk" value="${esc(draft.name)}"></label>
          <label class="field"><span>Aktion</span><select id="jkind">
            <option value="reboot" ${draft.kind === 'reboot' ? 'selected' : ''}>⟳ Neustart</option>
            <option value="update" ${draft.kind === 'update' ? 'selected' : ''}>⬆ Firmware-Update (ausstehende Updates installieren)</option></select>
            <small id="kindhint"></small></label>
          <label class="field"><span>Status</span><label class="check" style="margin-top:8px"><span class="switch"><input type="checkbox" id="jenabled" ${draft.enabled ? 'checked' : ''}><span class="slider"></span></span> aktiv</label></label>
        </div>
        <div class="card"><div class="card-head"><h3>Zeitplan</h3><span class="small muted">Zeitzone: ${esc(settings.timezone)}</span></div>
          <div class="card-body"><div class="form-grid">
            <label class="field"><span>Wiederholung</span><select id="stype">
              <option value="daily">Täglich</option><option value="weekly">Wöchentlich</option><option value="monthly">Monatlich</option>
              <option value="once">Einmalig</option><option value="cron">Cron-Ausdruck</option><option value="manual">Nur manuell</option></select></label>
            <label class="field" data-s="daily weekly monthly"><span>Uhrzeit</span><input type="time" id="stime" value="${esc(sch.time)}"></label>
            <div class="field full" data-s="weekly"><span style="display:block;font-weight:550;margin-bottom:5px;font-size:13px">Wochentage</span>
              <div class="weekdays">${WEEKDAYS.map((d, i) => `<label><input type="checkbox" value="${i}" ${sch.days.includes(i) ? 'checked' : ''}>${d}</label>`).join('')}</div></div>
            <label class="field" data-s="monthly"><span>Tag im Monat</span><select id="sday">
              ${Array.from({ length: 31 }, (_, i) => `<option value="${i + 1}">${i + 1}.</option>`).join('')}<option value="last">Letzter Tag</option></select>
              <small>Monate ohne diesen Tag werden übersprungen.</small></label>
            <label class="field" data-s="once"><span>Datum und Uhrzeit</span><input type="datetime-local" id="sdt" value="${esc(sch.datetime)}"></label>
            <label class="field full" data-s="cron"><span>Cron-Ausdruck</span><input type="text" id="sexpr" class="mono" value="${esc(sch.expr)}">
              <small>Minute Stunde Tag Monat Wochentag (0/7 = Sonntag), z. B. <code>30 3 * * 1-5</code> = Mo–Fr um 03:30</small></label>
            <div class="full small muted" data-s="manual">Wird nur über „▶ Jetzt“ ausgeführt.</div>
          </div></div></div>
        <div>
          <div class="row" style="margin-bottom:10px"><h3 class="grow" id="chainhead"></h3><span class="small muted" id="chainhint"></span></div>
          <div class="steps" id="steps"></div>
          <button type="button" data-act="addstep" style="margin-top:12px">+ Schritt hinzufügen</button>
        </div>
        <div id="jmsg"></div>
      </div>`,
    foot: `<button data-close>Abbrechen</button><button class="primary" data-act="save">Speichern</button>`,
  });
  const root = $('.modal', m.el);
  $('#stype', root).value = sch.type;
  $('#sday', root).value = String(sch.day);

  const syncScheduleVisibility = () => {
    const t = $('#stype', root).value;
    $$('[data-s]', root).forEach((el) => { el.hidden = !el.dataset.s.split(' ').includes(t); });
  };
  $('#stype', root).addEventListener('change', syncScheduleVisibility);
  syncScheduleVisibility();

  const syncKindTexts = () => {
    const upd = draft.kind === 'update';
    $('#chainhead', root).textContent = upd ? 'Update-Kette' : 'Neustart-Kette';
    $('#chainhint', root).textContent = upd
      ? 'Geräte eines Schritts werden gleichzeitig aktualisiert, Schritte nacheinander. Geräte ohne ausstehendes Update werden übersprungen.'
      : 'Geräte eines Schritts starten gleichzeitig neu, Schritte nacheinander.';
    $('#kindhint', root).textContent = upd
      ? 'Installiert die vom Controller angebotene Firmware; das Gerät startet dabei neu.'
      : '';
  };
  $('#jkind', root).addEventListener('change', (e) => {
    const old = draft.kind;
    draft.kind = e.target.value;
    draft.steps.forEach((s) => { if (s.timeout === defTimeout(old)) s.timeout = defTimeout(draft.kind); });
    syncKindTexts();
    renderSteps();
  });

  let inventory = null;
  let invError = null;
  const openPickers = new Set();

  const renderSteps = () => {
    const devs = inventory ? flatDevices(inventory) : [];
    const known = new Map(devs.map((d) => [devKey(d), d]));
    const failedConsoles = new Set((inventory || []).filter((c) => c.error).map((c) => c.console_id));
    const usage = new Map();
    draft.steps.forEach((s, i) => s.devices.forEach((d) => usage.set(devKey(d), i + 1)));

    $('#steps', root).innerHTML = draft.steps.map((s, i) => {
      const chips = s.devices.map((d) => {
        const live = known.get(devKey(d));
        const missing = inventory && !live && !failedConsoles.has(d.console_id);
        return `<span class="chip" title="${esc(d.model)} ${esc(d.mac)}">${esc(live?.name || d.name)} <span class="sub">${esc(live?.model || d.model)}</span>
          ${live ? (draft.kind === 'update' ? fwChip(live) : '') + devBadge(live.state) : missing ? '<span class="badge err">nicht gefunden</span>' : ''}
          <button type="button" data-act="rmdev" data-step="${i}" data-key="${esc(devKey(d))}" title="Entfernen">×</button></span>`;
      }).join('');
      const picker = openPickers.has(i) ? renderPicker(i, devs, s, usage) : '';
      return `${i > 0 ? `<div class="connector">${draft.steps[i - 1].wait_online ? (draft.kind === 'update' ? 'wenn Update abgeschlossen' : 'wenn wieder online') : 'danach'}${draft.steps[i - 1].delay ? ` + ${draft.steps[i - 1].delay} s Pause` : ''}</div>` : ''}
        <div class="step">
          <div class="step-head"><div class="step-num">${i + 1}</div><b class="grow">Schritt ${i + 1}</b>
            <button type="button" class="ghost icon" data-act="up" data-step="${i}" ${i === 0 ? 'disabled' : ''} title="Nach oben">↑</button>
            <button type="button" class="ghost icon" data-act="down" data-step="${i}" ${i === draft.steps.length - 1 ? 'disabled' : ''} title="Nach unten">↓</button>
            <button type="button" class="ghost icon danger" data-act="rmstep" data-step="${i}" ${draft.steps.length === 1 ? 'disabled' : ''} title="Schritt löschen">🗑</button></div>
          <div class="step-body">
            <div class="chips">${chips || '<span class="muted small">Noch keine Geräte</span>'}
              <button type="button" class="sm" data-act="picker" data-step="${i}">${openPickers.has(i) ? 'Auswahl schließen' : '+ Geräte'}</button></div>
            ${picker}
            <div class="step-opts">
              <label class="check"><input type="checkbox" data-f="wait_online" data-step="${i}" ${s.wait_online ? 'checked' : ''}> ${draft.kind === 'update' ? 'warten bis Update abgeschlossen' : 'warten bis wieder online'}, max.</label>
              <span class="row" style="gap:6px"><input type="number" min="30" max="7200" data-f="timeout" data-step="${i}" value="${s.timeout}" ${s.wait_online ? '' : 'disabled'}> s</span>
              <span class="row" style="gap:6px">Pause danach <input type="number" min="0" max="7200" data-f="delay" data-step="${i}" value="${s.delay}"> s</span>
              <span class="row" style="gap:6px">Bei Fehler <select data-f="on_error" data-step="${i}">
                <option value="stop" ${s.on_error === 'stop' ? 'selected' : ''}>Kette abbrechen</option>
                <option value="continue" ${s.on_error === 'continue' ? 'selected' : ''}>fortfahren</option></select></span>
            </div>
          </div>
        </div>`;
    }).join('');
  };

  const renderPicker = (i, devs, step, usage) => {
    if (invError) return `<div class="alert err">${esc(invError)}</div>`;
    if (!inventory) return '<div class="muted small">Lade Geräte…</div>';
    if (!devs.length) return '<div class="alert warn">Keine Geräte gefunden. Ist eine Konsole eingerichtet?</div>';
    const sel = new Set(step.devices.map(devKey));
    let lastGroup = '';
    const rows = devs.map((d) => {
      const grp = `${d.console_name} · ${d.site_name}`;
      const head = grp !== lastGroup ? `<div class="grp">${esc(grp)}</div>` : '';
      lastGroup = grp;
      const k = devKey(d);
      const other = usage.get(k) && usage.get(k) !== i + 1 ? `<span class="badge plain">Schritt ${usage.get(k)}</span>` : '';
      return `${head}<label data-name="${esc(`${d.name} ${d.model} ${d.ip}`.toLowerCase())}"><input type="checkbox" data-pick="${i}" value="${esc(k)}" ${sel.has(k) ? 'checked' : ''}>
        <span class="grow"><b>${esc(d.name)}</b> <span class="muted small">${esc(d.model)} · ${esc(d.ip || d.mac)} · ${esc(d.firmware || '?')}</span></span>${other}${fwChip(d)}${devBadge(d.state)}</label>`;
    }).join('');
    const errs = inventory.filter((c) => c.error).map((c) => `<div class="alert err small" style="margin-bottom:6px">${esc(c.console_name)}: ${esc(c.error)}</div>`).join('');
    const updCount = devs.filter((d) => d.update_available).length;
    const bulk = draft.kind === 'update'
      ? `<button type="button" class="sm" data-act="pickupd" data-step="${i}" ${updCount ? '' : 'disabled'}>⬆ Alle mit Update auswählen (${updCount})</button>`
      : '';
    return `<div>${errs}<div class="row" style="margin-bottom:6px"><input type="text" placeholder="Filtern…" data-filter="${i}" class="grow" style="width:auto">${bulk}</div><div class="picker" data-pk="${i}">${rows}</div></div>`;
  };

  root.addEventListener('input', (e) => {
    const t = e.target;
    if (t.dataset.filter !== undefined) {
      const q = t.value.toLowerCase();
      $$('label[data-name]', t.closest('div:not(.row)')).forEach((l) => { l.hidden = !l.dataset.name.includes(q); });
      return;
    }
    if (t.dataset.f && t.type === 'number') draft.steps[+t.dataset.step][t.dataset.f] = parseInt(t.value || '0', 10);
  });
  root.addEventListener('change', (e) => {
    const t = e.target;
    if (t.dataset.pick !== undefined) {
      const step = draft.steps[+t.dataset.pick];
      if (t.checked) {
        const d = flatDevices(inventory).find((x) => devKey(x) === t.value);
        if (d && !step.devices.some((x) => devKey(x) === t.value)) step.devices.push(pickRef(d));
      } else {
        step.devices = step.devices.filter((x) => devKey(x) !== t.value);
      }
      const scroll = t.closest('.picker').scrollTop;
      const filter = $(`[data-filter="${t.dataset.pick}"]`, root)?.value || '';
      renderSteps();
      const picker = $(`.picker[data-pk="${t.dataset.pick}"]`, root);
      const fi = $(`[data-filter="${t.dataset.pick}"]`, root);
      if (fi && filter) { fi.value = filter; fi.dispatchEvent(new Event('input', { bubbles: true })); }
      if (picker) picker.scrollTop = scroll;
      return;
    }
    if (t.dataset.f) {
      const step = draft.steps[+t.dataset.step];
      if (t.type === 'checkbox') step[t.dataset.f] = t.checked;
      else if (t.tagName === 'SELECT') step[t.dataset.f] = t.value;
      else step[t.dataset.f] = parseInt(t.value || '0', 10);
      renderSteps();
    }
  });

  const move = (i, dir) => {
    const j = i + dir;
    [draft.steps[i], draft.steps[j]] = [draft.steps[j], draft.steps[i]];
    openPickers.clear();
    renderSteps();
  };
  const msg = (html, cls) => { $('#jmsg', root).innerHTML = html ? `<div class="alert ${cls}">${html}</div>` : ''; };

  bindActions(root, {
    addstep: () => { draft.steps.push(newStep()); openPickers.clear(); openPickers.add(draft.steps.length - 1); renderSteps(); },
    rmstep: (d) => { draft.steps.splice(+d.step, 1); openPickers.clear(); renderSteps(); },
    up: (d) => move(+d.step, -1),
    down: (d) => move(+d.step, 1),
    picker: (d) => { const i = +d.step; openPickers.has(i) ? openPickers.delete(i) : openPickers.add(i); renderSteps(); },
    pickupd: (d) => {
      const step = draft.steps[+d.step];
      const have = new Set(draft.steps.flatMap((x) => x.devices.map(devKey)));
      flatDevices(inventory).filter((x) => x.update_available && !have.has(devKey(x))).forEach((x) => step.devices.push(pickRef(x)));
      renderSteps();
    },
    rmdev: (d) => { const s = draft.steps[+d.step]; s.devices = s.devices.filter((x) => devKey(x) !== d.key); renderSteps(); },
    save: async (_d, el) => {
      const type = $('#stype', root).value;
      const time = $('#stime', root).value;
      const schedule = { type };
      if (['daily', 'weekly', 'monthly'].includes(type)) schedule.time = time;
      if (type === 'weekly') schedule.days = $$('.weekdays input:checked', root).map((x) => +x.value);
      if (type === 'monthly') schedule.day = $('#sday', root).value;
      if (type === 'once') schedule.datetime = $('#sdt', root).value;
      if (type === 'cron') schedule.expr = $('#sexpr', root).value.trim();
      const body = { name: $('#jname', root).value.trim(), kind: draft.kind, enabled: $('#jenabled', root).checked, schedule, steps: draft.steps };
      if (!body.name) { msg('Bitte einen Namen eingeben.', 'err'); $('#jname', root).focus(); return; }
      if (!body.steps.some((s) => s.devices.length)) { msg('Bitte mindestens ein Gerät auswählen.', 'err'); return; }
      el.disabled = true;
      try {
        await api(isNew ? 'POST' : 'PUT', isNew ? '/api/jobs' : `/api/jobs/${job.id}`, body);
        m.close();
        toast('Zeitplan gespeichert');
        onSaved && onSaved();
      } catch (e) { msg(esc(e.message), 'err'); } finally { el.disabled = false; }
    },
  });

  if (isNew) openPickers.add(0);
  syncKindTexts();
  renderSteps();
  if (isNew) $('#jname', root).focus();
  loadInventory().then((inv) => { inventory = inv; }).catch((e) => { invError = e.message; })
    .finally(() => { if (!m.isClosed()) renderSteps(); });
}

/* =================================================================== history & runs */
async function viewHistory() {
  view.innerHTML = `
    <div class="page-head"><div><h1>Verlauf</h1><p>Alle ausgeführten Neustart- und Update-Ketten mit Protokoll</p></div>
      <button class="danger" data-act="clear">Verlauf leeren</button></div>
    <div class="card"><div class="table-wrap" id="list"><div class="empty">Lade…</div></div></div>`;
  const draw = async () => {
    const runs = await api('GET', '/api/runs?limit=300');
    $('#list').innerHTML = runs.length ? `<table><thead><tr><th>#</th><th>Name</th><th>Auslöser</th><th>Start</th><th>Dauer</th><th>Status</th><th></th></tr></thead><tbody>
      ${runs.map((r) => `<tr style="cursor:pointer" data-act="run" data-id="${r.id}"><td class="muted">${r.id}</td><td><b>${esc(r.job_name)}</b> ${kindBadge(r.kind)}</td>
        <td>${r.trigger === 'manual' ? 'manuell' : 'Zeitplan'}</td><td>${esc(fmtDate(r.started_at))}</td>
        <td>${esc(fmtDuration(r.started_at, r.finished_at))}</td><td>${runBadge(r.status)}</td><td class="actions"><span class="muted">Protokoll →</span></td></tr>`).join('')}
      </tbody></table>` : '<div class="empty">Noch keine Läufe.</div>';
  };
  bindActions(view, {
    run: (d) => openRunModal(+d.id),
    clear: async () => {
      if (!await confirmDialog('Gesamten Verlauf löschen? Laufende Ketten bleiben erhalten.', { ok: 'Löschen', danger: true })) return;
      await api('DELETE', '/api/runs');
      draw();
    },
  });
  await draw();
  setPoll(() => { if (!document.querySelector('.modal-bg')) draw().catch(() => {}); }, 5000);
}

function openRunModal(runId) {
  let timer = null;
  const m = openModal({
    title: `Lauf #${runId}`,
    wide: true,
    body: '<div id="rhead" class="row" style="margin-bottom:14px"></div><div class="log" id="rlog"></div>',
    foot: '<button class="danger" data-act="cancel" hidden>Abbrechen</button><button data-close>Schließen</button>',
    onClose: () => clearTimeout(timer),
  });
  const root = $('.modal', m.el);
  let lastCount = -1;
  const load = async () => {
    let r;
    try { r = await api('GET', `/api/runs/${runId}`); } catch (e) { $('#rlog', root).innerHTML = `<div class="error">${esc(e.message)}</div>`; return; }
    if (m.isClosed()) return;
    $('h2', root).textContent = `Lauf #${r.id} – ${r.job_name}`;
    $('#rhead', root).innerHTML = `${runBadge(r.status)}<span class="muted">Start ${esc(fmtDate(r.started_at))} · Dauer ${esc(fmtDuration(r.started_at, r.finished_at))} · ${r.trigger === 'manual' ? 'manuell' : 'Zeitplan'}</span>`;
    if (r.log.length !== lastCount) {
      const box = $('#rlog', root);
      const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
      box.innerHTML = r.log.map((l) => `<div><span class="ts">${esc(new Date(l.ts).toLocaleTimeString('de-DE'))}</span><span class="${esc(l.level)}">${esc(l.msg)}</span></div>`).join('') || '<div class="muted">Noch keine Einträge…</div>';
      if (atBottom || lastCount === -1) box.scrollTop = box.scrollHeight;
      lastCount = r.log.length;
    }
    $('[data-act=cancel]', root).hidden = r.status !== 'running';
    if (r.status === 'running') timer = setTimeout(load, 2000);
  };
  bindActions(root, {
    cancel: async () => {
      if (!await confirmDialog('Laufende Kette abbrechen? Bereits ausgelöste Neustarts laufen weiter.', { ok: 'Kette abbrechen', danger: true })) return;
      try { await api('POST', `/api/runs/${runId}/cancel`); } catch (e) { toast(e.message, 'err'); }
      setTimeout(load, 500);
    },
  });
  load();
}

/* =================================================================== settings */
async function viewSettings() {
  const [s, zones] = await Promise.all([api('GET', '/api/settings'), api('GET', '/api/timezones')]);
  view.innerHTML = `
    <div class="page-head"><div><h1>Einstellungen</h1><p>Zugangsdaten und Port werden in der docker-compose.yml festgelegt.</p></div></div>
    <form id="sf" class="stack" style="max-width:820px">
      <div class="card"><div class="card-head"><h2>Allgemein</h2></div><div class="card-body form-grid">
        <label class="field"><span>Zeitzone für Zeitpläne</span><select name="timezone">${zones.map((z) => `<option ${z === s.timezone ? 'selected' : ''}>${esc(z)}</option>`).join('')}</select>
          <small>Container-Zeitzone (TZ): ${esc(s.env.container_tz)}</small></label>
        <label class="field"><span>Verlauf aufbewahren (Tage)</span><input type="number" name="history_days" min="1" max="3650" value="${s.history_days}"></label>
      </div></div>
      <div class="card"><div class="card-head"><h2>Neustart-Verhalten</h2></div><div class="card-body form-grid">
        <label class="field"><span>Standard-Timeout „wieder online“ (s)</span><input type="number" name="default_timeout" min="30" max="7200" value="${s.default_timeout}">
          <small>Vorgabe für neue Schritte</small></label>
        <label class="field"><span>Standard-Timeout Firmware-Update (s)</span><input type="number" name="default_update_timeout" min="60" max="7200" value="${s.default_update_timeout}">
          <small>Vorgabe für neue Schritte in Update-Zeitplänen</small></label>
        <label class="field"><span>Standard-Pause nach einem Schritt (s)</span><input type="number" name="default_delay" min="0" max="7200" value="${s.default_delay}">
          <small>Vorgabe für neue Schritte</small></label>
        <label class="field"><span>Abfrageintervall (s)</span><input type="number" name="poll_interval" min="3" max="120" value="${s.poll_interval}">
          <small>Wie oft der Gerätestatus während des Wartens abgefragt wird</small></label>
        <label class="field"><span>Offline-Erkennung (s)</span><input type="number" name="offline_window" min="10" max="1800" value="${s.offline_window}">
          <small>So lange wird nach dem Neustart-Befehl darauf gewartet, dass das Gerät offline geht</small></label>
      </div></div>
      <div class="card"><div class="card-head"><h2>Benachrichtigungen</h2></div><div class="card-body form-grid">
        <label class="field full"><span>Webhook-URL</span><input type="text" name="webhook_url" placeholder="https://…" value="${esc(s.webhook_url)}">
          <small>POST mit JSON (<code>text</code>, <code>content</code>, <code>message</code>, <code>status</code>, …) – kompatibel mit Discord, Slack, Mattermost, Home Assistant, n8n u. a.</small></label>
        <label class="field"><span>Senden bei</span><select name="webhook_mode">
          <option value="failure" ${s.webhook_mode === 'failure' ? 'selected' : ''}>nur bei Fehlern</option>
          <option value="always" ${s.webhook_mode === 'always' ? 'selected' : ''}>jedem Lauf</option>
          <option value="never" ${s.webhook_mode === 'never' ? 'selected' : ''}>nie</option></select></label>
        <div class="field" style="align-self:end"><button type="button" data-act="testhook">Test senden</button></div>
      </div></div>
      <div class="row"><button class="primary" type="submit">Speichern</button><span id="smsg"></span></div>
      <div class="card"><div class="card-head"><h2>Aus docker-compose.yml</h2><span class="small muted">nur lesend</span></div><div class="card-body">
        <table><tbody>
          <tr><td class="muted">Web-Port</td><td class="mono">${esc(s.env.web_port)}</td></tr>
          <tr><td class="muted">Benutzer</td><td class="mono">${esc(s.env.admin_username)}</td></tr>
          <tr><td class="muted">Container-Zeitzone</td><td class="mono">${esc(s.env.container_tz)}</td></tr>
          <tr><td class="muted">Version</td><td class="mono">${esc(s.env.version)}</td></tr>
        </tbody></table></div></div>
    </form>`;
  const f = $('#sf');
  const values = () => ({
    timezone: f.timezone.value,
    history_days: +f.history_days.value, default_timeout: +f.default_timeout.value, default_update_timeout: +f.default_update_timeout.value, default_delay: +f.default_delay.value,
    poll_interval: +f.poll_interval.value, offline_window: +f.offline_window.value,
    webhook_url: f.webhook_url.value.trim(), webhook_mode: f.webhook_mode.value,
  });
  const save = async () => {
    if (!f.reportValidity()) return false;
    try { await api('PUT', '/api/settings', values()); toast('Einstellungen gespeichert'); return true; } catch (e) { toast(e.message, 'err'); return false; }
  };
  f.addEventListener('submit', (e) => { e.preventDefault(); save(); });
  bindActions(view, {
    testhook: async (_d, el) => {
      el.disabled = true;
      try {
        if (!await save()) return;
        await api('POST', '/api/settings/test-webhook');
        toast('Test-Webhook gesendet');
      } catch (e) { toast(e.message, 'err'); } finally { el.disabled = false; }
    },
  });
}

/* =================================================================== boot */
api('GET', '/api/me').then((me) => { $('#whoami').textContent = me.user || ''; }).catch(() => {});
render();
