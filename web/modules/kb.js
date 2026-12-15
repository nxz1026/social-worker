// 社工管理界面 · 拆分模块 kb.js（原生 ES Module）
import { renderSimpleMd } from './activity.js';
import { pageDoc, pageSearch } from './docs.js';
import { downloadDocSource } from './events.js';
import { route } from './project-wizard.js';
import { consumeFeishuBindFromSearch, errorState, logoutLocal, pageHead, renderSidebar, setTitle, showApp, showLogin } from './shell.js';
/* ============================================================
 * 9. 公共知识库（#/kb）
 * 只读视图：概览 / 文档 / 详情，数据来自 /api/kb/public/*。
 * 与 pageSearch / pageDoc 完全独立，不改动其行为。
 * ============================================================ */
export const kbState = { category: '', q: '', offset: 0 };
const KB_PAGE_SIZE = 20;

function kbTabs(active) {
  const tabs = [['overview', '概览'], ['docs', '文档'], ['search', '语义检索'], ['src', '抓取源'], ['settings', '参数']];
  return `<div class="tabs">${tabs.map(([k, label]) =>
    `<button data-act="kb-tab" data-tab="${k}" class="${active === k ? 'active' : ''}">${label}</button>`).join('')}</div>`;
}

export async function pageKb(tab, sub) {
  if (tab === 'doc' && sub) return pageKbDoc(sub);
  if (tab === 'search') return pageKbSearch();
  if (tab === 'src') return pageKbSrc();
  if (tab === 'settings') return pageKbSettings();
  const which = tab === 'docs' ? 'docs' : 'overview';
  setTitle('公共知识库');
  $('view').innerHTML = loading();
  let stats;
  try {
    stats = await api('/kb/public/stats');
  } catch (e) {
    $('view').innerHTML = errorState(e);
    return;
  }
  if (which === 'overview') return renderKbOverview(stats);
  return renderKbDocs(stats);
}

function renderKbOverview(stats) {
  const cats = Array.isArray(stats.categories) ? stats.categories : [];
  const recent = Array.isArray(stats.recent) ? stats.recent.slice(0, 5) : [];
  const top3 = cats.slice()
    .sort((a, b) => Number(b.count || 0) - Number(a.count || 0))
    .slice(0, 3).map(c => c.category).filter(Boolean);
  const recentHtml = recent.map(r => `<a class="recent-item" href="#/kb/doc/${enc(r.token)}">
      <div class="t"><b>${esc(r.name || '未命名')}</b><span>${esc(r.category || '未分类')}</span></div>
      <div class="when">${esc(fmtTime(r.archived_at))}</div>
    </a>`).join('');
  $('view').innerHTML = `
    ${pageHead('公共知识库', '公众号时事管线归档的公共文档，只读浏览')}
    <div class="card">
      ${kbTabs('overview')}
      <div class="stats">
        <div class="stat"><div class="k">文档总数</div><div class="v">${Number(stats.total || 0)}</div></div>
        <div class="stat"><div class="k">类别数</div><div class="v">${cats.length}</div></div>
        <div class="stat"><div class="k">最近入库时间</div><div class="v" style="font-size:18px">${esc(fmtTime(stats.last_archived_at))}</div></div>
        <div class="stat"><div class="k">覆盖类别 top3</div><div class="v" style="font-size:16px">${top3.length ? esc(top3.join('、')) : '—'}</div></div>
      </div>
      <div class="card-head"><h3>最近入库</h3><span class="muted">最近 5 条</span></div>
      ${recentHtml ? `<div class="recent-list">${recentHtml}</div>` : empty('暂无入库记录')}
      <div class="hint" style="margin-top:12px">内容来自公众号时事管线，入库后可在共享参考资料中检索。</div>
    </div>`;
}

