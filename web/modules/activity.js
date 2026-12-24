// 社工管理界面 · 拆分模块 activity.js（原生 ES Module）
import { renderFieldNotesCardHtml, renderStageGuideHtml } from './activity-stage.js';
import { mountActivityPeople } from './people-activity.js';
import { route } from './project-wizard.js';
import { canWrite, closeModal, ensureProjects, ensureTemplates, errorState, openModal, setTitle } from './shell.js';
/* ============================================================
 * 4. 活动详情（核心页）
 * ============================================================ */
export async function pageActivity(name, dirname, params) {
  setTitle('活动详情');
  const sub = params.get('sub') || '';
  const base = `/projects/${enc(name)}/activities/${enc(dirname)}`;
  $('view').innerHTML = loading();
  const [detail, entries, proj, fieldNotes] = await Promise.all([
    api(base),
    api(base + '/files' + (sub ? '?sub=' + enc(sub) : '')),
    api('/projects/' + enc(name)),
    api(base + '/field-notes').catch(() => ({ items: [] })),
  ]);
  // 保留同一活动内已生成的 LLM 结果：整对象重建会把 actCtx.llm 冲掉，
  // 于是「生成」完再点「应用并落盘」会提示「请先生成内容」（2026-11-23 实测）。
  const keepLlm = (actCtx && actCtx.projectName === name
                   && actCtx.dirname === dirname) ? actCtx.llm : null;
  const keepSel = (actCtx && actCtx.projectName === name
                   && actCtx.dirname === dirname) ? actCtx.selected : 0;
  actCtx = { projectName: name, dirname, sub, detail, entries, project: proj,
             fieldNotes, selected: keepSel || 0 };
  if (keepLlm) actCtx.llm = keepLlm;

  const check = detail.check || { items: [], ok_count: 0, partial_count: 0, missing_count: 0, na_count: 0, complete: false };
  const paths = sub.split('/').filter(Boolean);
  const crumb = ['<a href="#" data-act="go-root">根目录</a>']
    .concat(paths.map((p, i) => `<a href="#" data-act="go-sub" data-sub="${esc(paths.slice(0, i + 1).join('/'))}">${esc(p)}</a>`))
    .join(' / ');

  const applicable = (check.ok_count || 0) + (check.partial_count || 0) + (check.missing_count || 0);
  const readyPct = applicable ? Math.round(((check.ok_count || 0) / applicable) * 100) : 0;

  $('view').innerHTML = `
    <div class="crumb"><a href="#/dashboard">工作台总览</a> /
      <a href="#/project/${enc(name)}">${esc(projectShort(proj))}</a> /
      <a href="#/project/${enc(name)}/activities">活动列表</a> / ${esc(dirname)}</div>
    <div class="card act-header-card">
      <div class="act-header-top">
        <div>
          <h2>${esc(dirname)}</h2>
          <div class="sub" style="margin-top:6px;display:flex;align-items:center;gap:8px;flex-wrap:wrap">
            ${detail.code ? `<span class="pill">编号 <span class="mono">${esc(detail.code)}</span></span>` : ''}
            ${statusBadge(detail.status)} ${checkBadge(check)}
            <button class="btn ghost sm" data-act="export-act-zip" title="打包下载当前活动全部材料">⬇ 导出活动包</button>
            ${canWrite() ? '<button class="btn ghost sm" data-act="do-act-readme" title="生成/刷新活动目录说明">📝 生成 README</button>' : ''}
          </div>
        </div>
        <div class="act-progress-box">
          <div class="act-progress-meta"><span>材料完备度</span><b>${readyPct}%</b></div>
          <div class="bar"><i style="width:${readyPct}%"></i></div>
          <div class="muted" style="font-size:11.5px;margin-top:4px">已齐 ${check.ok_count || 0} · 待补 ${check.partial_count || 0} · 缺失 ${check.missing_count || 0}</div>
        </div>
      </div>

      ${renderStageGuideHtml(check, fieldNotes, detail.workflow, canWrite(), isAdmin())}

      <div class="act-workbench">
        <div class="act-wb-card">
          <h4>常用操作</h4>
          <div class="act-wb-actions">
            <button class="btn sm" data-act="open-photo-upload" ${canWrite() ? '' : 'disabled title="需 editor/admin"'}>📷 上传照片</button>
            <button class="btn sm" data-act="act-upload" ${canWrite() ? '' : 'disabled title="需 editor/admin"'}>上传文件</button>
            <button class="btn primary sm" data-act="open-fill" ${canWrite() ? '' : 'disabled title="需 editor/admin"'}>✨ 生成材料</button>
            <button class="btn sm" data-act="open-invoice" ${canWrite() ? '' : 'disabled title="需 editor/admin"'}>报销校验</button>
            <button class="btn sm" data-act="do-check">重新核对</button>
            <details class="more-tools">
              <summary class="btn ghost sm">更多工具 ▾</summary>
              <div class="more-tools-menu">
                <button class="btn sm" data-act="open-photo-zip" ${canWrite() ? '' : 'disabled title="需 editor/admin"'}>📦 ZIP 批量传图</button>
                <button class="btn sm" data-act="open-tidy" ${canWrite() ? '' : 'disabled title="需 editor/admin"'}>自动整理</button>
                <button class="btn ghost sm" data-act="open-trash">回收站</button>
                <button class="btn sm" data-act="open-ai-tone" ${canWrite() ? '' : 'disabled title="需 editor/admin"'}>🧹 一键去 AI 味</button>
                <button class="btn sm" data-act="open-caption" ${canWrite() ? '' : 'disabled title="需 editor/admin"'}>生成图注</button>
                <button class="btn sm" data-act="do-images-fill" ${canWrite() ? '' : 'disabled title="需 editor/admin"'}>🖼 照片自动插表</button>
                <button class="btn sm" data-act="open-sat" ${canWrite() ? '' : 'disabled title="需 editor/admin"'}>满意度统计</button>
                ${isAdmin() ? '<button class="btn ghost sm" data-act="sync-feishu">同步飞书</button>' : ''}
              </div>
            </details>
          </div>
        </div>
      </div>
    </div>
    ${renderFieldNotesCardHtml(fieldNotes, canWrite())}
    <div id="actPeople"></div>
    <div class="act-layout">
      <div class="card checklist pad0" id="checkCard">
        <div class="card-head" style="padding:14px 14px 0"><h3>材料清单</h3>
          <span class="muted">15 项 · ✓ 已齐 ◐ 待补 ✗ 缺 — 不适用</span></div>
        <div id="checkList">${renderChecklistHtml(check)}</div>
        <div class="check-sum" id="checkSum">${checkSummary(check)}</div>
        <div class="check-sum" id="reviewSum">${reviewSummary(check)}</div>
      </div>
      <div class="card">
        <div class="files-head">
          <div class="path">${crumb}</div>
          <div style="margin-left:auto" class="row">
            ${sub ? '<button class="btn sm" data-act="up-dir">返回上级</button>' : ''}
            <a class="btn sm" href="#/docs?project=${enc(name)}">上传归档</a>
            <button class="btn sm" data-act="refresh-act">刷新</button>
          </div>
        </div>
        <div id="fileList">${renderFileRows(entries, sub, check)}</div>
        <div class="hint" style="margin-top:10px">「上传文件」直接传到当前活动目录；「上传归档」进入文档库归档流程。</div>
      </div>
    </div>`;
  mountActivityPeople(name, dirname);   // 参与人员（通讯录联动），失败静默

  // 点清单项后按前缀过滤文件（按钮点击不触发，避免误切换过滤）
  els('#checkList .check-item').forEach(node => {
    node.addEventListener('click', ev => {
      if (ev.target.closest('button')) return;
      const no = Number(node.dataset.no);
      actCtx.selected = actCtx.selected === no ? 0 : no;
      els('#checkList .check-item').forEach(x => x.classList.toggle('active', Number(x.dataset.no) === actCtx.selected));
      renderFilesPanel();
    });
  });
}

