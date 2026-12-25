// 社工管理界面 · 垂直业务 AI 副驾（支持 #/copilot 全屏页 + 右侧可收起侧边栏 #copilotDock）
import { openModal, closeModal, setTitle } from './shell.js';

const DOCK_PREF_KEY = 'sw_cp_dock';
const DOCK_WIDE_KEY = 'sw_cp_wide';

const cpState = {
  sessionId: '',
  sessions: [],
  messages: [],
  activeProject: '',
  activeActivity: '',
  pageProject: '',
  pageActivity: '',
  suggestions: [],
  sending: false,
  statusText: '',
  dockOpen: false,
  dockWide: (() => { try { return localStorage.getItem(DOCK_WIDE_KEY) === '1'; } catch { return false; } })(),
  onFullPage: false,
  loaded: false,
};

let _syncListenerBound = false;

function _hasNativeOpenFile() {
  return Boolean(window.SW_HOST && typeof window.SW_HOST.openFile === 'function');
}

function _hasNativeSyncFile() {
  return Boolean(window.SW_HOST && typeof window.SW_HOST.syncModifiedFile === 'function');
}

function _renderMiniMd(raw) {
  let s = esc(String(raw || ''));
  s = s.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
  s = s.replace(/`([^`]+)`/g, '<code class="cp-code">$1</code>');
  return s.replace(/\n/g, '<br>');
}

function _activityHref(project, activity) {
  return `#/project/${enc(project)}/activity/${enc(activity)}`;
}

function _activeRoot() {
  if (cpState.onFullPage) return $('view');
  return $('copilotDock');
}

function _hasLocalFs() {
  return Boolean(window.SW_HOST && typeof window.SW_HOST.saveFileToLocal === 'function');
}

function _renderLocalFsCard(card) {
  const cid = esc(card.card_id || '');
  const st = card.status || 'pending';
  const action = card.action || '';
  if (st === 'running') {
    return `<div class="cp-card cp-card-localfs">
      <div class="cp-card-title">正在处理本地磁盘操作…</div>
      <div class="cp-card-summary">${esc(card.filename || card.dest_dir || '')}</div>
    </div>`;
  }
  if (st === 'needs_auth') {
    const dir = card.suggested_dir || card.dest_dir || '';
    return `<div class="cp-card cp-card-confirm">
      <div class="cp-card-title">需要授权本机文件夹</div>
      <div class="cp-card-summary">目录 <code>${esc(dir)}</code> 不在默认白名单（桌面/下载）中。授权后将记住该目录，下次自动执行。</div>
      <div class="cp-card-actions">
        <button type="button" class="btn primary sm" data-cp-lfs-auth="${cid}" data-dir="${esc(dir)}">授权并执行</button>
        <button type="button" class="btn sm" data-cp-lfs-once="${cid}">仅本次执行</button>
        <button type="button" class="btn ghost sm" data-cp-lfs-cancel="${cid}">取消</button>
      </div>
    </div>`;
  }
  if (st === 'error') {
    return `<div class="cp-card cp-card-confirm">
      <div class="cp-card-title">本地操作未完成</div>
      <div class="cp-card-summary">${esc(card.error || '操作失败')}</div>
      <div class="cp-card-actions">
        <button type="button" class="btn sm" data-cp-lfs-once="${cid}">重试</button>
      </div>
    </div>`;
  }
  if (st === 'cancelled') {
    return `<div class="cp-card cp-card-localfs"><div class="muted">已取消本地操作（${esc(card.dest_dir || card.filename || '')}）</div></div>`;
  }
  if (st === 'done') {
    if (action === 'save_file') {
      return `<div class="cp-card cp-card-artifact">
        <div class="cp-card-head"><span class="badge ok">已保存到本机</span></div>
        <div class="cp-card-file">${esc(card.saved_filename || card.filename || '')}</div>
        <div class="cp-card-summary" style="word-break:break-all">${esc(card.saved_path || '')}</div>
        <div class="cp-card-actions">
          <button type="button" class="btn primary sm" data-cp-lfs-open="${esc(card.saved_path || '')}" data-mode="file">用 WPS/Word 打开</button>
          <button type="button" class="btn sm" data-cp-lfs-open="${esc(card.saved_path || '')}" data-mode="folder">打开所在文件夹</button>
        </div>
      </div>`;
    }
    if (action === 'list_dir') {
      const entries = Array.isArray(card.entries) ? card.entries : [];
      const rows = entries.slice(0, 12).map(it => {
        const upBtn = (!it.isDir && card.project && card.activity)
          ? `<button type="button" class="btn ghost sm" data-cp-lfs-up="${esc(it.fullPath || '')}" data-project="${esc(card.project)}" data-activity="${esc(card.activity)}">上传</button>`
          : '';
        return `<div style="display:flex;align-items:center;justify-content:space-between;gap:8px;padding:4px 0;border-bottom:1px dashed var(--line)">
          <span style="font-size:12px;word-break:break-all">${it.isDir ? '📁' : '📄'} ${esc(it.name || '')}</span>${upBtn}
        </div>`;
      }).join('') || '<div class="muted">该目录为空</div>';
      return `<div class="cp-card cp-card-artifact">
        <div class="cp-card-head"><span class="badge ok">本机目录</span><span class="cp-card-meta">${entries.length} 项</span></div>
        <div class="cp-card-summary" style="word-break:break-all">${esc(card.resolved_dir || card.dest_dir || '')}</div>
        <div style="margin:6px 0">${rows}</div>
        <div class="cp-card-actions">
          <button type="button" class="btn sm" data-cp-lfs-open="${esc(card.resolved_dir || card.dest_dir || '')}" data-mode="folder">打开文件夹</button>
        </div>
      </div>`;
    }
    if (action === 'upload_file') {
      return `<div class="cp-card cp-card-artifact">
        <div class="cp-card-head"><span class="badge ok">已上传到工作台</span></div>
        <div class="cp-card-summary">${esc(card.filename || '')} → ${esc(card.project || '')} / ${esc(card.activity || '')}</div>
      </div>`;
    }
  }
  return `<div class="cp-card cp-card-localfs"><div class="muted">待执行本地操作：${esc(card.filename || card.dest_dir || '')}</div></div>`;
}

