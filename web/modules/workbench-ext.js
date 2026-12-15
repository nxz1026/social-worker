// 社工管理界面 · v3 扩展能力模块 workbench-ext.js（原生 ES Module）
// 收纳所有新接入的前端高价值能力：去 AI 味、照片插表、ZIP 批量传图、单活动导出/新建、
// 清单人工覆盖、编号回填、系统备份、批处理任务、飞书绑定口令、API Key 吊销、AI 运维看板。
import { openModal, closeModal } from './shell.js';
import { route } from './project-wizard.js';

/* ---------------- 顶栏双模式 Spotlight 检索（项目活动检索 / 知识库检索） + `/` 快捷键 ---------------- */
export async function openActivitySearchModal(q) {
  const kw = (q || '').trim();
  const low = kw.toLowerCase();
  openModal(
    kw ? `项目与活动检索 · "${kw}"` : '项目与活动进度总览检索',
    loading(),
    '<button class="btn" type="button" data-close-modal>关闭</button>',
    true
  );
  try {
    const dash = await api('/dashboard');
    const ps = dash.projects || [];
    const matchedProjs = kw
      ? ps.filter(p => `${p.name || ''} ${projectShort(p)}`.toLowerCase().includes(low))
      : ps;

    const actLists = await Promise.all(
      ps.map(p => api(`/projects/${enc(p.name)}/activities`)
        .then(res => ({ project: p, res }))
        .catch(() => ({ project: p, res: { planned: [], existing: [] } })))
    );

    const matchedActs = [];
    for (const { project, res } of actLists) {
      const pLabel = projectShort(project);
      const existingSet = new Set(res.existing || []);
      const seen = new Set();
      for (const item of (res.planned || [])) {
        const dir = item.existing || item.dirname || '';
        if (!dir || seen.has(dir)) continue;
        seen.add(dir);
        const hay = `${project.name} ${pLabel} ${dir} ${item.indicator || ''}`.toLowerCase();
        if (!kw || hay.includes(low)) {
          matchedActs.push({
            project: project.name,
            projectLabel: pLabel,
            dirname: dir,
            exists: existingSet.has(dir),
          });
        }
      }
      for (const dir of (res.existing || [])) {
        if (seen.has(dir)) continue;
        seen.add(dir);
        const hay = `${project.name} ${pLabel} ${dir}`.toLowerCase();
        if (!kw || hay.includes(low)) {
          matchedActs.push({
            project: project.name,
            projectLabel: pLabel,
            dirname: dir,
            exists: true,
          });
        }
      }
    }

    const alerts = (dash.alerts || []).filter(a =>
      !kw || `${a.project || ''} ${a.activity || ''} ${a.message || ''}`.toLowerCase().includes(low)
    );

    const projHtml = matchedProjs.length
      ? matchedProjs.map(p => {
          const t = Number(p.activity_total || 0);
          const c = Number(p.activity_complete || 0);
          const pct = t ? Math.round(c / t * 100) : 0;
          const due = p.days_left != null
            ? (p.days_left < 0 ? `超期 ${Math.abs(p.days_left)} 天` : `剩 ${p.days_left} 天`)
            : '';
          return `<div class="kv-row" style="display:flex;justify-content:space-between;align-items:center;gap:10px;padding:8px 0">
            <div>
              <a href="#/project/${enc(p.name)}/activities" data-close-modal><b>${esc(projectShort(p))}</b></a>
              <div class="muted" style="font-size:12px">完整 ${c}/${t}（${pct}%）· 督导通过 ${p.approved_count || 0}${due ? ' · ' + due : ''}</div>
            </div>
            <div class="row" style="gap:6px">
              <a class="btn ghost sm" href="#/project/${enc(p.name)}" data-close-modal>概览</a>
              <a class="btn sm" href="#/project/${enc(p.name)}/activities" data-close-modal>活动列表</a>
            </div>
          </div>`;
        }).join('')
      : '<div class="muted">无匹配项目</div>';

    const actHtml = matchedActs.length
      ? `<div class="table-wrap" style="max-height:260px;overflow:auto"><table class="tbl">
          <thead><tr><th>项目</th><th>活动目录</th><th>状态</th><th></th></tr></thead>
          <tbody>${matchedActs.slice(0, 40).map(a => `<tr>
            <td class="muted">${esc(a.projectLabel)}</td>
            <td>${a.exists ? `<a href="#/project/${enc(a.project)}/activity/${enc(a.dirname)}" data-close-modal>${esc(a.dirname)}</a>` : esc(a.dirname)}</td>
            <td class="nowrap">${a.exists ? '<span class="badge ok">已建目录</span>' : '<span class="badge muted">未建目录</span>'}</td>
            <td class="nowrap">${a.exists ? `<a class="btn sm" href="#/project/${enc(a.project)}/activity/${enc(a.dirname)}" data-close-modal>打开</a>` : ''}</td>
          </tr>`).join('')}</tbody>
        </table></div>`
      : '<div class="muted">无匹配活动</div>';

    const alertHtml = alerts.length
      ? alerts.slice(0, 8).map(a => {
          const href = a.activity
            ? `#/project/${enc(a.project)}/activity/${enc(a.activity)}`
            : `#/project/${enc(a.project)}`;
          return `<div style="padding:4px 0"><a href="${href}" data-close-modal><span class="badge ${a.level === 'high' ? 'err' : 'warn'}">${a.level === 'high' ? '紧急' : '预警'}</span> ${esc(a.message)}</a></div>`;
        }).join('')
      : '<div class="muted">无相关履约或审阅预警</div>';

    $('modalBody').innerHTML = `
      <div class="section-title" style="margin-top:0">项目进度（${matchedProjs.length}）</div>
      ${projHtml}
      <div class="section-title">活动目录（${matchedActs.length}${matchedActs.length > 40 ? '，仅展示前 40 项' : ''}）</div>
      ${actHtml}
      <div class="section-title">履约与审阅预警（${alerts.length}）</div>
      ${alertHtml}`;
  } catch (e) {
    $('modalBody').innerHTML = `<div class="notice">检索失败：${esc(e.message)}</div>`;
  }
}

