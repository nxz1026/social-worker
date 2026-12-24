// 社工管理界面 · 拆分模块 docs.js（原生 ES Module）
import { canWrite, ensureProjects, pageHead, setTitle } from './shell.js';
/* ============================================================
 * 7. 检索 + 文档库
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
  const rawToggle = `<details style="margin-top:10px"><summary style="cursor:pointer;color:#2563eb;font-size:12px">查看原始输出</summary>
    <pre class="rawbox">${esc(raw)}</pre></details>`;
  return meta + cards + rawToggle;
}

export async function pageSearch(params) {
  const tab = params.get('tab') === 'docs' ? 'docs' : 'search';
  setTitle(tab === 'docs' ? '文档库' : '检索');
  const projects = await ensureProjects().catch(() => []);
  const wantProject = params.get('project') || '';
  const projOptions = projects.map(p => `<option value="${esc(p.name)}"${p.name === wantProject ? ' selected' : ''}>${esc(projectShort(p))}</option>`).join('');
  const tabs = `<div class="tabs">
    <button data-act="search-tab" data-tab="search" class="${tab === 'search' ? 'active' : ''}">知识检索</button>
    <button data-act="search-tab" data-tab="docs" class="${tab === 'docs' ? 'active' : ''}">文档库</button>
  </div>`;

  const wantQ = params.get('q') || '';
  const centerTabs = `<div class="ws-tabs kb-unified-tabs" role="tablist">
    <a class="ws-tab" href="#/kb">公共知识库</a>
    <a class="ws-tab${tab === 'search' ? ' active' : ''}" href="#/search">项目知识检索</a>
    <a class="ws-tab${tab === 'docs' ? ' active' : ''}" href="#/search?tab=docs">归档文档库</a>
    ${isAdmin() ? `<a class="ws-tab" href="#/kb/src">抓取源队列</a>
    <a class="ws-tab" href="#/kb/settings">抓取参数</a>` : ''}
  </div>`;

  if (tab === 'search') {
    $('view').innerHTML = `
      ${pageHead('知识中心', '项目知识库全文检索与归档文档')}
      ${centerTabs}
      <div class="card">
        <div class="row">
          <input id="searchQ" class="grow" value="${esc(wantQ)}" placeholder="检索词，例：民乐北巷 治理公约 协商议事">
          <select id="searchProject"><option value="">全部授权项目</option>${projOptions}</select>
          <button class="btn primary" data-act="search-run">检索</button>
        </div>
        <div class="hint" style="margin-top:8px">不带项目时按项目串行检索，多项目耗时叠加。</div>
        <div id="searchOut" style="margin-top:14px"></div>
      </div>`;
    if (wantQ) await runSearch();
    return;
  }

  $('view').innerHTML = `
    ${pageHead('知识中心', '归档文档的浏览、上传、下载与编辑')}
    ${centerTabs}
    <div class="card">
      <div class="row">
        <select id="dProject"><option value="">全部项目</option>${projOptions}</select>
        <select id="dCategory"><option value="">全部类别</option>
          ${CATS.map(c => `<option value="${esc(c)}">${esc(c)}</option>`).join('')}
        </select>
        <select id="dHealth">
          <option value="">全部状态</option>
          <option value="source_missing">源文件缺失</option>
          <option value="index_stale">索引过期</option>
          <option value="index_missing">未索引</option>
        </select>
        <input id="dQ" placeholder="文件名关键词" style="width:180px">
        <button class="btn" data-act="docs-filter">筛选</button>
        <span class="muted" id="docCount"></span>
      </div>
      <div class="hint" id="docHealth" style="margin-top:6px"></div>
      <div class="table-wrap" style="margin-top:10px"><table>
        <thead><tr><th>文件名</th><th>项目</th><th>类别</th><th>状态</th><th>归档时间</th><th></th></tr></thead>
        <tbody id="docRows"><tr><td colspan="6">${loading()}</td></tr></tbody>
      </table></div>
    </div>
    <div class="card">
      <div class="card-head"><h3>上传归档</h3><span class="muted">归档 3–30 秒；索引由定时器异步补</span></div>
      <div class="upload-box">
        <input type="file" id="upFile">
        <select id="upProject">${projects.map(p => `<option value="${esc(p.name)}"${p.name === wantProject ? ' selected' : ''}>${esc(projectShort(p))}</option>`).join('')}</select>
        <select id="upCategory"><option value="">自动分类</option>
          ${CATS.map(c => `<option value="${esc(c)}">${esc(c)}</option>`).join('')}
        </select>
        <button class="btn primary" data-act="upload-run">上传归档</button>
      </div>
      <div class="hint" style="margin-top:8px">图片 / PDF 必须按「日期-项目名称-描述」命名，否则服务端拒收。</div>
      <div id="upMsg" style="margin-top:8px"></div>
    </div>`;
  await loadDocsPane();
}

export async function loadDocsPane() {
  const p = el('#dProject').value;
  const c = el('#dCategory').value;
  const q = el('#dQ').value.trim();
  const hf = el('#dHealth').value;
  const qs = new URLSearchParams();
  if (p) qs.set('project', p);
  if (c) qs.set('category', c);
  if (q) qs.set('q', q);
  const [data, health] = await Promise.all([
    api('/docs?' + qs.toString()),
    api('/docs/health' + (p ? '?project=' + enc(p) : '')).catch(() => ({ items: {} })),
  ]);
  const hmap = health.items || {};
  const rows = (data.items || []).filter(d => {
    const h = hmap[d.token] || {};
    if (!hf) return true;
    if (hf === 'source_missing') return h.source === 'missing';
    if (hf === 'index_stale') return h.index === 'stale';
    if (hf === 'index_missing') return h.index === 'missing';
    return true;
  });
  el('#docCount').textContent = `共 ${rows.length} / ${data.total || 0} 条`;
  const counts = { stale: 0, missing: 0, source: 0 };
  Object.values(hmap).forEach(h => {
    if (h.index === 'stale') counts.stale++;
    if (h.index === 'missing') counts.missing++;
    if (h.source === 'missing') counts.source++;
  });
  el('#docHealth').textContent =
    `索引过期 ${counts.stale} · 未索引 ${counts.missing} · 原件缺失 ${counts.source}`;

  el('#docRows').innerHTML = rows.map(d => {
    const h = hmap[d.token] || {};
    const badges = [];
    if (h.source === 'missing') badges.push('<span class="badge err">原件缺失</span>');
    if (h.index === 'stale') badges.push('<span class="badge warn">索引过期</span>');
    if (h.index === 'missing') badges.push('<span class="badge warn">未索引</span>');
    if (!badges.length) badges.push(h.source === 'ok' ? '<span class="badge ok">正常</span>' : '<span class="muted">—</span>');
    return `<tr>
      <td><a href="#/doc/${enc(d.token)}">${esc(d.name)}</a></td>
      <td>${esc(d.project)}</td>
      <td>${esc(d.category || '')}</td>
      <td>${badges.join(' ')}</td>
      <td class="nowrap">${esc(fmtTime(d.archived_at))}</td>
      <td class="nowrap">${isAdmin() ? `<button class="btn sm danger" data-act="doc-del" data-token="${esc(d.token)}" data-name="${esc(d.name)}">删除</button>` : ''}</td>
    </tr>`;
  }).join('') || `<tr><td colspan="6">${empty('没有匹配的文档')}</td></tr>`;
}

export async function runSearch() {
  const q = el('#searchQ').value.trim();
  if (!q) { toast('请输入检索词', 'warn'); return; }
  const project = el('#searchProject').value;
  el('#searchOut').innerHTML = '<div class="loading">检索中，可能要 10–90 秒…</div>';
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

export async function uploadDoc() {
  const f = el('#upFile').files[0];
  if (!f) { toast('请选择文件', 'warn'); return; }
  const fd = new FormData();
  fd.append('file', f);
  fd.append('project', el('#upProject').value);
  const cat = el('#upCategory').value;
  if (cat) fd.append('category', cat);
  el('#upMsg').innerHTML = '<span class="muted">上传归档中，3–30 秒…</span>';
  try {
    const d = await api('/docs', { method: 'POST', body: fd });
    if (d && d.accepted) {
      el('#upMsg').innerHTML = `<div class="notice">归档超时（已受理）。用 token 查状态：<span class="mono">${esc(d.token)}</span></div>`;
      toast('归档超时，已受理', 'warn');
    } else if (d && d.duplicate) {
      el('#upMsg').innerHTML = `<div class="notice green">内容重复，已存在：${esc(d.name || d.token)}</div>`;
      toast('内容重复，未重复建档', 'ok');
    } else {
      el('#upMsg').innerHTML = `<div class="notice green">已归档：${esc(d.name || f.name)} → ${esc(d.project || '')}</div>`;
      toast('上传归档成功', 'ok');
    }
    el('#upFile').value = '';
    await loadDocsPane();
  } catch (e) {
    el('#upMsg').innerHTML = `<div class="notice">上传失败：${esc(e.message)}</div>`;
    toast('上传失败：' + e.message, 'err');
  }
}

export async function deleteDoc(tok, name) {
  if (!isAdmin()) { toast('仅 admin 可删除', 'warn'); return; }
  if (!confirm(`删除「${name}」？默认移入回收站，可恢复。`)) return;
  try {
    await api('/docs/' + enc(tok), { method: 'DELETE' });
    toast('已移入回收站', 'ok');
    await loadDocsPane();
  } catch (e) {
    toast('删除失败：' + e.message, 'err');
  }
}

/* ---------------- 文档详情 ---------------- */
export async function pageDoc(tok) {
  setTitle('文档详情');
  $('view').innerHTML = loading();
  const d = await api('/docs/' + enc(tok));
  $('view').innerHTML = `
    <div class="crumb"><a href="#/search?tab=docs">文档库</a> / ${esc(d.name)}</div>
    <div class="page-head">
      <div>
        <h2>${esc(d.name)}</h2>
        <div class="sub">${esc(d.project)} / ${esc(d.category || '未分类')}</div>
      </div>
      <div class="actions">
        <button class="btn" data-act="doc-source">下载原件</button>
        ${canWrite() ? '<button class="btn" data-act="doc-edit">编辑 md</button>' : ''}
        ${isAdmin() ? '<button class="btn danger" data-act="doc-delete">删除</button>' : ''}
        <a class="btn" href="#/search?tab=docs">返回</a>
      </div>
    </div>
    <div class="card">
      <div id="docView" class="docbody">${esc(d.content || '（无 md 内容）')}</div>
      <textarea id="docEditor" class="hidden" style="min-height:50vh"></textarea>
      <div class="row hidden" id="docEditBar" style="margin-top:12px">
        <button class="btn primary" data-act="doc-save">保存</button>
        <button class="btn" data-act="doc-cancel">取消</button>
        <span class="hint">保存后触发索引重建，可能 1–3 分钟</span>
      </div>
    </div>`;
  actCtx = { docToken: tok, docName: d.name, docContent: d.content || '' };
}