function _findLocalFsCard(cardId) {
  for (let i = cpState.messages.length - 1; i >= 0; i--) {
    const cards = cpState.messages[i].cards || [];
    const hit = cards.find(c => c && c.type === 'local_fs' && c.card_id === cardId);
    if (hit) return hit;
  }
  return null;
}

async function _runLocalFsCard(card, opts = {}) {
  if (!card || !_hasLocalFs()) return;
  const force = Boolean(opts.force);
  const skipConfirm = Boolean(opts.skipConfirm);
  card.status = 'running';
  _rerender();
  try {
    let res = null;
    if (card.action === 'save_file') {
      res = await window.SW_HOST.saveFileToLocal({
        downloadUrl: card.download_url || '',
        destDir: card.dest_dir || 'desktop',
        filename: card.filename || 'file',
        force,
      });
    } else if (card.action === 'list_dir') {
      res = await window.SW_HOST.listLocalDir({
        dirPath: card.dest_dir || 'desktop',
        force,
      });
    } else if (card.action === 'upload_file') {
      res = await window.SW_HOST.uploadLocalFile({
        project: card.project || '',
        activity: card.activity || '',
        localPath: card.local_path || '',
        sub: card.sub || undefined,
      });
    }
    if (res && res.needsAuth) {
      const sugDir = res.suggestedDir || card.dest_dir || '';
      card.suggested_dir = sugDir;
      card.status = 'needs_auth';
      _rerender();
      if (!skipConfirm && window.confirm(`是否允许社工工作台访问并记住此本机文件夹？\n\n${sugDir}\n\n（点「取消」后仍可在卡片上选择「仅本次执行」或「授权并执行」）`)) {
        await window.SW_HOST.authorizeLocalDir(sugDir);
        await _runLocalFsCard(card, { force: true, skipConfirm: true });
      }
      return;
    }
    if (res && res.ok !== false) {
      card.status = 'done';
      if (card.action === 'save_file') {
        card.saved_path = res.savedPath || '';
        card.saved_filename = res.filename || card.filename || '';
        toast(`已保存到本机：${card.saved_filename}`, 'ok');
      } else if (card.action === 'list_dir') {
        card.resolved_dir = res.dir || card.dest_dir || '';
        card.entries = res.entries || [];
      } else if (card.action === 'upload_file') {
        toast(`已上传：${card.filename || ''}`, 'ok');
      }
    } else {
      card.status = 'error';
      card.error = (res && res.error) || '本地操作失败';
    }
  } catch (e) {
    card.status = 'error';
    card.error = (e && e.message) || '本地操作失败';
    toast(card.error, 'err');
  }
  _rerender();
}

