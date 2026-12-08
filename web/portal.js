'use strict';

const $ = (sel) => document.querySelector(sel);

function toast(msg) {
  const el = $('#toast');
  el.textContent = msg;
  el.hidden = false;
  clearTimeout(toast._t);
  toast._t = setTimeout(() => { el.hidden = true; }, 3600);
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

async function loadHealth() {
  const res = await fetch('/api/health');
  if (!res.ok) throw new Error('服务未连接');
  const h = await res.json();
  $('#navStats').textContent = `${h.records} 条 · ${h.docs} 份`;
  $('#portalStats').innerHTML = [
    [h.records, '条可回查记载'],
    [h.docs, '份入库资料'],
    [h.active_docs, '份当前生效'],
    [h.sessions || 0, '个本地对话'],
  ].map(([n, label]) => `<div class="stat"><strong>${n}</strong><span>${label}</span></div>`).join('');
}

$('#themeBtn').addEventListener('click', toggleTheme);
applyThemeIcon();
loadHealth().catch((err) => {
  $('#navStats').textContent = '服务未连接';
  toast(err.message || '服务未连接');
});
