// 社工工作台 UI v5 · 活动阶段条 + 一线现场速记 + 督导审阅流 activity-stage.js
import { closeModal, openModal } from './shell.js';

const PRE_NOS = [1, 2, 3];          // 活动前：计划书 / 通知 / 签到表
const FIELD_NOS = [10, 11];         // 现场采集：物资照 / 活动照
const POST_NOS = [4, 5, 6, 7, 9];   // 活动后：满意度 / 总结 / 简报 / 监督记录
const FINANCE_NOS = [8, 12, 13];    // 报账与归档：决算 / 发票 / 报销

function stageDone(items, nos) {
  const subset = (items || []).filter(it => nos.includes(Number(it.no)) && it.status !== 'na');
  if (!subset.length) return true;
  return subset.every(it => it.status === 'ok');
}

function stageAny(items, nos) {
  return (items || []).some(it => nos.includes(Number(it.no)) && (it.status === 'ok' || it.status === 'partial'));
}

export function computeActivityStage(check, fieldNotes, workflow) {
  const items = (check && check.items) || [];
  const notes = (fieldNotes && fieldNotes.items) || [];
  const wfStage = (workflow && workflow.stage) || 'draft';

  const s1Done = stageDone(items, PRE_NOS);
  const s2Done = stageDone(items, FIELD_NOS);
  const s3Done = stageDone(items, POST_NOS);
  const s4Done = stageDone(items, FINANCE_NOS) && wfStage === 'approved';

  const stages = [
    { key: 'pre', no: 1, title: '活动前备料', sub: '计划书·通知·签到', done: s1Done, active: !s1Done },
    { key: 'field', no: 2, title: '现场采集', sub: `照片·${notes.length}条速记`, done: s2Done, active: s1Done && !s2Done },
    { key: 'post', no: 3, title: '活动后出稿', sub: '简报·总结·满意度', done: s3Done, active: s1Done && s2Done && !s3Done },
    { key: 'archive', no: 4, title: '报账与审阅', sub: '核对·审阅归档', done: s4Done, active: s1Done && s2Done && s3Done && !s4Done },
  ];

  const activeKey = !s1Done ? 'pre' : !s2Done ? 'field' : !s3Done ? 'post' : 'archive';
  const stageActionMap = {
    pre: [
      { label: '✨ 生成计划书/通知', act: 'open-fill', primary: true, writeOnly: true },
      { label: '上传文件', act: 'act-upload', primary: false, writeOnly: true },
    ],
    field: [
      { label: '📷 上传现场照片', act: 'open-photo-upload', primary: true, writeOnly: true },
      { label: '📦 ZIP 批量传图', act: 'open-photo-zip', primary: false, writeOnly: true },
    ],
    post: [
      { label: '✨ 生成简报/总结', act: 'open-fill', primary: true, writeOnly: true },
      { label: '🖼 照片自动插表', act: 'do-images-fill', primary: false, writeOnly: true },
    ],
    archive: [
      { label: '🧾 报销校验', act: 'open-invoice', primary: true, writeOnly: true },
      { label: '重新核对', act: 'do-check', primary: false, writeOnly: false },
    ],
  };

  let nextAction;
  if (wfStage === 'changes_requested') {
    nextAction = {
      label: '✨ 按批注修改并重生成',
      hint: `督导驳回：${workflow.comment || '请查看批注并补充材料'}`,
      act: 'open-fill',
    };
  } else if (!s1Done) {
    nextAction = {
      label: '✨ 生成计划书/通知',
      hint: '当前：活动前备料，建议先补齐计划书、通知与签到表',
      act: 'open-fill',
    };
  } else if (!s2Done) {
    nextAction = {
      label: '📷 上传现场照片',
      hint: '当前：现场采集，上传照片或在飞书发 /现场 传图与速记',
      act: 'open-photo-upload',
    };
  } else if (!s3Done) {
    nextAction = {
      label: '✨ 生成简报/总结',
      hint: notes.length
        ? `已收录 ${notes.length} 条现场速记，出稿时自动作为优先事实`
        : '照片已就位，可一键生成带图简报、总结与满意度表',
      act: 'open-fill',
    };
  } else if (!stageDone(items, FINANCE_NOS) && stageAny(items, FINANCE_NOS)) {
    nextAction = {
      label: '🧾 报销三表校验',
      hint: '当前：报账与归档，核对决算、报销单与发票金额一致',
      act: 'open-invoice',
    };
  } else if (wfStage === 'submitted') {
    nextAction = {
      label: '✓ 督导审阅通过',
      hint: '已提交审阅，管理员核对无误后点击通过',
      act: 'wf-approve',
      adminOnly: true,
    };
  } else if (wfStage !== 'approved') {
    nextAction = {
      label: '提交督导审阅',
      hint: '主要材料已齐备，可提交督导在线审阅与归档确认',
      act: 'wf-submit',
    };
  } else {
    nextAction = {
      label: '导出活动包',
      hint: '本场活动已通过督导审阅，可随时归档交付',
      act: 'export-act-zip',
    };
  }

  return { stages, nextAction, activeKey, stageActions: stageActionMap[activeKey] };
}

