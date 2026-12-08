'use strict';

const state = {
  docs: [],
  saved: [],
  draft: new Set(),
  stats: null,
  previews: [],
  datasets: [],
  archives: [],
  ontology: null,
  semantic: null,
};

const $ = (sel) => document.querySelector(sel);

function esc(v) {
  return String(v == null ? '' : v).replace(/[&<>"']/g, (c) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));
}

function toast(msg) {
  const el = $('#toast');
  el.textContent = msg;
  el.hidden = false;
  clearTimeout(toast._t);
  toast._t = setTimeout(() => { el.hidden = true; }, 4200);
}

async function api(path, body = null, method = null) {
  const m = method || (body ? 'POST' : 'GET');
  const res = await fetch(path, {
    method: m,
    headers: body ? { 'Content-Type': 'application/json' } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  let data = null;
  try { data = await res.json(); } catch (e) {}
  if (!res.ok) throw new Error((data && data.detail) || `请求失败（${res.status}）`);
  return data;
}

function applyThemeIcon() {
  const dark = document.documentElement.dataset.theme === 'dark';
  const btn = $('#themeBtn');
  if (btn) {
    btn.textContent = dark ? '☀' : '☾';
    btn.title = dark ? '切换到白天模式' : '切换到夜间模式';
  }
}

function toggleTheme() {
  const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
  document.documentElement.dataset.theme = next;
  try { localStorage.setItem('zl-theme', next); } catch (e) {}
  applyThemeIcon();
}

function renderStats() {
  const h = state.stats || {};
  const items = [
    [h.docs || 0, '份入库资料'],
    [h.records || 0, '条记录'],
    [h.active_docs || 0, '份生效'],
    [h.active_records || 0, '条生效记录'],
    [h.managed_docs || 0, '份上传数据'],
    [h.managed_records || 0, '条上传记录'],
    [h.sessions || 0, '个对话'],
    [h.messages || 0, '条消息'],
  ];
  $('#statsGrid').innerHTML = items.map(
    ([n, label]) => `<div class="stat-card"><strong>${n}</strong><span>${label}</span></div>`,
  ).join('');
}

function typesText(types) {
  return Object.entries(types || {})
    .map(([k, v]) => `${k}:${v}`)
    .join(' · ') || '无记录';
}

function fmtTime(v) {
  if (!v) return '—';
  const d = (typeof v === 'number') ? new Date(v * 1000) : new Date(v);
  return Number.isNaN(d.getTime()) ? String(v) : d.toLocaleString();
}

function renderDocs() {
  const list = $('#docList');
  list.innerHTML = state.docs.map((d) => {
    const selectable = d.selectable !== false;
    const checked = state.draft.has(d.doc_id);
    const layerLabel = d.layer === 'spec' ? '规范层'
      : (d.layer === 'managed' ? '上传数据' : '录入层');
    const layerClass = d.layer === 'spec' ? 'spec'
      : (d.layer === 'managed' ? 'managed' : 'input');
    const badges = [
      `<span class="doc-badge ${layerClass}">${layerLabel}</span>`,
      d.status === 'archived' ? '<span class="doc-badge warn">已归档</span>' : '',
      d.original_missing ? '<span class="doc-badge warn" title="源文件未随数据提供；CIR 记录与原文片段仍在">缺原件</span>' : '',
    ].join('');
    const canArchive = selectable && d.status !== 'archived';
    return `<div class="doc-row ${selectable ? '' : 'locked'}">
      <label class="doc-check">
        <input type="checkbox" data-doc="${esc(d.doc_id)}"
               ${checked ? 'checked' : ''} ${selectable ? '' : 'disabled'}>
        <span class="scope-box" aria-hidden="true"></span>
      </label>
      <div class="doc-info">
        <div class="doc-title">
          <span class="doc-name">${esc(d.doc_id)}</span>
          ${badges}
        </div>
        <div class="doc-meta">${d.record_count} 条 · ${esc(d.trust_level || '未标注')} · 结构 ${esc(d.structure_strength || '未标注')}${d.ingested_at ? ` · 录入 ${esc(fmtTime(d.ingested_at))}` : ''}</div>
        <div class="doc-types">${esc(typesText(d.types))}${d.variants ? ` · 变体 ${d.variants}` : ''}</div>
      </div>
      <div class="dataset-actions">
        ${canArchive ? `<button class="dataset-del" type="button" data-archive-doc="${esc(d.doc_id)}">移到回收站</button>` : ''}
      </div>
    </div>`;
  }).join('');

  const selectable = state.docs.filter((d) => d.selectable !== false);
  const selected = selectable.filter((d) => state.draft.has(d.doc_id));
  const records = selected.reduce((sum, d) => sum + (d.record_count || 0), 0);
  $('#docCounter').textContent = `${state.saved.length} 生效`;
  $('#saveCount').textContent = `已选 ${selected.length} / ${selectable.length} 份 · ${records} 条`;
  $('#saveBtn').disabled = selected.length === 0;
  const dirty = selected.length !== state.saved.length
    || selected.some((d) => !state.saved.includes(d.doc_id));
  $('#saveBar').classList.toggle('dirty', dirty);
  $('#saveHint').textContent = dirty ? '有未保存的变更' : '只影响新建对话';
}

function renderPreviews() {
  const box = $('#previewList');
  if (!state.previews.length) {
    box.innerHTML = '<p class="muted" style="font-size:12px">还没有待确认文件。</p>';
  } else {
    box.innerHTML = state.previews.map((p, i) => {
      const samples = (p.samples || []).map(
        (s) => `<li><strong>${esc(s.title)}</strong> · ${esc(s.meta)}${s.symptoms ? ` · ${esc(s.symptoms)}` : ''}</li>`,
      ).join('');
      const sem = p.semantic || {};
      const semLine = sem.enabled
        ? `<div class="preview-meta">语义补链：${sem.links || 0} 条${sem.links_low ? ` · 低置信留痕 ${sem.links_low} 条` : ''}${sem.pending ? ` · 待确认 ${sem.pending} 条` : ''}${sem.error ? ` · ${esc(sem.error)}` : ''}</div>`
        : '';
      const ff = p.freeform || {};
      const ffLine = (ff.enabled && (ff.parsed || ff.error))
        ? `<div class="preview-meta">医案解析：${ff.cases || 0} 条${(ff.unparsed || []).length ? ` · 未解析 ${(ff.unparsed || []).length} 段` : ''}${ff.error ? ` · ${esc(ff.error)}` : ''}</div>`
        : '';
      const pdf = p.pdf || {};
      const ocr = pdf.ocr || {};
      const ocrLine = (ocr.paras !== undefined)
        ? `<div class="preview-meta">OCR：${ocr.paras || 0} 段 / ${ocr.lines || 0} 行${(ocr.review || []).length ? ` · 低置信待复核 ${ocr.review.length} 行` : ''}${(ocr.dropped || []).length ? ` · 已丢弃 ${ocr.dropped.length} 行` : ''}</div>`
        : '';
      return `<div class="preview-item">
        <div class="preview-main">
          <div class="preview-title">${esc(p.filename)}
            ${p.unchanged ? '<span class="doc-badge weak">内容未变化</span>'
              : (p.existing ? '<span class="doc-badge warn">将更新现有数据</span>' : '<span class="doc-badge managed">新数据</span>')}
          </div>
          <div class="preview-meta">${esc(p.format || 'docx')} · ${p.record_count} 条 · ${esc(typesText(p.types))} · ${(p.size / 1024).toFixed(0)} KB</div>
          ${semLine}
          ${ffLine}
          ${ocrLine}
          ${samples ? `<ul class="preview-samples">${samples}</ul>` : ''}
        </div>
        <button class="preview-drop" type="button" data-drop="${i}" title="移除">×</button>
      </div>`;
    }).join('');
  }
  $('#importCounter').textContent = `${state.previews.length} 个待确认`;
  $('#publishBtn').disabled = !state.previews.length;
}

function fillTargetDoc() {
  const sel = $('#targetDoc');
  if (!sel) return;
  const cur = sel.value;
  sel.innerHTML = '<option value="">选择要更新的资料</option>' +
    state.datasets.map((d) => `<option value="${esc(d.doc_id)}">${esc(d.doc_id)}</option>`).join('');
  if (cur) sel.value = cur;
}

function renderArchives() {
  const box = $('#archiveList');
  if (!state.archives.length) {
    box.innerHTML = '<p class="muted" style="font-size:12px">回收站是空的。资料归档后可在这里恢复或彻底删除。</p>';
    $('#archiveCounter').textContent = '0 份在回收站';
    return;
  }
  box.innerHTML = state.archives.map((a) => {
    const st = a.status === 'archived' ? '已归档'
      : (a.status === 'purged' ? '已彻底删除' : '已恢复');
    const times = [];
    if (a.ingested_at) times.push(`录入 ${fmtTime(a.ingested_at)}`);
    if (a.archived_at) times.push(`归档 ${fmtTime(a.archived_at)}`);
    if (a.restored_at) times.push(`恢复 ${fmtTime(a.restored_at)}`);
    if (a.purged_at) times.push(`删除 ${fmtTime(a.purged_at)}`);
    const actions = a.status === 'archived'
      ? `<button class="dataset-del" type="button" data-restore-doc="${esc(a.doc_id)}">恢复</button>
         <button class="dataset-del" type="button" data-purge-doc="${esc(a.doc_id)}">彻底删除</button>`
      : '';
    return `<div class="dataset-row">
      <div class="dataset-main">
        <div class="dataset-name">${esc(a.doc_id)} <span class="doc-badge warn">${st}</span></div>
        <div class="dataset-meta">${a.record_count || 0} 条 · ${esc(times.join(' · ') || '时间未记录')}</div>
      </div>
      <div class="dataset-actions">${actions}</div>
    </div>`;
  }).join('');
  const n = state.archives.filter((a) => a.status === 'archived').length;
  $('#archiveCounter').textContent = `${n} 份在回收站`;
}

function renderOntology() {
  const o = state.ontology || {};
  const domains = (o.entities && o.entities.domains) || {};
  const rels = o.relations || [];
  const chips = [
    ...Object.entries(domains).map(([k, v]) => `${k} ${v.count}`),
    ...rels.map((r) => `${r.type} ${r.count}`),
  ];
  $('#ontologyBox').innerHTML = chips.map(
    (x) => `<span class="ontology-chip">${esc(x)}</span>`,
  ).join('');
  $('#ontologyCounter').textContent = `${Object.keys(domains).length} 域 / ${rels.length} 关系`;
}

function renderSemantic() {
  const s = state.semantic || {};
  const stateText = s.enabled
    ? (s.available ? '已启用（模型在线）' : '已启用（模型离线时自动跳过）')
    : '未启用';
  const rows = [
    ['状态', stateText],
    ['向量模型', s.model || '—'],
    ['术语索引', s.cached ? `${s.terms} 个词（已缓存）` : '未建或待重建'],
  ];
  $('#semanticBox').innerHTML = rows.map(
    ([k, v]) => `<div class="semantic-row"><span>${esc(k)}</span><strong>${esc(v)}</strong></div>`,
  ).join('');
  $('#semanticCounter').textContent = s.enabled ? (s.cached ? '已就绪' : '待建索引') : '未启用';
}

async function loadAll() {
  const [docsData, stats, dsData, arcData, ontoData, semData, prevData] = await Promise.all([
    api('/api/admin/docs'),
    api('/api/admin/stats'),
    api('/api/admin/datasets'),
    api('/api/admin/archives'),
    api('/api/admin/ontology'),
    api('/api/admin/semantic'),
    api('/api/admin/previews'),
  ]);
  state.docs = docsData.docs || [];
  state.saved = docsData.active_scope || [];
  state.draft = new Set(state.saved);
  state.stats = stats;
  state.datasets = dsData.datasets || [];
  state.archives = arcData.archives || [];
  state.ontology = ontoData || {};
  state.semantic = semData || {};
  state.previews = prevData.previews || [];
renderStats();
renderDocs();
fillTargetDoc();
renderArchives();
  renderOntology();
  renderSemantic();
  renderPreviews();
}

async function save() {
  const docs = state.docs
    .filter((d) => d.selectable !== false && state.draft.has(d.doc_id))
    .map((d) => d.doc_id);
  if (!docs.length) {
    toast('至少保留一份生效资料');
    return;
  }
  $('#saveBtn').disabled = true;
  try {
    await api('/api/admin/active', { docs });
    toast('已保存：用户端新建对话将使用新范围');
    await loadAll();
  } catch (err) {
    toast(err.message || '保存失败');
    $('#saveBtn').disabled = false;
  }
}

const SUPPORTED = ['.docx', '.pdf', '.doc', '.csv', '.txt', '.md'];
let uploadAbort = false;
let uploading = false;
let currentXhr = null;

function setUploadUi(on) {
  $('#uploadProgress').style.display = on ? '' : 'none';
  if (!on) { $('#uploadQueue').textContent = ''; $('#uploadStatus').textContent = '上传中'; }
  $('#pickFiles').disabled = on;
  $('#fileInput').disabled = on;
  $('#importMode').disabled = on;
  $('#targetDoc').disabled = on;
  $('#pdfMode').disabled = on;
  $('#publishBtn').disabled = on || !state.previews.length;
  $('#clearPreview').disabled = on;
}

async function uploadFiles(files) {
  if (uploading) return;
  uploading = true;
  uploadAbort = false;
  const done = [];
  setUploadUi(true);
  for (let i = 0; i < files.length; i++) {
    if (uploadAbort) break;
    const f = files[i];
    const ext = f.name.toLowerCase().slice(f.name.lastIndexOf('.'));
    const pct = Math.round((i / files.length) * 100);
    $('#uploadStatus').textContent = `上传中 ${i + 1}/${files.length} · ${pct}% · ${f.name}`;
    $('#uploadQueue').textContent = done.length ? '已完成：' + done.join('、') : '';
    if (!SUPPORTED.includes(ext)) {
      toast(`${f.name}：只支持 docx / pdf / doc / csv / txt / md`);
      continue;
    }
    $('#importCounter').textContent = `正在解析 ${i + 1}/${files.length}…`;
    try {
      const mode = $('#importMode').value || 'new';
      const target = mode === 'update' ? ($('#targetDoc').value || '') : '';
      if (mode === 'update' && !target) { toast('请先选择要更新的资料'); break; }
      const qs = `filename=${encodeURIComponent(f.name)}&mode=${encodeURIComponent(mode)}` +
        (target ? `&target_doc_id=${encodeURIComponent(target)}` : '') +
        `&pdf_mode=${encodeURIComponent($('#pdfMode').value || 'auto')}`;
      const res = await new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        currentXhr = xhr;
        xhr.open('POST', `/api/admin/import/upload?${qs}`);
        xhr.setRequestHeader('Content-Type', 'application/octet-stream');
        xhr.upload.onprogress = (ev) => {
          if (ev.lengthComputable) {
            const pct = Math.round((ev.loaded / ev.total) * 100);
            $('#uploadStatus').textContent = pct >= 100
              ? `已上传，正在解析 ${i + 1}/${files.length} · ${f.name}`
              : `上传中 ${i + 1}/${files.length} · ${pct}% · ${f.name}`;
          }
        };
        // 传输完成后服务端还要抽取（PDF 可能走 OCR/模型），百分比无法覆盖这段，单独提示
        xhr.upload.onload = () => {
          $('#uploadStatus').textContent = `已上传，正在解析 ${i + 1}/${files.length} · ${f.name}`;
        };
        xhr.onload = () => resolve({
          ok: xhr.status >= 200 && xhr.status < 300,
          status: xhr.status,
          json: () => Promise.resolve(JSON.parse(xhr.responseText || '{}')),
        });
        xhr.onabort = () => resolve({ ok: false, status: 0, aborted: true, json: () => Promise.resolve({}) });
        xhr.onerror = () => reject(new Error('网络错误'));
        xhr.send(f);
      });
      if (res.aborted) break;
      let data = null;
      try { data = await res.json(); } catch (e) {}
      if (!res.ok) throw new Error((data && data.detail) || `解析失败（${res.status}）`);
      state.previews = state.previews.filter((p) => p.doc_id !== data.doc_id);
      state.previews.push(data);
      renderPreviews();
      done.push(f.name);
      $('#uploadQueue').textContent = '已完成：' + done.join('、');
    } catch (err) {
      toast(`${f.name}：${err.message || '解析失败'}`);
    }
  }
  uploading = false;
  setUploadUi(false);
  $('#importCounter').textContent = `${state.previews.length} 个待确认`;
  if (uploadAbort) toast('已中断：未上传的文件已清空，已完成的部分保留');
}

async function publishPreviews() {
  if (!state.previews.length) return;
  $('#publishBtn').disabled = true;
  $('#publishBtn').textContent = '正在入库…';
  try {
    const jobs = state.previews.map((p) => p.job_id);
    const data = await api('/api/admin/import/publish', { jobs });
    const ok = (data.published || []).length;
    const errs = data.errors || [];
    state.previews = [];
    renderPreviews();
    await loadAll();
    toast(errs.length
      ? `已入库 ${ok} 份；${errs.length} 份失败：${errs[0].error}`
      : `已入库 ${ok} 份，用户端可检索`);
  } catch (err) {
    toast(err.message || '入库失败');
  } finally {
    $('#publishBtn').textContent = '确认入库';
    $('#publishBtn').disabled = !state.previews.length;
  }
}

async function rebuildOntology() {
  try {
    state.ontology = await api('/api/admin/ontology/rebuild', {});
    renderOntology();
    toast('本体已重建');
  } catch (err) {
    toast(err.message || '重建失败');
  }
}

async function rebuildSemantic() {
  try {
    state.semantic = await api('/api/admin/semantic/rebuild', {});
    renderSemantic();
    toast('向量索引已重建');
  } catch (err) {
    toast(err.message || '重建失败');
  }
}

async function archiveDoc(docId) {
  if (!confirm(`归档「${docId}」？\n归档后用户端不再检索该份；记录与快照保留，可随时恢复。`)) return;
  try {
    const r = await api(`/api/admin/docs/${encodeURIComponent(docId)}/archive`, {});
    await loadAll();
    toast(`已归档 ${docId}（${r.record_count} 条）`);
  } catch (err) {
    toast(err.message || '归档失败');
  }
}

async function restoreDoc(docId) {
  if (!confirm(`恢复「${docId}」？\n恢复后会自动加回用户端生效范围。`)) return;
  try {
    const r = await api(`/api/admin/archives/${encodeURIComponent(docId)}/restore`, {});
    await loadAll();
    toast(r.copied ? `已恢复为副本：${r.restored_as}` : `已恢复 ${docId}`);
  } catch (err) {
    toast(err.message || '恢复失败');
  }
}

async function purgeDoc(docId) {
  if (!confirm(`彻底删除「${docId}」？\n会从内置 CIR 真正移除该份全部记录与归档快照，不可恢复。\n如需保留请改用「恢复」。`)) return;
  try {
    await api(`/api/admin/archives/${encodeURIComponent(docId)}`, null, 'DELETE');
    await loadAll();
    toast(`已彻底删除 ${docId}`);
  } catch (err) {
    toast(err.message || '彻底删除失败');
  }
}

$('#docList').addEventListener('change', (e) => {
  const cb = e.target.closest('input[data-doc]');
  if (!cb) return;
  if (cb.checked) state.draft.add(cb.dataset.doc);
  else state.draft.delete(cb.dataset.doc);
  renderDocs();
});

$('#fileInput').addEventListener('change', (e) => {
  const files = [...(e.target.files || [])];
  e.target.value = '';
  if (files.length) uploadFiles(files);
});

$('#pickFiles').addEventListener('click', () => $('#fileInput').click());
$('#abortBtn').addEventListener('click', () => { uploadAbort = true; if (currentXhr) currentXhr.abort(); });
$('#starBtn').addEventListener('click', () => { $('#starPanel').hidden = !$('#starPanel').hidden; });
document.addEventListener('click', (e) => {
  const b = e.target.closest('[data-open-dir]');
  if (!b) return;
  api(`/api/admin/open-dir?which=${encodeURIComponent(b.dataset.openDir)}`)
    .then(() => toast('已打开目录'))
    .catch((err) => toast(err.message || '打开失败'));
});
$('#importMode').addEventListener('change', () => {
  $('#targetDoc').style.display = $('#importMode').value === 'update' ? '' : 'none';
});
$('#publishBtn').addEventListener('click', publishPreviews);
$('#clearPreview').addEventListener('click', () => {
  state.previews = [];
  renderPreviews();
});
$('#previewList').addEventListener('click', (e) => {
  const btn = e.target.closest('[data-drop]');
  if (!btn) return;
  state.previews.splice(Number(btn.dataset.drop), 1);
  renderPreviews();
});
$('#docList').addEventListener('click', (e) => {
const btn = e.target.closest('[data-archive-doc]');
  if (!btn) return;
  archiveDoc(btn.dataset.archiveDoc);
});
$('#archiveList').addEventListener('click', (e) => {
  const restore = e.target.closest('[data-restore-doc]');
  if (restore) { restoreDoc(restore.dataset.restoreDoc); return; }
  const purge = e.target.closest('[data-purge-doc]');
  if (purge) purgeDoc(purge.dataset.purgeDoc);
});
$('#saveBtn').addEventListener('click', save);
$('#rebuildOntology').addEventListener('click', rebuildOntology);
$('#rebuildSemantic').addEventListener('click', rebuildSemantic);
$('#themeBtn').addEventListener('click', toggleTheme);

applyThemeIcon();
loadAll().catch((err) => toast(err.message || '加载失败'));