export function renderChecklistHtml(check) {
  const marks = { ok: '✓', partial: '◐', missing: '✗', na: '—' };
  const labels = { ok: '已齐', partial: '待补（有未签字文档，缺签字扫描件）', missing: '缺', na: '不适用' };
  const write = canWrite();
  return (check.items || []).map(it => {
    const reviewed = !!it.review;
    const review = reviewed
      ? `<span class="badge ${it.signed ? 'ok' : 'muted'}">${reviewText(it)}</span>`
      : '<span class="badge muted">未核对</span>';
    // 已签字确认但文件还没上传：状态已归位为齐备，这里提醒补扫描件
    const pend = it.pending_upload
      ? ' <span class="badge warn" title="已人工签字确认，文件待上传">待补文件</span>'
      : '';
    const nextOv = it.status === 'na' ? 'missing' : 'na';
    const ovLabel = it.status === 'na' ? '恢复' : '不适用';
    const ops = write ? `<span class="ops">
        <button class="btn sm" data-act="rev-review" data-no="${it.no}">${reviewed ? '改核对' : '核对'}</button>
        <button class="btn sm" data-act="rev-sign" data-no="${it.no}" ${it.signed ? 'disabled' : ''}>签字</button>
        <button class="btn ghost sm" data-act="toggle-check-na" data-item="${esc(it.key || String(it.no))}" data-next="${nextOv}">${ovLabel}</button>
        ${reviewed ? `<button class="btn sm danger" data-act="rev-clear" data-no="${it.no}">撤销</button>` : ''}
      </span>` : '';
    return `<div class="check-item ${reviewed ? 'reviewed' : ''}" data-no="${it.no}">
    <span class="no">${it.no}</span>
    <span class="mark ${esc(it.status)}" title="${esc(labels[it.status] || '')}">${marks[it.status] || '—'}</span>
    <span class="body">
      <span class="name">${esc(it.name)}</span>
      <span class="detail" title="${esc(it.detail || '')}">${esc(it.detail || '')}</span>
      <span class="review">${review}${pend}${it.review && it.review.reviewed_note ? ` <span class="muted">${esc(it.review.reviewed_note)}</span>` : ''}</span>
    </span>
    ${ops}
  </div>`;
  }).join('');
}

/* 活动目录内的图片/PDF，给「签字扫描件」下拉用；拿不到就留空 */
async function collectActivityScans(base, rel = '', depth = 0, acc = []) {
  const entries = await api(base + '/files' + (rel ? '?sub=' + enc(rel) : ''));
  for (const e of entries) {
    const path = rel ? `${rel}/${e.name}` : e.name;
    if (e.is_dir) {
      if (depth < 2) await collectActivityScans(base, path, depth + 1, acc);
    } else if (/\.(jpe?g|png|gif|bmp|webp|pdf)$/i.test(e.name)) {
      acc.push(path);
    }
  }
  return acc;
}

/* item_no → 材料名，弹窗标题用 */
function checkItemName(check, no) {
  const it = (check.items || []).find(x => Number(x.no) === Number(no));
  return it ? `${it.no} · ${it.name}` : `第 ${no} 项`;
}

export async function openReviewModal(no, mode) {
  if (!actCtx) return;
  if (!canWrite()) { toast('需 editor/admin 权限', 'warn'); return; }
  const { projectName, dirname } = actCtx;
  const base = `/projects/${enc(projectName)}/activities/${enc(dirname)}`;
  const name = checkItemName(actCtx.detail.check, no);
  const it = (actCtx.detail.check.items || []).find(x => Number(x.no) === Number(no)) || {};
  let scans = [];
  try { scans = await collectActivityScans(base); } catch (e) { /* ignore */ }
  const scanOpts = ['<option value="">不上传扫描件（人工确认，扫描件后补）</option>']
    .concat(scans.map(p => `<option value="${esc(p)}"${it.scan === p ? ' selected' : ''}>${esc(p)}</option>`))
    .join('');
  openModal(`${mode === 'sign' ? '签字确认' : '核对确认'}：${esc(name)}`, `
    <div class="form-grid">
      <label class="field full"><span>备注（可选）</span>
        <textarea id="revNote" placeholder="例如：金额与人数已核对">${esc(it.review && it.review.reviewed_note || '')}</textarea></label>
      <label class="field full"><span>扫描件（可选，仅图片 / PDF）</span>
        <select id="revScan">${scanOpts}</select></label>
    </div>
    <div class="hint" style="margin-top:8px">
      签字不强制扫描件：现场点击确认即记为已签字，扫描件可后补。
    </div>
    <div id="revMsg" style="margin-top:10px"></div>
  `, `<button class="btn" data-close-modal>取消</button>
     <button class="btn primary" data-act="rev-submit"
             data-no="${no}" data-mode="${mode}">确认</button>`);
}

export async function submitReview(node) {
  if (!actCtx) return;
  const no = node.dataset.no;
  const mode = node.dataset.mode;
  const body = {
    item: Number(no),
    note: el('#revNote').value.trim(),
    signed: mode === 'sign',
    scan: el('#revScan').value,
  };
  node.disabled = true;
  el('#revMsg').innerHTML = '<span class="muted">提交中…</span>';
  try {
    await api(`/projects/${enc(actCtx.projectName)}/activities/${enc(actCtx.dirname)}/review`, {
      method: 'POST', body,
    });
    closeModal();
    toast(mode === 'sign' ? `已标记第 ${no} 项为已签字` : `已核对第 ${no} 项`, 'ok');
    await recheckActivity();
  } catch (e) {
    el('#revMsg').innerHTML = `<div class="notice">保存失败：${esc(e.message)}</div>`;
    node.disabled = false;
  }
}

export async function clearReview(no) {
  if (!actCtx) return;
  if (!confirm(`撤销第 ${no} 项的核对记录？`)) return;
  try {
    await api(`/projects/${enc(actCtx.projectName)}/activities/${enc(actCtx.dirname)}/review`, {
      method: 'POST', body: { item: Number(no), clear: true },
    });
    toast(`已撤销第 ${no} 项`, 'ok');
    await recheckActivity();
  } catch (e) {
    toast('撤销失败：' + e.message, 'err');
  }
}

function renderFileRows(entries, sub, check) {
  const selected = actCtx ? actCtx.selected : 0;
  let list = entries || [];
  if (selected && !sub) {
    const prefixes = CHECK_PREFIX[selected] || [];
    if (prefixes.length) {
      list = list.filter(e => prefixes.some(p => String(e.name).startsWith(p)));
    } else {
      list = [];
    }
  }
  // 活动元数据与索引文件不是给用户看的：activity.yaml 是内部配置，
  // _X-资料索引.md 是生成的目录清单，列出来只会让人困惑。
  const HIDDEN_NAMES = new Set(['activity.yaml', '_photos.json', 'scores.json']);
  const visible = list.filter(e => {
    if (!e || e.is_dir) return true;
    const name = String(e.name);
    if (HIDDEN_NAMES.has(name)) return false;          // 内部元数据
    if (name.startsWith('_') && name.endsWith('.md')) return false;  // 生成的索引
    return true;
  });

  if (!visible.length) {
    return empty(selected && !sub ? '该项没有对应文件' : '目录为空');
  }
  return visible.map(item => {
    const path = sub ? `${sub}/${item.name}` : item.name;
    const isDir = !!item.is_dir;
    const nameHtml = isDir
      ? `<a href="#" data-act="enter-dir" data-path="${esc(path)}">${esc(item.name)}/</a>`
      : `<a href="#" data-act="preview" data-path="${esc(path)}">${esc(item.name)}</a>`;
    return `<div class="file-row ${isDir ? 'dir' : ''}">
      <span class="ico">${isDir ? '▸' : '·'}</span>
      <span class="nm">${nameHtml}</span>
      <span class="sz">${isDir ? '目录' : esc(fmtBytes(item.size))}</span>
      <span class="tm">${esc(fmtTime(item.mtime))}</span>
      <span class="op">
        ${isDir ? '' : `<button class="btn sm" data-act="download" data-path="${esc(path)}">下载</button>`}
        ${canWrite() ? `<button class="btn sm danger" data-act="del-file" data-path="${esc(path)}">删除</button>` : ''}
      </span>
    </div>`;
  }).join('');
}

function renderFilesPanel() {
  if (!actCtx) return;
  const box = el('#fileList');
  if (!box) return;
  box.innerHTML = renderFileRows(actCtx.entries, actCtx.sub, actCtx.detail.check);
}

export async function refreshActivity() {
  if (!actCtx) return;
  const { projectName, dirname, sub } = actCtx;
  const hash = `#/project/${enc(projectName)}/activity/${enc(dirname)}` + (sub ? `?sub=${enc(sub)}` : '');
  if (location.hash === hash) await route(); else location.hash = hash;
}

export async function gotoSub(path) {
  if (!actCtx) return;
  const { projectName, dirname } = actCtx;
  location.hash = `#/project/${enc(projectName)}/activity/${enc(dirname)}?sub=${enc(path)}`;
}

