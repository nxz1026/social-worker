// 社工管理界面 · 拆分模块 templates-sync.js（原生 ES Module）
import { currentSuite, ensureProjects, ensureTemplateSuites, ensureTemplates, openModal, pageHead, setTitle, setCurrentSuite } from './shell.js';
import { bindBackupAndBatchEvents, renderBackupAndBatchHtml } from './workbench-ext.js';
/* ============================================================
 * 5. 模板
 * ============================================================ */
export let tplExpanded = new Set();

export async function pageTemplates(params) {
  setTitle('模板');
  const tab = params.get('tab') === 'generate' ? 'generate' : 'library';
  $('view').innerHTML = loading();
  const sInfo = await ensureTemplateSuites();
  const suites = sInfo.suites && sInfo.suites.length ? sInfo.suites : [sInfo.default || '益嘉仁'];
  if (!suites.includes(currentSuite)) setCurrentSuite(sInfo.default || suites[0]);
  const tpls = await ensureTemplates(false, currentSuite);
  const projects = await ensureProjects().catch(() => []);
  const isAdmin = me && me.role === 'admin';

  const tabs = `<div class="tabs">
    <button data-act="tpl-tab" data-tab="library" class="${tab === 'library' ? 'active' : ''}">模板库</button>
    <button data-act="tpl-tab" data-tab="generate" class="${tab === 'generate' ? 'active' : ''}">文书生成</button>
  </div>`;

  if (tab === 'generate') {
    $('view').innerHTML = `
      ${pageHead('模板', '模板库与文书生成')}
      <div class="card">
        ${tabs}
        <div class="form-grid">
          <label class="field"><span>文书类型</span>
            <select id="genType">
              ${['个案记录', '家访提纲', '服务计划', '活动方案', '项目申报', '评估报告']
                .map(t => `<option value="${esc(t)}">${esc(t)}</option>`).join('')}
            </select>
          </label>
          <label class="field"><span>项目（素材范围）</span>
            <select id="genProject"><option value="">全部授权项目</option>
              ${projects.map(p => `<option value="${esc(p.name)}">${esc(projectShort(p))}</option>`).join('')}
            </select>
          </label>
          <label class="field full"><span>主题 / 关键词</span>
            <textarea id="genContext" placeholder="例：惠民社区为老服务活动，参与者 30 人"></textarea>
          </label>
        </div>
        <div class="row" style="margin-top:12px">
          <button class="btn primary" data-act="gen-run">生成</button>
          <span class="muted">生成 2–6 分钟，请勿重复点击</span>
        </div>
        <div id="genOut"></div>
      </div>`;
    return;
  }

  const rows = tpls.map(t => {
    const open = tplExpanded.has(t.name);
    const phs = t.placeholders || [];
    return `<tr class="tpl-row ${open ? 'open' : ''}" data-act="tpl-toggle" data-name="${esc(t.name)}">
        <td>${esc(t.name)}</td>
        <td><span class="badge ${t.kind === 'xlsx' ? 'info' : 'muted'}">${esc(t.kind)}</span></td>
        <td class="num">${phs.length}</td>
        <td class="nowrap">${open ? '收起' : '查看占位符'}</td>
      </tr>
      ${open ? `<tr class="tpl-detail"><td colspan="4">
        <div class="label">占位符（${phs.length}）</div>
        <div class="chips">${phs.length ? phs.map(p => `<span class="chip">${esc(p)}</span>`).join('') : '<span class="muted">无</span>'}</div>
      </td></tr>` : ''}`;
  }).join('');

  const suiteBar = `
    <div class="row" style="gap:10px;align-items:center;margin-bottom:12px;flex-wrap:wrap">
      <label class="row" style="gap:6px;align-items:center">
        <span class="muted">模板套</span>
        <select id="tplSuiteSel" data-act="tpl-suite-change" style="min-width:140px">
          ${suites.map(s => `<option value="${esc(s)}" ${s === currentSuite ? 'selected' : ''}>${esc(s)}</option>`).join('')}
        </select>
      </label>
      <button class="btn ghost sm" id="btnTplSchema" type="button">📋 查看字段 Schema</button>
      ${isAdmin ? `
        <input id="newSuiteName" type="text" placeholder="新模板套名称" style="width:150px">
        <button class="btn" data-act="tpl-suite-create">新建模板套</button>
        <input id="tplUploadFile" type="file" accept=".docx,.xlsx" style="max-width:210px">
        <button class="btn primary" data-act="tpl-upload">上传模板到此套</button>
      ` : ''}
    </div>`;

  $('view').innerHTML = `
    ${pageHead('模板', `模板套「${esc(currentSuite)}」共 ${tpls.length} 个（docx / xlsx）`)}
    <div class="card">
      ${tabs}
      ${suiteBar}
      <div class="table-wrap"><table>
        <thead><tr><th>模板名</th><th>类型</th><th class="num">占位符数</th><th>操作</th></tr></thead>
        <tbody>${rows || `<tr><td colspan="4">${empty('模板库为空')}</td></tr>`}</tbody>
      </table></div>
    </div>`;
  const btnSchema = $('btnTplSchema');
  if (btnSchema) {
    btnSchema.onclick = async () => {
      openModal(`模板套字段 Schema · ${currentSuite}`, loading(), '<button class="btn" type="button" data-close-modal>关闭</button>', true);
      try {
        const sc = await api(`/template-suites/${enc(currentSuite)}/schema`);
        $('modalBody').innerHTML = `<pre class="mono" style="white-space:pre-wrap;font-size:12px;max-height:60vh;overflow:auto">${esc(JSON.stringify(sc, null, 2))}</pre>`;
      } catch (e) {
        $('modalBody').innerHTML = `<div class="notice">获取 Schema 失败：${esc(e.message)}</div>`;
      }
    };
  }
}