async function renderKbDocs(stats) {
  const cats = Array.isArray(stats.categories) ? stats.categories : [];
  const catOptions = cats.map(c => `<option value="${esc(c.category)}"${c.category === kbState.category ? ' selected' : ''}>${esc(c.category)}（${Number(c.count || 0)}）</option>`).join('');
  $('view').innerHTML = `
    ${pageHead('公共知识库', '公众号时事管线归档的公共文档，只读浏览')}
    <div class="card">
      ${kbTabs('docs')}
      <div class="row">
        <select id="kbCat">
          <option value="">全部类别</option>${catOptions}
        </select>
        <input id="kbQ" class="grow" placeholder="搜索标题 / 摘要，回车检索" value="${esc(kbState.q)}">
        <button class="btn primary" data-act="kb-search">搜索</button>
      </div>
      <div class="table-wrap" style="margin-top:10px"><table class="tbl">
        <thead><tr><th>标题</th><th>类别</th><th>入库时间</th><th>摘要</th><th>操作</th></tr></thead>
        <tbody id="kbRows"><tr><td colspan="5">${loading()}</td></tr></tbody>
      </table></div>
      <div class="row" id="kbPager" style="justify-content:flex-end;margin-top:10px"></div>
    </div>`;
  await loadKbDocs();
}

async function loadKbDocs() {
  const rows = el('#kbRows');
  if (!rows) return;
  const qs = new URLSearchParams();
  if (kbState.category) qs.set('category', kbState.category);
  if (kbState.q) qs.set('q', kbState.q);
  qs.set('limit', String(KB_PAGE_SIZE));
  qs.set('offset', String(kbState.offset));
  let d;
  try {
    d = await api('/kb/public/docs?' + qs.toString());
  } catch (e) {
    rows.innerHTML = `<tr><td colspan="5"><div class="error-box">加载失败：${esc(e.message)}</div></td></tr>`;
    el('#kbPager').innerHTML = '';
    return;
  }
  const items = Array.isArray(d.items) ? d.items : [];
  rows.innerHTML = items.map(it => {
    const sum = String(it.summary || '');
    const short = sum.length > 80 ? sum.slice(0, 80) + '…' : sum;
    return `<tr>
      <td><a href="#/kb/doc/${enc(it.token)}">${esc(it.name || '未命名')}</a></td>
      <td>${esc(it.category || '未分类')}</td>
      <td class="nowrap">${esc(fmtTime(it.archived_at))}</td>
      <td>${short ? esc(short) : '<span class="muted">—</span>'}</td>
      <td class="nowrap"><a class="btn sm" href="#/kb/doc/${enc(it.token)}">查看</a></td>
    </tr>`;
  }).join('') || `<tr><td colspan="5">${empty('没有匹配的文档')}</td></tr>`;
  const total = Number(d.total || 0);
  const start = total ? kbState.offset + 1 : 0;
  const end = Math.min(kbState.offset + items.length, total);
  const prevOff = Math.max(0, kbState.offset - KB_PAGE_SIZE);
  const nextOff = kbState.offset + KB_PAGE_SIZE;
  el('#kbPager').innerHTML = `
    <span class="muted">共 ${total} 条${total ? ` · 当前 ${start}–${end}` : ''}</span>
    <button class="btn sm" data-act="kb-page" data-offset="${prevOff}" ${kbState.offset <= 0 ? 'disabled' : ''}>上一页</button>
    <button class="btn sm" data-act="kb-page" data-offset="${nextOff}" ${nextOff >= total ? 'disabled' : ''}>下一页</button>`;
}

async function pageKbSearch() {
  setTitle('公共知识库 · 语义检索');
  $('view').innerHTML = `
    ${pageHead('公共知识库', '公众号时事管线归档的公共文档，只读浏览')}
    <div class="card">
      ${kbTabs('search')}
      <div class="row">
        <input id="kbSearchQ" class="grow" placeholder="输入关键词或问题，回车检索公共知识库" value="${esc(kbState.searchQ || '')}">
        <button class="btn primary" data-act="kb-semantic-search">检索</button>
      </div>
      <div id="kbSearchResults" style="margin-top:12px">${kbState.searchQ ? loading() : empty('输入关键词开始语义检索')}</div>
    </div>`;
  if (kbState.searchQ) await runKbSearch();
}

