'use strict';

const state = {
  sessions: [],
  sessionId: null,
  session: null,
  messages: [],
  docs: [],
  health: null,
  busy: false,
  scopeTimer: null,
  scopeSeq: 0,
};

const $ = (sel, root = document) => root.querySelector(sel);

function esc(v) {
  return String(v == null ? '' : v).replace(/[&<>"']/g, (c) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));
}

let toastTimer = null;

function toast(msg) {
  const el = $('#toast');
  el.textContent = msg;
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.hidden = true; }, 3600);
}

/* ── 请求与忙碌态 ─────────────────────────────────────── */

function detailText(detail) {
  if (typeof detail === 'string') return detail;
  if (Array.isArray(detail)) return detail.map((d) => d.msg || '').filter(Boolean).join('；');
  return '请求失败';
}

async function api(path, body = null, method = null) {
  const m = method || (body === null ? 'GET' : 'POST');
  const res = await fetch(path, {
    method: m,
    headers: body ? { 'Content-Type': 'application/json' } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  let data = null;
  try { data = await res.json(); } catch (e) { /* 非 JSON 响应 */ }
  if (!res.ok) throw new Error(detailText(data && data.detail) || `请求失败（${res.status}）`);
  return data;
}

let busyCount = 0;

function busy(on) {
  busyCount = Math.max(0, busyCount + (on ? 1 : -1));
  const bar = $('#progress');
  if (busyCount) {
    bar.hidden = false;
    bar.style.width = '72%';
    document.body.classList.add('is-busy');
  } else {
    bar.style.width = '100%';
    document.body.classList.remove('is-busy');
    setTimeout(() => { bar.hidden = true; bar.style.width = '0'; }, 280);
  }
}

async function run(fn) {
  if (state.busy) return false;
  state.busy = true;
  busy(true);
  try {
    await fn();
    return true;
  } catch (err) {
    toast(err && err.message ? err.message : '出错了，请再试一次');
    return false;
  } finally {
    state.busy = false;
    busy(false);
  }
}

/* ── 主题 ─────────────────────────────────────────────── */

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

/* ── 格式化 ───────────────────────────────────────────── */

function fmtSource(src) {
  if (!src || !src.doc_id) return '出处未标注';
  const loc = src.para != null ? `第 ${src.para} 段`
    : (src.page != null ? `第 ${src.page} 页`
      : (src.row != null ? `第 ${src.row} 行` : '位置未标注'));
  return `${src.doc_id} · ${loc}`;
}

function highlightText(text, terms) {
  if (!text) return '';
  let out = esc(text);
  const list = [...new Set((terms || []).filter(Boolean))]
    .sort((a, b) => b.length - a.length);
  for (const t of list) {
    const e = esc(t);
    if (!e) continue;
    out = out.split(e).join(`<mark>${e}</mark>`);
  }
  return out;
}

function matchBadge(n) {
  const label = n > 0 ? `命中 ${n} 项` : '名称/类目匹配';
  const cls = n >= 2 ? 'strong' : (n === 1 ? 'mid' : 'weak');
  return `<span class="match-badge ${cls}" title="命中项数越多，依据越充分；这不是概率评分">${label}</span>`;
}

function fmtComp(c) {
  if (!c || !c.herb) return '';
  let dose = '';
  if (c.dose != null) {
    const max = c.dose_max != null && c.dose_max !== c.dose ? `–${c.dose_max}` : '';
    dose = `${c.dose}${max}${c.unit || ''}`;
  }
  return `<span class="herb">${esc(c.herb)}${dose ? ` <b>${esc(dose)}</b>` : ''}</span>`;
}

function fmtTime(ts) {
  if (!ts) return '';
  const d = new Date(ts * 1000);
  const now = new Date();
  const sameDay = d.toDateString() === now.toDateString();
  const hh = String(d.getHours()).padStart(2, '0');
  const mm = String(d.getMinutes()).padStart(2, '0');
  return sameDay ? `${hh}:${mm}` : `${d.getMonth() + 1}-${d.getDate()}`;
}

const FIELD_LABEL = {
  indications: '主治',
  contraindications: '禁忌',
  cautions: '注意',
  unparsed: '原文片段',
};

function warnBox(c) {
  const items = [...(c.structured || []), ...(c.unparsed || [])]
    .filter((x) => x && x.raw && x.field !== 'indications')
    .slice(0, 6);
  if (items.length) {
    return `<div class="warn-box">
      <div class="warn-head">原文约束 · 未润色</div>
      ${items.map((x) => `<p><span class="warn-field">${esc(FIELD_LABEL[x.field] || x.field)}</span>${esc(x.raw)}${x.in_quote === false ? ' <em class="muted">（原文片段未含此段，按页码回查）</em>' : ''}</p>`).join('')}
    </div>`;
  }
  if (c && c.missing) {
    return `<div class="warn-box">
      <div class="warn-head">安全边界</div>
      <p>该条未记载禁忌（原文未提及），不能据此认为安全。</p>
    </div>`;
  }
  return '';
}

/* ── 侧栏 / 顶栏 ──────────────────────────────────────── */

function renderSidebar() {
  const list = $('#sessionList');
  if (!state.sessions.length) {
    list.innerHTML = '<div class="session-empty">还没有对话。<br>点「新对话」开始。</div>';
    return;
  }
  list.innerHTML = state.sessions.map((s) => `
    <div class="session-item ${s.session_id === state.sessionId ? 'active' : ''}"
         data-session="${esc(s.session_id)}" role="button" tabindex="0">
      <span class="session-text">
        <span class="session-title">${esc(s.title || '新对话')}</span>
        <span class="session-meta">${esc(fmtTime(s.updated_at))} · ${s.message_count} 条</span>
      </span>
      <button class="session-del" type="button" data-del="${esc(s.session_id)}"
              aria-label="删除对话" title="删除对话">×</button>
    </div>`).join('');
}

function renderTopbar() {
  const s = state.session;
  const current = state.sessions.find((x) => x.session_id === state.sessionId);
  $('#sessionTitle').textContent = (current && current.title) || '新对话';
  const turns = (s && s.turns) || 0;
  const pr = s && s.priority ? ` · 主症 ${s.priority}` : '';
  $('#memoryPill').textContent = `记忆 ${turns} 轮${pr}`;
  $('#resetBtn').disabled = !state.messages.length;
}

function closeSidebar() {
  $('#sidebar').classList.remove('open');
  $('#scrim').classList.remove('open');
}

function openSidebar() {
  $('#sidebar').classList.add('open');
  $('#scrim').classList.add('open');
}

/* ── 数据范围 ─────────────────────────────────────────── */

function currentScope() {
  if (state.session && state.session.scope) return [...state.session.scope];
  return state.docs.map((d) => d.doc_id);
}

function scopeStats(scope = currentScope()) {
  const picked = state.docs.filter((d) => scope.includes(d.doc_id));
  return {
    count: picked.length,
    records: picked.reduce((sum, d) => sum + (d.record_count || 0), 0),
    inputCount: state.docs.length,
  };
}

function renderScope() {
  const box = $('#scopeList');
  const scope = currentScope();
  box.innerHTML = state.docs.map((d) => {
    const on = scope.includes(d.doc_id);
    return `<label class="scope-item ${on ? 'is-on' : ''}">
      <input type="checkbox" data-doc="${esc(d.doc_id)}" ${on ? 'checked' : ''}>
      <span class="scope-box" aria-hidden="true"></span>
      <span class="scope-text">
        <span class="scope-name">${esc(d.doc_id)}</span>
        <span class="scope-meta">${d.record_count} 条 · ${esc(d.trust_level || '未标注')}</span>
      </span>
    </label>`;
  }).join('');

  const s = scopeStats(scope);
  $('#scopeCounter').textContent = `${s.count} / ${s.inputCount}`;
  $('#scopeAll').disabled = s.count >= s.inputCount;
  $('#scopeNone').disabled = s.count <= 1;

  const alert = $('#scopeAlert');
  if (state.activeChanged) {
    alert.hidden = false;
    alert.textContent = '开发端已调整生效数据集。本对话仍按创建时的范围；新建对话可应用新范围。';
  } else {
    alert.hidden = true;
    alert.textContent = '';
  }
}

function renderEvidence() {
  const scope = currentScope();
  const s = scopeStats(scope);
  let answer = null;
  for (let i = state.messages.length - 1; i >= 0; i -= 1) {
    const m = state.messages[i];
    if (m.role === 'assistant' && m.kind === 'answer' && m.payload && m.payload.answer) {
      answer = m.payload.answer;
      break;
    }
  }
  const rows = [['本轮范围', `${s.count} 份 · ${s.records} 条`]];
  if (answer) {
    const docsHit = new Set([
      ...(answer.packs || []).map((p) => (p.source || {}).doc_id),
      ...(answer.regimen || []).map((r) => (r.source || {}).doc_id),
      ...(answer.qa || []).map((r) => (r.source || {}).doc_id),
    ].filter(Boolean));
    rows.push(['结果来自', `${docsHit.size} 份资料`]);
    rows.push(['候选记载', `${(answer.packs || []).length} 条方药/技术 · ${(answer.regimen || []).length} 条针灸 · ${(answer.qa || []).length} 条问答`]);
    const redacted = (answer.packs || []).filter((p) => p.redacted > 0).length;
    if (redacted) rows.push(['已隐去', `${redacted} 条含无法回查内容`]);
  }
  rows.push(['核对方式', '逐字回查原文']);
  $('#evidenceList').innerHTML = rows.map(
    ([k, v]) => `<div><dt>${esc(k)}</dt><dd>${esc(v)}</dd></div>`,
  ).join('');

  const box = $('#safetyBox');
  const blocks = (answer && answer.block_details) || [];
  const cautions = (answer && answer.caution_details) || [];
  if (!blocks.length && !cautions.length) {
    box.hidden = true;
    box.innerHTML = '';
    return;
  }
  box.hidden = false;
  box.innerHTML = [
    blocks.length ? `<div class="safety-side-item danger">
      <strong>禁忌 · 已移出候选（${blocks.length}）</strong>
      ${blocks.slice(0, 3).map((d) => `<p>${esc(d.title)}：${esc(d.why)}</p>`).join('')}
    </div>` : '',
    cautions.length ? `<div class="safety-side-item caution">
      <strong>需医师判断（${cautions.length}）</strong>
      ${cautions.slice(0, 3).map((d) => `<p>${esc(d.title)}：${esc(d.why)}</p>`).join('')}
    </div>` : '',
  ].join('');
}

/* ── 回显块 ───────────────────────────────────────────── */

function previewHtml(preview) {
  if (!preview) return '';
  const names = preview.names || [];
  const regs = preview.regimen || [];
  if (!names.length && !regs.length) return '';
  return `<div class="preview">
    <div class="preview-head"><span class="dot-live"></span>确认前先看一眼</div>
    ${names.length ? `<p>已有 <strong>${preview.name_count}</strong> 条方药/技术记载可能相关：</p>
      <div class="mini-chips">${names.map((n) => `<span class="mini-chip">${esc(n)}</span>`).join('')}</div>` : ''}
    ${regs.length ? `<p>针灸处方共 ${preview.regimen_total} 条，前 ${regs.length} 条：</p>
      <div class="mini-chips">${regs.map((it) => `<span class="mini-chip">${esc(it.disease)} / ${esc(it.syndrome)} · ${esc(it.counts)}</span>`).join('')}</div>` : ''}
  </div>`;
}

function clarifyCard(payload) {
  const c = payload.clarify;
  if (!c) return '';
  const dirs = c.directions || [];
  const opts = c.options || [];
  if (!dirs.length && !opts.length) return '';
  return `<div class="priority-card">
    <h3>先补充一点</h3>
    <p>${esc(c.question)}</p>
    ${dirs.length ? `<div class="mini-chips" style="margin:10px 0">${dirs.map((d) => `<span class="mini-chip">${esc(d)}</span>`).join('')}</div>` : ''}
    ${opts.length ? `<div class="priority-options">
      ${opts.map((o) => `<button type="button" class="priority-opt" data-clarify="${esc(o)}">${esc(o)}</button>`).join('')}
    </div>` : ''}
    <p class="priority-hint">${esc(c.hint)}</p>
  </div>`;
}

function priorityCard(payload) {
  const pr = payload.priority_ask;
  if (!pr || !pr.options || !pr.options.length) return '';
  return `<div class="priority-card">
    <h3>先确认主次</h3>
    <p>${esc(pr.question)}</p>
    <div class="priority-options">
      ${pr.options.map((o) => `<button type="button" class="priority-opt" data-priority="${esc(o)}">${esc(o)}</button>`).join('')}
      <button type="button" class="priority-opt" data-priority="">说不清 / 差不多</button>
    </div>
    <p class="priority-hint">${esc(pr.hint)}</p>
  </div>`;
}

function echoBlock(payload, interactive) {
  const s = payload.session || {};
  const slots = s.slots || {};
  const symptoms = slots.symptoms || [];
  const surfaces = slots.surfaces || [];
  const items = surfaces.length
    ? surfaces
    : symptoms.map((x) => ({ surface: x, canonicals: [x] }));
  const sem = payload.semantic || s.semantic || [];

  const chips = items.map((g, i) => {
    const cans = [...new Set(g.canonicals || [])].filter((c) => c && c !== g.surface);
    return `<span class="chip"><span class="chip-num">${i + 1}</span>${esc(g.surface)}${cans.length ? `<em>${esc(cans.join('、'))}</em>` : ''}</span>`;
  }).join('');

  const facts = [
    ['duration', '病程'], ['trigger', '诱因'], ['tongue', '舌象'], ['pulse', '脉象'],
  ].filter(([k]) => slots[k]).map(
    ([k, label]) => `<span class="fact"><span>${label}</span>${esc(slots[k])}</span>`,
  ).join('');

  const negated = (s.negated || []).length
    ? `<div class="echo-line"><span class="tag red">已排除</span>${(s.negated || []).map(esc).join('、')}</div>`
    : '';
  const unknown = (s.unknown || []).length && !sem.length
    ? `<div class="echo-line"><span class="tag amber">没听出来</span>${(s.unknown || []).map(esc).join('、')}，可以换个常见说法，或先跳过。</div>`
    : '';
  const priority = s.priority
    ? `<div class="echo-line"><span class="tag blue">主症</span>${esc(s.priority)}（只记录，不改变本轮排序）</div>`
    : '';
  const semantic = sem.length
    ? `<div class="echo-line"><span class="tag blue">语义召回${payload.semantic_source === 'model' || s.semantic_source === 'model' ? ' · 4B复核' : ''}</span>${sem.map((x) => `${esc(x.canonical)}<em class="score">${Number(x.score || 0).toFixed(2)}</em>`).join('、')}（仅作检索线索，未当作你说过的症状）</div>`
    : '';
  const fb = payload.fallback || s.fallback;
  const fallback = (fb && fb.used)
    ? `<div class="echo-line"><span class="tag blue">模型兜底</span>${esc((fb.symptoms || []).join('、') || '——')}${(fb.negated || []).length ? `；排除 ${esc(fb.negated.join('、'))}` : ''}（只做词表归一，未诊断）</div>`
    : '';

  const actions = interactive ? `<div class="actions">
      <button class="btn primary" data-action="confirm" ${(symptoms.length || sem.length) ? '' : 'disabled'}>对，查看完整结果</button>
      <button class="btn ghost" data-action="undo">撤回上一步</button>
    </div>` : '';

  return `<section class="block echo rise">
    <div class="block-kicker">第 1 步 · 确认理解</div>
    <h2 class="block-title">我理解到 ${items.length} 点</h2>
    ${items.length ? `<div class="chips">${chips}</div>` : (sem.length
      ? '<p class="muted">规则没直接认出症状词，先用语义召回找线索。</p>'
      : '<p class="muted">我还没听出具体的症状名词，能再说说哪里不舒服吗？</p>')}
    ${facts ? `<div class="facts">${facts}</div>` : ''}
    ${negated}${unknown}${priority}${semantic}${fallback}
    ${previewHtml(payload.preview)}
    ${interactive ? clarifyCard(payload) : ''}
    ${interactive ? priorityCard(payload) : ''}
    ${actions}
    <details class="raw"><summary>系统回显原文</summary><pre>${esc(payload.text || '')}</pre></details>
  </section>`;
}

/* ── 结果块 ───────────────────────────────────────────── */

function quoteBlock(text) {
  if (!text) return '';
  return `<div class="quote-wrap">
    <blockquote class="quote">${esc(text)}</blockquote>
    <button type="button" class="text-btn" data-action="expand">展开原文</button>
  </div>`;
}

function packCard(p) {
  const isFormula = p.record_type === 'formula';
  const composition = (p.composition || []).map(fmtComp).filter(Boolean).join('');
  const matched = (p.matched || []).length
    ? `<div class="matched"><span class="label">命中</span>${p.matched.map((m) => `<span class="mini-chip">${esc(m)}</span>`).join('')}</div>`
    : '';
  const points = (!isFormula && (p.points || []).length)
    ? `<div class="field"><span class="label">穴位</span><div class="mini-chips">${p.points.map((x) => `<span class="mini-chip point">${esc(x)}</span>`).join('')}</div></div>`
    : '';
  const steps = (!isFormula && p.steps)
    ? `<div class="field"><span class="label">操作步骤</span><p>原文含 ${p.steps} 项步骤；操作需由专业人员执行。</p></div>`
    : '';
  const modification = (p.modification || []).length
    ? `<div class="field"><span class="label">加减（原文）</span><p>${p.modification.map(esc).join('；')}</p></div>`
    : '';
  const cases = (p.cases || []).length
    ? `<div class="field"><span class="label">附医案 · 经验层</span>${p.cases.map((c) => `<p class="case">${esc(c.text)}</p>`).join('')}</div>`
    : '';
  const seeAlso = (p.see_also || []).length
    ? `<div class="see-also">另见：${p.see_also.map(esc).join('；')}</div>`
    : '';

  return `<article class="card">
    <header class="card-head">
      <span class="badge ${isFormula ? 'blue' : 'slate'}">${esc(p.type_label || '记载')}</span>
      <h3>${esc(p.title)}</h3>
      ${p.expert ? `<span class="expert">${esc(p.expert)}</span>` : ''}
      ${matchBadge((p.matched || []).length)}
    </header>
    <p class="summary">${highlightText(p.summary, p.matched)}</p>
    ${matched}
    ${composition ? `<div class="field"><span class="label">组成（原文）</span><p class="herbs">${composition}</p></div>` : ''}
    ${p.indications ? `<div class="field"><span class="label">主治（原文）</span><p>${highlightText(p.indications, p.matched)}</p></div>` : ''}
    ${p.usage ? `<div class="field"><span class="label">用法（原文）</span><p>${esc(p.usage)}</p></div>` : ''}
    ${modification}
    ${points}
    ${steps}
    ${cases}
    ${warnBox(p.constraints)}
    <footer class="source">
      <div class="source-line"><span class="label">出处</span>${esc(fmtSource(p.source))}</div>
      ${quoteBlock(p.quote)}
      <div class="verify">${p.redacted ? `有 ${p.redacted} 处内容无法在原文逐字回查，已隐去。` : '以上字段均可在原文逐字回查。'}</div>
      ${seeAlso}
    </footer>
  </article>`;
}

function regimenCard(r) {
  const matched = r.matched || [];
  const groups = ['主方', '辅方', '处方'].map((g) => {
    const pts = ((r.points || {})[g]) || [];
    if (!pts.length) return '';
    return `<div class="point-group">
      <span class="label">${g} · ${pts.length} 穴</span>
      <div class="mini-chips">${pts.map((p) => `<span class="mini-chip point">${esc(p)}</span>`).join('')}</div>
    </div>`;
  }).join('');

  return `<article class="card">
    <header class="card-head">
      <span class="badge teal">针灸处方</span>
      <h3>${esc(r.disease)} / ${esc(r.syndrome)}</h3>
      ${matchBadge(matched.length)}
    </header>
    ${r.symptoms ? `<div class="field"><span class="label">症状（原文）</span><p>${highlightText(r.symptoms, matched)}</p></div>` : ''}
    ${r.tongue_pulse ? `<div class="field"><span class="label">舌脉（原文）</span><p>${esc(r.tongue_pulse)}</p></div>` : ''}
    ${r.treatment ? `<div class="field"><span class="label">治则（原文）</span><p>${highlightText(r.treatment, matched)}</p></div>` : ''}
    ${groups}
    <footer class="source">
      <div class="source-line"><span class="label">出处</span>${esc(fmtSource(r.source))}</div>
      ${quoteBlock(r.quote)}
      <div class="verify">穴位与症状均可在原文逐字回查。</div>
    </footer>
  </article>`;
}

function qaCard(r) {
  return `<article class="card qa-card">
    <header class="card-head">
      <span class="badge teal">资料问答</span>
      <h3>Q：${esc(r.question)}</h3>
    </header>
    <p class="summary">A：${esc(r.answer)}</p>
    ${r.tags ? `<div class="field"><span class="label">标签</span><p>${esc(r.tags)}</p></div>` : ''}
    <footer class="source">
      <div class="source-line"><span class="label">出处</span>${esc(fmtSource(r.source))}</div>
      <div class="verify">来自上传资料的问答记载，不是诊断结论。</div>
    </footer>
  </article>`;
}

function indexStrip(packs) {
  if (packs.length < 2) return '';
  return `<div class="preview">
    <div class="preview-head">先看有哪些</div>
    <div class="mini-chips">${packs.slice(0, 6).map((p, i) => `<span class="mini-chip">${i + 1}. ${esc(p.title)}</span>`).join('')}${packs.length > 6 ? `<span class="mini-chip">另有 ${packs.length - 6} 条</span>` : ''}</div>
  </div>`;
}

function safetyHtml(answer) {
  const blockOf = (d) => `<div class="safety-item">
    <p><strong>${esc(d.title)}</strong><span class="muted">${esc(fmtSource(d.source))}</span></p>
    <p>${esc(d.why)}。${esc(d.advice || '需医师判断')}</p>
  </div>`;
  const blocks = (answer.block_details || []).map(blockOf).join('');
  const cautions = (answer.caution_details || []).map(blockOf).join('');
  return `${blocks ? `<section class="safety-band danger">
      <header><span class="safety-icon" aria-hidden="true">!</span><h3>禁忌 · 已移出候选</h3></header>
      ${blocks}
    </section>` : ''}
    ${cautions ? `<section class="safety-band caution">
      <header><span class="safety-icon" aria-hidden="true">!</span><h3>需注意 · 可看，但需医师判断</h3></header>
      ${cautions}
    </section>` : ''}`;
}

function rangeLine(answer, payload) {
  const scope = (payload.session && payload.session.scope) || currentScope();
  const s = scopeStats(scope);
  const hit = new Set([
    ...(answer.packs || []).map((p) => (p.source || {}).doc_id),
    ...(answer.regimen || []).map((r) => (r.source || {}).doc_id),
    ...(answer.qa || []).map((r) => (r.source || {}).doc_id),
  ].filter(Boolean));
  return `本轮范围：${s.count} 份、${s.records} 条记录；结果来自其中 ${hit.size} 份。未选中的资料不参与回答。`;
}

function answerBlock(payload, interactive) {
  const answer = payload.answer;
  if (!answer) {
    return `<section class="block result rise">
      <div class="block-kicker">第 2 步 · 文献结果</div>
      <pre class="summary">${esc(payload.text || '')}</pre>
    </section>`;
  }

  const stage = (payload.session && payload.session.stage) || '';
  if (answer.refused) {
    return `<section class="block result rise">
      <div class="block-kicker">安全边界</div>
      <h2 class="result-title">这个问题不在可回答范围</h2>
      <p class="result-sub">系统不调剂量、不判预后、不下诊断。</p>
      <div class="refusal"><pre>${esc(answer.text || '')}</pre></div>
      ${interactive ? `<div class="actions">
        <button class="btn ghost" data-action="restart">重新描述</button>
      </div>` : ''}
    </section>`;
  }

  const packs = answer.packs || [];
  const regimen = answer.regimen || [];
  const qa = answer.qa || [];
  const total = packs.length + regimen.length + qa.length;
  const syms = ((payload.session || {}).slots || {}).symptoms || [];
  const title = total
    ? `按你确认的 ${syms.length} 点，查到 ${total} 条记载`
    : '这次没有查到直接对应的记载';
  const note = stage === 'stopped'
    ? '<p class="note">你已连续纠正两轮，系统按当前理解给出结果。</p>'
    : '';

  const body = total
    ? `${indexStrip(packs)}
      ${packs.length ? `<div class="cards">${packs.map(packCard).join('')}</div>` : ''}
      ${qa.length ? `<div class="cards">${qa.map(qaCard).join('')}</div>` : ''}
      ${regimen.length ? `<section class="regimen-group">
        <div class="section-head"><h3>针灸处方</h3><span>病证教材 · 录入层 · 不含操作规范</span></div>
        <div class="cards">${regimen.map(regimenCard).join('')}</div>
      </section>` : ''}`
    : `<div class="preview">
        <div class="preview-head">可能的原因</div>
        <p>可能是未收录，也可能是说法不同。可以换一个常见说法，或在右侧扩大数据范围后再试。</p>
        <p>文献里没有对应记载，不等于你的情况不存在；不舒服请及时就医。</p>
      </div>`;

  return `<section class="block result rise">
    <div class="block-kicker">第 2 步 · 文献结果</div>
    <h2 class="result-title">${esc(title)}</h2>
    <p class="result-sub">文献记载的对应关系，不是诊断结论。${total ? '每个字段都能回到原文。' : ''}</p>
    ${note}
    <p class="range-line">${esc(rangeLine(answer, payload))}</p>
    ${safetyHtml(answer)}
    ${body}
    ${interactive ? `<div class="actions">
      <button class="btn ghost" data-action="reconfirm">按当前范围重新查看</button>
      <button class="btn ghost" data-action="restart">重新描述</button>
    </div>` : ''}
    <details class="raw"><summary>查看完整回答原文</summary><pre>${esc(payload.text || answer.text || '')}</pre></details>
  </section>`;
}

function composerHtml() {
  return `<form class="composer" data-role="correct" autocomplete="off">
    <label class="sr-only" for="correctionInput">纠正或补充</label>
    <input id="correctionInput" class="composer-input" name="text" maxlength="200"
           placeholder="哪里不对？例如：不是夜里出汗，是一动就出汗">
    <button class="btn pill" type="submit">发送</button>
  </form>
  <p class="composer-hint">需要换一个话题，点左侧「新对话」；只想清空本轮上下文，点顶部「重置记忆」。</p>`;
}

/* ── 主视图 ───────────────────────────────────────────── */

function renderThread(scroll = false) {
  const thread = $('#thread');
  const empty = $('#emptyState');
  const hasMessages = state.messages.length > 0;
  document.body.classList.toggle('has-thread', hasMessages);
  $('#hero').hidden = hasMessages;
  empty.hidden = hasMessages;

  if (!hasMessages) {
    thread.innerHTML = '';
    return;
  }

  const stage = (state.session && state.session.stage) || 'new';
  let lastAssistant = -1;
  state.messages.forEach((m, i) => {
    if (m.role === 'assistant') lastAssistant = i;
  });

  const parts = [];
  state.messages.forEach((m, i) => {
    if (m.role === 'user') {
      parts.push(`<div class="msg user"><div class="msg-bubble">${esc(m.text)}</div></div>`);
      return;
    }
    if (m.role === 'system') {
      parts.push(`<div class="notice">${esc(m.text)}</div>`);
      return;
    }
    const payload = m.payload || {};
    if (m.kind === 'echo') {
      const interactive = i === lastAssistant && stage === 'confirm';
      parts.push(`<div class="msg assistant">${echoBlock(payload, interactive)}</div>`);
    } else if (m.kind === 'answer') {
      const interactive = i === lastAssistant && (stage === 'answered' || stage === 'stopped');
      parts.push(`<div class="msg assistant">${answerBlock(payload, interactive)}</div>`);
    } else {
      parts.push(`<div class="msg assistant"><section class="block"><pre class="summary">${esc(m.text)}</pre></section></div>`);
    }
  });

  if (lastAssistant >= 0 && ['confirm', 'answered', 'stopped'].includes(stage)) {
    parts.push(composerHtml());
  }

  thread.innerHTML = parts.join('');
  if (scroll) {
    requestAnimationFrame(() => {
      // 滚到新回复的开头，而不是滚到页面最底部；
      // 否则用户一提交就被推到输入框，看不到答案第一行。
      const blocks = thread.querySelectorAll('.block');
      const el = blocks.length ? blocks[blocks.length - 1] : thread.lastElementChild;
      if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' });
    });
  }
}

function renderAll(scroll = false) {
  renderSidebar();
  renderTopbar();
  renderScope();
  renderEvidence();
  renderThread(scroll);
}

/* ── 数据加载 ─────────────────────────────────────────── */

async function loadHealth() {
  const h = await api('/api/health');
  state.health = h;
  $('#heroStats').innerHTML = [
    [h.records, '条可回查记载'],
    [h.docs, '份入库资料'],
    [h.active_docs, '份当前生效'],
  ].map(([n, label]) => `<div class="stat"><strong>${n}</strong><span>${label}</span></div>`).join('');
}

async function loadDocs() {
  const data = await api('/api/docs');
  state.docs = data.docs || [];
}

async function loadSessions() {
  const data = await api('/api/sessions');
  state.sessions = data.sessions || [];
}

async function applySession(data, scroll = false) {
  state.sessionId = data.session.session_id;
  state.session = data.session;
  state.messages = data.messages || [];
  state.activeChanged = !!data.active_changed;
  if (data.active_docs) {
    const before = state.docs.map((d) => d.doc_id);
    const same = before.length === data.active_docs.length
      && data.active_docs.every((id) => before.includes(id));
    if (!same) await loadDocs();
  }
  renderAll(scroll);
}

async function loadSession(sid) {
  const data = await api(`/api/sessions/${encodeURIComponent(sid)}`);
  await applySession(data);
}

async function createSession() {
  const data = await api('/api/sessions', {});
  await loadSessions();
  await applySession(data);
}

async function refreshSessions() {
  const currentTitle = $('#sessionTitle').textContent;
  await loadSessions();
  renderSidebar();
  renderTopbar();
  if (currentTitle !== $('#sessionTitle').textContent) renderTopbar();
}

/* ── 流程 ─────────────────────────────────────────────── */

async function doAsk(text) {
  await run(async () => {
    if (!state.sessionId) await createSession();
    if (!currentScope().length) {
      toast('至少选择一份资料');
      return;
    }
    const data = await api(`/api/sessions/${state.sessionId}/describe`, { text });
    await applySession(data, true);
    await refreshSessions();
  });
}

async function doConfirm() {
  if (!state.sessionId) return;
  await run(async () => {
    const data = await api(`/api/sessions/${state.sessionId}/confirm`, {}, 'POST');
    await applySession(data, true);
    await refreshSessions();
  });
}

async function doCorrect(text) {
  if (!state.sessionId) return;
  await run(async () => {
    const data = await api(`/api/sessions/${state.sessionId}/correct`, { text });
    await applySession(data, true);
    await refreshSessions();
  });
}

async function doUndo() {
  if (!state.sessionId) return;
  await run(async () => {
    const data = await api(`/api/sessions/${state.sessionId}/undo`, {}, 'POST');
    if (!data.ok) {
      toast('没有可回退的上一步');
      return;
    }
    await applySession(data, true);
    await refreshSessions();
  });
}

async function doPriority(symptom) {
  if (!state.sessionId) return;
  await run(async () => {
    const data = await api(`/api/sessions/${state.sessionId}/priority`, { symptom });
    await applySession(data, true);
    await refreshSessions();
  });
}

async function doNewChat() {
  await run(async () => {
    await createSession();
    closeSidebar();
    $('#askInput').focus();
  });
}

async function doReset() {
  if (!state.sessionId || !state.messages.length) return;
  if (!confirm('清空当前对话的记忆与消息？对话会保留在左侧。')) return;
  await run(async () => {
    const data = await api(`/api/sessions/${state.sessionId}/reset`, {}, 'POST');
    await applySession(data);
    await refreshSessions();
    toast('已重置当前对话');
    $('#askInput').focus();
  });
}

async function doDelete(sid) {
  if (!confirm('删除这个对话？删除后不能恢复。')) return;
  await run(async () => {
    await api(`/api/sessions/${encodeURIComponent(sid)}`, null, 'DELETE');
    await loadSessions();
    if (sid === state.sessionId) {
      if (state.sessions.length) await loadSession(state.sessions[0].session_id);
      else await createSession();
    } else {
      renderSidebar();
    }
  });
}

let scopeTimer = null;
let scopeSeq = 0;

async function applyScope(scope) {
  if (!state.sessionId) return;
  const seq = ++scopeSeq;
  busy(true);
  try {
    const data = await api(`/api/sessions/${state.sessionId}/scope`, { scope });
    if (seq !== scopeSeq) return;
    await applySession(data, true);
  } catch (err) {
    toast(err && err.message ? err.message : '范围更新失败');
    await loadSession(state.sessionId);
  } finally {
    busy(false);
  }
}

function scheduleScope(scope) {
  clearTimeout(scopeTimer);
  scopeTimer = setTimeout(() => { applyScope(scope); }, 320);
}

/* ── 事件 ─────────────────────────────────────────────── */

function bindEvents() {
  $('#askForm').addEventListener('submit', (e) => {
    e.preventDefault();
    const input = $('#askInput');
    const text = (input.value || '').trim();
    if (!text) { input.focus(); return; }
    input.value = '';
    doAsk(text);
  });

  $('#newChat').addEventListener('click', doNewChat);
  $('#resetBtn').addEventListener('click', doReset);
  $('#themeBtn').addEventListener('click', toggleTheme);
  $('#menuBtn').addEventListener('click', openSidebar);
  $('#sidebarClose').addEventListener('click', closeSidebar);
  $('#scrim').addEventListener('click', closeSidebar);

  $('#sessionList').addEventListener('click', (e) => {
    const del = e.target.closest('[data-del]');
    if (del) {
      e.stopPropagation();
      doDelete(del.dataset.del);
      return;
    }
    const item = e.target.closest('[data-session]');
    if (item) {
      run(async () => {
        await loadSession(item.dataset.session);
        closeSidebar();
      });
    }
  });

  $('#sessionList').addEventListener('keydown', (e) => {
    if (e.key !== 'Enter' && e.key !== ' ') return;
    if (e.target.closest('[data-del]')) return;
    const item = e.target.closest('[data-session]');
    if (!item) return;
    e.preventDefault();
    run(async () => {
      await loadSession(item.dataset.session);
      closeSidebar();
    });
  });

  $('#scopeList').addEventListener('change', () => {
    const scope = [...document.querySelectorAll('#scopeList input:checked')]
      .map((x) => x.dataset.doc);
    if (!scope.length) {
      toast('至少保留一份资料');
      renderScope();
      return;
    }
    state.session.scope = scope;
    renderScope();
    renderEvidence();
    scheduleScope(scope);
  });

  $('#scopeAll').addEventListener('click', () => {
    const scope = state.docs.map((d) => d.doc_id);
    state.session.scope = scope;
    renderScope();
    renderEvidence();
    scheduleScope(scope);
  });

  $('#scopeNone').addEventListener('click', () => {
    toast('至少保留一份资料');
  });

  document.addEventListener('submit', (e) => {
    const form = e.target.closest('form[data-role="correct"]');
    if (!form) return;
    e.preventDefault();
    const input = form.querySelector('input[name="text"]');
    const text = (input.value || '').trim();
    if (!text) { input.focus(); return; }
    input.value = '';
    doCorrect(text);
  });

  document.addEventListener('click', (e) => {
    const clarify = e.target.closest('[data-clarify]');
    if (clarify) {
      doCorrect(clarify.dataset.clarify);
      return;
    }
    const priority = e.target.closest('[data-priority]');
    if (priority) {
      doPriority(priority.dataset.priority);
      return;
    }
    const expand = e.target.closest('[data-action="expand"]');
    if (expand) {
      const wrap = expand.closest('.quote-wrap');
      if (!wrap) return;
      const open = wrap.classList.toggle('open');
      expand.textContent = open ? '收起原文' : '展开原文';
      return;
    }
    const btn = e.target.closest('[data-action]');
    if (!btn) return;
    const action = btn.dataset.action;
    if (action === 'confirm' || action === 'reconfirm') doConfirm();
    else if (action === 'undo') doUndo();
    else if (action === 'restart') doNewChat();
  });

  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') closeSidebar();
  });
}

async function init() {
  bindEvents();
  applyThemeIcon();
  await run(async () => {
    await loadHealth();
    await loadDocs();
    await loadSessions();
    if (state.sessions.length) await loadSession(state.sessions[0].session_id);
    else await createSession();
  });
}

init();