export function bindTopSpotlight() {
  const form = $('topSearchForm');
  const inp = $('topSearchInput');
  const scopeSel = $('topSearchScope');
  if (form && inp && !form.dataset.bound) {
    form.dataset.bound = '1';
    const syncPlaceholder = () => {
      const mode = (scopeSel && scopeSel.value) || 'activity';
      inp.placeholder = mode === 'kb' ? '检索项目与公共知识库…' : '查活动进度 / 编号 / 项目…';
    };
    if (scopeSel) {
      scopeSel.addEventListener('change', syncPlaceholder);
      syncPlaceholder();
    }
    form.addEventListener('submit', e => {
      e.preventDefault();
      const q = (inp.value || '').trim();
      const mode = (scopeSel && scopeSel.value) || 'activity';
      if (mode === 'kb') {
        location.hash = q ? '#/search?q=' + enc(q) : '#/kb';
      } else {
        openActivitySearchModal(q);
      }
    });
    document.addEventListener('keydown', e => {
      if (e.key === '/' && !/INPUT|TEXTAREA|SELECT/.test((document.activeElement || {}).tagName)) {
        if ($('appShell') && !$('appShell').classList.contains('hidden')) {
          e.preventDefault();
          inp.focus();
        }
      }
    });
  }
}

/* ---------------- 活动：去 AI 味工坊（检测 + 改写对比 + 采纳） ---------------- */
export function openAiToneModal() {
  openModal(
    '去 AI 味工坊（检测与改写）',
    `<div class="field">
       <span>粘贴需要去 AI 味的活动文书/总结段落</span>
       <textarea id="toneSrc" rows="6" placeholder="粘贴需要检测或改写的文本…"></textarea>
     </div>
     <div class="row" style="gap:8px;margin-top:8px">
       <button class="btn sm" id="btnToneDetect" type="button">🔍 仅检测痕迹</button>
       <button class="btn primary sm" id="btnToneRewrite" type="button">✨ 一键改写对比</button>
       <span class="muted" id="toneScore"></span>
     </div>
     <div id="toneResult"></div>`,
    '<button class="btn" type="button" data-close-modal>关闭</button>',
    true
  );

  const srcEl = $('toneSrc');
  const resEl = $('toneResult');
  const scoreEl = $('toneScore');
  let lastRewrite = null;

  $('btnToneDetect').onclick = async () => {
    const text = (srcEl.value || '').trim();
    if (!text) { toast('请先输入文本', 'warn'); return; }
    scoreEl.textContent = '检测中…';
    try {
      const d = await api('/materials/ai-tone/detect', { method: 'POST', body: { text } });
      const hits = (d.hits || d.signals || []).map(h =>
        typeof h === 'string' ? h : (h.phrase || h.pattern || JSON.stringify(h))
      );
      scoreEl.textContent = `AI 味指数：${d.score ?? d.ai_score ?? '—'}`;
      resEl.innerHTML = hits.length
        ? `<div class="hint" style="margin-top:10px">命中的 AI 腔表达：${hits.map(x => `<span class="pill warn" style="margin:2px">${esc(x)}</span>`).join('')}</div>`
        : '<div class="hint" style="margin-top:10px">未检出明显 AI 腔痕迹。</div>';
    } catch (e) {
      scoreEl.textContent = '';
      toast('检测失败：' + e.message, 'err');
    }
  };

  $('btnToneRewrite').onclick = async () => {
    const text = (srcEl.value || '').trim();
    if (!text) { toast('请先输入文本', 'warn'); return; }
    scoreEl.textContent = 'AI 改写中…';
    try {
      const d = await api('/materials/ai-tone/rewrite', { method: 'POST', body: { text } });
      const rewritten = d.rewritten || d.text || d.result || '';
      lastRewrite = { original: text, rewritten, meta: d };
      scoreEl.textContent = d.score_after != null ? `改写后指数：${d.score_after}` : '改写完成';
      resEl.innerHTML = `
        <div class="tone-diff">
          <div class="tone-pane"><h4>原文</h4>${esc(text)}</div>
          <div class="tone-pane"><h4>去 AI 味改写</h4>${esc(rewritten)}</div>
        </div>
        <div class="row" style="gap:8px;margin-top:10px">
          <button class="btn primary sm" id="btnToneAdopt" type="button">✓ 采纳并复制</button>
        </div>`;
      $('btnToneAdopt').onclick = async () => {
        if (!lastRewrite) return;
        try {
          if (navigator.clipboard) await navigator.clipboard.writeText(lastRewrite.rewritten);
          await api('/materials/ai-tone/adopt', {
            method: 'POST',
            body: { original: lastRewrite.original, rewritten: lastRewrite.rewritten, adopted: true },
          }).catch(() => null);
          toast('已复制改写结果并记录采纳反馈', 'ok');
        } catch (e) {
          toast('采纳失败：' + e.message, 'err');
        }
      };
    } catch (e) {
      scoreEl.textContent = '';
      toast('改写失败：' + e.message, 'err');
    }
  };
}

