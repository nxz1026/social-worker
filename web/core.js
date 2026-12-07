'use strict';

/* ============================================================
 * 社工管理界面 · 核心运行时（状态、DOM 工具、API、鉴权）
 * 加载顺序：util.js -> core.js -> app.js -> 各独立页面模块
 * ============================================================ */

const API = '/sw-api/api';
const CATS = ['发票票据', '项目计划', '项目执行', '日常工作佐证', '政策文件', '其他', '时事资讯'];
// 15 项核对 → 文件前缀（仅用于点清单项时过滤右侧文件，判定仍以后端 check 为准）
const CHECK_PREFIX = {
  1: ['01-'], 2: ['02-'], 3: ['03-'], 4: ['05-'], 5: ['06-'],
  6: ['07-'], 7: ['08-'], 8: ['09-'], 9: ['09-', '21-'], 10: ['10-'],
  11: ['11-'], 12: ['12-'], 13: ['13-'], 14: ['04-'], 15: [],
};
const TASKS = [
  { v: 'brief', label: '简报（brief）' },
  { v: 'plan', label: '计划书（plan）' },
  { v: 'summary', label: '总结报告（summary）' },
];
const STYLES = ['务实', '平实', '党建'];

let token = localStorage.getItem('sw_token') || '';
let me = null;
let projectsCache = null;
let projectsPromise = null;
let tplCache = null;
let usersCache = null;      // 用户管理页当前列表（编辑弹窗用）
let keysCache = {};         // API Key 明文缓存：{keyId: secret}，只在当前页面内存里
let routeSeq = 0;
let actCtx = null;          // 当前活动页上下文（文件操作 / 弹窗用）
let previewUrl = '';        // 预览弹窗当前占用的 blob URL（关闭时 revoke）

/* ---------------- 基础工具 ---------------- */
const $ = id => document.getElementById(id);
const el = (sel, root = document) => root.querySelector(sel);
const els = (sel, root = document) => Array.from(root.querySelectorAll(sel));
const enc = encodeURIComponent;

const loading = () => '<div class="loading">加载中…</div>';
const empty = text => `<div class="empty">${esc(text || '暂无数据')}</div>`;

function toast(msg, kind = 'info') {
  const box = document.createElement('div');
  box.className = 'toast ' + kind;
  box.textContent = String(msg ?? '');
  $('toasts').appendChild(box);
  setTimeout(() => {
    box.classList.add('out');
    setTimeout(() => box.remove(), 320);
  }, 3600);
}

async function api(path, opts = {}) {
  const headers = Object.assign({}, opts.headers || {});
  if (token) headers['x-token'] = token;
  let body = opts.body;
  if (body && typeof body === 'object' && !(body instanceof FormData)) {
    headers['Content-Type'] = 'application/json';
    body = JSON.stringify(body);
  }
  const res = await fetch(API + path, Object.assign({}, opts, { headers, body }));
  if (res.status === 401 && !opts.noAuthRedirect) {
    token = '';
    localStorage.removeItem('sw_token');
    me = null;
    if (typeof showLogin === 'function') showLogin('登录已失效，请重新登录');
    throw new Error('未登录');
  }
  const ct = res.headers.get('content-type') || '';
  const data = ct.includes('application/json') ? await res.json() : await res.text();
  if (!res.ok) {
    const msg = (data && data.detail) || (typeof data === 'string' && data) || ('HTTP ' + res.status);
    throw new Error(typeof msg === 'string' ? msg : JSON.stringify(msg));
  }
  return data;
}

function isAdmin() { return me && me.role === 'admin'; }