export async function downloadActivityFile(path) {
  if (!actCtx) return;
  const { projectName, dirname } = actCtx;
  const url = `${API}/projects/${enc(projectName)}/activities/${enc(dirname)}/download?path=${enc(path)}`;
  const r = await fetch(url, { headers: token ? { 'x-token': token } : {} });
  if (!r.ok) {
    let msg = r.status + '';
    try { const d = await r.json(); msg = d.detail || msg; } catch { /* ignore */ }
    toast('下载失败：' + msg, 'err');
    return;
  }
  const blob = await r.blob();
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = path.split('/').pop() || 'file';
  document.body.appendChild(a);
  a.click();
  setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 800);
}

/* ---------------- 文件预览 ---------------- */
// 按扩展名分流：图片/PDF 走 blob URL，md 轻量渲染，Office 只提示下载，压缩包直接下载
const PREVIEW_IMG = ['jpg', 'jpeg', 'png', 'gif', 'bmp', 'webp'];
const PREVIEW_ARCHIVE = ['zip', 'rar', '7z'];
// Office 类：服务端 LibreOffice 转 PDF 后预览（版式 100% 保真，前端零依赖）
const PREVIEW_OFFICE = ['docx', 'xlsx', 'doc', 'xls', 'ppt', 'pptx', 'odt', 'ods'];

function fileExt(path) {
  const base = String(path).split('/').pop() || '';
  const i = base.lastIndexOf('.');
  return i > 0 ? base.slice(i + 1).toLowerCase() : '';
}

/* 极简 markdown：标题 / 列表 / 代码块 / 段落。
 * 只求「能看」，不追完整语法；先转义再加标签，避免 XSS。 */