export const WF_LABELS = {
  draft: { text: '草稿中', cls: 'muted' },
  submitted: { text: '待督导审阅', cls: 'warn' },
  changes_requested: { text: '驳回待改', cls: 'err' },
  approved: { text: '已审通过', cls: 'ok' },
};

export function renderStageGuideHtml(check, fieldNotes, workflow, _write, _admin) {
  const wf = workflow || { stage: 'draft', comment: '' };
  const { stages, nextAction } = computeActivityStage(check, fieldNotes, wf);

  const stepsHtml = stages.map(st => {
    const cls = st.done ? 'done' : st.active ? 'active' : '';
    return `<div class="stage-chip ${cls}" title="${esc(st.sub)}">
      <span class="stage-num">${st.done ? '✓' : st.no}</span>
      <span class="stage-name">${esc(st.title)}</span>
    </div>`;
  }).join('<span class="stage-sep" aria-hidden="true">›</span>');

  const rejectBanner = wf.stage === 'changes_requested' && wf.comment
    ? `<div class="stage-reject-note"><b>督导批注（${esc(wf.updated_by || '管理员')}）：</b>${esc(wf.comment)}</div>`
    : '';

  return `<div class="stage-bar">
    <div class="stage-chips">${stepsHtml}</div>
    <div class="stage-hint">${esc(nextAction.hint)}</div>
  </div>${rejectBanner}`;
}

const SRC_LABEL = {
  feishu_voice: '飞书语音',
  feishu_text: '飞书文字',
  feishu_minutes: '飞书妙记',
  web: '工作台',
};

export function renderFieldNotesCardHtml(fieldNotes, write) {
  const items = (fieldNotes && fieldNotes.items) || [];
  const rows = items.length
    ? items.map(it => {
        const ts = String(it.ts || '').slice(0, 16).replace('T', ' ');
        const src = SRC_LABEL[it.source] || '现场记录';
        return `<div class="fn-item">
          <div class="fn-dot"></div>
          <div class="fn-body">
            <div class="fn-meta">
              <span class="badge muted">${esc(src)}</span>
              ${it.author ? `<span>${esc(it.author)}</span>` : ''}
              <span class="muted">${esc(ts)}</span>
            </div>
            <div class="fn-text">${esc(it.text)}</div>
          </div>
        </div>`;
      }).join('')
    : '<div class="empty">暂无现场速记。在飞书给机器人发 <code>/现场</code> 传语音/文字，或直接在上方录入，写简报时将自动优先引用。</div>';

  const form = write ? `<div class="fn-form">
      <input id="fnInput" type="text" placeholder="记录现场真实人数、居民反馈或亮点（写简报时优先引用）…">
      <button class="btn primary sm" data-act="fn-add">记录速记</button>
    </div>` : '';

  return `<div class="card field-notes-card" id="fieldNotesCard">
    <div class="card-head">
      <h3>一线现场速记 <span class="muted" style="font-weight:400">共 ${items.length} 条</span></h3>
      ${write ? '<button class="btn sm" type="button" data-act="fn-import-minutes">导入飞书妙记</button>' : '<span class="muted">飞书现场采集自动汇总</span>'}
    </div>
    ${form}
    <div class="fn-timeline">${rows}</div>
  </div>`;
}