/* ---------------- 活动：照片自动插表 ---------------- */
export async function runImagesFill() {
  if (!actCtx) return;
  const base = `/projects/${enc(actCtx.projectName)}/activities/${enc(actCtx.dirname)}`;
  toast('正在将活动照片自动排入记录表…', 'info');
  try {
    const r = await api(base + '/images/fill', { method: 'POST', body: {} });
    toast(r.message || `照片插表完成（${r.inserted ?? r.count ?? '已更新'}）`, 'ok');
    await route();
  } catch (e) {
    toast('照片插表失败：' + e.message, 'err');
  }
}

/* ---------------- 活动：ZIP 压缩包批量传照片 ---------------- */
export function openPhotoZipModal() {
  if (!actCtx) return;
  openModal(
    'ZIP 压缩包批量上传照片',
    `<p class="muted">将现场照片打包为 <code>.zip</code> 后一次性上传，后端自动解压校验并归类。</p>
     <div class="field" style="margin-top:10px">
       <span>选择照片压缩包（.zip）</span>
       <input id="photoZipFile" type="file" accept=".zip,application/zip">
     </div>`,
    '<button class="btn" type="button" data-close-modal>取消</button>'
      + '<button class="btn primary" id="btnDoPhotoZip" type="button">上传并解压</button>'
  );
  $('btnDoPhotoZip').onclick = async () => {
    const f = $('photoZipFile').files && $('photoZipFile').files[0];
    if (!f) { toast('请选择 .zip 文件', 'warn'); return; }
    const fd = new FormData();
    fd.append('file', f);
    fd.append('project', actCtx.projectName);
    fd.append('activity', actCtx.dirname);
    try {
      const r = await api('/sw/photos/upload-archive', { method: 'POST', body: fd });
      closeModal();
      toast(r.message || `已上传解压 ${r.saved || r.count || ''} 张照片`, 'ok');
      await route();
    } catch (e) {
      toast('压缩包上传失败：' + e.message, 'err');
    }
  };
}

