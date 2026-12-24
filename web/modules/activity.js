// 社工管理界面 · 拆分模块 activity.js（原生 ES Module）
import { computeActivityStage, renderFieldNotesCardHtml, renderStageGuideHtml } from './activity-stage.js';
import { mountActivityPeople } from './people-activity.js';
import { route } from './project-wizard.js';
import { canWrite, closeModal, ensureProjects, ensureTemplates, errorState, openModal, setTitle } from './shell.js';
import { collapsibleMenu } from './ui.js';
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

      ${(() => {
        const write = canWrite();
        const dis = write ? '' : 'disabled title="需 editor/admin"';
        const { stageActions } = computeActivityStage(check, fieldNotes, detail.workflow);
        const primaryActs = new Set(stageActions.map(a => a.act));
        const primaryHtml = stageActions.map(a =>
          `<button class="btn ${a.primary ? 'primary ' : ''}sm" data-act="${esc(a.act)}" ${a.writeOnly && !write ? 'disabled title="需 editor/admin"' : ''}>${esc(a.label)}</button>`
        ).join('');
        const allTools = [
          { act: 'open-photo-upload', html: `<button class="btn sm" data-act="open-photo-upload" ${dis}>📷 上传照片</button>` },
          { act: 'act-upload', html: `<button class="btn sm" data-act="act-upload" ${dis}>上传文件</button>` },
          { act: 'open-fill', html: `<button class="btn sm" data-act="open-fill" ${dis}>✨ 生成材料</button>` },
          { act: 'open-invoice', html: `<button class="btn sm" data-act="open-invoice" ${dis}>报销校验</button>` },
          { act: 'do-check', html: '<button class="btn sm" data-act="do-check">重新核对</button>' },
          { act: 'open-photo-zip', html: `<button class="btn sm" data-act="open-photo-zip" ${dis}>📦 ZIP 批量传图</button>` },
          { act: 'open-tidy', html: `<button class="btn sm" data-act="open-tidy" ${dis}>自动整理</button>` },
          { act: 'open-trash', html: '<button class="btn ghost sm" data-act="open-trash">回收站</button>' },
          { act: 'open-ai-tone', html: `<button class="btn sm" data-act="open-ai-tone" ${dis}>🧹 一键去 AI 味</button>` },
          { act: 'open-caption', html: `<button class="btn sm" data-act="open-caption" ${dis}>生成图注</button>` },
          { act: 'do-images-fill', html: `<button class="btn sm" data-act="do-images-fill" ${dis}>🖼 照片自动插表</button>` },
          { act: 'open-sat', html: `<button class="btn sm" data-act="open-sat" ${dis}>满意度统计</button>` },
        ];
        if (isAdmin()) allTools.push({ act: 'sync-feishu', html: '<button class="btn ghost sm" data-act="sync-feishu">同步飞书</button>' });
        const extraHtml = allTools.filter(t => !primaryActs.has(t.act)).map(t => t.html).join('');
        return `<div class="act-workbench">
        <div class="act-wb-card">
          <h4>当前阶段操作</h4>
          <div class="act-wb-actions">
            ${primaryHtml}
            ${collapsibleMenu('更多工具', extraHtml)}
          </div>
        </div>
      </div>`;
      })()}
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
        ${!isDir && hasNativeOpenFile() ? `<button class="btn sm primary" data-act="open-native" data-path="${esc(path)}">用 WPS/Word 打开</button>` : ''}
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

function hasNativeOpenFile() {
  return Boolean(window.SW_HOST && typeof window.SW_HOST.openFile === 'function');
}

export async function openActivityFileNative(path) {
  if (!actCtx || !hasNativeOpenFile()) return;
  const { projectName, dirname } = actCtx;
  const url = `${API}/projects/${enc(projectName)}/activities/${enc(dirname)}/download?path=${enc(path)}`;
  const filename = String(path).split('/').pop() || 'file';
  try {
    const res = await window.SW_HOST.openFile({
      url,
      filename,
      project: projectName,
      activity: dirname,
      relPath: path,
      watchForSync: true,
    });
    if (res && res.ok) toast('已打开本地文档，保存后将提示同步回工作台', 'ok');
    else toast((res && res.message) || '打开失败', 'err');
  } catch (err) {
    toast((err && err.message) || '调用本地程序失败', 'err');
  }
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

// 弹窗底部按钮：WPS/Word 打开（桌面端）+ 下载 + 关闭
function previewFoot(path) {
  const nativeBtn = hasNativeOpenFile()
    ? `<button class="btn primary" data-act="preview-open-native" data-path="${esc(path)}">用 WPS/Word 打开</button>`
    : '';
  return `${nativeBtn}<button class="btn${nativeBtn ? '' : ' primary'}" data-act="preview-download" data-path="${esc(path)}">下载</button>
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

// 向后兼容重导出弹窗域（保持 events.js 等既有 import 零改动）
export {
  applyLlm,
  applyTidy,
  openFillModal,
  openPhotoUploadModal,
  openTidyModal,
  runLlm,
  runPhotoPrecheck,
  submitFill,
  uploadPhotos,
} from './activity-modals.js';
