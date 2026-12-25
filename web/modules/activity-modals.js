// 社工管理界面 · 活动弹窗域模块 activity-modals.js（原生 ES Module）
// 承接批量上传照片、模板填表、文件整理与 LLM 写作弹窗，给 activity.js 减负。
import { canWrite, ensureProjects, ensureTemplates, openModal } from './shell.js';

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
  const staff = d.staff || {};
  const leader = staff.leader || {};
  const sw = staff.social_worker || {};
  const execSw = (detail && detail['执行社工']) || sw.name || leader.name || '';
  const executer = parties.executer || {};
  return {
    '项目名称': p.name || (proj && proj.name) || '',
    '活动名称': activityNameFromDir(dirname),
    '项目编号': (detail && detail.code) || '',
    '项目负责人': leader.name || '',
    '项目社工': execSw,
    '执行社工': execSw,
    '负责社工': execSw,
    '年月日': todayCn(),
    '填表日期': todayCn(),
    '收款单位': executer.name || '',
    '账号': executer.account || '',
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