export async function runKbSearch() {
  const input = el('#kbSearchQ');
  const box = el('#kbSearchResults');
  if (!box) return;
  const q = input ? input.value.trim() : (kbState.searchQ || '');
  kbState.searchQ = q;
  if (!q) {
    box.innerHTML = empty('请输入检索关键词');
    return;
  }
  box.innerHTML = loading();
  let d;
  try {
    d = await api('/kb/public/search?q=' + enc(q));
  } catch (e) {
    box.innerHTML = `<div class="error-box">检索失败：${esc(e.message)}</div>`;
    return;
  }
  const items = Array.isArray(d.items) ? d.items : [];
  if (!items.length) {
    box.innerHTML = empty('未找到相关内容');
    return;
  }
  box.innerHTML = items.map(it => {
    const title = it.name || it.title || it.token || '未命名文档';
    const text = it.snippet || it.text || it.content || it.summary || '';
    const link = it.token ? `<a href="#/kb/doc/${enc(it.token)}">${esc(title)}</a>` : esc(title);
    const meta = [it.category, it.score != null ? `相关度 ${Number(it.score).toFixed(2)}` : ''].filter(Boolean).join(' · ');
    return `<div class="recent-item" style="display:block">
      <div class="t"><b>${link}</b>${meta ? `<span>${esc(meta)}</span>` : ''}</div>
      ${text ? `<div class="muted" style="margin-top:4px;white-space:pre-wrap">${esc(String(text))}</div>` : ''}
    </div>`;
  }).join('');
}

async function pageKbDoc(tok) {
  setTitle('公共知识库 · 文档');
  $('view').innerHTML = loading();
  let d;
  try {
    d = await api('/kb/public/doc/' + enc(tok));
  } catch (e) {
    $('view').innerHTML = errorState(e);
    return;
  }
  // 下载原件复用现有 downloadDocSource（读 actCtx.docToken / docName）
  actCtx = { docToken: d.token || tok, docName: d.name || 'source' };
  const md = d.md || d.body || '';
  const url = /^https?:\/\//i.test(String(d.url || '')) ? d.url : '';
  $('view').innerHTML = `
    <div class="crumb"><a href="#/kb/docs">公共知识库</a> / ${esc(d.name || '未命名')}</div>
    <div class="page-head">
      <div>
        <h2>${esc(d.name || '未命名')}</h2>
        <div class="sub">${esc(d.category || '未分类')} · 入库 ${esc(fmtTime(d.archived_at))}</div>
      </div>
      <div class="actions">
        ${url ? `<a class="btn" href="${esc(url)}" target="_blank" rel="noopener">打开原文</a>` : ''}
        <button class="btn" data-act="doc-source">下载原件</button>
        <a class="btn" href="#/kb/docs">返回</a>
      </div>
    </div>
    <div class="card"><div class="docbody">${md ? renderSimpleMd(md) : empty('（无正文）')}</div></div>`;
}

/* 公共知识库：回车检索 / 类别切换（change 不冒泡到 click 委托） */
document.addEventListener('keydown', e => {
  if (e.key === 'Enter' && e.target && e.target.id === 'kbQ') {
    e.preventDefault();
    kbState.q = e.target.value.trim();
    kbState.offset = 0;
    pageKb('docs');
  } else if (e.key === 'Enter' && e.target && e.target.id === 'kbSearchQ') {
    e.preventDefault();
    runKbSearch();
  }
});
document.addEventListener('change', e => {
  if (e.target && e.target.id === 'kbCat') {
    kbState.category = e.target.value;
    kbState.offset = 0;
    pageKb('docs');
  }
});

