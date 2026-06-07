/* editor.js — client-side PDF text editor UI */

const RENDER_DPI = 150;

const state = {
  docId: null,
  name: null,
  pages: 0,
  page: 0,
  scale: 1,          // CSS display scale on top of the rendered image
  pageData: null,    // last /api/page response
  edits: {},         // key span.id -> edit object (pending, unsaved to PDF)
  activeEditor: null,
};

const $ = (id) => document.getElementById(id);
const els = {
  fileInput: $('fileInput'),
  pager: $('pager'), prevBtn: $('prevBtn'), nextBtn: $('nextBtn'), pageLabel: $('pageLabel'),
  zoomWrap: $('zoomWrap'), zoomIn: $('zoomIn'), zoomOut: $('zoomOut'), zoomLabel: $('zoomLabel'),
  saveBtn: $('saveBtn'), downloadBtn: $('downloadBtn'), status: $('status'),
  stage: $('stage'), dropHint: $('dropHint'), pageWrap: $('pageWrap'),
  pageImg: $('pageImg'), overlay: $('overlay'), toast: $('toast'),
};

/* --------------------------------------------------------------- helpers */
function toast(msg, ms = 2200) {
  els.toast.textContent = msg;
  els.toast.hidden = false;
  clearTimeout(toast._t);
  toast._t = setTimeout(() => (els.toast.hidden = true), ms);
}
function setStatus(s) { els.status.textContent = s || ''; }

function pendingCount() { return Object.keys(state.edits).length; }
function refreshButtons() {
  const has = pendingCount() > 0;
  els.saveBtn.disabled = !has;
  els.downloadBtn.disabled = !state.docId;
  els.saveBtn.textContent = has ? `Apply ${pendingCount()} edit${pendingCount() > 1 ? 's' : ''}` : 'Apply edits';
}

/* --------------------------------------------------------------- open pdf */
els.fileInput.addEventListener('change', (e) => {
  const f = e.target.files[0];
  if (f) openFile(f);
});

// drag & drop onto the stage
['dragover', 'drop'].forEach((evt) =>
  els.stage.addEventListener(evt, (e) => { e.preventDefault(); }));
els.stage.addEventListener('drop', (e) => {
  const f = e.dataTransfer.files[0];
  if (f) openFile(f);
});

async function openFile(file) {
  setStatus('opening…');
  const fd = new FormData();
  fd.append('file', file);
  try {
    const r = await fetch('/api/open', { method: 'POST', body: fd });
    const data = await r.json();
    if (!r.ok) throw new Error(data.error || 'open failed');
    state.docId = data.doc_id;
    state.name = data.name;
    state.pages = data.pages;
    state.page = 0;
    state.edits = {};
    els.dropHint.hidden = true;
    els.pageWrap.hidden = false;
    els.pager.hidden = false;
    els.zoomWrap.hidden = false;
    setStatus('');
    refreshButtons();
    await loadPage(0);
    toast(`Opened "${data.name}" — ${data.pages} page(s)`);
  } catch (err) {
    setStatus('');
    toast('Error: ' + err.message);
  }
}

/* --------------------------------------------------------------- load page */
async function loadPage(n) {
  commitActiveEditor();
  setStatus('rendering…');
  const r = await fetch(`/api/page/${state.docId}/${n}?dpi=${RENDER_DPI}`);
  if (!r.ok) { setStatus(''); toast('Could not load page'); return; }
  const data = await r.json();
  state.pageData = data;
  state.page = n;
  els.pageImg.src = 'data:image/png;base64,' + data.image;
  els.pageImg.onload = () => { applyScale(); renderOverlay(); };
  els.pageLabel.textContent = `${n + 1} / ${state.pages}`;
  setStatus('');
}

function applyScale() {
  const baseW = state.pageData.width_px;
  const baseH = state.pageData.height_px;
  els.pageWrap.style.width = baseW * state.scale + 'px';
  els.pageWrap.style.height = baseH * state.scale + 'px';
  els.pageImg.style.width = baseW * state.scale + 'px';
  els.pageImg.style.height = baseH * state.scale + 'px';
  els.zoomLabel.textContent = Math.round(state.scale * 100) + '%';
}

/* --------------------------------------------------------- overlay + boxes */
function renderOverlay() {
  els.overlay.innerHTML = '';
  const s = state.scale;
  for (const span of state.pageData.spans) {
    const box = document.createElement('div');
    box.className = 'span-box';
    if (state.edits[span.id]) box.classList.add('edited');
    box.style.left = span.px.x * s + 'px';
    box.style.top = span.px.y * s + 'px';
    box.style.width = span.px.w * s + 'px';
    box.style.height = span.px.h * s + 'px';
    box.title = span.embeddable
      ? 'Click to edit (original font available)'
      : 'Click to edit (best-match font — embedded font not re-embeddable)';
    box.addEventListener('click', () => beginEdit(span, box));
    els.overlay.appendChild(box);
  }
}