/* ---------------- 活动：单活动打包导出 ZIP ---------------- */
export async function exportActivityZip() {
  if (!actCtx) return;
  const url = `${API}/projects/${enc(actCtx.projectName)}/activities/${enc(actCtx.dirname)}/export`;
  toast('正在打包当前活动材料…', 'info');
  try {
    const resp = await fetch(url, { headers: token ? { 'x-token': token, Authorization: 'Bearer ' + token } : {} });
    if (!resp.ok) throw new Error('HTTP ' + resp.status);
    const blob = await resp.blob();
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = `${actCtx.dirname}.zip`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 5000);
    toast('活动导出包已开始下载', 'ok');
  } catch (e) {
    toast('导出失败：' + e.message, 'err');
  }
}

/* ---------------- 活动：生成 README & 人工覆盖清单项 ---------------- */
export async function runActivityReadme() {
  if (!actCtx) return;
  const base = `/projects/${enc(actCtx.projectName)}/activities/${enc(actCtx.dirname)}`;
  try {
    await api(base + '/readme', { method: 'POST', body: {} });
    toast('已生成活动 README', 'ok');
    await route();
  } catch (e) {
    toast('生成失败：' + e.message, 'err');
  }
}

export async function toggleCheckOverride(itemKey, nextStatus) {
  if (!actCtx) return;
  const base = `/projects/${enc(actCtx.projectName)}/activities/${enc(actCtx.dirname)}`;
  try {
    await api(base + '/check', { method: 'PATCH', body: { item: itemKey, status: nextStatus } });
    toast(`已标记「${itemKey}」为 ${nextStatus}`, 'ok');
    await route();
  } catch (e) {
    toast('更新清单状态失败：' + e.message, 'err');
  }
}

/* ---------------- 项目：单场新建活动 & 编号批量回填 ---------------- */
export function openCreateActivityModal(projName) {
  openModal(
    '新建单场活动',
    `<div class="field"><span>活动目录名（如 2026-12-20_长者防诈骗讲座）</span>
       <input id="newActName" placeholder="YYYY-MM-DD_活动主题"></div>
     <div class="field"><span>活动编号（选填，留空自动分配）</span>
       <input id="newActCode" placeholder="如 HD-2026-01"></div>`,
    '<button class="btn" type="button" data-close-modal>取消</button>'
      + '<button class="btn primary" id="btnDoCreateAct" type="button">创建</button>'
  );
  $('btnDoCreateAct').onclick = async () => {
    const dirname = ($('newActName').value || '').trim();
    const code = ($('newActCode').value || '').trim();
    if (!dirname) { toast('请填写活动目录名', 'warn'); return; }
    try {
      await api(`/projects/${enc(projName)}/activities`, {
        method: 'POST',
        body: code ? { dirname, code } : { dirname },
      });
      closeModal();
      toast('活动已创建', 'ok');
      location.hash = `#/project/${enc(projName)}/activity/${enc(dirname)}`;
    } catch (e) {
      toast('创建失败：' + e.message, 'err');
    }
  };
}