export function openImportMinutesModal() {
  openModal('导入飞书妙记为现场速记', `
    <div class="form-grid">
      <label class="field full"><span>妙记标题（选填）</span>
        <input id="fmTitle" type="text" placeholder="例如：爱邻议事会第三期会议纪要"></label>
      <label class="field full"><span>妙记链接（选填）</span>
        <input id="fmUrl" type="url" placeholder="https://...feishu.cn/minutes/..."></label>
      <label class="field full"><span>妙记摘要或逐字稿正文 *</span>
        <textarea id="fmContent" rows="7" placeholder="粘贴飞书妙记生成的智能纪要或发言要点，系统将自动脱敏手机号并拦截高敏证件号…"></textarea></label>
    </div>
  `, `<button class="btn" data-close-modal>取消</button>
     <button class="btn primary" data-act="fn-import-minutes-submit">导入到现场速记</button>`, true);
}

export async function submitImportMinutes(projectName, dirname, onDone) {
  const title = (el('#fmTitle') && el('#fmTitle').value || '').trim();
  const source_url = (el('#fmUrl') && el('#fmUrl').value || '').trim();
  const content = (el('#fmContent') && el('#fmContent').value || '').trim();
  if (!content) { toast('请粘贴飞书妙记内容', 'warn'); return; }
  await api(`/projects/${enc(projectName)}/activities/${enc(dirname)}/field-notes/import-minutes`, {
    method: 'POST',
    body: { title, source_url, content },
  });
  closeModal();
  toast('飞书妙记已导入现场速记，写简报/总结时将自动引用', 'ok');
  if (typeof onDone === 'function') await onDone();
}

export async function addFieldNote(projectName, dirname, onDone) {
  const inp = el('#fnInput');
  const text = (inp && inp.value || '').trim();
  if (!text) { toast('请先输入现场速记内容', 'warn'); return; }
  await api(`/projects/${enc(projectName)}/activities/${enc(dirname)}/field-notes`, {
    method: 'POST',
    body: { text, source: 'web' },
  });
  toast('现场速记已保存', 'ok');
  if (typeof onDone === 'function') await onDone();
}

export async function runWorkflowAction(projectName, dirname, action, comment = '', onDone) {
  await api(`/projects/${enc(projectName)}/activities/${enc(dirname)}/workflow`, {
    method: 'POST',
    body: { action, comment },
  });
  const msgMap = {
    submit: '已提交督导审阅',
    approve: '已标记督导审阅通过',
    request_changes: '已驳回并记录修改批注',
    reopen: '已退回草稿状态',
  };
  toast(msgMap[action] || '审阅状态已更新', 'ok');
  if (typeof onDone === 'function') await onDone();
}

export function openWorkflowRejectModal() {
  openModal('督导驳回与修改批注', `
    <div class="form-grid">
      <label class="field full">
        <span>修改意见（必填，社工将在活动工作台顶部看到）</span>
        <textarea id="wfRejectComment" rows="4" placeholder="例如：第 7 项简报需补充现场参与人数，第 9 项监督记录缺签字扫描件"></textarea>
      </label>
    </div>
  `, `<button class="btn" data-close-modal>取消</button>
     <button class="btn danger" data-act="wf-reject-submit">确认驳回</button>`);
}

export async function submitWorkflowReject(projectName, dirname, onDone) {
  const comment = (el('#wfRejectComment') && el('#wfRejectComment').value || '').trim();
  if (!comment) { toast('请填写驳回修改意见', 'warn'); return; }
  closeModal();
  await runWorkflowAction(projectName, dirname, 'request_changes', comment, onDone);
}