/* ---------------------------------------------------------------- editing */
function beginEdit(span, box) {
  commitActiveEditor();
  const s = state.scale;
  const cur = state.edits[span.id]?.new_text ?? span.text;

  const inp = document.createElement('input');
  inp.type = 'text';
  inp.className = 'span-edit';
  inp.value = cur;
  inp.spellcheck = false;

  // position & size the input to match the span exactly
  inp.style.left = span.px.x * s + 'px';
  inp.style.top = span.px.y * s + 'px';
  inp.style.height = span.px.h * s + 'px';
  inp.style.minWidth = span.px.w * s + 'px';
  inp.style.fontSize = span.size_px * s + 'px';
  inp.style.color = span.color_css;
  inp.style.fontWeight = span.bold ? '700' : '400';
  inp.style.fontStyle = span.italic ? 'italic' : 'normal';
  inp.style.fontFamily = cssFontFamily(span.font);

  els.overlay.appendChild(inp);
  state.activeEditor = { span, box, input: inp, original: span.text };

  inp.focus();
  inp.setSelectionRange(0, inp.value.length);

  inp.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') { e.preventDefault(); commitActiveEditor(); }
    else if (e.key === 'Escape') { e.preventDefault(); cancelActiveEditor(); }
  });
  inp.addEventListener('blur', () => commitActiveEditor());
}

function cssFontFamily(name) {
  const n = (name || '').toLowerCase();
  if (/(mono|courier|consol)/.test(n)) return 'ui-monospace, monospace';
  if (/(times|serif|georgia|garamond|minion)/.test(n)) return 'Georgia, "Times New Roman", serif';
  return '-apple-system, "Helvetica Neue", Arial, sans-serif';
}

function commitActiveEditor() {
  const a = state.activeEditor;
  if (!a) return;
  state.activeEditor = null;
  const newText = a.input.value;
  a.input.remove();

  if (newText !== a.original) {
    state.edits[a.span.id] = {
      page: a.span.page,
      pdf: a.span.pdf,
      color: a.span.color,
      font: a.span.font,
      bold: a.span.bold,
      italic: a.span.italic,
      new_text: newText,
    };
    a.box.classList.add('edited');
  } else {
    delete state.edits[a.span.id];
    a.box.classList.remove('edited');
  }
  refreshButtons();
}

function cancelActiveEditor() {
  const a = state.activeEditor;
  if (!a) return;
  state.activeEditor = null;
  a.input.remove();
}

/* --------------------------------------------------------------- save/dl */
els.saveBtn.addEventListener('click', applyEdits);
async function applyEdits() {
  commitActiveEditor();
  const edits = Object.values(state.edits);
  if (!edits.length) return;
  setStatus('applying…');
  els.saveBtn.disabled = true;
  try {
    const r = await fetch(`/api/save/${state.docId}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ edits }),
    });
    const data = await r.json();
    if (!r.ok) throw new Error(data.error || 'save failed');
    state.edits = {};
    setStatus('');
    toast(`Applied ${data.applied} edit(s) to the PDF`);
    await loadPage(state.page);   // re-render so you SEE the result baked in
    refreshButtons();
  } catch (err) {
    setStatus('');
    toast('Error: ' + err.message);
    refreshButtons();
  }
}

els.downloadBtn.addEventListener('click', () => {
  if (pendingCount() > 0) {
    toast('You have unsaved edits — click "Apply edits" first.');
    return;
  }
  window.location = `/api/download/${state.docId}`;
});

/* ------------------------------------------------------------ navigation */
els.prevBtn.addEventListener('click', () => { if (state.page > 0) loadPage(state.page - 1); });
els.nextBtn.addEventListener('click', () => { if (state.page < state.pages - 1) loadPage(state.page + 1); });

els.zoomIn.addEventListener('click', () => { state.scale = Math.min(3, state.scale + 0.15); applyScale(); renderOverlay(); });
els.zoomOut.addEventListener('click', () => { state.scale = Math.max(0.3, state.scale - 0.15); applyScale(); renderOverlay(); });

document.addEventListener('keydown', (e) => {
  if (state.activeEditor) return;
  if (e.key === 'ArrowLeft' && state.page > 0) loadPage(state.page - 1);
  if (e.key === 'ArrowRight' && state.page < state.pages - 1) loadPage(state.page + 1);
});