export async function runBackfillCodes(projName) {
  try {
    const pre = await api(`/projects/${enc(projName)}/activities/backfill-code`, {
      method: 'POST', body: { dry_run: true },
    });
    const list = pre.would_fill || [];
    if (!list.length) {
      toast('当前项目所有活动均已有编号，无需回填', 'ok');
      return;
    }
    if (!confirm(`共 ${list.length} 场活动缺少编号，确认立即批量补齐？`)) return;
    const r = await api(`/projects/${enc(projName)}/activities/backfill-code`, {
      method: 'POST', body: { dry_run: false },
    });
    toast(`编号回填完成（已补齐 ${(r.filled || []).length} 场）`, 'ok');
    await route();
  } catch (e) {
    toast('编号回填失败：' + e.message, 'err');
  }
}

/* ---------------- 项目：权限审计弹窗（Admin） ---------------- */
export async function openPermAuditModal(projName) {
  openModal('项目权限审计 · ' + projName, loading(), '<button class="btn" type="button" data-close-modal>关闭</button>', true);
  try {
    const d = await api(`/projects/${enc(projName)}/permissions-audit`);
    const rows = (d.items || d.users || d.grants || []).map(u => `<tr>
      <td><b>${esc(u.username || u.user || '—')}</b></td>
      <td>${esc(u.role || '—')}</td>
      <td><span class="badge ${u.level === 'write' ? 'ok' : 'muted'}">${esc(u.level || u.perm || '—')}</span></td>
      <td class="muted">${esc(u.source || u.note || '')}</td>
    </tr>`).join('');
    $('modalBody').innerHTML = rows
      ? `<div class="table-wrap"><table class="tbl"><thead><tr><th>用户</th><th>角色</th><th>权限</th><th>来源/说明</th></tr></thead><tbody>${rows}</tbody></table></div>`
      : `<pre class="mono" style="white-space:pre-wrap;font-size:12px">${esc(JSON.stringify(d, null, 2))}</pre>`;
  } catch (e) {
    $('modalBody').innerHTML = `<div class="notice">获取权限审计失败：${esc(e.message)}</div>`;
  }
}

/* ---------------- 自动化中心：系统备份卡片 & 批处理任务卡片 ---------------- */
let _backupRunsCache = [];