export async function runGenerate() {
  const type = el('#genType').value;
  const project = el('#genProject').value;
  const context = el('#genContext').value.trim();
  if (!context) { toast('请输入主题 / 关键词', 'warn'); return; }
  const out = el('#genOut');
  out.innerHTML = '<div class="loading">生成中，2–6 分钟…</div>';
  try {
    const body = { type, context };
    if (project) body.project = project;
    const d = await api('/generate', { method: 'POST', body });
    const text = (d && (d.content || d.output || d.result || d.text)) || JSON.stringify(d, null, 2);
    out.innerHTML = `${d.truncated ? '<div class="notice">正文被模型输出上限截断，建议缩短主题或拆分文书。</div>' : ''}
      <pre class="genout">${esc(text)}</pre>`;
  } catch (e) {
    out.innerHTML = `<div class="error-box">生成失败：${esc(e.message)}</div>`;
    toast('生成失败：' + e.message, 'err');
  }
}

/* ============================================================
 * 6. 同步
 * ============================================================ */
export async function pageSync() {
  setTitle('同步');
  $('view').innerHTML = loading();
  const projects = await ensureProjects().catch(() => []);
  let datasets = null;
  let dsError = '';
  try { datasets = await api('/cognee/datasets'); }
  catch (e) { dsError = e.message; }

  const projOptions = projects.map(p => `<option value="${esc(p.name)}">${esc(projectShort(p))}</option>`).join('');
  const dsRows = datasets && datasets.items && datasets.items.length
    ? datasets.items.map(d => `<tr>
        <td>${esc(d.name || d.id)}</td>
        <td class="num">${d.count == null ? '—' : esc(d.count)}</td>
        <td class="num">${d.nodes == null ? '—' : esc(d.nodes)}</td>
        <td class="nowrap">${esc(fmtTime(d.created_at))}</td>
      </tr>`).join('')
    : `<tr><td colspan="4">${empty(dsError ? '读取失败：' + dsError : '暂无数据集')}</td></tr>`;

  const backupAndBatch = await renderBackupAndBatchHtml(projects);

  $('view').innerHTML = `
    ${pageHead('同步 · 备份 · 批处理', '飞书镜像、Cognee 向量入库、Google Drive 异地备份与项目级批处理中心')}
    <div class="bento-2">
      <div class="card">
        <div class="card-head"><h3>飞书同步</h3>${isAdmin() ? '' : '<span class="badge muted">需 admin</span>'}</div>
        <div class="row">
          <select id="syncProject" class="grow">
            <option value="">全部项目</option>${projOptions}
          </select>
          <button class="btn primary" data-act="sync-run" ${isAdmin() ? '' : 'disabled'}>开始同步</button>
        </div>
        <div class="notice blue" style="margin:12px 0 0">同步在后台跑，页面不会实时更新；进度与结果请看服务日志和飞书目录。</div>
        <div id="syncMsg"></div>
      </div>
      <div class="card">
        <div class="card-head"><h3>Cognee 入库</h3>${isAdmin() ? '' : '<span class="badge muted">需 admin</span>'}</div>
        <div class="row">
          <select id="indexProject" class="grow">
            <option value="">全部项目</option>${projOptions}
          </select>
          <button class="btn primary" data-act="index-run" ${isAdmin() ? '' : 'disabled'}>开始入库</button>
        </div>
        <div id="indexMsg"></div>
      </div>
      ${backupAndBatch}
    </div>
    <div class="card" style="margin-top:16px">
      <div class="card-head"><h3>已有数据集</h3><span class="muted">条数 / 图节点数</span>
        <div class="actions"><button class="btn sm" data-act="ds-refresh">刷新</button></div>
      </div>
      <div class="table-wrap"><table>
        <thead><tr><th>数据集</th><th class="num">条数</th><th class="num">节点数</th><th>创建时间</th></tr></thead>
        <tbody>${dsRows}</tbody>
      </table></div>
    </div>`;
  bindBackupAndBatchEvents();
}

export async function startFeishuSync() {
  const project = el('#syncProject').value;
  el('#syncMsg').innerHTML = '<div class="muted" style="margin-top:10px">提交中…</div>';
  try {
    const r = await api('/sync/feishu', { method: 'POST', body: { project } });
    const names = (r.projects || []).map(p => p.name).join('、');
    el('#syncMsg').innerHTML = `<div class="notice green" style="margin:12px 0 0">
      已开始：${esc(r.task || '飞书同步')}；范围：${esc(names || '全部项目')}。</div>`;
    toast('飞书同步已在后台开始', 'ok');
  } catch (e) {
    el('#syncMsg').innerHTML = `<div class="notice" style="margin:12px 0 0">提交失败：${esc(e.message)}</div>`;
    toast('同步失败：' + e.message, 'err');
  }
}

export async function startCogneeIndex() {
  const project = el('#indexProject').value;
  el('#indexMsg').innerHTML = '<div class="muted" style="margin-top:10px">提交中…</div>';
  try {
    const r = await api('/cognee/index', { method: 'POST', body: { project } });
    el('#indexMsg').innerHTML = `<div class="notice green" style="margin:12px 0 0">
      已开始：${esc(r.task || 'Cognee 入库')}；范围：${esc((r.projects || []).join('、') || '全部项目')}。</div>`;
    toast('Cognee 入库已在后台开始', 'ok');
  } catch (e) {
    el('#indexMsg').innerHTML = `<div class="notice" style="margin:12px 0 0">提交失败：${esc(e.message)}</div>`;
    toast('入库失败：' + e.message, 'err');
  }
}
