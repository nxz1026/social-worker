// 社工管理界面 · 垂直业务 AI 副驾（Chat-First 对话即入口）
import { setTitle } from './shell.js';

const cpState = {
  sessionId: '',
  sessions: [],
  messages: [],
  activeProject: '',
  activeActivity: '',
  suggestions: [],
  sending: false,
  statusText: '',
};

function _renderMiniMd(raw) {
  let s = esc(String(raw || ''));
  s = s.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
  s = s.replace(/`([^`]+)`/g, '<code class="cp-code">$1</code>');
  return s.replace(/\n/g, '<br>');
}

function _hasNativeOpenFile() {
  return Boolean(window.SW_HOST && typeof window.SW_HOST.openFile === 'function');
}

function _activityHref(project, activity) {
  return `#/project/${enc(project)}/activity/${enc(activity)}`;
}

function _renderCard(card) {
  if (!card || typeof card !== 'object') return '';
  if (card.type === 'disambiguation') {
    const btns = (card.candidates || []).map(c => {
      const tag = c.exists ? '' : '<span class="badge warn">未建目录</span>';
      const label = `${esc(c.project_short || c.project)} · ${esc(c.name || c.activity)}`;
      return `<button type="button" class="cp-pick-btn" data-cp-pick="${esc(`就是「${c.project}」的「${c.activity}」`)}">
        <span>${label}</span>${tag}
      </button>`;
    }).join('');
    return `<div class="cp-card cp-card-disambig">
      <div class="cp-card-title">${esc(card.title || '请点选你要操作的活动：')}</div>
      <div class="cp-pick-list">${btns}</div>
    </div>`;
  }

  if (card.type === 'artifact') {
    const warns = (card.warnings || []).length
      ? `<ul class="cp-card-warns">${card.warnings.map(w => `<li>${esc(w)}</li>`).join('')}</ul>`
      : '';
    const openNativeBtn = _hasNativeOpenFile()
      ? `<button type="button" class="btn primary sm" data-cp-open-native="1"
            data-url="${esc(card.download_url || '')}"
            data-filename="${esc(card.filename || '')}"
            data-project="${esc(card.project || '')}"
            data-activity="${esc(card.activity || '')}"
            data-rel="${esc(card.rel_path || '')}">用 WPS/Word 打开</button>`
      : '';
    const undoBtn = card.backup_path
      ? `<button type="button" class="btn ghost sm" data-cp-undo="1"
            data-project="${esc(card.project || '')}"
            data-activity="${esc(card.activity || '')}"
            data-backup="${esc(card.backup_path || '')}"
            data-target="${esc(card.rel_path || '')}">恢复旧版</button>`
      : '';
    return `<div class="cp-card cp-card-artifact">
      <div class="cp-card-head">
        <span class="badge ok">${esc(card.title || '已生成材料')}</span>
        <span class="cp-card-meta">${esc(card.project || '')} / ${esc(card.activity || '')}</span>
      </div>
      <div class="cp-card-file">${esc(card.filename || '')}</div>
      <div class="cp-card-summary">${esc(card.summary || '')}</div>
      ${warns}
      <div class="cp-card-actions">
        ${openNativeBtn}
        ${card.preview_url ? `<a class="btn sm${openNativeBtn ? '' : ' primary'}" href="${esc(card.preview_url)}" target="_blank" rel="noopener">在线预览</a>` : ''}
        ${card.download_url ? `<a class="btn sm" href="${esc(card.download_url)}" target="_blank" rel="noopener">下载</a>` : ''}
        ${card.project && card.activity ? `<a class="btn ghost sm" href="${_activityHref(card.project, card.activity)}">打开活动页</a>` : ''}
        ${undoBtn}
      </div>
    </div>`;
  }

  if (card.type === 'confirm') {
    const resolved = card._resolved || '';
    const foot = resolved
      ? `<span class="muted">${resolved === 'executed' ? '✓ 已确认执行' : '已取消'}</span>`
      : `<button type="button" class="btn primary sm" data-cp-confirm="${esc(card.action_id || '')}" data-decision="confirm">确认执行</button>
         <button type="button" class="btn ghost sm" data-cp-confirm="${esc(card.action_id || '')}" data-decision="cancel">取消</button>`;
    return `<div class="cp-card cp-card-confirm">
      <div class="cp-card-title">需要你确认一下</div>
      <div class="cp-card-summary">${esc(card.summary || '')}</div>
      <div class="cp-card-actions">${foot}</div>
    </div>`;
  }

  return '';
}

