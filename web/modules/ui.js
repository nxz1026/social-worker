// 社工管理界面 · 轻量通用 UI 辅助函数（零构建原生 ES Module）
// 仅收口重复出现的小块渲染与交互工具，不引入任何框架依赖。

export function badge(text, cls = 'muted', title = '') {
  const t = title ? ` title="${esc(title)}"` : '';
  return `<span class="badge ${esc(cls)}"${t}>${esc(text)}</span>`;
}

export function emptyBox(text, hint = '') {
  return `<div class="empty">${esc(text || '暂无数据')}${
    hint ? `<div class="muted" style="font-size:12px;margin-top:6px">${esc(hint)}</div>` : ''
  }</div>`;
}

export function errorBox(msg, retryAct = 'reload') {
  const text = typeof msg === 'string' ? msg : ((msg && msg.message) || '加载失败');
  return `<div class="notice">
    <div>${esc(text)}</div>
    ${retryAct ? `<button class="btn sm" data-act="${esc(retryAct)}" style="margin-top:8px">重试</button>` : ''}
  </div>`;
}

export function debounce(fn, wait = 200) {
  let timer = null;
  return function (...args) {
    clearTimeout(timer);
    timer = setTimeout(() => fn.apply(this, args), wait);
  };
}

export function collapsibleMenu(label, innerHtml, cls = 'more-tools') {
  return `<details class="${esc(cls)}">
    <summary class="btn ghost sm">${esc(label)} ▾</summary>
    <div class="more-tools-menu">${innerHtml}</div>
  </details>`;
}