/* ============================================================
 * 9.1 抓取源 / 参数与运行（#/kb/src、#/kb/settings）
 * 后端契约：/wx/status、/wx/queue、/wx/settings、/wx/run(s)
 * ============================================================ */
const kbSrcState = { status: null, queue: [], busy: false };
const kbSetState = { data: null, dirty: false };
const KB_CATS = ['政策文件', '时事资讯'];
function kbSrcStatusHtml() {
  const s = kbSrcState.status || {};
  const timer = s.timer_enabled
    ? '<span class="badge ok">已启用</span>'
    : '<span class="badge muted">未启用</span>';
  const running = s.running
    ? '<span class="badge ok">运行中</span>'
    : '<span class="badge muted">空闲</span>';
  const last = s.last_run_at
    ? `${esc(fmtTime(s.last_run_at))} ${s.last_run_ok === true
        ? '<span class="badge ok">成功</span>'
        : s.last_run_ok === false
          ? '<span class="badge err">失败</span>' : ''}`
    : '<span class="muted">—</span>';
  const times = (Array.isArray(s.timer_times) ? s.timer_times : []).join('、') || '—';
  const next = s.timer_next ? fmtTime(s.timer_next) : '—';
  const pending = Number(s.queue_pending || 0);
  const total = Number(s.queue_urls || 0);
  return `
    <div class="stats">
      <div class="stat"><div class="k">定时</div><div class="v" style="font-size:16px">${timer}</div><div class="muted">${esc(times)}</div></div>
      <div class="stat"><div class="k">下次运行</div><div class="v" style="font-size:14px">${esc(next)}</div></div>
      <div class="stat"><div class="k">上次运行</div><div class="v" style="font-size:14px">${last}</div></div>
      <div class="stat"><div class="k">队列待处理</div><div class="v">${pending}</div><div class="muted">共 ${total} 条</div></div>
      <div class="stat"><div class="k">状态</div><div class="v" style="font-size:16px">${running}</div></div>
    </div>`;
}
function kbSrcShell() {
  return `
    ${pageHead('公共知识库', '公众号抓取源与运行参数')}
    <div class="card">
      ${kbTabs('src')}
      <div id="kbSrcStatus"></div>
    </div>
    <div class="card">
      <div class="card-head"><h3>添加链接</h3><span class="muted">一行一个公众号文章 URL，单次最多 50 条</span></div>
      <textarea id="kbQueueUrls" class="grow" rows="4" placeholder="https://mp.weixin.qq.com/s/..."></textarea>
      <div class="row" style="margin-top:10px"><button class="btn primary" data-act="kb-src-add">添加</button></div>
    </div>
    <div class="card">
      <div class="card-head"><h3>URL 队列</h3><span class="muted">最近 100 条</span>
        <div class="actions"><button class="btn primary sm" data-act="kb-src-run">立即抓取待处理</button></div>
      </div>
      <div class="table-wrap"><table class="tbl">
        <thead><tr><th>URL</th><th>类别</th><th>状态</th><th>时间</th><th>操作</th></tr></thead>
        <tbody id="kbQueueRows"></tbody>
      </table></div>
    </div>`;
}
function kbSrcRenderStatus() {
  const box = el('#kbSrcStatus');
  if (box) box.innerHTML = kbSrcStatusHtml();
}
function kbSrcRenderQueue() {
  const box = el('#kbQueueRows');
  if (!box) return;
  box.innerHTML = kbSrcState.queue.map(it => {
    const url = String(it.url || '');
    const short = url.length > 72 ? url.slice(0, 72) + '…' : url;
    const st = String(it.status || 'pending');
    const badge = st === 'done' ? 'ok' : st === 'failed' ? 'err' : 'muted';
    const msg = it.message ? `<div class="muted">${esc(it.message)}</div>` : '';
    return `<tr>
      <td title="${esc(url)}">${esc(short)}</td>
      <td>${esc(it.category || '—')}</td>
      <td><span class="badge ${badge}">${esc(st)}</span>${msg}</td>
      <td class="nowrap">${esc(fmtTime(it.added_at))}</td>
      <td class="nowrap"><button class="btn sm danger" data-act="kb-src-del" data-url="${esc(url)}">删除</button></td>
    </tr>`;
  }).join('') || `<tr><td colspan="5">${empty('队列为空')}</td></tr>`;
}
async function pageKbSrc() {
  setTitle('公共知识库 · 抓取源');
  $('view').innerHTML = loading();
  try {
    const [st, q] = await Promise.all([api('/wx/status'), api('/wx/queue')]);
    kbSrcState.status = st;
    kbSrcState.queue = (q && q.items) || [];
  } catch (e) {
    $('view').innerHTML = errorState(e);
    return;
  }
  $('view').innerHTML = kbSrcShell();
  kbSrcRenderStatus();
  kbSrcRenderQueue();
}
async function kbSrcRefresh() {
  try {
    const [st, q] = await Promise.all([api('/wx/status'), api('/wx/queue')]);
    kbSrcState.status = st;
    kbSrcState.queue = (q && q.items) || [];
    kbSrcRenderStatus();
    kbSrcRenderQueue();
  } catch (e) {
    toast('刷新失败：' + e.message, 'err');
  }
}
export async function kbSrcAdd() {
  const box = el('#kbQueueUrls');
  const urls = String(box ? box.value : '').split(/\s+/).map(s => s.trim()).filter(Boolean);
  if (!urls.length) { toast('请先填写链接', 'warn'); return; }
  if (urls.length > 50) { toast('单次最多 50 条链接', 'warn'); return; }
  try {
    const r = await api('/wx/queue', { method: 'POST', body: { urls } });
    const skipped = Array.isArray(r.skipped) ? r.skipped.length : 0;
    toast(`已添加 ${r.added || 0} 条，跳过 ${skipped} 条`, r.added ? 'ok' : 'warn');
    if (box) box.value = '';
    await kbSrcRefresh();
  } catch (e) {
    toast('添加失败：' + e.message, 'err');
  }
}
export async function kbSrcDel(url) {
  if (!confirm('确认从队列删除该链接？')) return;
  try {
    await api('/wx/queue', { method: 'DELETE', body: { urls: [url] } });
    toast('已删除', 'ok');
    await kbSrcRefresh();
  } catch (e) {
    toast('删除失败：' + e.message, 'err');
  }
}
export async function kbSrcRun(node) {
  if (kbSrcState.busy) return;
  kbSrcState.busy = true;
  if (node) node.disabled = true;
  try {
    const r = await api('/wx/queue/run', { method: 'POST' });
    toast(`抓取完成：成功 ${r.done || 0}，失败 ${r.failed || 0}`, 'ok');
  } catch (e) {
    toast('抓取失败：' + e.message, 'err');
  } finally {
    kbSrcState.busy = false;
    await kbSrcRefresh();
  }
}
/* ---------------- 参数与运行 ---------------- */
function kbSettingsShell(d, runs) {
  const cats = Array.isArray(d.categories) ? d.categories : [];
  const sched = d.schedule || {};
  const times = Array.isArray(sched.times) ? sched.times : [];
  const catBox = KB_CATS.map(c => `<label class="row" style="gap:4px"><input type="checkbox" name="kbSetCat" value="${esc(c)}"${cats.includes(c) ? ' checked' : ''}>${esc(c)}</label>`).join('');
  const slots = Math.max(2, Math.min(4, times.length || 0));
  const timeInputs = Array.from({ length: slots }, (_, i) => {
    const fallback = i === 0 ? '09:10' : i === 1 ? '21:10' : '';
    return `<label class="field"><span>时间${['一', '二', '三', '四'][i]}</span><input class="kb-set-time" type="time" value="${esc(times[i] || fallback)}"></label>`;
  }).join('');
  return `
    ${pageHead('公共知识库', '公众号抓取源与运行参数')}
    <div class="card">
      ${kbTabs('settings')}
      <form id="kbSetForm">
        <div class="form-grid">
          <div class="field"><span>类别</span><div class="row">${catBox}</div></div>
          <label class="field"><span>推送飞书</span><input id="kbSetPush" type="checkbox"${d.push_feishu ? ' checked' : ''}></label>
          <label class="field"><span>即时建 Cognee</span><input id="kbSetCognee" type="checkbox"${d.cognee_now ? ' checked' : ''}></label>
          <label class="field"><span>定时运行</span><input id="kbSetSched" type="checkbox"${sched.enabled ? ' checked' : ''}></label>
          ${timeInputs}
        </div>
        <div class="row" style="margin-top:12px">
          <button type="button" class="btn primary" data-act="kb-settings-save">保存</button>
          <button type="button" class="btn" data-act="kb-settings-run">立即运行</button>
          <span id="kbSetDirty" class="muted"></span>
        </div>
      </form>
    </div>
    <div class="card">
      <div class="card-head"><h3>运行记录</h3><span class="muted">最近 20 条</span></div>
      <div class="table-wrap"><table class="tbl">
        <thead><tr><th>开始时间</th><th>状态</th><th>新增数</th></tr></thead>
        <tbody id="kbRunRows"></tbody>
      </table></div>
    </div>`;
}
function kbSettingsRenderRuns(runs) {
  const box = el('#kbRunRows');
  if (!box) return;
  const items = Array.isArray(runs) ? runs : [];
  // 状态沿用后端约定：ok 全成 / partial 有条目失败 / failed / error 启动错 / running 未结束
  const RUN_LABEL = { ok: '成功', partial: '部分失败', failed: '失败', error: '启动失败', running: '运行中' };
  box.innerHTML = items.map(r => {
    const t = r.totals || {};
    const failed = Number(t.failed || 0);
    return `<tr>
    <td class="nowrap">${esc(fmtTime(r.started_at))}</td>
    <td>${esc(RUN_LABEL[r.status] || r.status || '—')}${failed ? `（失败 ${failed}）` : ''}</td>
    <td>${esc(t.new ?? '—')}</td>
  </tr>`;
  }).join('') || `<tr><td colspan="3">${empty('暂无运行记录')}</td></tr>`;
}
function kbSettingsMarkDirty() {
  kbSetState.dirty = true;
  const n = el('#kbSetDirty');
  if (n) n.textContent = '有未保存修改';
}
function kbSettingsCollect() {
  const cats = els('input[name="kbSetCat"]:checked').map(x => x.value);
  const times = els('.kb-set-time').map(x => x.value).filter(Boolean);
  return {
    categories: cats,
    push_feishu: el('#kbSetPush').checked,
    cognee_now: el('#kbSetCognee').checked,
    schedule: { enabled: el('#kbSetSched').checked, times },
  };
}
async function pageKbSettings() {
  setTitle('公共知识库 · 参数与运行');
  $('view').innerHTML = loading();
  let d, runs;
  try {
    [d, runs] = await Promise.all([api('/wx/settings'), api('/wx/runs?limit=20')]);
  } catch (e) {
    $('view').innerHTML = errorState(e);
    return;
  }
  kbSetState.data = d;
  kbSetState.dirty = false;
  $('view').innerHTML = kbSettingsShell(d, runs && runs.items);
  kbSettingsRenderRuns(runs && runs.items);
  const form = el('#kbSetForm');
  if (form) {
    form.addEventListener('input', kbSettingsMarkDirty);
    form.addEventListener('change', kbSettingsMarkDirty);
  }
}
export async function kbSettingsSave() {
  try {
    const d = await api('/wx/settings', { method: 'PUT', body: kbSettingsCollect() });
    kbSetState.data = d;
    kbSetState.dirty = false;
    const n = el('#kbSetDirty');
    if (n) n.textContent = '';
    toast('已保存', 'ok');
  } catch (e) {
    toast('保存失败：' + e.message, 'err');
  }
}
async function kbSettingsRefreshRuns() {
  try {
    const d = await api('/wx/runs?limit=20');
    kbSettingsRenderRuns(d && d.items);
  } catch (e) {
    toast('刷新运行记录失败：' + e.message, 'err');
  }
}
export async function kbSettingsRun() {
  try {
    await api('/wx/run', { method: 'POST' });
    toast('已启动，稍后看下方运行记录', 'ok');
    await kbSettingsRefreshRuns();
  } catch (e) {
    if (e.status === 409) toast('已有任务在跑', 'warn');
    else toast('启动失败：' + e.message, 'err');
  }
}/* 启动 */
(async function boot() {
  if (!token) { showLogin(); return; }
  try {
    me = await api('/me');
    showApp();
    await renderSidebar();
    await consumeFeishuBindFromSearch();
    if (!location.hash) history.replaceState(null, '', '#/dashboard');
    await route();
  } catch {
    logoutLocal();
  }
})();