export async function renderBackupAndBatchHtml(projects = []) {
  const [st, runs] = await Promise.all([
    api('/backup/status').catch(() => null),
    api('/backup/runs?limit=8').catch(() => ({ items: [] })),
  ]);
  const items = (runs && (runs.items || runs.runs)) || [];
  _backupRunsCache = items;

  const runRows = items.slice(0, 6).map((r, idx) => {
    const ts = r.started || r.started_at || r.time || '—';
    const exitCode = r.exit;
    const stBadge = exitCode === 0
      ? '<span class="badge ok">成功</span>'
      : (exitCode == null
        ? '<span class="badge warn">未知</span>'
        : `<span class="badge err">失败 (${esc(String(exitCode))})</span>`);
    return `<tr>
      <td class="mono nowrap">${esc(ts)}</td>
      <td class="nowrap">${stBadge}</td>
      <td class="muted">${esc(r.summary || r.detail || '')}</td>
      <td class="nowrap"><button class="btn ghost sm" type="button" data-bk-log="${idx}">日志</button></td>
    </tr>`;
  }).join('');

  const latest = items[0];
  const latestText = latest
    ? `最近：${latest.started || '—'}（${latest.exit === 0 ? '成功' : latest.exit == null ? '未知' : '失败 EXIT=' + latest.exit}）`
    : '暂无历史记录';
  const stBadgeTop = st
    ? (st.running
      ? `<span class="badge warn">运行中 (PID ${esc(String(st.pid || ''))})</span>`
      : '<span class="badge ok">空闲就绪</span>')
    : '<span class="badge muted">仅 admin 可查看</span>';

  const projOpts = (projects || []).map(p =>
    `<option value="${esc(p.name)}">${esc(projectShort(p))}</option>`
  ).join('');

  return `
    <div class="card">
      <div class="card-head">
        <h3>异地备份（Google Drive / Rclone）</h3>
        <div class="row" style="gap:6px">
          <button class="btn ghost sm" id="btnBackupRemote" type="button" ${isAdmin() ? '' : 'disabled'}>☁ 云端配额</button>
          <button class="btn primary sm" id="btnRunBackup" type="button" ${isAdmin() ? '' : 'disabled'}>▶ 立即执行</button>
        </div>
      </div>
      <div class="row" style="gap:8px;align-items:center;margin-bottom:10px;flex-wrap:wrap">
        ${stBadgeTop}
        <span class="muted" style="font-size:12.5px">${esc(latestText)}</span>
        <select id="bkModeSel" style="margin-left:auto;width:auto">
          <option value="upload">上传同步（upload）</option>
          <option value="check">一致性校验（check）</option>
        </select>
        <label class="row" style="gap:4px;font-size:12.5px;cursor:pointer">
          <input id="bkDryRun" type="checkbox"><span>仅预演</span>
        </label>
      </div>
      ${runRows
        ? `<div class="table-wrap"><table class="tbl"><thead><tr><th>开始时间</th><th>状态</th><th>摘要</th><th></th></tr></thead><tbody>${runRows}</tbody></table></div>`
        : '<div class="muted">暂无备份记录</div>'}
    </div>
    <div class="card">
      <div class="card-head">
        <h3>批量任务中心（Agent Batch）</h3>
        <span class="muted" style="font-size:12px">单项失败不影响其余活动</span>
      </div>
      <div class="form-grid" style="margin-bottom:10px">
        <label class="field">
          <span>目标项目</span>
          <select id="batchProjSel">
            <option value="">全部授权项目</option>
            ${projOpts}
          </select>
        </label>
        <label class="field">
          <span>批量动作</span>
          <select id="batchActionSel">
            <option value="check">🔍 批量核对 15 项清单与缺号预检</option>
            <option value="backfill_code">🏷 批量补齐缺失活动编号</option>
            <option value="tidy">🧹 批量整理活动目录文件</option>
            <option value="readme">📝 批量刷新活动 README</option>
            <option value="generate">✨ 批量按模板生成文书</option>
          </select>
        </label>
        <label class="field full" id="batchTplWrap" style="display:none">
          <span>模板名（如：01-活动计划书 / 03-活动简报 / 05-活动总结）</span>
          <input id="batchTplInput" placeholder="输入模板名或关键词">
        </label>
        <label class="field full">
          <span>指定活动目录（选填，多个用逗号分隔；留空=项目下全部活动）</span>
          <input id="batchActsInput" placeholder="留空则作用于目标项目下所有活动">
        </label>
      </div>
      <div class="row" style="gap:10px;align-items:center;flex-wrap:wrap">
        <label class="row" style="gap:5px;font-size:13px;cursor:pointer" id="batchDryWrap">
          <input id="batchDryRun" type="checkbox" checked><span>干跑预演（dry_run，不改磁盘）</span>
        </label>
        <button class="btn primary sm" id="btnStartBatch" type="button" style="margin-left:auto">▶ 执行批量任务</button>
      </div>
      <div id="batchStatus" style="margin-top:12px"></div>
    </div>`;
}