function _renderMessages() {
  if (!cpState.messages.length) {
    const chips = (cpState.suggestions || []).map(s =>
      `<button type="button" class="cp-chip" data-cp-prompt="${esc(s.prompt)}">${esc(s.label)}</button>`
    ).join('');
    return `<div class="cp-empty">
      <div class="cp-empty-mark">AI</div>
      <h3>直接说你要做什么，不用到处点菜单</h3>
      <p class="muted">例如：「帮我生成端午手工活动的计划书，预算 1200」「看看哪些活动缺材料」「记一条速记：今天实到 32 人」</p>
      <div class="cp-chips">${chips}</div>
    </div>`;
  }
  return cpState.messages.map(m => {
    const isUser = m.role === 'user';
    const cardsHtml = (m.cards || []).map(_renderCard).join('');
    return `<div class="cp-msg ${isUser ? 'user' : 'assistant'}">
      <div class="cp-bubble">${_renderMiniMd(m.content || '')}</div>
      ${cardsHtml}
    </div>`;
  }).join('');
}

function _renderSessions() {
  if (!cpState.sessions.length) {
    return '<div class="cp-sess-empty muted">暂无历史对话</div>';
  }
  return cpState.sessions.map(s => {
    const active = s.id === cpState.sessionId ? ' on' : '';
    const title = s.title || '新对话';
    return `<div class="cp-sess-item${active}" data-cp-sess="${esc(s.id)}">
      <span class="cp-sess-title">${esc(title)}</span>
      <button type="button" class="cp-sess-del" data-cp-del-sess="${esc(s.id)}" title="删除对话" aria-label="删除对话">×</button>
    </div>`;
  }).join('');
}

function _renderView() {
  const ctxBar = cpState.activeProject && cpState.activeActivity
    ? `<div class="cp-ctx-bar">
        <span>当前活动：<strong>${esc(cpState.activeProject)} / ${esc(cpState.activeActivity)}</strong></span>
        <button type="button" class="link-btn" data-cp-clear-ctx="1">清除</button>
      </div>`
    : '';
  const statusBar = cpState.statusText
    ? `<div class="cp-status"><span class="cp-dot"></span>${esc(cpState.statusText)}</div>`
    : '';

  $('view').innerHTML = `<div class="cp-layout">
    <aside class="cp-side">
      <button type="button" class="btn primary sm block" data-cp-new="1">+ 新对话</button>
      <div class="cp-sess-list">${_renderSessions()}</div>
    </aside>
    <section class="cp-main">
      ${ctxBar}
      <div class="cp-feed" id="cpFeed">${_renderMessages()}${statusBar}</div>
      <form class="cp-composer" id="cpForm" action="javascript:void(0)">
        <textarea id="cpInput" rows="2" placeholder="直接说：帮我生成 XX 活动计划书，预算 1200…" ${cpState.sending ? 'disabled' : ''}></textarea>
        <button type="submit" class="btn primary" id="cpSend" ${cpState.sending ? 'disabled' : ''}>${cpState.sending ? '处理中…' : '发送'}</button>
      </form>
    </section>
  </div>`;
  const feed = $('cpFeed');
  if (feed) feed.scrollTop = feed.scrollHeight;
  _bindEvents();
}

async function _loadSessions() {
  try {
    const res = await api('/copilot/sessions');
    cpState.sessions = res.items || [];
  } catch {
    cpState.sessions = [];
  }
}

async function _loadSuggestions() {
  try {
    const res = await api('/copilot/suggestions');
    cpState.suggestions = res.items || [];
  } catch {
    cpState.suggestions = [];
  }
}

