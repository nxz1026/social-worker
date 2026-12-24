// 社工管理界面 · 拆分模块 activity-stage.js（4 阶段引导 + 一线现场速记 + 督导审阅流）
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
    { key: 'pre', no: 1, title: '活动前备料', sub: '计划书 · 通知 · 签到表', done: s1Done, active: !s1Done },
    { key: 'field', no: 2, title: '现场采集', sub: `照片 + ${notes.length} 条速记`, done: s2Done, active: s1Done && !s2Done },
    { key: 'post', no: 3, title: '活动后出稿', sub: '简报 · 总结 · 满意度', done: s3Done, active: s1Done && s2Done && !s3Done },
    { key: 'archive', no: 4, title: '报账与督导审阅', sub: '三表核对 · 审阅归档', done: s4Done, active: s1Done && s2Done && s3Done && !s4Done },
  ];

  const activeKey = !s1Done ? 'pre' : !s2Done ? 'field' : !s3Done ? 'post' : 'archive';
  const stageActionMap = {
    pre: [
      { label: '✨ 生成计划书/通知', act: 'open-fill', primary: true, writeOnly: true },
      { label: '上传文件', act: 'act-upload', primary: false, writeOnly: true },
    ],
    field: [
      { label: '📷 上传照片', act: 'open-photo-upload', primary: true, writeOnly: true },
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
  const stageActions = stageActionMap[activeKey];

  // 计算唯一推荐下一步（Next Best Action）
  let nextAction;
  if (wfStage === 'changes_requested') {
    nextAction = {
      label: '✨ 按督导批注修改并重生成',
      hint: `督导已驳回：${workflow.comment || '请查看批注并补充材料'}`,
      act: 'open-fill',
    };
  } else if (!s1Done) {
    nextAction = {
      label: '✨ 生成活动前材料（计划书/通知）',
      hint: '当前处于【活动前备料】阶段，先补齐计划书、通知与签到表。',
      act: 'open-fill',
    };
  } else if (!s2Done) {
    nextAction = {
      label: '📷 上传现场照片',
      hint: '当前处于【现场采集】阶段，可在此上传照片，或在飞书发 /现场 直接传图与语音速记。',
      act: 'open-photo-upload',
    };
  } else if (!s3Done) {
    nextAction = {
      label: '✨ 一键生成活动后简报 / 总结',
      hint: notes.length
        ? `已收录 ${notes.length} 条一手现场速记，生成简报时将自动作为最高优先级事实引用。`
        : '现场照片已就位，可一键生成带图简报、总结与满意度汇总。',
      act: 'open-fill',
    };
  } else if (!stageDone(items, FINANCE_NOS) && stageAny(items, FINANCE_NOS)) {
    nextAction = {
      label: '🧾 执行报销三表校验',
      hint: '当前处于【报账与归档】阶段，核对决算、报销单与发票金额一致。',
      act: 'open-invoice',
    };
  } else if (wfStage === 'submitted') {
    nextAction = {
      label: '✅ 督导审阅通过',
      hint: '材料已提交督导审阅，管理员核对无误后可点击通过锁定。',
      act: 'wf-approve',
      adminOnly: true,
    };
  } else if (wfStage !== 'approved') {
    nextAction = {
      label: '📤 提交督导审阅',
      hint: '主要材料已齐备，点击提交督导在线审阅与归档确认。',
      act: 'wf-submit',
    };
  } else {
    nextAction = {
      label: '📦 导出整活动验收包',
      hint: '本场活动已通过督导审阅，可随时归档或导出交付。',
      act: 'do-check',
    };
  }

  return { stages, nextAction, activeKey, stageActions };
}

const WF_LABELS = {
  draft: { text: '草稿编辑中', cls: 'muted' },
  submitted: { text: '待督导审阅', cls: 'warn' },
  changes_requested: { text: '督导驳回待改', cls: 'err' },
  approved: { text: '督导已通过', cls: 'ok' },
};

export function renderStageGuideHtml(check, fieldNotes, workflow, write, admin) {
  const wf = workflow || { stage: 'draft', comment: '' };
  const wfMeta = WF_LABELS[wf.stage] || WF_LABELS.draft;
  const { stages, nextAction } = computeActivityStage(check, fieldNotes, wf);

  const stepsHtml = stages.map(st => {
    const cls = st.done ? 'done' : st.active ? 'active' : '';
    return `<div class="stage-step ${cls}">
      <span class="stage-num">${st.done ? '✓' : st.no}</span>
      <div>
        <div class="stage-title">${esc(st.title)}</div>
        <div class="stage-sub">${esc(st.sub)}</div>
      </div>
    </div>`;
  }).join('');

  const ctaDisabled = (nextAction.adminOnly ? !admin : !write) ? 'disabled' : '';
  const wfBtns = [];
  if (write && (wf.stage === 'draft' || wf.stage === 'changes_requested')) {
    wfBtns.push('<button class="btn sm" data-act="wf-submit">提交审阅</button>');
  }
  if (admin && wf.stage === 'submitted') {
    wfBtns.push('<button class="btn primary sm" data-act="wf-approve">督导通过</button>');
    wfBtns.push('<button class="btn danger sm" data-act="wf-reject-open">驳回批注</button>');
  }
  if (write && (wf.stage === 'approved' || wf.stage === 'submitted')) {
    wfBtns.push('<button class="btn ghost sm" data-act="wf-reopen">退回草稿</button>');
  }

  const rejectBanner = wf.stage === 'changes_requested' && wf.comment
    ? `<div class="stage-reject-note"><b>督导批注（${esc(wf.updated_by || '管理员')}）：</b>${esc(wf.comment)}</div>`
    : '';

  return `<div class="stage-guide">
    <div class="stage-stepper">${stepsHtml}</div>
    <div class="stage-nba">
      <div class="stage-nba-left">
        <span class="badge ${wfMeta.cls}">${wfMeta.text}</span>
        <span class="stage-nba-hint">${esc(nextAction.hint)}</span>
      </div>
      <div class="stage-nba-actions">
        <button class="btn primary sm" data-act="${esc(nextAction.act)}" ${ctaDisabled}>${esc(nextAction.label)}</button>
        ${wfBtns.join('')}
      </div>
    </div>
    ${rejectBanner}
  </div>`;
}

const SRC_LABEL = {
  feishu_voice: '飞书语音',
  feishu_text: '飞书文字',
  web: '工作台',
};

export function renderFieldNotesCardHtml(fieldNotes, write) {
  const items = (fieldNotes && fieldNotes.items) || [];
  const rows = items.length
    ? items.map(it => {
        const ts = String(it.ts || '').slice(0, 16).replace('T', ' ');
        const src = SRC_LABEL[it.source] || '现场记录';
        return `<div class="fn-item">
          <div class="fn-meta">
            <span class="badge muted">${esc(src)}</span>
            ${it.author ? `<span>${esc(it.author)}</span>` : ''}
            <span class="muted">${esc(ts)}</span>
          </div>
          <div class="fn-text">${esc(it.text)}</div>
        </div>`;
      }).join('')
    : '<div class="muted" style="font-size:13px;padding:6px 0">暂无现场速记。在飞书给机器人发 <code>/现场</code> 传语音/文字，或直接在下方随手记一条，写简报时将优先引用。</div>';

  const form = write ? `<div class="fn-form">
      <input id="fnInput" type="text" placeholder="记录现场真实人数、居民反馈或亮点（写简报时优先引用）…">
      <button class="btn sm primary" data-act="fn-add">记录速记</button>
    </div>` : '';

  return `<div class="card field-notes-card" id="fieldNotesCard">
    <div class="card-head">
      <h3>一线现场速记</h3>
      <span class="muted">共 ${items.length} 条 · 飞书现场采集自动汇总</span>
    </div>
    <div class="fn-list">${rows}</div>
    ${form}
  </div>`;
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
        <span>修改意见（必填，社工将在活动页顶部看到）</span>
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