export function bindBackupAndBatchEvents() {
  document.querySelectorAll('[data-bk-log]').forEach(btn => {
    btn.addEventListener('click', () => {
      const idx = Number(btn.dataset.bkLog);
      const item = _backupRunsCache[idx];
      if (!item) return;
      openModal(
        `备份日志 · ${item.started || ''}`,
        `<pre class="mono" style="white-space:pre-wrap;font-size:12px;max-height:65vh;overflow:auto">${esc(item.log || '无日志内容')}</pre>`,
        '<button class="btn" type="button" data-close-modal>关闭</button>',
        true
      );
    });
  });

  const btnRemote = $('btnBackupRemote');
  if (btnRemote) {
    btnRemote.onclick = async () => {
      openModal('Google Drive 云端备份配额与目录', loading(), '<button class="btn" type="button" data-close-modal>关闭</button>', true);
      try {
        const d = await api('/backup/remote');
        $('modalBody').innerHTML = `<pre class="mono" style="white-space:pre-wrap;font-size:12px;max-height:65vh;overflow:auto">${esc(JSON.stringify(d, null, 2))}</pre>`;
      } catch (e) {
        $('modalBody').innerHTML = `<div class="notice">获取云端信息失败：${esc(e.message)}</div>`;
      }
    };
  }

  const btnBk = $('btnRunBackup');
  if (btnBk) {
    btnBk.onclick = async () => {
      const mode = ($('bkModeSel') && $('bkModeSel').value) || 'upload';
      const dry_run = Boolean($('bkDryRun') && $('bkDryRun').checked);
      btnBk.disabled = true;
      try {
        const r = await api('/backup/run', { method: 'POST', body: { mode, dry_run } });
        toast(`备份任务已启动（${mode}${dry_run ? ' · 预演' : ''}，${r.started_at || ''}）`, 'ok');
      } catch (e) {
        toast('触发失败：' + e.message, 'err');
      } finally {
        btnBk.disabled = false;
      }
    };
  }

  const actSel = $('batchActionSel');
  const tplWrap = $('batchTplWrap');
  const dryWrap = $('batchDryWrap');
  const dryChk = $('batchDryRun');
  if (actSel) {
    const syncUi = () => {
      const v = actSel.value;
      if (tplWrap) tplWrap.style.display = v === 'generate' ? '' : 'none';
      const hasDry = v === 'generate' || v === 'backfill_code' || v === 'tidy';
      if (dryWrap) dryWrap.style.display = hasDry ? '' : 'none';
      if (dryChk && v === 'tidy') dryChk.checked = true;
    };
    actSel.addEventListener('change', syncUi);
    syncUi();
  }

  const btnBatch = $('btnStartBatch');
  if (btnBatch) {
    btnBatch.onclick = async () => {
      const project = ($('batchProjSel') && $('batchProjSel').value) || '';
      const action = ($('batchActionSel') && $('batchActionSel').value) || 'check';
      const actsRaw = ($('batchActsInput') && $('batchActsInput').value || '').trim();
      const activities = actsRaw ? actsRaw.split(/[,，\n]/).map(s => s.trim()).filter(Boolean) : [];
      const params = {};
      if (action === 'generate') {
        const tpl = ($('batchTplInput') && $('batchTplInput').value || '').trim();
        if (!tpl) { toast('请填写要生成的模板名', 'warn'); return; }
        params.template = tpl;
        params.dry_run = Boolean($('batchDryRun') && $('batchDryRun').checked);
      } else if (action === 'backfill_code' || action === 'tidy') {
        params.dry_run = Boolean($('batchDryRun') && $('batchDryRun').checked);
      }
      const box = $('batchStatus');
      btnBatch.disabled = true;
      box.innerHTML = '<div class="muted">批量执行中，请稍候…</div>';
      try {
        const body = { action, params };
        if (project) body.project = project;
        if (activities.length) body.activities = activities;
        const r = await api('/sw/batch', { method: 'POST', body });
        const rows = (r.results || []).map(it => {
          const ok = it.status === 'ok';
          const det = it.detail || {};
          let msg = '';
          if (!ok) {
            msg = det.message || det.code || '失败';
          } else if (action === 'check') {
            const iss = (det.issues || []).length;
            msg = det.complete ? '15 项完整且可生成' : `待处理 ${iss} 项${det.generatable === false ? '（缺编号）' : ''}`;
          } else if (action === 'backfill_code') {
            msg = det.skipped ? `已有编号 ${det.code}` : det.dry_run ? '缺编号（预演将分配）' : `已分配 ${det.code}`;
          } else if (action === 'tidy') {
            msg = det.dry_run ? `预演可整理 ${det.planned ?? 0} 项` : `已整理 ${det.moved ?? 0} 项`;
          } else if (action === 'readme') {
            msg = det.written ? `已更新 ${det.path}` : '内容无变化';
          } else if (action === 'generate') {
            msg = det.path ? `输出 ${det.path}` : '完成';
          }
          const href = `#/project/${enc(it.project)}/activity/${enc(it.activity)}`;
          return `<tr>
            <td class="muted">${esc(it.project)}</td>
            <td><a href="${href}">${esc(it.activity)}</a></td>
            <td class="nowrap"><span class="badge ${ok ? 'ok' : 'err'}">${ok ? '成功' : '失败'}</span></td>
            <td class="${ok ? 'muted' : ''}">${esc(msg)}</td>
          </tr>`;
        }).join('');
        box.innerHTML = `
          <div class="row" style="gap:8px;margin-bottom:8px;align-items:center">
            <span class="badge info">总计 ${r.total ?? 0}</span>
            <span class="badge ok">成功 ${r.ok ?? 0}</span>
            ${(r.failed || 0) > 0 ? `<span class="badge err">失败 ${r.failed}</span>` : ''}
          </div>
          ${rows ? `<div class="table-wrap" style="max-height:300px;overflow:auto"><table class="tbl">
            <thead><tr><th>项目</th><th>活动</th><th>状态</th><th>结果详情</th></tr></thead>
            <tbody>${rows}</tbody>
          </table></div>` : '<div class="muted">没有匹配到活动目录</div>'}`;
      } catch (e) {
        box.innerHTML = `<div class="notice">执行失败：${esc(e.message)}</div>`;
      } finally {
        btnBatch.disabled = false;
      }
    };
  }
}