async function _openSession(sessionId) {
  try {
    const res = await api('/copilot/sessions/' + enc(sessionId));
    cpState.sessionId = res.id || sessionId;
    cpState.messages = res.messages || [];
    cpState.activeProject = res.active_project || '';
    cpState.activeActivity = res.active_activity || '';
    cpState.statusText = '';
    _renderView();
  } catch (e) {
    toast(e.message || '打开对话失败', 'err');
  }
}

function _startNewChat() {
  cpState.sessionId = '';
  cpState.messages = [];
  cpState.activeProject = '';
  cpState.activeActivity = '';
  cpState.statusText = '';
  _renderView();
  const inp = $('cpInput');
  if (inp) inp.focus();
}

async function _sendMessage(text) {
  const clean = String(text || '').trim();
  if (!clean || cpState.sending) return;
  cpState.sending = true;
  cpState.statusText = '正在理解你的指令…';
  cpState.messages.push({ role: 'user', content: clean, cards: [] });
  const draftMsg = { role: 'assistant', content: '', cards: [] };
  cpState.messages.push(draftMsg);
  _renderView();

  try {
    const headers = { 'Content-Type': 'application/json' };
    if (token) headers['x-token'] = token;
    const res = await fetch(API + '/copilot/chat', {
      method: 'POST',
      headers,
      body: JSON.stringify({
        message: clean,
        session_id: cpState.sessionId || '',
        active_project: cpState.activeProject || null,
        active_activity: cpState.activeActivity || null,
        stream: true,
      }),
    });
    if (res.status === 401) {
      toast('登录已失效，请重新登录', 'err');
      cpState.sending = false;
      cpState.statusText = '';
      _renderView();
      return;
    }
    if (!res.ok || !res.body) {
      throw new Error(`请求失败（${res.status}）`);
    }

    const reader = res.body.getReader();
    const decoder = new TextDecoder('utf-8');
    let buf = '';
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      const blocks = buf.split('\n\n');
      buf = blocks.pop() || '';
      for (const blk of blocks) {
        let ev = 'message';
        const dataLines = [];
        for (const line of blk.split('\n')) {
          if (line.startsWith('event:')) ev = line.slice(6).trim();
          else if (line.startsWith('data:')) dataLines.push(line.slice(5).trim());
        }
        if (!dataLines.length) continue;
        let payload = {};
        try { payload = JSON.parse(dataLines.join('\n')); } catch { continue; }
        _handleSseEvent(ev, payload, draftMsg);
      }
    }
    await _loadSessions();
  } catch (e) {
    draftMsg.content = draftMsg.content || `抱歉，出了点问题：${e.message || '请稍后再试'}`;
    toast(e.message || '发送失败', 'err');
  } finally {
    cpState.sending = false;
    cpState.statusText = '';
    _renderView();
  }
}

function _handleSseEvent(ev, payload, draftMsg) {
  if (ev === 'session') {
    if (payload.session_id) cpState.sessionId = payload.session_id;
    if (payload.active_project) cpState.activeProject = payload.active_project;
    if (payload.active_activity) cpState.activeActivity = payload.active_activity;
  } else if (ev === 'status') {
    cpState.statusText = payload.text || '正在处理…';
  } else if (ev === 'tool_start') {
    cpState.statusText = payload.label || '正在执行…';
  } else if (ev === 'tool_done') {
    cpState.statusText = payload.ok ? '步骤完成，正在汇总…' : '遇到一点问题，正在调整…';
  } else if (ev === 'card') {
    draftMsg.cards = draftMsg.cards || [];
    draftMsg.cards.push(payload);
  } else if (ev === 'delta') {
    draftMsg.content = (draftMsg.content || '') + (payload.text || '');
  } else if (ev === 'error') {
    draftMsg.content = payload.message || 'AI 助手暂时开小差了，请稍后再试。';
  } else if (ev === 'done') {
    if (payload.session_id) cpState.sessionId = payload.session_id;
    if (payload.active_project) cpState.activeProject = payload.active_project;
    if (payload.active_activity) cpState.activeActivity = payload.active_activity;
    if (!draftMsg.content && payload.reply) draftMsg.content = payload.reply;
  }
  _renderView();
}

