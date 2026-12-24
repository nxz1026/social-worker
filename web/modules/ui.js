// 社工工作台 UI v5 · 轻量通用组件基元（零构建原生 ES Module）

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

/** SVG 环形进度指示器（0-100），tabular-nums 等宽百分比。 */
export function progressRing(pct, size = 48, stroke = 4.5, label = '') {
  const val = Math.max(0, Math.min(100, Math.round(Number(pct) || 0)));
  const r = (size - stroke) / 2;
  const c = 2 * Math.PI * r;
  const offset = c * (1 - val / 100);
  const tone = val >= 100 ? 'ok' : val >= 50 ? 'primary' : 'warn';
  return `<div class="ring-wrap tone-${tone}" style="width:${size}px;height:${size}px" title="${esc(label || `完成率 ${val}%`)}">
    <svg viewBox="0 0 ${size} ${size}" width="${size}" height="${size}">
      <circle class="ring-bg" cx="${size / 2}" cy="${size / 2}" r="${r}" stroke-width="${stroke}" fill="none"/>
      <circle class="ring-fg" cx="${size / 2}" cy="${size / 2}" r="${r}" stroke-width="${stroke}" fill="none"
        stroke-linecap="round" stroke-dasharray="${c.toFixed(2)}" stroke-dashoffset="${offset.toFixed(2)}"
        transform="rotate(-90 ${size / 2} ${size / 2})"/>
    </svg>
    <span class="ring-val" style="font-size:${size <= 40 ? 10 : size <= 50 ? 11.5 : 13}px">${val}%</span>
  </div>`;
}

/**
 * 统一页签栏。
 * items: [{ key, label, href?, act?, count?, attrs? }]
 */
export function segmentedTabs(items, activeKey, cls = 'ws-tabs') {
  return `<div class="${esc(cls)}" role="tablist">${items.map(it => {
    const active = it.key === activeKey;
    const countHtml = it.count != null ? `<span class="tab-count">${esc(String(it.count))}</span>` : '';
    const extra = it.attrs || '';
    if (it.href) {
      return `<a class="ws-tab${active ? ' active' : ''}" href="${it.href}" role="tab" aria-selected="${active ? 'true' : 'false'}"${extra}>${esc(it.label)}${countHtml}</a>`;
    }
    return `<button type="button" class="ws-tab${active ? ' active' : ''}" data-act="${esc(it.act || '')}" data-tab="${esc(it.key)}" role="tab" aria-selected="${active ? 'true' : 'false'}"${extra}>${esc(it.label)}${countHtml}</button>`;
  }).join('')}</div>`;
}

/**
 * 分组下拉操作菜单（基于原生 details，自动点击外部关闭）。
 * sections: [{ title?, itemsHtml }]
 */
export function dropdownMenu(label, sectionsHtml, { align = 'right', btnCls = 'btn sm', badgeText = '' } = {}) {
  const b = badgeText ? `<span class="dd-badge">${esc(badgeText)}</span>` : '';
  return `<details class="sw-dropdown align-${esc(align)}">
    <summary class="${esc(btnCls)} sw-dd-trigger"><span>${esc(label)}</span>${b}<span class="dd-caret">▾</span></summary>
    <div class="sw-dd-panel">${sectionsHtml}</div>
  </details>`;
}

export function collapsibleMenu(label, innerHtml, cls = 'sw-dropdown align-right') {
  return `<details class="${esc(cls)}">
    <summary class="btn sm sw-dd-trigger"><span>${esc(label)}</span><span class="dd-caret">▾</span></summary>
    <div class="sw-dd-panel">${innerHtml}</div>
  </details>`;
}

/** 文件类型彩色徽标，提高文件列表扫码效率。 */
export function fileTypeBadge(filename, isDir = false) {
  if (isDir) return '<span class="ft-badge ft-dir" aria-hidden="true">DIR</span>';
  const base = String(filename || '');
  const i = base.lastIndexOf('.');
  const ext = i > 0 ? base.slice(i + 1).toLowerCase() : '';
  if (['doc', 'docx', 'odt', 'wps'].includes(ext)) return '<span class="ft-badge ft-doc">W</span>';
  if (['xls', 'xlsx', 'csv', 'ods'].includes(ext)) return '<span class="ft-badge ft-xls">X</span>';
  if (['ppt', 'pptx'].includes(ext)) return '<span class="ft-badge ft-ppt">P</span>';
  if (ext === 'pdf') return '<span class="ft-badge ft-pdf">PDF</span>';
  if (['jpg', 'jpeg', 'png', 'gif', 'bmp', 'webp', 'heic'].includes(ext)) return '<span class="ft-badge ft-img">IMG</span>';
  if (['zip', 'rar', '7z', 'tar', 'gz'].includes(ext)) return '<span class="ft-badge ft-zip">ZIP</span>';
  if (['md', 'markdown', 'txt'].includes(ext)) return '<span class="ft-badge ft-txt">TXT</span>';
  return `<span class="ft-badge ft-other">${esc((ext || 'FILE').slice(0, 3).toUpperCase())}</span>`;
}