/* ---------------- 公共知识库：手动上传弹窗 ---------------- */
export function openKbUploadModal() {
  openModal(
    '上传文档至公共知识库',
    `<div class="field"><span>选择文件（PDF / DOCX / MD / TXT）</span>
       <input id="kbUpFile" type="file"></div>
     <div class="field"><span>分类标签（选填，如 政策 / 案例 / 模板）</span>
       <input id="kbUpCat" placeholder="政策"></div>`,
    '<button class="btn" type="button" data-close-modal>取消</button>'
      + '<button class="btn primary" id="btnDoKbUp" type="button">上传入库</button>'
  );
  $('btnDoKbUp').onclick = async () => {
    const f = $('kbUpFile').files && $('kbUpFile').files[0];
    if (!f) { toast('请选择文件', 'warn'); return; }
    const fd = new FormData();
    fd.append('file', f);
    const cat = ($('kbUpCat').value || '').trim();
    if (cat) fd.append('category', cat);
    try {
      await api('/kb/public/upload', { method: 'POST', body: fd });
      closeModal();
      toast('已上传至公共知识库', 'ok');
      await route();
    } catch (e) {
      toast('上传失败：' + e.message, 'err');
    }
  };
}

/* ---------------- 系统管理：AI 运维监控看板（LLM Metrics + AI-Tone 采纳率） ---------------- */
export async function renderAiOpsBoardHtml() {
  const [llm, tone] = await Promise.all([
    api('/admin/llm-metrics').catch(() => null),
    api('/admin/ai-tone/feedback').catch(() => null),
  ]);
  const calls = llm ? (llm.total_calls ?? llm.calls ?? '—') : '—';
  const okRate = llm && llm.success_rate != null ? `${llm.success_rate}%` : '—';
  const avgMs = llm && llm.avg_latency_ms != null ? `${llm.avg_latency_ms}ms` : '—';
  const adoptCnt = tone ? (tone.adopted ?? tone.total ?? '—') : '—';
  return `
    <div class="kpi-strip" style="margin-bottom:18px">
      <div class="kpi-cell"><span class="k">LLM 总调用</span><strong class="v">${esc(String(calls))}</strong></div>
      <div class="kpi-cell"><span class="k">调用成功率</span><strong class="v ok">${esc(String(okRate))}</strong></div>
      <div class="kpi-cell"><span class="k">平均耗时</span><strong class="v">${esc(String(avgMs))}</strong></div>
      <div class="kpi-cell"><span class="k">去 AI 味采纳</span><strong class="v">${esc(String(adoptCnt))}</strong></div>
    </div>`;
}