function _bindEvents() {
  const form = $('cpForm');
  const input = $('cpInput');
  if (form && input) {
    form.addEventListener('submit', e => {
      e.preventDefault();
      const val = input.value;
      input.value = '';
      _sendMessage(val);
    });
    input.addEventListener('keydown', e => {
      if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault();
        const val = input.value;
        input.value = '';
        _sendMessage(val);
      }
    });
  }

  const root = $('view');
  if (!root) return;

  root.querySelectorAll('[data-cp-new]').forEach(btn => {
    btn.onclick = () => _startNewChat();
  });
  root.querySelectorAll('[data-cp-clear-ctx]').forEach(btn => {
    btn.onclick = () => {
      cpState.activeProject = '';
      cpState.activeActivity = '';
      _renderView();
    };
  });
  root.querySelectorAll('[data-cp-prompt]').forEach(btn => {
    btn.onclick = () => _sendMessage(btn.dataset.cpPrompt || '');
  });
  root.querySelectorAll('[data-cp-pick]').forEach(btn => {
    btn.onclick = () => _sendMessage(btn.dataset.cpPick || '');
  });
  root.querySelectorAll('[data-cp-sess]').forEach(el => {
    el.onclick = e => {
      if (e.target && e.target.closest('[data-cp-del-sess]')) return;
      _openSession(el.dataset.cpSess || '');
    };
  });
  root.querySelectorAll('[data-cp-del-sess]').forEach(btn => {
    btn.onclick = async e => {
      e.stopPropagation();
      const sid = btn.dataset.cpDelSess || '';
      if (!sid) return;
      try {
        await api('/copilot/sessions/' + enc(sid), { method: 'DELETE' });
        if (cpState.sessionId === sid) _startNewChat();
        await _loadSessions();
        _renderView();
      } catch (err) {
        toast(err.message || '删除失败', 'err');
      }
    };
  });
  root.querySelectorAll('[data-cp-open-native]').forEach(btn => {
    btn.onclick = async () => {
      try {
        const res = await window.SW_HOST.openFile({
          url: btn.dataset.url || '',
          filename: btn.dataset.filename || '',
          project: btn.dataset.project || '',
          activity: btn.dataset.activity || '',
          relPath: btn.dataset.rel || '',
          watchForSync: true,
        });
        if (res && res.ok) toast('已打开本地文档，保存后将提示同步回工作台', 'ok');
        else toast((res && res.message) || '打开失败', 'err');
      } catch (err) {
        toast(err.message || '调用本地程序失败', 'err');
      }
    };
  });
  root.querySelectorAll('[data-cp-undo]').forEach(btn => {
    btn.onclick = async () => {
      try {
        const res = await api('/copilot/undo', {
          method: 'POST',
          body: {
            project: btn.dataset.project || '',
            activity: btn.dataset.activity || '',
            backup_path: btn.dataset.backup || '',
            target_path: btn.dataset.target || '',
          },
        });
        toast(`已恢复上一版本：${res.restored_path || ''}`, 'ok');
      } catch (err) {
        toast(err.message || '恢复失败', 'err');
      }
    };
  });
  root.querySelectorAll('[data-cp-confirm]').forEach(btn => {
    btn.onclick = async () => {
      const actionId = btn.dataset.cpConfirm || '';
      const decision = btn.dataset.decision || 'cancel';
      if (!actionId) return;
      try {
        const res = await api('/copilot/actions/' + enc(actionId) + '/confirm', {
          method: 'POST',
          body: { decision },
        });
        for (const m of cpState.messages) {
          for (const c of (m.cards || [])) {
            if (c.action_id === actionId) c._resolved = res.status;
          }
        }
        toast(res.status === 'executed' ? '已确认执行' : '已取消该操作', res.status === 'executed' ? 'ok' : 'info');
        if (cpState.sessionId) await _openSession(cpState.sessionId);
        else _renderView();
      } catch (err) {
        toast(err.message || '操作失败', 'err');
      }
    };
  });
}

export async function pageCopilot() {
  setTitle('AI 助手');
  await Promise.all([_loadSessions(), _loadSuggestions()]);
  _renderView();
  const inp = $('cpInput');
  if (inp) inp.focus();
}
