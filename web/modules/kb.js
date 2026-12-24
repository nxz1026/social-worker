// 社工管理界面 · 拆分模块 kb.js（原生 ES Module）
import { renderSimpleMd } from './activity.js';
import { downloadDocSource } from './events.js';
import { route } from './project-wizard.js';
import { canWrite, consumeFeishuBindFromSearch, ensureProjects, errorState, logoutLocal, pageHead, renderSidebar, setTitle, showApp, showLogin } from './shell.js';
/* ============================================================
 * 9. 公共知识库（#/kb）
 * 只读视图：概览 / 文档 / 详情，数据来自 /api/kb/public/*。
 * 与 pageSearch / pageDoc 完全独立，不改动其行为。
 * ============================================================ */
export const kbState = { category: '', q: '', offset: 0 };
const KB_PAGE_SIZE = 20;

function kbCenterTabs(active) {
  return `<div class="ws-tabs kb-unified-tabs" role="tablist">
    <a class="ws-tab${active === 'kb-docs' || active === 'pub' ? ' active' : ''}" href="#/kb">公共知识库</a>
    <a class="ws-tab${active === 'proj-search' || active === 'proj-docs' ? ' active' : ''}" href="#/search">项目知识检索</a>
  </div>`;
}

function kbTabs(active) {
  const items = [
    ['overview', '概览'],
    ['docs', '文档'],
    ['search', '语义检索'],
  ];
  if (active === 'src' || active === 'settings') return '';
  return `<div class="seg-control" style="margin-bottom:14px">${items.map(([k, label]) =>
    `<button type="button" data-act="kb-tab" data-tab="${k}" class="seg-btn${active === k ? ' active' : ''}">${label}</button>`).join('')}</div>`;
}

export async function pageKb(tab, sub) {
  if (tab === 'doc' && sub) return pageKbDoc(sub);
  if (tab === 'search') return pageKbSearch();
  const admin = isAdmin();
  const which = tab === 'docs' ? 'docs' : (admin ? 'overview' : 'docs');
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
    ${pageHead('知识中心 · 公共知识库', '政策、案例与公众号时事管线归档的共享资料', canWrite() ? '<button class="btn primary" data-act="open-kb-upload">+ 上传公共文档</button>' : '')}
    ${kbCenterTabs('pub')}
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
    ${pageHead('知识中心 · 公共知识库', '政策、案例与公众号时事管线归档的共享资料', canWrite() ? '<button class="btn primary" data-act="open-kb-upload">+ 上传公共文档</button>' : '')}
    ${kbCenterTabs('pub')}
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
    ${pageHead('知识中心 · 公共知识库', '政策、案例与公众号时事管线归档的共享资料', canWrite() ? '<button class="btn primary" data-act="open-kb-upload">+ 上传公共文档</button>' : '')}
    ${kbCenterTabs('pub')}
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
 * 9.1 项目知识检索（原 docs.js 迁入，走统一 pgvector/关键词检索）
 * ============================================================ */
function renderSearchResults(output) {
  const { head, blocks, raw } = parseSearchOutput(output);
  if (!blocks.length) {
    return head || raw ? `<pre class="rawbox">${esc(head || raw)}</pre>` : empty('无结果');
  }
  const cards = blocks.map(b => `<div class="result">
    <h4>${esc(b.title)}${b.score != null ? `<span class="score">score ${esc(b.score)}</span>` : ''}</h4>
    <p class="snippet">${esc(b.content.slice(0, 240))}${b.content.length > 240 ? '…' : ''}</p>
    ${b.content.length > 240 ? `<details><summary>展开全文</summary><pre class="rawbox">${esc(b.content)}</pre></details>` : ''}
  </div>`).join('');
  const meta = `<div class="muted" style="margin-bottom:8px">共 ${blocks.length} 条结果${head ? ' · ' + esc(head.split('\n')[0]) : ''}</div>`;
  return meta + cards;
}

export async function pageSearch(params) {
  setTitle('项目知识检索');
  const projects = await ensureProjects().catch(() => []);
  const wantProject = params.get('project') || '';
  const wantQ = params.get('q') || '';
  const projOptions = projects.map(p => `<option value="${esc(p.name)}"${p.name === wantProject ? ' selected' : ''}>${esc(projectShort(p))}</option>`).join('');
  $('view').innerHTML = `
    ${pageHead('知识中心 · 项目知识检索', '基于统一向量与关键词兜底的项目知识库检索')}
    ${kbCenterTabs('proj-search')}
    <div class="card">
      <div class="row">
        <input id="searchQ" class="grow" value="${esc(wantQ)}" placeholder="检索词，例：民乐北巷 治理公约 协商议事">
        <select id="searchProject"><option value="">全部授权项目</option>${projOptions}</select>
        <button class="btn primary" data-act="search-run">检索</button>
      </div>
      <div id="searchOut" style="margin-top:14px"></div>
    </div>`;
  if (wantQ) await runSearch();
}

export async function runSearch() {
  const q = el('#searchQ').value.trim();
  if (!q) { toast('请输入检索词', 'warn'); return; }
  const project = el('#searchProject').value;
  el('#searchOut').innerHTML = '<div class="loading">检索中…</div>';
  try {
    const d = await api(`/search?q=${enc(q)}&project=${enc(project)}`);
    el('#searchOut').innerHTML = d.note
      ? `<div class="notice">${esc(d.note)}</div>` + renderSearchResults(d.output)
      : renderSearchResults(d.output);
  } catch (e) {
    el('#searchOut').innerHTML = `<div class="error-box">检索失败：${esc(e.message)}</div>`;
    toast('检索失败：' + e.message, 'err');
  }
}