function _renderCard(card) {
  if (!card || typeof card !== 'object') return '';
  if (card.type === 'local_fs') return _renderLocalFsCard(card);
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
        ${card.project && card.activity && card.rel_path ? `<button type="button" class="btn sm" data-cp-send-feishu="1"
            data-project="${esc(card.project || '')}"
            data-activity="${esc(card.activity || '')}"
            data-rel="${esc(card.rel_path || '')}"
            data-filename="${esc(card.filename || '')}">发到飞书</button>` : ''}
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

function _renderContextBar() {
  if (cpState.activeProject && cpState.activeActivity) {
    return `<div class="cp-ctx-bar">
      <span>当前活动：<strong>${esc(cpState.activeProject)} / ${esc(cpState.activeActivity)}</strong></span>
      <button type="button" class="link-btn" data-cp-clear-ctx="1">清除</button>
    </div>`;
  }
  if (cpState.pageProject && cpState.pageActivity) {
    return `<div class="cp-ctx-bar cp-ctx-hint">
      <span>当前浏览：${esc(cpState.pageActivity)}</span>
      <button type="button" class="link-btn" data-cp-bind-page="1">关联到对话</button>
    </div>`;
  }
  return '';
}

function _renderInto(root, compact) {
  if (!root) return;
  const ctxBar = _renderContextBar();
  const statusBar = cpState.statusText
    ? `<div class="cp-status"><span class="cp-dot"></span>${esc(cpState.statusText)}</div>`
    : '';
  const composerHtml = `<form class="cp-composer" id="${compact ? 'cpDockForm' : 'cpForm'}" action="javascript:void(0)">
    <textarea id="${compact ? 'cpDockInput' : 'cpInput'}" rows="2" placeholder="直接说：帮我生成 XX 活动计划书，预算 1200…" ${cpState.sending ? 'disabled' : ''}></textarea>
    <button type="submit" class="btn primary sm" ${cpState.sending ? 'disabled' : ''}>${cpState.sending ? '处理中…' : '发送'}</button>
  </form>`;

  if (compact) {
    const opts = cpState.sessions.map(s =>
      `<option value="${esc(s.id)}"${s.id === cpState.sessionId ? ' selected' : ''}>${esc(s.title || '新对话')}</option>`
    ).join('');
    root.innerHTML = `<div class="cp-dock-inner">
      <div class="cp-dock-head">
        <strong>✦ AI 助手</strong>
        <div class="cp-dock-tools">
          ${cpState.sessions.length ? `<select class="cp-dock-sel" data-cp-sel-sess aria-label="切换对话"><option value="">新对话</option>${opts}</select>` : ''}
          <button type="button" class="btn ghost sm" data-cp-new="1" title="新对话">＋</button>
          <button type="button" class="btn ghost sm" data-cp-wide-dock="1" title="${cpState.dockWide ? '恢复标准宽度' : '加宽侧边栏'}">${cpState.dockWide ? '⇥' : '⇤'}</button>
          <button type="button" class="icon-btn" data-cp-close-dock="1" title="收起侧边栏" aria-label="收起侧边栏">×</button>
        </div>
      </div>
      ${ctxBar}
      <div class="cp-feed" id="cpDockFeed">${_renderMessages()}${statusBar}</div>
      ${composerHtml}
    </div>`;
    const feed = $('cpDockFeed');
    if (feed) feed.scrollTop = feed.scrollHeight;
  } else {
    root.innerHTML = `<div class="cp-layout">
      <aside class="cp-side">
        <button type="button" class="btn primary sm block" data-cp-new="1">+ 新对话</button>
        <div class="cp-sess-list">${_renderSessions()}</div>
      </aside>
      <section class="cp-main">
        ${ctxBar}
        <div class="cp-feed" id="cpFeed">${_renderMessages()}${statusBar}</div>
        ${composerHtml}
      </section>
    </div>`;
    const feed = $('cpFeed');
    if (feed) feed.scrollTop = feed.scrollHeight;
  }
  _bindEvents(root, compact);
}

function _rerender() {
  if (cpState.onFullPage) {
    _renderInto($('view'), false);
  } else if (cpState.dockOpen) {
    _renderInto($('copilotDock'), true);
  }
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

async function _ensureLoaded() {
  if (cpState.loaded) return;
  await Promise.all([_loadSessions(), _loadSuggestions()]);
  cpState.loaded = true;
}

async function _openSession(sessionId) {
  if (!sessionId) { _startNewChat(); return; }
  try {
    const res = await api('/copilot/sessions/' + enc(sessionId));
    cpState.sessionId = res.id || sessionId;
    cpState.messages = res.messages || [];
    cpState.activeProject = res.active_project || '';
    cpState.activeActivity = res.active_activity || '';
    cpState.statusText = '';
    _rerender();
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
  _rerender();
  const inp = $(cpState.onFullPage ? 'cpInput' : 'cpDockInput');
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
  _rerender();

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
        client_capabilities: _hasLocalFs() ? ['local_fs'] : [],
      }),
    });
    if (res.status === 401) {
      toast('登录已失效，请重新登录', 'err');
      cpState.sending = false;
      cpState.statusText = '';
      _rerender();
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
    _rerender();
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
    if (payload && payload.type === 'local_fs' && _hasLocalFs()) {
      // 默认 B：白名单内自动执行；超出白名单则弹窗 + 保留待授权卡片
      setTimeout(() => { _runLocalFsCard(payload, { force: false }); }, 0);
    }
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
  _rerender();
}

