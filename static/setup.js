// Setup: what the app can use (ffmpeg, faster-whisper, yt-dlp, models, font): is it there, download it, use another place;
// shortcut icons. Settings shows the whole list, the first start (#setupBox) offers what is missing. Loaded last.
'use strict';
const su = { st: null, polling: false, tried: '' };
const suSize = (t) => { const [n, u] = t.split(' '); return n * ({ KB: .001, MB: 1, GB: 1000 }[u] || 0); };
const suTotal = (mb) => mb >= 1000 ? (mb / 1000).toFixed(1) + ' GB' : Math.max(1, Math.round(mb)) + ' MB';
const suModel = (host) => $('.su-model', host)?.value || 'small';
const suItemSize = (i, model) => i.id === 'model' ? su.st.models.find(m => m.name === model)?.size || i.size : i.size;
const suBusy = () => !!(su.st && su.st.job);

function suModelSelect(value) {
  const s = document.createElement('select'); s.className = 'su-model'; s.setAttribute('aria-label', 'Whisper model');
  su.st.models.forEach(m => s.add(new Option(`${su.st.cached.includes(m.name) ? '✓ ' : ''}${m.name} · ${m.size} · ${m.note}`, m.name)));
  s.value = value;
  return s;
}
function suRow(i) {                       // one line in Settings
  const d = document.createElement('div'); d.className = 'su'; d.dataset.id = i.id;
  d.innerHTML = `<span class="pillstate ${i.ok ? 'ok' : i.needed ? 'bad' : ''}">${i.ok ? '✓' : i.needed ? '✗' : '–'}</span><div class="su-t"><b></b> <small></small><div class="su-d" dir="ltr"></div></div>`;
  $('b', d).textContent = i.name; $('small', d).textContent = i.what;
  $('.su-d', d).textContent = i.ok ? i.detail : i.needed ? 'Not on this computer yet' : 'Optional, not on this computer';
  if (i.can) {
    const b = document.createElement('button'); b.className = 'btn sm'; b.disabled = suBusy();
    const label = () => {
      const have = i.id === 'model' ? su.st.cached.includes(suModel(d)) : i.ok;
      b.textContent = have ? 'Update' : 'Download'; b.title = suItemSize(i, suModel(d));
      b.hidden = have && !['whisper', 'ytdlp', 'ffmpeg'].includes(i.id);      // models and the font do not change
    };
    b.onclick = () => suInstall([i.id], suModel(d));
    if (i.id === 'model') { const s = suModelSelect('small'); s.onchange = label; $('.su-t', d).append(s); }
    label(); d.append(b);
  } else if (!i.ok) $('.su-d', d).textContent = 'Install it with your system (brew / apt), or choose its place';
  const loc = document.createElement('details'); loc.className = 'su-loc';
  loc.innerHTML = `<summary>${i.path ? 'Location: chosen by you' : 'Use another location'}</summary><div class="field"><input id="su_${i.id}" spellcheck="false"><button class="btn">Browse</button></div><div class="note">Empty = found automatically.</div>`;
  const f = $('input', loc); f.value = i.path; f.placeholder = i.hint; f.setAttribute('aria-label', i.name + ' location');
  f.onchange = async () => {
    try { su.st = await api('/api/setup/path', { id: i.id, path: f.value }); toast('Saved.', 'ok'); suDraw(); trLoadStatus(); }
    catch (e) { toast(e.message); }                  // the text stays, to correct it
  };
  $('button', loc).onclick = () => pickPath(i.kind, f.id);
  d.append(loc);
  return d;
}
const SU_PLACES = { desktop: 'On the desktop', menu: 'In the Start menu', folder: 'In the app’s folder' };
function suShortcuts(host) {
  host.innerHTML = '';
  for (const [k, name] of Object.entries(SU_PLACES)) {
    if (!(k in su.st.shortcuts)) continue;
    const l = document.createElement('label'); l.className = 'check'; l.innerHTML = '<input type="checkbox"> '; l.append(name);
    const c = $('input', l); c.checked = su.st.shortcuts[k];
    c.onchange = async () => {
      c.disabled = true;
      try { su.st.shortcuts = await api('/api/setup/shortcut', { where: k, on: c.checked }); toast(c.checked ? 'Icon added.' : 'Icon removed.', 'ok'); }
      catch (e) { toast(e.message); }
      suIcons();
    };
    host.append(l);
  }
}
const suIcons = () => $$('.su-icons').forEach(suShortcuts);
function suDraw() {
  const st = su.st; if (!st) return;
  const open = $$('#suList .su-loc').filter(x => x.open).map(x => x.closest('.su').dataset.id);
  $('#suList').replaceChildren(...st.items.map(suRow));
  open.forEach(id => { $(`#suList .su[data-id="${id}"] .su-loc`).open = true; });
  const miss = st.items.filter(i => !i.ok && i.can);
  $('#suAll').hidden = !miss.length || suBusy();
  $('#suAll').textContent = `Download everything missing (${suTotal(miss.reduce((n, i) => n + suSize(i.size), 0))})`;
  $$('.su-shortcuts').forEach(x => { x.hidden = !st.windows; });
  suIcons();
  $('#suGo').disabled = suBusy();
}
// ---- first start: the missing things, ticked
function suWelcome() {
  const box = $('#suWelcome'), miss = su.st.items.filter(i => !i.ok && i.can); box.innerHTML = '';
  miss.forEach(i => {
    const l = document.createElement('label'); l.className = 'su-pick';
    l.innerHTML = '<input type="checkbox"><span><b></b> <small></small></span><span class="su-s"></span>';
    $('input', l).checked = i.id !== 'nllb'; $('input', l).value = i.id; $('b', l).textContent = i.name; $('small', l).textContent = i.what;
    box.append(l);
    if (i.id === 'model') { const s = suModelSelect('small'); box.append(s); s.onchange = suSum; }
  });
  box.onchange = suSum; suSum();
  $('#suNone').hidden = !!miss.length; $('#suGo').hidden = !miss.length;
}
function suSum() {
  const box = $('#suWelcome'); let mb = 0;
  $$('.su-pick', box).forEach(l => {
    const c = $('input', l), i = su.st.items.find(x => x.id === c.value), size = suItemSize(i, suModel(box));
    $('.su-s', l).textContent = size; if (c.checked) mb += suSize(size);
  });
  $('#suGo').textContent = mb ? `Download (${suTotal(mb)})` : 'Download';
}
// ---- downloads
async function suInstall(items, model) {
  if (!items.length) return toast('Tick what you want to download.', 'warn');
  if (trBusy()) return;
  try { su.st.job = (await api('/api/setup/install', { items, model, python: '' })).job; }
  catch (e) { return toast(e.message); }
  suDraw(); suPoll();
}
async function suPoll() {
  if (su.polling) return;
  su.polling = true;
  let j;
  do {
    j = await jobState(su.st.job);
    suProgress(j);
    if (!j.finished) await new Promise(r => setTimeout(r, 400));
  } while (!j.finished);
  if (!j.errors.length) $$('.su-run').forEach(r => { r.hidden = false; $('.su-st', r).textContent = 'Checking…'; });
  await suLoad(true);                        // the buttons stay off until the new state is there
  su.polling = false; su.st.job = ''; suDraw(); trLoadStatus();
  if (!j.errors.length) $$('.su-run').forEach(r => { r.hidden = true; });
  if (!$('#setupBox').hidden) suWelcome();
  toast(j.errors.length ? j.stage + '.' : j.cancelled ? 'Cancelled.' : 'Ready.', j.errors.length ? 'warn' : 'ok');
}
function suProgress(j) {
  $$('.su-run').forEach(r => {
    r.hidden = j.finished && !(j.errors || []).length;
    const n = (j.items || []).length || 1, all = j.finished ? 1 : ((j.index || 0) + (j.part || 0)) / n;
    r.innerHTML = `<div class="su-now"><span>${j.finished ? '' : '<span class="spin"></span> '}<span class="su-st"></span></span>${j.finished ? '' : '<button class="btn sm">Cancel</button>'}</div><div class="su-bar"><i style="width:${Math.round(all * 100)}%"></i></div><div class="su-log" dir="ltr"></div><div class="su-err"></div>`;
    $('.su-st', r).textContent = (j.stage || '') + (!j.finished && j.part ? ` ${Math.round(j.part * 100)}%` : '') + (!j.finished && n > 1 ? ` (${(j.index || 0) + 1} of ${n})` : '');
    $('.su-log', r).textContent = j.finished ? '' : (j.log || []).slice(-1)[0] || '';
    $('.su-err', r).textContent = (j.errors || []).join('\n');
    const c = $('button', r); if (c) c.onclick = () => api('/api/tr/cancel', { job: su.st.job }).catch(e => toast(e.message));
  });
}
async function suLoad(fresh) {
  try { su.st = await api('/api/setup/status', { fresh: !!fresh }); } catch (e) { toast(e.message); return null; }
  suDraw(); if (su.st.job) suPoll();
  return su.st;
}
$('#suAll').onclick = () => suInstall(su.st.items.filter(i => !i.ok && i.can).map(i => i.id), suModel($('#suList')));
$('#suCheck').onclick = async () => { $('#suCheck').disabled = true; if (await suLoad(true)) toast('Checked.', 'ok'); $('#suCheck').disabled = false; };
$('#suGo').onclick = () => suInstall($$('#suWelcome .su-pick input:checked').map(c => c.value), suModel($('#suWelcome')));
$('#openSettings').addEventListener('click', () => suLoad());
$('#suWelcomeAgain').onclick = async () => { if (!su.st && !(await suLoad())) return; overlayClose('settingsBox'); suWelcome(); overlayOpen('setupBox'); };
new MutationObserver(() => { if ($('#setupBox').hidden) api('/api/setup/seen').catch(() => {}); }).observe($('#setupBox'), { attributes: true, attributeFilter: ['hidden'] });
suLoad().then(st => { if (st && st.first) { suWelcome(); overlayOpen('setupBox'); } });