// ── 去 AI 味检测与改写对比助手（计划书 / 简报 / 总结） ──
window.aiToneHelper = {
  async detect(text, docType = 'summary', project = null, activity = null) {
    return api('/materials/ai-tone/detect', {
      method: 'POST',
      body: JSON.stringify({ text, doc_type: docType, project, activity }),
    });
  },
  async openRewriteModal(text, docType = 'summary', onAdopt = null, project = null, activity = null) {
    const res = await api('/materials/ai-tone/rewrite', {
      method: 'POST',
      body: JSON.stringify({ text, doc_type: docType, project, activity }),
    });
    const overlay = document.createElement('div');
    overlay.style.cssText = 'position:fixed;inset:0;background:rgba(15,23,42,.55);z-index:9999;display:flex;align-items:center;justify-content:center;padding:16px;';
    overlay.innerHTML = `
      <div style="background:#fff;border-radius:10px;max-width:960px;width:100%;max-height:88vh;display:flex;flex-direction:column;padding:18px;box-shadow:0 20px 50px rgba(0,0,0,.25);">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;">
          <h3 style="margin:0;font-size:16px;">去 AI 味改写对比</h3>
          <span class="muted" style="font-size:12px;">命中项：${res.before_report.issue_count} → ${res.after_report.issue_count}</span>
        </div>
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:12px;overflow:auto;flex:1;">
          <div>
            <div style="font-weight:600;font-size:13px;margin-bottom:6px;">原稿（${res.before_report.issue_count} 处提示）</div>
            <pre style="white-space:pre-wrap;font-size:13px;background:#f8fafc;padding:10px;border-radius:6px;border:1px solid #e2e8f0;margin:0;">${esc(res.original)}</pre>
          </div>
          <div>
            <div style="font-weight:600;font-size:13px;margin-bottom:6px;color:#0f766e;">改写稿（${res.after_report.issue_count} 处提示）</div>
            <pre style="white-space:pre-wrap;font-size:13px;background:#f0fdf4;padding:10px;border-radius:6px;border:1px solid #bbf7d0;margin:0;">${esc(res.rewritten)}</pre>
          </div>
        </div>
        <div style="display:flex;justify-content:flex-end;gap:10px;margin-top:14px;">
          <button type="button" class="btn" data-adopt="original">采纳原稿</button>
          <button type="button" class="btn primary" data-adopt="rewritten">采纳改写稿</button>
        </div>
      </div>`;
    document.body.appendChild(overlay);
    overlay.querySelectorAll('button[data-adopt]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const choice = btn.getAttribute('data-adopt');
        const chosenText = choice === 'rewritten' ? res.rewritten : res.original;
        await api('/materials/ai-tone/adopt', {
          method: 'POST',
          body: JSON.stringify({ choice, text: chosenText, doc_type: docType, project, activity }),
        });
        overlay.remove();
        if (typeof onAdopt === 'function') onAdopt(chosenText, choice);
      });
    });
  },
};