function _bindEvents(root, compact) {
  const form = $(compact ? 'cpDockForm' : 'cpForm');
  const input = $(compact ? 'cpDockInput' : 'cpInput');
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

  root.querySelectorAll('[data-cp-new]').forEach(btn => {
    btn.onclick = () => _startNewChat();
  });
  root.querySelectorAll('[data-cp-close-dock]').forEach(btn => {
    btn.onclick = () => setCopilotDockOpen(false);
  });
  root.querySelectorAll('[data-cp-wide-dock]').forEach(btn => {
    btn.onclick = () => {
      cpState.dockWide = !cpState.dockWide;
      try { localStorage.setItem(DOCK_WIDE_KEY, cpState.dockWide ? '1' : '0'); } catch { /* ignore */ }
      const dock = $('copilotDock');
      if (dock) dock.classList.toggle('is-wide', cpState.dockWide);
      _rerender();
    };
  });
  root.querySelectorAll('[data-cp-sel-sess]').forEach(sel => {
    sel.onchange = () => _openSession(sel.value || '');
  });
  root.querySelectorAll('[data-cp-clear-ctx]').forEach(btn => {
    btn.onclick = () => {
      cpState.activeProject = '';
      cpState.activeActivity = '';
      _rerender();
    };
  });
  root.querySelectorAll('[data-cp-bind-page]').forEach(btn => {
    btn.onclick = () => {
      cpState.activeProject = cpState.pageProject;
      cpState.activeActivity = cpState.pageActivity;
      _rerender();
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
        _rerender();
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
  root.querySelectorAll('[data-cp-send-feishu]').forEach(btn => {
    btn.onclick = async () => {
      const p = btn.dataset.project || '';
      const a = btn.dataset.activity || '';
      const rel = btn.dataset.rel || '';
      const fn = btn.dataset.filename || rel;
      btn.disabled = true;
      try {
        await api(`/projects/${enc(p)}/activities/${enc(a)}/send-feishu`, {
          method: 'POST',
          body: { path: rel },
        });
        toast(`已将《${fn}》发送到你的飞书`, 'ok');
      } catch (err) {
        toast((err && err.message) || '发送到飞书失败', 'err');
      } finally {
        btn.disabled = false;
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
  root.querySelectorAll('[data-cp-lfs-auth]').forEach(btn => {
    btn.onclick = async () => {
      const card = _findLocalFsCard(btn.dataset.cpLfsAuth);
      const dir = btn.dataset.dir || '';
      if (!card || !_hasLocalFs()) return;
      try {
        if (dir) await window.SW_HOST.authorizeLocalDir(dir);
        await _runLocalFsCard(card, { force: true, skipConfirm: true });
      } catch (e) { toast(`授权失败：${e.message}`, 'err'); }
    };
  });
  root.querySelectorAll('[data-cp-lfs-once]').forEach(btn => {
    btn.onclick = () => {
      const card = _findLocalFsCard(btn.dataset.cpLfsOnce);
      if (card) _runLocalFsCard(card, { force: true, skipConfirm: true });
    };
  });
  root.querySelectorAll('[data-cp-lfs-cancel]').forEach(btn => {
    btn.onclick = () => {
      const card = _findLocalFsCard(btn.dataset.cpLfsCancel);
      if (card) { card.status = 'cancelled'; _rerender(); }
    };
  });
  root.querySelectorAll('[data-cp-lfs-open]').forEach(btn => {
    btn.onclick = async () => {
      if (!_hasLocalFs() || typeof window.SW_HOST.revealInExplorer !== 'function') return;
      try {
        await window.SW_HOST.revealInExplorer({
          path: btn.dataset.cpLfsOpen || '',
          openFile: btn.dataset.mode === 'file',
        });
      } catch (e) { toast(`打开失败：${e.message}`, 'err'); }
    };
  });
  root.querySelectorAll('[data-cp-lfs-up]').forEach(btn => {
    btn.onclick = async () => {
      if (!_hasLocalFs()) return;
      try {
        await window.SW_HOST.uploadLocalFile({
          project: btn.dataset.project || '',
          activity: btn.dataset.activity || '',
          localPath: btn.dataset.cpLfsUp || '',
        });
        toast('已上传到当前活动', 'ok');
      } catch (e) { toast(`上传失败：${e.message}`, 'err'); }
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
        else _rerender();
      } catch (err) {
        toast(err.message || '操作失败', 'err');
      }
    };
  });
}

async function _openExternalFilesModal(paths) {
  const list = Array.isArray(paths) ? paths.filter(Boolean) : [];
  if (!list.length) return;
  if (!window.SW_HOST || typeof window.SW_HOST.uploadLocalFile !== 'function') return;

  let projects = [];
  try {
    const res = await api('/projects');
    projects = (res && res.items) || [];
  } catch {
    toast('获取项目列表失败，无法归档外部文件', 'err');
    return;
  }
  if (!projects.length) {
    toast('当前没有可归档的项目', 'warn');
    return;
  }
  const curProj = (actCtx && actCtx.projectName) || projects[0].name;
  const curAct = (actCtx && actCtx.dirname) || '';
  const filesHtml = list.map(p => `<li class="mono" style="font-size:12px">${esc(String(p).split(/[\\/]/).pop() || p)}</li>`).join('');
  const projOpts = projects.map(p =>
    `<option value="${esc(p.name)}"${p.name === curProj ? ' selected' : ''}>${esc(projectShort(p))}</option>`
  ).join('');

  openModal('发送到社工工作台 · 快速归档', `
    <div class="hint" style="margin-bottom:8px">以下 ${list.length} 个文件将直接上传归档（图片自动进 <code>11-活动照片资料</code>）：</div>
    <ul style="margin:0 0 12px;padding-left:18px">${filesHtml}</ul>
    <div class="form-grid">
      <label class="field"><span>目标项目</span><select id="extArchProj">${projOpts}</select></label>
      <label class="field"><span>目标活动</span><select id="extArchAct"><option value="">加载中…</option></select></label>
    </div>
  `, `<button class="btn" data-close-modal>取消</button>
      <button class="btn primary" id="btnExtArchGo">立即归档 (${list.length})</button>`);

  const loadActs = async (pName) => {
    const sel = $('extArchAct');
    if (!sel) return;
    sel.innerHTML = '<option value="">加载中…</option>';
    try {
      const data = await api(`/projects/${enc(pName)}/activities`);
      const dirs = data.existing || [];
      sel.innerHTML = dirs.length
        ? dirs.map(d => `<option value="${esc(d)}"${d === curAct ? ' selected' : ''}>${esc(d)}</option>`).join('')
        : '<option value="">（该项目暂无活动目录）</option>';
    } catch {
      sel.innerHTML = '<option value="">加载失败</option>';
    }
  };
  await loadActs(curProj);
  const pSel = $('extArchProj');
  if (pSel) pSel.onchange = () => loadActs(pSel.value);

  const goBtn = $('btnExtArchGo');
  if (goBtn) {
    goBtn.onclick = async () => {
      const pName = $('extArchProj') ? $('extArchProj').value : '';
      const aName = $('extArchAct') ? $('extArchAct').value : '';
      if (!pName || !aName) { toast('请选择目标项目与活动', 'warn'); return; }
      goBtn.disabled = true;
      goBtn.textContent = '归档中…';
      let okCnt = 0;
      let failCnt = 0;
      for (const localPath of list) {
        try {
          const r = await window.SW_HOST.uploadLocalFile({ project: pName, activity: aName, localPath });
          if (r && r.ok) okCnt += 1;
          else failCnt += 1;
        } catch { failCnt += 1; }
      }
      closeModal();
      toast(failCnt ? `已归档 ${okCnt} 个，失败 ${failCnt} 个` : `已归档 ${okCnt} 个文件到「${aName}」`, failCnt ? 'warn' : 'ok');
      location.hash = _activityHref(pName, aName);
    };
  }
}

function _bindSyncBannerListener() {
  if (_syncListenerBound) return;
  _syncListenerBound = true;
  window.addEventListener('sw-host:file-modified', e => {
    const detail = (e && e.detail) || {};
    const banner = $('swSyncBanner');
    if (!banner || !detail.watchId) return;
    banner.classList.remove('is-ok');
    banner.innerHTML = `<span class="sw-sync-text">检测到本地修改：<strong>${esc(detail.filename || '')}</strong>，是否同步回工作台？（旧版自动备份）</span>
      <span class="sw-sync-ops">
        <button type="button" class="btn primary sm" id="swSyncNow">立即同步</button>
        <button type="button" class="btn ghost sm" id="swSyncDismiss">忽略</button>
      </span>`;
    banner.classList.remove('hidden');
    const dismiss = $('swSyncDismiss');
    if (dismiss) dismiss.onclick = () => banner.classList.add('hidden');
    const nowBtn = $('swSyncNow');
    if (nowBtn) {
      nowBtn.onclick = async () => {
        if (!_hasNativeSyncFile()) return;
        nowBtn.disabled = true;
        nowBtn.textContent = '同步中…';
        try {
          const res = await window.SW_HOST.syncModifiedFile(detail.watchId);
          if (res && res.ok) {
            banner.classList.add('hidden');
            toast(`已同步《${detail.filename || ''}》回工作台${res.backupPath ? '（旧版已备份）' : ''}`, 'ok');
          } else {
            toast((res && res.message) || '同步失败，请稍后重试', 'err');
            nowBtn.disabled = false;
            nowBtn.textContent = '重试同步';
          }
        } catch (err) {
          toast((err && err.message) || '同步失败', 'err');
          nowBtn.disabled = false;
          nowBtn.textContent = '重试同步';
        }
      };
    }
  });

  // WPS/Word 保存后静默自动同步成功
  window.addEventListener('sw-host:file-auto-synced', e => {
    const detail = (e && e.detail) || {};
    const banner = $('swSyncBanner');
    if (!banner) return;
    banner.classList.add('is-ok');
    const canUndo = Boolean(detail.backupPath && detail.project && detail.activity && detail.relPath);
    banner.innerHTML = `<span class="sw-sync-text">✓ 已自动同步 <strong>${esc(detail.filename || '')}</strong> 回工作台（${detail.backupReused ? '沿用本轮编辑前快照' : '旧版已备份'}）</span>
      <span class="sw-sync-ops">
        ${canUndo ? '<button type="button" class="btn sm" id="swUndoAutoSync">撤回旧版</button>' : ''}
        <button type="button" class="btn ghost sm" id="swSyncDismiss">知道了</button>
      </span>`;
    banner.classList.remove('hidden');
    const dismiss = $('swSyncDismiss');
    if (dismiss) dismiss.onclick = () => banner.classList.add('hidden');
    const undoBtn = $('swUndoAutoSync');
    if (undoBtn) {
      undoBtn.onclick = async () => {
        undoBtn.disabled = true;
        try {
          await api('/copilot/undo', {
            method: 'POST',
            body: {
              project: detail.project,
              activity: detail.activity,
              backup_path: detail.backupPath,
              target_path: detail.relPath,
            },
          });
          banner.classList.add('hidden');
          toast(`已恢复《${detail.filename || ''}》的上一版本`, 'ok');
          if (actCtx && actCtx.projectName === detail.project && actCtx.dirname === detail.activity) {
            window.dispatchEvent(new HashChangeEvent('hashchange'));
          }
        } catch (err) {
          toast((err && err.message) || '撤回失败', 'err');
          undoBtn.disabled = false;
        }
      };
    }
    if (actCtx && actCtx.projectName === detail.project && actCtx.dirname === detail.activity) {
      window.dispatchEvent(new HashChangeEvent('hashchange'));
    }
  });

  // WPS 表格双向联动回传成功
  window.addEventListener('sw-host:excel-synced', e => {
    const d = (e && e.detail) || {};
    toast(d.message || `表格《${d.filename || ''}》已自动同步回工作台`, 'ok');
    if (d.kind === 'people' && actCtx && actCtx.projectName === d.project && actCtx.dirname === d.activity) {
      import('./people-activity.js').then(m => m.mountActivityPeople(d.project, d.activity)).catch(() => {});
    } else if (d.kind === 'satisfaction' && actCtx && !$('modal').classList.contains('hidden')) {
      import('./activity-tools.js').then(m => m.openSatModal()).catch(() => {});
    }
  });

  // WPS/Word 文件编辑锁定占用态实时更新
  window.addEventListener('sw-host:edit-state', e => {
    const d = (e && e.detail) || {};
    window.__swActiveEdits = Array.isArray(d.edits) ? d.edits : [];
    import('./activity.js').then(m => {
      if (typeof m.refreshActiveEditBadges === 'function') m.refreshActiveEditBadges();
    }).catch(() => {});
  });

  // Windows 右键菜单「发送到社工工作台」
  window.addEventListener('sw-host:external-files', e => {
    const d = (e && e.detail) || {};
    _openExternalFilesModal(d.paths || []);
  });

  // 桌面实时事件（飞书采集 / 督导驳回 / 待审）
  window.addEventListener('sw-host:desktop-event', e => {
    const d = (e && e.detail) || {};
    const banner = $('swSyncBanner');
    if (!banner || !d.title) return;
    banner.classList.remove('is-ok');
    banner.innerHTML = `<span class="sw-sync-text">🔔 <strong>${esc(d.title)}</strong>${d.body ? ` · ${esc(d.body)}` : ''}</span>
      <span class="sw-sync-ops">
        ${d.route ? `<a class="btn primary sm" href="${esc(d.route)}" id="swEventGo">立即查看</a>` : ''}
        <button type="button" class="btn ghost sm" id="swSyncDismiss">忽略</button>
      </span>`;
    banner.classList.remove('hidden');
    const dismiss = $('swSyncDismiss');
    if (dismiss) dismiss.onclick = () => banner.classList.add('hidden');
    const go = $('swEventGo');
    if (go) go.onclick = () => banner.classList.add('hidden');
  });

  // 登录态就绪后安全拉取右键菜单挂起的待归档文件（优先 peek/clear 防未登录丢文件）
  const _checkPendingFiles = () => {
    if (!me || !token || !window.SW_HOST) return;
    if (typeof window.SW_HOST.peekPendingFiles === 'function') {
      window.SW_HOST.peekPendingFiles().then(res => {
        if (res && Array.isArray(res.paths) && res.paths.length) {
          _openExternalFilesModal(res.paths);
          if (typeof window.SW_HOST.clearPendingFiles === 'function') {
            window.SW_HOST.clearPendingFiles().catch(() => {});
          }
        }
      }).catch(() => {});
    } else if (typeof window.SW_HOST.takePendingFiles === 'function') {
      window.SW_HOST.takePendingFiles().then(res => {
        if (res && Array.isArray(res.paths) && res.paths.length) {
          _openExternalFilesModal(res.paths);
        }
      }).catch(() => {});
    }
  };
  _checkPendingFiles();
  window.SW_OPEN_COPILOT = () => setCopilotDockOpen(true);
}

export function setCopilotDockOpen(open, { persist = true } = {}) {
  cpState.dockOpen = Boolean(open);
  if (persist) {
    try { localStorage.setItem(DOCK_PREF_KEY, cpState.dockOpen ? '1' : '0'); } catch { /* ignore */ }
  }
  const dock = $('copilotDock');
  const btn = $('btnToggleCopilot');
  if (dock) {
    dock.classList.toggle('hidden', !cpState.dockOpen || cpState.onFullPage);
    dock.classList.toggle('is-wide', cpState.dockWide);
  }
  if (btn) btn.classList.toggle('active', cpState.dockOpen && !cpState.onFullPage);
  if (cpState.dockOpen && !cpState.onFullPage) {
    _ensureLoaded().then(() => _rerender());
  }
}

export function toggleCopilotDock() {
  if (cpState.onFullPage) {
    location.hash = '#/dashboard';
    return;
  }
  setCopilotDockOpen(!cpState.dockOpen);
}

export function syncCopilotDock(parts) {
  _bindSyncBannerListener();
  cpState.onFullPage = parts[0] === 'copilot';
  if (parts[0] === 'project' && parts[1] && parts[2] === 'activity' && parts[3]) {
    cpState.pageProject = parts[1];
    cpState.pageActivity = parts[3];
  } else {
    cpState.pageProject = '';
    cpState.pageActivity = '';
  }

  const dock = $('copilotDock');
  const btn = $('btnToggleCopilot');
  if (cpState.onFullPage) {
    if (dock) dock.classList.add('hidden');
    if (btn) btn.classList.remove('active');
    return;
  }

  let saved = null;
  try { saved = localStorage.getItem(DOCK_PREF_KEY); } catch { saved = null; }
  const isDash = !parts.length || parts[0] === 'dashboard';
  const shouldOpen = saved === '1' || (saved === null && isDash && window.innerWidth >= 1180);
  setCopilotDockOpen(shouldOpen, { persist: false });
}

export async function pageCopilot() {
  _bindSyncBannerListener();
  cpState.onFullPage = true;
  const dock = $('copilotDock');
  if (dock) dock.classList.add('hidden');
  setTitle('AI 助手');
  await _ensureLoaded();
  _renderInto($('view'), false);
  const inp = $('cpInput');
  if (inp) inp.focus();
}