export function renderSimpleMd(text) {
  const lines = String(text).replace(/\r\n?/g, '\n').split('\n');
  const out = [];
  let inCode = false;
  let inList = false;
  const closeList = () => { if (inList) { out.push('</ul>'); inList = false; } };
  for (const raw of lines) {
    if (/^```/.test(raw)) {
      if (inCode) { out.push('</code></pre>'); inCode = false; }
      else { closeList(); out.push('<pre class="preview-code"><code>'); inCode = true; }
      continue;
    }
    if (inCode) { out.push(esc(raw)); continue; }
    if (!raw.trim()) { closeList(); out.push(''); continue; }
    const h = raw.match(/^(#{1,6})\s+(.*)$/);
    if (h) {
      closeList();
      out.push(`<h${h[1].length}>${inlineMd(h[2])}</h${h[1].length}>`);
      continue;
    }
    const li = raw.match(/^\s*(?:[-*+]|\d+\.)\s+(.*)$/);
    if (li) {
      if (!inList) { out.push('<ul>'); inList = true; }
      out.push(`<li>${inlineMd(li[1])}</li>`);
      continue;
    }
    closeList();
    out.push(`<p>${inlineMd(raw)}</p>`);
  }
  if (inCode) out.push('</code></pre>');
  closeList();
  return `<div class="preview-md">${out.join('\n')}</div>`;
}

function inlineMd(s) {
  return esc(s)
    .replace(/`([^`]+)`/g, '<code>$1</code>')
    .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
}

// 弹窗底部按钮：下载 + 关闭（下载复用原有 downloadActivityFile）
function previewFoot(path) {
  return `<button class="btn primary" data-act="preview-download" data-path="${esc(path)}">下载</button>
    <button class="btn" data-close-modal>关闭</button>`;
}

// 找不到目录项时仍能显示文件信息（大小/时间留空）
function previewMeta(path) {
  const sub = actCtx ? actCtx.sub : '';
  const full = sub ? `${sub}/${path.split('/').pop()}` : path;
  const item = (actCtx && actCtx.entries || []).find(e => (sub ? `${sub}/${e.name}` : e.name) === full)
    || (actCtx && actCtx.entries || []).find(e => e.name === path.split('/').pop());
  return item
    ? `大小 ${esc(fmtBytes(item.size || 0))} · 修改于 ${esc(fmtTime(item.mtime))}`
    : '';
}

export async function openPreview(path) {
  if (!actCtx) return;
  const name = String(path).split('/').pop() || path;
  const ext = fileExt(path);

  // 压缩包不预览：直接走原有下载逻辑
  if (PREVIEW_ARCHIVE.includes(ext)) {
    await downloadActivityFile(path);
    return;
  }

  // 切换文件时先释放上一个 blob URL
  if (previewUrl) { URL.revokeObjectURL(previewUrl); previewUrl = ''; }
  openModal('预览 · ' + name, loading(), previewFoot(path), true);
  const foot = previewFoot(path);

  const { projectName, dirname } = actCtx;
  const base = `/projects/${enc(projectName)}/activities/${enc(dirname)}`;
  // Office 走 preview（服务端转 PDF），其余走 download 拿原文件
  const isOffice = PREVIEW_OFFICE.includes(ext);
  const url = isOffice
    ? `${API}${base}/preview?path=${enc(path)}`
    : `${API}${base}/download?path=${enc(path)}`;
  if (isOffice) {
    $('modalBody').innerHTML = `<div class="preview-tip">
      <div class="preview-tip-title">${esc(name)}</div>
      <p class="muted">正在转换为 PDF 预览…</p>
      <p class="muted">${previewMeta(path)}</p>
    </div>`;
  }

  // md / txt 只需要文本，其他类型拿 blob 做对象 URL
  const wantText = ext === 'md' || ext === 'markdown' || ext === 'txt';
  try {
    const r = await fetch(url, { headers: token ? { 'x-token': token } : {} });
    if (!r.ok) {
      let msg = String(r.status);
      try { const d = await r.json(); msg = d.detail || msg; } catch { /* ignore */ }
      throw new Error(msg);
    }
    // 用户可能在 fetch 期间已关掉弹窗
    if ($('modal').classList.contains('hidden')) return;

    if (PREVIEW_IMG.includes(ext)) {
      const blob = await r.blob();
      previewUrl = URL.createObjectURL(blob);
      $('modalBody').innerHTML = `<div class="preview-img-wrap">
        <img src="${previewUrl}" alt="${esc(name)}"></div>`;
    } else if (ext === 'pdf' || isOffice) {
      // 服务端已把 docx/xlsx 转成 PDF，这里和原生 pdf 同一条渲染路径
      const blob = await r.blob();
      previewUrl = URL.createObjectURL(blob);
      const note = isOffice
        ? '<div class="preview-note">由 LibreOffice 转换预览，版式与原件一致；下载可拿原始文件</div>'
        : '';
      $('modalBody').innerHTML = note +
        `<iframe class="preview-frame" src="${previewUrl}" title="${esc(name)}"></iframe>`;
    } else if (wantText) {
      const text = await r.text();
      $('modalBody').innerHTML = ext === 'txt'
        ? `<pre class="preview-pre">${esc(text)}</pre>`
        : renderSimpleMd(text);
    } else {
      // 其他格式（doc/xls/ppt 等旧格式）一律提示下载
      $('modalBody').innerHTML = `<div class="preview-tip">
        <div class="preview-tip-title">${esc(name)}</div>
        <p>该格式暂不支持预览，请下载后打开。</p>
        <p class="muted">${previewMeta(path)}</p>
      </div>`;
    }
  } catch (e) {
    if ($('modal').classList.contains('hidden')) return;
    $('modalBody').innerHTML = `<div class="notice">预览失败：${esc(e.message)}</div>`;
  }
  $('modalFoot').innerHTML = foot;
}

export async function deleteActivityFile(path) {
  if (!actCtx) return;
  const { projectName, dirname } = actCtx;
  if (!confirm(`删除「${path}」？\n会移到回收站，可在活动页「回收站」里恢复。`)) return;
  await api(`/projects/${enc(projectName)}/activities/${enc(dirname)}/files`, {
    method: 'DELETE', body: { path },
  });
  toast('已移入回收站', 'ok');
  await refreshActivity();
}

/* 回收站：列出与恢复。
 * 后端 /trash 与 /trash/restore 早已实现，但界面一直没入口 ——
 * 删除提示写着「可在磁盘恢复」，用户实际只能上服务器找（审计 PR-06 / E2E-3）。
 */
export async function openTrash() {
  if (!actCtx) return;
  const { projectName, dirname } = actCtx;
  const base = `/projects/${enc(projectName)}/activities/${enc(dirname)}`;
  openModal('回收站', loading());
  let items = [];
  try {
    const res = await api(base + '/trash');
    items = res.items || [];
  } catch (e) {
    $('modalBody').innerHTML = errorState(e.message || '读取回收站失败');
    return;
  }
  const rows = items.map(it => `<tr>
      <td>${esc(it.deleted_at || '—')}</td>
      <td class="mono">${esc(it.original || '')}</td>
      <td>${fmtBytes(it.size || 0)}</td>
      <td>${canWrite() ? `<button class="btn sm" data-act="restore-file" data-trash="${esc(it.trash)}">恢复</button>` : '—'}</td>
    </tr>`).join('');
  $('modalBody').innerHTML = items.length
    ? `<table class="tbl"><thead><tr><th>删除时间</th><th>原路径</th><th>大小</th><th></th></tr></thead>
       <tbody>${rows}</tbody></table>
       <p class="muted" style="margin-top:8px">恢复后回到原位置；原位置已有同名文件会提示冲突。</p>`
    : empty('回收站是空的');
  $('modalFoot').innerHTML = '<button class="btn" data-close-modal>关闭</button>';
}

export async function restoreFromTrash(trashPath) {
  if (!actCtx) return;
  const { projectName, dirname } = actCtx;
  const base = `/projects/${enc(projectName)}/activities/${enc(dirname)}`;
  try {
    await api(base + '/trash/restore', { method: 'POST', body: { trash: trashPath } });
    toast('已恢复', 'ok');
    await openTrash();          // 刷新列表
    await refreshActivity();
  } catch (e) {
    toast(e.message || '恢复失败', 'err');
  }
}

export async function recheckActivity() {
  if (!actCtx) return;
  const { projectName, dirname } = actCtx;
  const check = await api(`/projects/${enc(projectName)}/activities/${enc(dirname)}/check`);
  actCtx.detail.check = check;
  const list = el('#checkList');
  if (list) {
    list.innerHTML = renderChecklistHtml(check);
    els('#checkList .check-item').forEach(node => {
      node.addEventListener('click', ev => {
        if (ev.target.closest('button')) return;
        const no = Number(node.dataset.no);
        actCtx.selected = actCtx.selected === no ? 0 : no;
        els('#checkList .check-item').forEach(x => x.classList.toggle('active', Number(x.dataset.no) === actCtx.selected));
        renderFilesPanel();
      });
    });
  }
  const sum = el('#checkSum');
  if (sum) sum.innerHTML = checkSummary(check);
  const rsum = el('#reviewSum');
  if (rsum) rsum.innerHTML = reviewSummary(check);
  const partial = Number(check.partial_count || 0);
  const missing = Number(check.missing_count || 0);
  if (check.complete) {
    toast('核对完成：材料齐全', 'ok');
  } else if (!missing && partial) {
    toast(`核对完成：${partial} 项待补签字件`, 'warn');
  } else {
    toast(`核对完成：还缺 ${missing} 项`, 'warn');
  }
}

/* ---------------- 活动目录上传 ---------------- */
async function collectActivityDirs(base, rel = '', depth = 0, acc = []) {
  const entries = await api(base + '/files' + (rel ? '?sub=' + enc(rel) : ''));
  for (const e of entries) {
    if (!e.is_dir) continue;
    const path = rel ? `${rel}/${e.name}` : e.name;
    acc.push(path);
    if (depth < 1) await collectActivityDirs(base, path, depth + 1, acc);
  }
  return acc;
}

export async function openActivityUploadModal() {
  if (!actCtx) return;
  if (!canWrite()) { toast('需 editor/admin 权限', 'warn'); return; }
  const { projectName, dirname } = actCtx;
  const base = `/projects/${enc(projectName)}/activities/${enc(dirname)}`;
  openModal('上传文件到活动目录', `
    <div class="form-grid">
      <label class="field"><span>目标子目录</span>
        <select id="actUpSub"><option value="">活动根目录</option></select></label>
      <label class="field"><span>文件（≤50MB）</span><input type="file" id="actUpFile"></label>
    </div>
    <div class="hint" style="margin-top:8px">
      同名文件不会覆盖；扩展名限 docx / xlsx / doc / xls / pdf / 图片 / txt / md / zip / 7z。
    </div>
    <div id="actUpMsg" style="margin-top:10px"></div>
  `, `<button class="btn" data-close-modal>取消</button>
      <button class="btn primary" data-act="act-upload-run">上传</button>`);

  const sel = el('#actUpSub');
  try {
    const dirs = await collectActivityDirs(base);
    sel.innerHTML += dirs.map(d => `<option value="${esc(d)}">${esc(d)}</option>`).join('');
    if (actCtx.sub) sel.value = actCtx.sub;
  } catch (e) {
    // 子目录列表拿不到时仍可传到活动根目录
    toast('子目录列表加载失败：' + e.message, 'warn');
  }
}

export async function uploadActivityFile() {
  if (!actCtx) return;
  const input = el('#actUpFile');
  const f = input && input.files[0];
  if (!f) { toast('请选择文件', 'warn'); return; }
  const { projectName, dirname } = actCtx;
  const sub = el('#actUpSub').value;
  const fd = new FormData();
  fd.append('file', f);
  fd.append('sub', sub);
  el('#actUpMsg').innerHTML = '<span class="muted">上传中…</span>';
  try {
    const d = await api(`/projects/${enc(projectName)}/activities/${enc(dirname)}/upload`, {
      method: 'POST', body: fd,
    });
    closeModal();
    if (d.warning) toast('已上传；' + d.warning, 'warn');
    else toast(`已上传：${d.path}`, 'ok');
    await refreshActivity();          // 刷新文件列表与核对结果
  } catch (e) {
    el('#actUpMsg').innerHTML = `<div class="notice">上传失败：${esc(e.message)}</div>`;
    toast('上传失败：' + e.message, 'err');   // 409/400/413 显示后端 detail
  }
}

/* 项目级资料上传：不属于任何活动的文档（中期评估、管理制度、合同等）。
   服务端二元判断：命中 19 项清单就归到对应项，不命中落 其他/ 并给改名建议。 */
export async function openProjectFileModal(project) {
  if (!canWrite()) { toast('需 editor/admin 权限', 'warn'); return; }
  openModal('上传项目资料', `
    <div class="form-grid">
      <label class="field"><span>项目</span>
        <input type="text" id="pfProject" value="${esc(project)}" readonly></label>
      <label class="field"><span>文件</span>
        <input type="file" id="pfFile" accept=".docx,.xlsx,.doc,.xls,.pdf,.zip,.7z">
      </label>
    </div>
    <div class="hint" style="margin-top:10px">
      命中文档清单（19 项）的文件自动归到对应项，落在 <code>报告/</code>；
      认不出的落在 <code>其他/</code>，返回规范的命名建议。
    </div>
    <div id="pfMsg" class="hint" style="margin-top:8px"></div>
    <div id="pfResult"></div>
  `, `<button class="btn" data-close-modal>取消</button>
      <button class="btn primary" data-act="pf-upload" id="pfUploadBtn">上传</button>`);
}

export async function doProjectFileUpload() {
  const project = el('#pfProject')?.value || '';
  const input = el('#pfFile');
  const file = input?.files && input.files[0];
  const msg = el('#pfMsg');
  const btn = el('#pfUploadBtn');
  if (!file) { msg.textContent = '请先选择文件'; return; }
  btn.disabled = true;
  msg.textContent = '上传中…';
  try {
    const fd = new FormData();
    fd.append('project', project);
    fd.append('file', file);
    const r = await api('/sw/project-files/upload', { method: 'POST', body: fd });
    const m = r.matched;
    const sug = r.suggestion;
    el('#pfResult').innerHTML = `
      <div class="card" style="margin-top:10px">
        <div class="kv-row"><span class="k">已保存</span>
          <span class="v mono">${esc(r.stored)}</span></div>
        <div class="kv-row"><span class="k">大小</span>
          <span class="v">${(r.size / 1024 / 1024).toFixed(2)} MB</span></div>
        <div class="kv-row"><span class="k">归属</span>
          <span class="v">${m ? `清单第 ${m.item} 项：${esc(m.name)}` : '未命中清单，已放入 其他/'}</span></div>
        ${sug && sug.rename_to ? `
        <div class="kv-row"><span class="k">建议命名</span>
          <span class="v mono">${esc(sug.rename_to)}</span></div>
        <div class="hint">${esc(sug.hint || ('改名为上面这个，就能自动归到第 ' + (sug.item || '?') + ' 项'))}</div>` : ''}
      </div>`;
    msg.textContent = '';
  } catch (e) {
    msg.textContent = '上传失败：' + e.message;
  } finally {
    btn.disabled = false;
  }
}

export async function openPhotoUploadModal() {
  if (!actCtx) return;
  if (!canWrite()) { toast('需 editor/admin 权限', 'warn'); return; }
  const { projectName, dirname } = actCtx;
  actCtx.photo = {
    files: [], hashes: [], precheck: null, busy: false,
    project: projectName, activity: dirname,
  };
  openModal('上传活动照片', `
    <div class="form-grid">
      <label class="field"><span>项目 *</span><select id="photoProject"></select></label>
      <label class="field"><span>活动 *</span><select id="photoActivity"></select></label>
      <label class="field"><span>拍摄日期 *</span>
        <input type="date" id="photoDate" max="${todayIso()}" value="${todayIso()}"></label>
      <label class="field"><span>场景（可选）</span>
        <input type="text" id="photoScene" placeholder="主会场 / 分组走访"></label>
      <label class="field full"><span>照片（最多 60 张，单张 ≤20MB，整批 ≤120MB）</span>
        <div id="photoDrop" class="photo-drop">
          <input type="file" id="photoFiles" accept="image/*" multiple hidden>
          <div>拖拽照片到这里，或 <a href="#" data-act="photo-pick">选择文件</a></div>
          <div id="photoSelInfo" class="hint">已选 0 张 / 0 MB</div>
        </div>
      </label>
    </div>
    <label class="row" style="margin-top:10px;gap:6px">
      <input type="checkbox" id="photoAllowDup">
      <span class="hint">允许重复上传（跳过 24 小时同日期同场景批次检查）</span>
    </label>
    <div id="photoMsg" class="hint" style="margin-top:8px"></div>
    <div id="photoResult"></div>
  `, `<button class="btn" data-close-modal>取消</button>
      <button class="btn" data-act="photo-precheck">重新预检</button>
      <button class="btn primary" data-act="photo-upload" id="photoUploadBtn" disabled>上传</button>`);

  const selP = el('#photoProject');
  const projects = await ensureProjects().catch(() => []);
  selP.innerHTML = (projects || [])
    .map(p => `<option value="${esc(p.name)}">${esc(p.name)}</option>`).join('');
  selP.value = projectName;
  selP.addEventListener('change', () => loadPhotoActivities(selP.value, ''));

  const drop = el('#photoDrop');
  drop.addEventListener('dragover', e => { e.preventDefault(); drop.classList.add('over'); });
  drop.addEventListener('dragleave', () => drop.classList.remove('over'));
  drop.addEventListener('drop', e => {
    e.preventDefault();
    drop.classList.remove('over');
    setPhotoFiles(Array.from(e.dataTransfer.files || []));
  });
  el('#photoFiles').addEventListener('change', e => setPhotoFiles(Array.from(e.target.files || [])));

  await loadPhotoActivities(projectName, dirname);
}

async function loadPhotoActivities(project, preferred) {
  const sel = el('#photoActivity');
  if (!sel) return;
  sel.innerHTML = '<option value="">加载中…</option>';
  try {
    const d = await api('/projects/' + enc(project) + '/activities');
    const names = d.existing || [];
    sel.innerHTML = names.length
      ? names.map(n => `<option value="${esc(n)}">${esc(n)}</option>`).join('')
      : '<option value="">（该项目还没有活动目录）</option>';
    if (preferred && names.includes(preferred)) sel.value = preferred;
  } catch (e) {
    sel.innerHTML = '<option value="">加载失败</option>';
    toast('活动列表加载失败：' + e.message, 'warn');
  }
}

function setPhotoFiles(files) {
  const st = actCtx && actCtx.photo;
  if (!st) return;
  const images = files.filter(f => /\.(jpe?g|png|gif|bmp|webp)$/i.test(f.name));
  const ignored = files.length - images.length;
  st.files = images.slice(0, 200);
  st.hashes = [];
  st.precheck = null;
  const bytes = st.files.reduce((n, f) => n + f.size, 0);
  el('#photoSelInfo').textContent = `已选 ${st.files.length} 张 / ${fmtBytes(bytes)}`
    + (images.length > 200 ? '（超出 200 张，已截断）' : '')
    + (ignored ? `（忽略 ${ignored} 个非图片文件）` : '');
  el('#photoResult').innerHTML = '';
  el('#photoMsg').textContent = '';
  const btn = el('#photoUploadBtn');
  if (btn) btn.disabled = !st.files.length;
  if (st.files.length) runPhotoPrecheck();
}

// 浏览器端 SHA-256：Web Crypto 只收 ArrayBuffer，逐张算避免大文件卡死
async function fileSha256(file) {
  const buf = await file.arrayBuffer();
  const digest = await crypto.subtle.digest('SHA-256', buf);
  return Array.from(new Uint8Array(digest))
    .map(b => b.toString(16).padStart(2, '0')).join('');
}

export async function runPhotoPrecheck() {
  const st = actCtx && actCtx.photo;
  if (!st || !st.files.length) { toast('先选择照片', 'warn'); return; }
  const project = el('#photoProject').value;
  const activity = el('#photoActivity').value;
  const date = el('#photoDate').value;
  const scene = el('#photoScene').value.trim();
  if (!project || !activity) { toast('项目和活动必填', 'warn'); return; }
  if (!date) { toast('拍摄日期必填', 'warn'); return; }
  if (date > todayIso()) { toast('拍摄日期不能晚于今天', 'warn'); return; }

  st.project = project;
  st.activity = activity;
  const msg = el('#photoMsg');
  const btn = el('#photoUploadBtn');
  st.busy = true;
  if (btn) btn.disabled = true;

  try {
    if (!(window.crypto && crypto.subtle)) {
      st.precheck = { new: st.files.length, duplicated: [], duplicate_batch: null };
      msg.textContent = '当前环境不支持浏览器哈希，跳过预检；上传时由服务端按 sha256 去重。';
      if (btn) btn.disabled = false;
      return;
    }
    st.hashes = [];
    for (let i = 0; i < st.files.length; i++) {
      st.hashes.push(await fileSha256(st.files[i]));
      // 每 3 张让出一次主线程，进度条才动得起来
      if (i % 3 === 0 || i === st.files.length - 1) {
        msg.textContent = `计算哈希 ${i + 1}/${st.files.length}…`;
        await new Promise(r => setTimeout(r, 0));
      }
    }
    msg.textContent = '预检中…';
    const r = await api('/sw/photos/precheck', { method: 'POST', body: {
      project, activity, hashes: st.hashes, shot_date: date, scene,
    } });
    st.precheck = r;
    const dup = new Set(r.duplicated || []);
    const dupNames = st.files.filter((f, i) => dup.has(st.hashes[i])).map(f => f.name);
    let text = `新增 ${r.new} 张 / 重复 ${(r.duplicated || []).length} 张`;
    if (dupNames.length) {
      text += `（${dupNames.slice(0, 3).join('、')}${dupNames.length > 3 ? ' 等' : ''}）`;
    }
    if (r.duplicate_batch) {
      text += `；24 小时内已传过同日期同场景批次 ${r.duplicate_batch}，需勾选「允许重复上传」`;
    }
    msg.textContent = text;
    if (btn) btn.disabled = false;
  } catch (e) {
    msg.innerHTML = `<span class="err">预检失败：${esc(e.message)}</span>`;
    toast('预检失败：' + e.message, 'err');
    if (btn) btn.disabled = !st.files.length;
  } finally {
    st.busy = false;
  }
}

export async function uploadPhotos() {
  const st = actCtx && actCtx.photo;
  if (!st || !st.files.length) { toast('先选择照片', 'warn'); return; }
  if (st.busy) { toast('正在预检，请稍候', 'warn'); return; }
  const project = el('#photoProject').value;
  const activity = el('#photoActivity').value;
  const date = el('#photoDate').value;
  const scene = el('#photoScene').value.trim();
  const allowDup = el('#photoAllowDup').checked;
  if (!date) { toast('拍摄日期必填', 'warn'); return; }
  if (date > todayIso()) { toast('拍摄日期不能晚于今天', 'warn'); return; }
  if (st.precheck && st.precheck.duplicate_batch && !allowDup) {
    toast('该批次 24 小时内已上传过；确认重复请勾选「允许重复上传」', 'warn');
    return;
  }

  const fd = new FormData();
  fd.append('project', project);
  fd.append('activity', activity);
  fd.append('shot_date', date);
  fd.append('scene', scene);
  fd.append('note', '');
  fd.append('allow_duplicate', allowDup ? 'true' : 'false');
  fd.append('compress', 'true');
  st.files.forEach(f => fd.append('files', f, f.name));

  el('#photoMsg').textContent = `上传中（${st.files.length} 张）…`;
  el('#photoUploadBtn').disabled = true;
  try {
    const r = await api('/sw/photos/upload', { method: 'POST', body: fd });
    renderPhotoReceipt(r);
    toast(`已上传 ${r.saved} 张，跳过 ${(r.skipped || []).length} 张`,
      r.saved ? 'ok' : 'warn');
  } catch (e) {
    el('#photoMsg').innerHTML = `<span class="err">上传失败：${esc(e.message)}</span>`;
    toast('上传失败：' + e.message, 'err');
    el('#photoUploadBtn').disabled = false;
  }
}

function renderPhotoReceipt(r) {
  const reasons = { duplicate: '内容重复', exists: '同名已存在', invalid: '无法识别' };
  const skipped = (r.skipped || []).map(s =>
    `<li>${esc(s.original)} — ${esc(reasons[s.reason] || s.reason)}`
    + `${s.existing ? `（已有 ${esc(s.existing)}）` : ''}</li>`).join('');
  el('#photoResult').innerHTML = `
    <div class="notice green" style="margin-top:10px">
      批次 ${esc(r.batch_id)}：新增 ${r.saved} 张，跳过 ${(r.skipped || []).length} 张
      ${r.total_bytes ? `，共 ${fmtBytes(r.total_bytes)}` : ''}
    </div>
    ${skipped ? `<div class="section-title">跳过明细</div><ul class="hint">${skipped}</ul>` : ''}`;
  el('#photoMsg').textContent = '上传完成，点「完成」关闭并刷新。';
  $('modalFoot').innerHTML = '<button class="btn primary" data-act="photo-done">完成</button>';
}

/* ---------------- 生成材料弹窗 ---------------- */
function prefillData(proj, detail, dirname) {
  const d = (proj && proj.data) || {};
  const p = d.project || {};
  const parties = d.parties || {};
  const leader = (d.staff || {}).leader || {};
  const executer = parties.executer || {};
  return {
    '项目名称': p.name || (proj && proj.name) || '',
    '活动名称': activityNameFromDir(dirname),
    '项目编号': (detail && detail.code) || '',
    '项目负责人': leader.name || '',
    '项目社工': leader.name || '',
    '执行社工': leader.name || '',
    '年月日': todayCn(),
    '填表日期': todayCn(),
    '收款单位': executer.name || '',
    '帐号': executer.account || '',
    '开户行': executer.bank || '',
  };
}

export async function openFillModal() {
  if (!actCtx) return;
  const { projectName, dirname, project, detail } = actCtx;
  const projSuite = (project && (project.template_suite || project.suite)) || null;
  const allTpls = await ensureTemplates(false, projSuite);
  // 决算表/报销单只用于「上传后校验」：系统生成出来都是空壳，必须人工按
  // 实际票据填。后端在 /api/templates 用 fillable=false 标出来（2026-11-24）。
  const tpls = allTpls.filter(t => t.fillable !== false);
  if (!tpls.length) { toast('模板库为空，请检查 templates/library', 'warn'); return; }
  const defaults = prefillData(project, detail, dirname);
  // 满意度调查表/测评汇总表的「年 月 日」是活动举办日：后端按模板名取活动时间，
  // 弹窗这里同步显示，免得「页面上看到打印日、文件里却是活动日」对不上。
  const ACTIVITY_DATED_TPLS = ['服务对象满意度调查表', '满意度测评汇总表'];
  const activityDateCn = (detail && detail['活动时间_cn']) || '';
  const options = tpls.map(t => `<option value="${esc(t.name)}">${esc(t.name)}（${esc(t.kind)}）</option>`).join('');
  openModal('生成材料 · 模板填充', `
    <div class="form-grid">
      <label class="field"><span>模板</span><select id="fillTpl">${options}</select></label>
      <label class="field"><span>输出文件名（留空 = 模板名）</span><input id="fillOut" placeholder="如 01-活动计划.docx"></label>
      <label class="field" id="fillStyleField"><span>文风</span>
        <select id="fillStyle"><option value="">默认文风</option></select></label>
    </div>
    <label class="field" style="flex-direction:row;align-items:center;gap:8px;margin:4px 0 10px">
      <input type="checkbox" id="fillUseLlm" style="width:auto;margin:0">
      <span style="margin:0" id="fillLlmLabel">使用 LLM 生成内容</span>
    </label>
    <div id="fillLlmHint" class="hint" style="margin:-6px 0 10px"></div>
    <div class="section-title">模板占位符</div>
    <div id="fillPh" class="chips"></div>
    <div class="section-title">填充数据 <span class="hint">留空不改；改动过的值会覆盖系统数据</span></div>
    <div id="fillForm" class="form-grid"></div>
    <div id="fillMsg" style="margin-top:12px"></div>
  `, `<button class="btn" data-close-modal>取消</button>
      <button class="btn primary" data-act="fill-submit">提交生成</button>`, true);

  // 文风清单由 /capabilities 下发；拉取失败时静默隐藏，不影响生成
  api('/sw/capabilities').then(cap => {
    const sel = el('#fillStyle');
    if (!sel) return;
    const styles = (cap && cap.llm && cap.llm.styles) || [];
    const defStyle = (cap && cap.llm && cap.llm.default_style) || '';
    if (!styles.length) return;
    sel.innerHTML = styles.map(s => `<option value="${esc(s)}"${s === defStyle ? ' selected' : ''}>${esc(s)}</option>`).join('');
    if (defStyle && styles.includes(defStyle)) sel.value = defStyle;
  }).catch(() => {
    const field = el('#fillStyleField');
    if (field) field.classList.add('hidden');
  });

  const tplSel = el('#fillTpl');
  const renderForm = () => {
    const t = tpls.find(x => x.name === tplSel.value) || tpls[0];
    const phs = t.placeholders || [];
    el('#fillPh').innerHTML = phs.length
      ? phs.map(p => `<span class="chip">${esc(p)}</span>`).join('')
      : '<span class="muted">该模板没有占位符</span>';
    // 内容段只能由 LLM 产出的模板强制勾选并置灰；其余按推断出的 task 判定。
    // plan/brief/summary/supervision 必选 LLM；notice 可选；推断不出 task 则不支持 LLM。
    const task = inferLlmTask(t.name);
    const need = REQUIRED_LLM_TASKS.includes(task);
    const box = el('#fillUseLlm');
    if (box) {
      const supported = !!task;
      box.checked = need;
      box.disabled = need || !supported;
      el('#fillLlmLabel').textContent = need
        ? '使用 LLM 生成内容（该模板必须用 LLM，不可取消）'
        : (supported
          ? '使用 LLM 生成内容（可选：先用知识库+项目资料冷化，再填模板）'
          : '该模板不使用 LLM 生成（仅用系统数据填充）');
      el('#fillLlmHint').textContent = need
        ? '该模板的背景、目的、目标、总结等段落没有现成数据，只能由 LLM 依据项目书与知识库生成。'
        : (supported ? '不勾选则只用系统已有数据直接填充。' : '');
    }
    el('#fillForm').innerHTML = phs.map(p => {
      const key = phKey(p);
      const tplBase = String(t.name).replace(/^\d+[-_.\s]*/, '').replace(/\.(docx|xlsx)$/i, '');
      const fromActivity = key === '年月日' && activityDateCn
        && ACTIVITY_DATED_TPLS.includes(tplBase);
      const val = fromActivity
        ? activityDateCn
        : (defaults[key] != null ? defaults[key] : '');
      return `<label class="field"><span>${esc(key)}</span>
        <input data-fill-key="${esc(key)}" data-def="${esc(val)}" value="${esc(val)}" placeholder="留空则用系统数据">
      </label>`;
    }).join('') || '<div class="muted">无占位符，直接提交即可复制模板。</div>';
  };
  tplSel.addEventListener('change', renderForm);
  renderForm();
}

/* 模板名 → LLM 任务名。这五类模板有 LLM 内容段。
   先查精确映射，再按关键词匹配不同套件的模板名（如 08新闻稿模板 / 05活动简报 /
   06活动总结 / 10监督记录表）；其余返回 null（非 LLM 必选）。
   与 engine/llm.py 的 TASKS 及 api/routes/agent.py 的 _SW_TASK_TEMPLATE 保持一致。*/
const LLM_TASK_BY_TPL = {
  '计划书': 'plan',
  '简报': 'brief',
  '总结报告': 'summary',
  '监督记录': 'supervision',
  '活动通知': 'notice',
};
const REQUIRED_LLM_TASKS = ['plan', 'brief', 'summary', 'supervision'];

function inferLlmTask(tplName) {
  const raw = String(tplName || '').replace(/\.(docx|xlsx)$/i, '');
  const bare = raw.replace(/^\d+[-_.\s]*/, '');
  const exact = LLM_TASK_BY_TPL[raw] || LLM_TASK_BY_TPL[bare];
  if (exact) return exact;
  if (/计划/.test(bare)) return 'plan';
  if (/简报|新闻稿/.test(bare)) return 'brief';
  if (/总结/.test(bare)) return 'summary';
  if (/监督/.test(bare)) return 'supervision';
  if (/通知/.test(bare)) return 'notice';
  return null;
}

/* 轮询异步任务 /sw/tasks/{id}，每 2s 更新 #fillMsg 的阶段与百分比。
   成功返回 result；失败抛错。 */
async function pollSwTask(taskId) {
  for (;;) {
    await new Promise(resolve => setTimeout(resolve, 2000));
    const t = await api(`/sw/tasks/${enc(taskId)}`);
    const msg = el('#fillMsg');
    if (msg && t) {
      const stage = t.stage || (t.status === 'pending' ? '排队中' : '生成中');
      const pct = t.percent != null ? ` ${t.percent}%` : '';
      msg.innerHTML = `<span class="muted">${esc(stage)}${pct}…</span>`;
    }
    if (!t || t.status === 'done') return (t && t.result) || {};
    if (t.status === 'failed') throw new Error(t.error || 'LLM 异步任务失败');
  }
}

export async function submitFill() {
  if (!actCtx) return;
  const { projectName, dirname, project } = actCtx;
  const projSuite = (project && (project.template_suite || project.suite)) || null;
  const tpl = el('#fillTpl').value;
  const out = el('#fillOut').value.trim();
  const style = el('#fillStyle') ? el('#fillStyle').value : '';
  const data = {};
  els('[data-fill-key]').forEach(inp => {
    const key = inp.dataset.fillKey;
    const def = inp.dataset.def || '';
    const val = inp.value.trim();
    if (val !== def) data[key] = val;       // 包含「清空」：显式传空串覆盖
  });
  const body = { template: tpl, data };
  if (out) body.output = out;
  const useLlm = !!(el('#fillUseLlm') && el('#fillUseLlm').checked);
  const task = inferLlmTask(tpl);
  const llmEnabled = useLlm && !!task;
  // 勾了 LLM 就走 LLM（不管有没有改字段）：
  // 原实现在「勾选 + 改过字段」时静默走普通 fill，LLM 根本不执行，
  // 用户以为用了 LLM 其实没用（2026-11-24 查出的 bug）。
  // 复用的是 _llm 留档：有留档直接取，没有才调 LLM，避免重复等 2–4 分钟。
  const untouched = Object.keys(data).length === 0;
  if (llmEnabled) {
    el('#fillMsg').innerHTML = '<span class="muted">正在提交 LLM 生成任务（约 2–4 分钟，'
      + '依据项目书与知识库）…</span>';
  } else {
    el('#fillMsg').innerHTML = '<span class="muted">生成中…</span>';
  }
  try {
    let r;
    if (llmEnabled) {
      // 先看有没有留档：有就只补 LLM 字段（秒出），没有才真调 LLM
      let cached = null;
      try {
        const c = await api(`/projects/${enc(projectName)}/activities/${enc(dirname)}`
          + `/llm-cache?task=${enc(task)}`);
        if (c && c.exists && c.result) cached = c.result;
      } catch { /* 读不到就当没有 */ }
      if (cached && !untouched) {
        // 用户改过的字段优先，LLM 字段从留档补
        const merged = { ...Object.fromEntries(
          Object.entries(cached).filter(([k]) => !k.startsWith('_'))) , ...data };
        r = await api(`/projects/${enc(projectName)}/activities/${enc(dirname)}/fill`, {
          method: 'POST', body: { template: tpl, data: merged, ...(out ? { output: out } : {}) },
        });
        r.grounding_used = '复用留档';
      } else {
        const llmBody = {
          task,
          template: tpl,
          style,
          ...(out ? { output: out } : {}),
          ...(projSuite ? { suite: projSuite } : {}),
          ...(Object.keys(data).length ? { data } : {}),
        };
        let job;
        try {
          job = await api('/sw/run', {
            method: 'POST',
            body: {
              project: projectName,
              activity: dirname,
              ...llmBody,
              async: true,
            },
          });
        } catch (e) {
          // 旧后端没有异步 /sw/run 时回退同步 /llm-fill（仍带 style）
          if (e && (e.status === 404 || e.status === 405 || e.status === 501)) {
            r = await api(`/projects/${enc(projectName)}/activities/${enc(dirname)}/llm-fill`, {
              method: 'POST', body: llmBody,
            });
          } else {
            throw e;
          }
        }
        if (!r) {
          if (job && job.task_id) r = await pollSwTask(job.task_id);
          else if (job) r = job;
          else throw new Error('异步任务未返回结果');
        }
      }
    } else {
      r = await api(`/projects/${enc(projectName)}/activities/${enc(dirname)}/fill`, {
        method: 'POST', body,
      });
    }
    const missing = r.missing || [];
    const g = r.grounding ? `；冷化依据：${esc(r.grounding)}` : '';
    const cal = r.calendar_sync && r.calendar_sync.synced
      ? `<div style="margin-top:4px;">📅 已同步到日历（${esc(r.calendar_sync.start)}）· <a href="/calendar/" target="_blank" rel="noopener">查看日历 ↗</a></div>`
      : '';
    el('#fillMsg').innerHTML = `<div class="notice green">
      已生成 <b>${esc(r.path)}</b>，填充 ${esc(r.filled)} 处${missing.length ? `；缺 ${missing.length} 个占位符：${esc(missing.join('、'))}` : ''}${g}。${cal}
    </div>`;
    $('modalFoot').innerHTML = '<button class="btn" data-close-modal>关闭</button>' +
      '<button class="btn primary" data-act="close-refresh">关闭并刷新</button>';
    toast('材料已生成：' + r.path, 'ok');
  } catch (e) {
    el('#fillMsg').innerHTML = `<div class="notice">生成失败：${esc(e.message)}</div>`;
    toast('生成失败：' + e.message, 'err');
  }
}

/* ---------------- LLM 生成弹窗 ---------------- */
/* 自动整理：把放错位置/命名不规范的材料归位改名。先出方案给用户看。*/
let tidyPlan = null;
export async function openTidyModal() {
  if (!actCtx) return;
  const { projectName, dirname } = actCtx;
  openModal('自动整理 · 材料归位', '<div class="muted">正在扫描…</div>',
    '<button class="btn" data-close-modal>取消</button>', true);
  try {
    const p = await api(`/projects/${enc(projectName)}/activities/${enc(dirname)}/tidy`);
    tidyPlan = p.actions || [];
    if (!tidyPlan.length) {
      $('modalBody').innerHTML = '<div class="notice green">'
        + '材料位置与命名都符合规范，无需整理。</div>';
      if ((p.skipped || []).length) {
        $('modalBody').innerHTML += '<div class="section-title">已跳过</div>'
          + p.skipped.map(x => `<div class="muted">${esc(x.from)} — ${esc(x.reason)}</div>`).join('');
      }
      $('modalFoot').innerHTML = '<button class="btn" data-close-modal>关闭</button>';
      return;
    }
    $('modalBody').innerHTML = '<div class="notice">将执行以下 '
      + tidyPlan.length + ' 项整理（只搬动和改名，不改内容）：</div>'
      + tidyPlan.map(a => `<div class="file-row"><span class="nm">${esc(a.from)}</span>`
        + `<span class="sz">→ ${esc(a.to)}</span>`
        + `<span class="tm">${esc(a.reason)}</span></div>`).join('')
      + ((p.skipped || []).length
        ? '<div class="section-title">已跳过</div>'
          + p.skipped.map(x => `<div class="muted">${esc(x.from)} — ${esc(x.reason)}</div>`).join('')
        : '')
      + '<div id="tidyMsg" style="margin-top:12px"></div>';
    $('modalFoot').innerHTML = '<button class="btn" data-close-modal>取消</button>'
      + '<button class="btn primary" data-act="tidy-apply">执行整理</button>';
  } catch (e) {
    $('modalBody').innerHTML = `<div class="notice">扫描失败：${esc(e.message)}</div>`;
    $('modalFoot').innerHTML = '<button class="btn" data-close-modal>关闭</button>';
  }
}

export async function applyTidy() {
  if (!actCtx || !tidyPlan || !tidyPlan.length) return;
  const { projectName, dirname } = actCtx;
  el('#tidyMsg').innerHTML = '<span class="muted">整理中…</span>';
  try {
    const r = await api(`/projects/${enc(projectName)}/activities/${enc(dirname)}/tidy`, {
      method: 'POST', body: { actions: tidyPlan },
    });
    const errs = r.errors || [];
    el('#tidyMsg').innerHTML = `<div class="notice green">已整理 ${r.moved} 项`
      + `${errs.length ? `，${errs.length} 项失败` : ''}。</div>`
      + errs.map(e => `<div class="muted">${esc(e.from)} — ${esc(e.error)}</div>`).join('');
    $('modalFoot').innerHTML = '<button class="btn" data-close-modal>关闭</button>'
      + '<button class="btn primary" data-act="close-refresh">关闭并刷新</button>';
    toast(`已整理 ${r.moved} 项`, 'ok');
  } catch (e) {
    el('#tidyMsg').innerHTML = `<div class="notice">整理失败：${esc(e.message)}</div>`;
  }
}


/* 读取该任务上次留档的生成结果并回显。没有就保持空白，等用户点「生成」。*/
async function loadLlmCache(task) {
  if (!actCtx || !task) return;
  const { projectName, dirname } = actCtx;
  try {
    const r = await api(`/projects/${enc(projectName)}/activities/${enc(dirname)}`
      + `/llm-cache?task=${enc(task)}`);
    if (!r || !r.exists || !r.result) return;
    renderLlmResult(r.result, `（读取自 ${r.saved_at || ''} 的留档，可直接编辑或重新生成）`);
  } catch { /* 读不到就按没有处理 */ }
}

/* 把生成结果渲染成可编辑字段区。runLlm 与 loadLlmCache 共用。*/
function renderLlmResult(all, hint) {
  const check = all._check || null;
  const rewrites = Number(all._rewrites || 0);
  const fields = Object.fromEntries(
    Object.entries(all).filter(([k]) => !k.startsWith('_')));
  actCtx.llm = { result: fields, check };
  el('#llmMsg').textContent = hint || '生成完成，可逐字段修改。';
  el('#llmResult').innerHTML = renderSelfCheck(check, rewrites) +
    `<div class="section-title">生成结果</div>` +
    Object.entries(fields).map(([k, v]) => {
      const isArr = Array.isArray(v);
      const text = isArr ? JSON.stringify(v, null, 2) : String(v ?? '');
      return `<label class="field"><span>${esc(k)}${isArr ? '（数组，JSON）' : ''}</span>
        <textarea data-llm-key="${esc(k)}" data-array="${isArr ? '1' : '0'}">${esc(text)}</textarea>
      </label>`;
    }).join('');
}

/* 文风自检结果条：通过=绿色，未通过=黄色（.notice 默认色） */
function renderSelfCheck(check, rewrites) {
  if (!check || typeof check !== 'object') return '';
  const score = Number(check.score) || 0;
  const words = Number(check.words) || 0;
  if (check.ok) {
    return `<div class="notice green">文风自检通过（${score} 分，${words} 字${rewrites ? `，已自动重写 ${rewrites} 次` : ''}）</div>`;
  }
  const issues = (check.issues || []).map(esc).join('；') || '未达到文风要求';
  return `<div class="notice">自检未通过：${issues}（${words} 字）` +
    `<br>已自动重写 ${rewrites || 0} 次${rewrites ? '，仍未达标，可手动修改后落盘' : ''}</div>`;
}

/* LLM 生成阶段文案。一次调用实测 50~100 秒（含文风自检重写一次），
 * 全程静默会让人以为卡死，所以按后端进度改文案（2026-11-23）。*/
const STAGE_TEXT = {
  generating: s => `生成中（已 ${s}s，约需 1.5–4 分钟）…`,
  checking: s => `正在自检文风（已 ${s}s）…`,
  rewriting: s => `自检未达标，正在重写（已 ${s}s）…`,
  done: s => `生成完成（用时 ${s}s），可逐字段修改。`,
};

/* 轮询 /llm-progress，把「生成中」细化成具体阶段。返回停止函数。*/
function startLlmPoll(projectName, dirname) {
  const started = Date.now();
  let alive = true;
  const tick = async () => {
    if (!alive) return;
    const elapsed = Math.round((Date.now() - started) / 1000);
    try {
      const p = await api(`/projects/${enc(projectName)}/activities/${enc(dirname)}/llm-progress`);
      const fn = STAGE_TEXT[p && p.stage] || STAGE_TEXT.generating;
      if (alive) el('#llmMsg').textContent = fn(elapsed);
    } catch { /* 进度查询失败不影响生成 */ }
    if (alive) setTimeout(tick, 3000);
  };
  setTimeout(tick, 2000);
  return () => { alive = false; };
}

export async function runLlm() {
  if (!actCtx) return;
  const { projectName, dirname } = actCtx;
  const task = el('#llmTask').value;
  const style = el('#llmStyle').value;
  el('#llmMsg').textContent = STAGE_TEXT.generating(0);
  el('#llmResult').innerHTML = '';
  const stopPoll = startLlmPoll(projectName, dirname);
  try {
    const r = await api(`/projects/${enc(projectName)}/activities/${enc(dirname)}/llm`, {
      method: 'POST', body: { task, style },
    });
    stopPoll();
    renderLlmResult(r.result || {}, '生成完成，可逐字段修改。');
  } catch (e) {
    stopPoll();
    el('#llmMsg').textContent = '生成失败：' + e.message;
    toast('LLM 生成失败：' + e.message, 'err');
  }
}

export async function applyLlm() {
  if (!actCtx || !actCtx.llm || !actCtx.llm.result) {
    toast('请先生成内容', 'warn');
    return;
  }
  const { projectName, dirname } = actCtx;
  const task = el('#llmTask').value;
  const style = el('#llmStyle').value;
  const tpl = el('#llmTpl').value;
  const out = el('#llmOut').value.trim();
  const forceChecked = !!(el('#llmForce') && el('#llmForce').checked);
  if (!tpl) { toast('请先选择落盘模板（弹窗顶部「落盘模板」）', 'warn'); return; }

  const data = {};
  for (const ta of els('[data-llm-key]')) {
    const key = ta.dataset.llmKey;
    if (ta.dataset.array === '1') {
      try { data[key] = JSON.parse(ta.value); }
      catch { toast(`字段「${key}」不是合法 JSON`, 'err'); return; }
    } else {
      data[key] = ta.value;
    }
  }
  const dirty = JSON.stringify(data) !== JSON.stringify(actCtx.llm.result);
  const body = { task, style, template: tpl };
  if (out) body.output = out;
  if (forceChecked) body.force = true;
  el('#llmMsg').textContent = '落盘中…';
  try {
    let r;
    if (dirty) {
      r = await api(`/projects/${enc(projectName)}/activities/${enc(dirname)}/fill`, {
        method: 'POST', body: { template: tpl, data, ...(out ? { output: out } : {}) },
      });
    } else {
      r = await api(`/projects/${enc(projectName)}/activities/${enc(dirname)}/llm-fill`, {
        method: 'POST', body,
      });
    }
    const missing = r.missing || [];
    const calText = r.calendar_sync && r.calendar_sync.synced
      ? ` · 已同步到日历（${r.calendar_sync.start}）` : '';
    el('#llmMsg').textContent = `已落盘：${r.path}（填充 ${r.filled} 处${missing.length ? `，缺 ${missing.length} 项` : ''}）${calText}`;
    $('modalFoot').innerHTML = '<button class="btn" data-close-modal>关闭</button>' +
      '<button class="btn primary" data-act="close-refresh">关闭并刷新</button>';
    toast('已落盘：' + r.path, 'ok');
  } catch (e) {
    // 409 = 覆盖保护（目标文件已存在且活动状态是 imported/generated 等）。
    // 这是要防误覆盖人工修改，但界面之前没有任何确认入口，用户只看到
    // 「不起作用」（2026-11-23 实测：llmMsg 停在「落盘中…」→ 409）。
    // 处理：勾上「覆盖已存在」并提示用户再点一次，下次请求就带 force=true。
    const msg = String(e.message || '');
    if (/409|force=true|覆盖/.test(msg)) {
      // 不依赖 confirm（await 之后调用，部分浏览器会拦截）：
      // 直接把勾选框勾上并提示，用户再点一次即可。
      const box = el('#llmForce');
      if (box) box.checked = true;
      el('#llmMsg').textContent =
        `「${out || tpl}」已存在。已自动勾选「覆盖已存在的同名文件」，再点一次「应用并落盘」即可覆盖。`;
      toast('文件已存在：已勾选覆盖，请再点一次', 'warn');
    } else {
      el('#llmMsg').textContent = '落盘失败：' + e.message;
      toast('落盘失败：' + e.message, 'err');
    }
  }
}
