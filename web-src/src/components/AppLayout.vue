<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { apiFetch } from '@/api/http';
import { authApi, miscApi, v7Api, type NotificationItem } from '@/api/v7';
import { hasSwHost, onHostDesktopEvent, uploadLocalPathsToInbox, type HostDesktopEvent } from '@/api/swHost';
import { applyTheme, bumpUnitRefresh, canWrite, clearSession, isAdmin, refreshProjects, session, themeLabel, toast, type ThemeMode } from '@/stores/session';
import { executeLocatorItem, locateFeaturesAndDocs, searchFeaturesSync, type LocatorItem } from '@/utils/featureLocator';
import CopilotDock from './CopilotDock.vue';
import TaskCenterPopover from './TaskCenterPopover.vue';
import OnboardingGuide from './OnboardingGuide.vue';

const brandHeart = `${import.meta.env.BASE_URL || '/app/'}mascot/brand-heart.png`;

const route = useRoute();
const router = useRouter();
const searchInput = ref<HTMLInputElement | null>(null);
const userMenuOpen = ref(false);
const showNewProj = ref(false);
const newProjMode = ref<'docx' | 'blank'>('docx');
const newProjFile = ref<File | null>(null);
const newProjName = ref('');
const newProjShort = ref('');
const newProjSuite = ref('益嘉仁');
const suiteOptions = ref<string[]>(['益嘉仁']);
const newProjBudget = ref(0);
const creatingProj = ref(false);
const pendingFiles = ref<string[]>([]);
const feedingPending = ref(false);
const isNarrowViewport = ref(typeof window !== 'undefined' ? window.innerWidth <= 768 : false);
const showMobileEntry = computed(() => !hasSwHost() && isNarrowViewport.value);
const activeUnitId = computed(() => String(route.params.unitId || ''));

interface DesktopNoticeItem {
  id: string;
  kind: string;
  title: string;
  body: string;
  route: string;
}
const desktopNotices = ref<DesktopNoticeItem[]>([]);
let noticeSeq = 0;
let offDesktopEvent: (() => void) | null = null;

function pushDesktopNotice(ev: HostDesktopEvent) {
  const id = ev.id ? String(ev.id) : `notice-${++noticeSeq}`;
  if (desktopNotices.value.some((n) => n.id === id)) return;
  desktopNotices.value = [
    ...desktopNotices.value,
    {
      id,
      kind: String(ev.kind || 'info'),
      title: String(ev.title || '桌面通知'),
      body: String(ev.body || ''),
      route: String(ev.route || ''),
    },
  ].slice(-5);
}

function dismissDesktopNotice(id: string) {
  desktopNotices.value = desktopNotices.value.filter((n) => n.id !== id);
}

function navigateToTarget(raw: string) {
  let target = String(raw || '').trim();
  if (!target) return;
  if (target.startsWith('#')) target = target.slice(1);
  if (/^https?:\/\//i.test(target)) {
    try {
      const parsed = new URL(target);
      target = (parsed.hash || '').replace(/^#/, '') || `${parsed.pathname}${parsed.search}`;
    } catch {
      /* ignore malformed url */
    }
  }
  if (!target.startsWith('/')) target = `/${target}`;
  void router.push(target).catch(() => undefined);
}

function goDesktopNotice(n: DesktopNoticeItem) {
  dismissDesktopNotice(n.id);
  navigateToTarget(n.route);
}

// ---------------- 持久站内通知 ----------------
const notifOpen = ref(false);
const notifLoading = ref(false);
const notifItems = ref<NotificationItem[]>([]);
const notifUnread = ref(0);
let notifTimer: number | null = null;

async function loadNotifications(silent = true) {
  try {
    const res = await v7Api.notifications(30, false);
    notifItems.value = res.items || [];
    notifUnread.value = Number(res.unread_count || 0);
  } catch (err) {
    if (!silent) toast(err instanceof Error ? err.message : '加载通知失败', 'err');
  }
}

async function toggleNotif() {
  notifOpen.value = !notifOpen.value;
  if (!notifOpen.value) return;
  notifLoading.value = true;
  await loadNotifications(false);
  notifLoading.value = false;
}

async function openNotification(n: NotificationItem) {
  notifOpen.value = false;
  if (!n.read_at) {
    try {
      await v7Api.markNotificationsRead({ ids: [n.id] });
      const nowIso = new Date().toISOString();
      notifItems.value = notifItems.value.map((it) =>
        it.id === n.id ? { ...it, read_at: it.read_at || nowIso } : it,
      );
      notifUnread.value = Math.max(0, notifUnread.value - 1);
    } catch (err) {
      toast(err instanceof Error ? err.message : '标记通知已读失败', 'err');
    }
  }
  navigateToTarget(n.route);
}

async function markAllNotificationsRead() {
  try {
    await v7Api.markNotificationsRead({ all: true });
    const nowIso = new Date().toISOString();
    notifItems.value = notifItems.value.map((it) => ({ ...it, read_at: it.read_at || nowIso }));
    notifUnread.value = 0;
    toast('全部通知已标为已读', 'ok');
  } catch (err) {
    toast(err instanceof Error ? err.message : '全部已读失败', 'err');
  }
}

function fmtNotifTime(iso?: string): string {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso).slice(0, 16).replace('T', ' ');
  return d.toLocaleString('zh-CN', {
    timeZone: 'Asia/Shanghai',
    hour12: false,
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  });
}

async function feedPendingToActiveUnit() {
  if (!activeUnitId.value || !pendingFiles.value.length || feedingPending.value) return;
  if (!hasSwHost()) {
    toast('请在桌面客户端使用一键投喂', 'warn');
    return;
  }
  const count = pendingFiles.value.length;
  const unitId = activeUnitId.value;
  feedingPending.value = true;
  try {
    const ws = await v7Api.getUnit(unitId);
    const projectId = ws.project?.id || '';
    if (!projectId) throw new Error('未找到当前活动所属项目');
    await uploadLocalPathsToInbox({
      projectId,
      unitId,
      localPaths: [...pendingFiles.value],
    });
    await clearPending();
    bumpUnitRefresh(unitId);
    toast(`已投喂 ${count} 个文件到当前活动收件箱`, 'ok');
  } catch (err) {
    toast(err instanceof Error ? err.message : '投喂失败', 'err');
  } finally {
    feedingPending.value = false;
  }
}

// ---------------- 个人改密与飞书绑定 ----------------
const showAccountModal = ref(false);
const accountTab = ref<'password' | 'feishu'>('password');
const pwdForm = reactive({ old_password: '', new_password: '', confirm: '' });
const changingPwd = ref(false);
const feishuBindings = ref<Array<Record<string, unknown>>>([]);
const feishuLoading = ref(false);
const unbindingOpenId = ref('');

function openAccountModal() {
  pwdForm.old_password = '';
  pwdForm.new_password = '';
  pwdForm.confirm = '';
  accountTab.value = 'password';
  showAccountModal.value = true;
}

async function loadFeishuBindings() {
  feishuLoading.value = true;
  try {
    const res = await apiFetch<{ items?: Array<Record<string, unknown>> } | Array<Record<string, unknown>>>('/feishu/binding');
    feishuBindings.value = Array.isArray(res) ? res : (res.items || []);
  } catch (err) {
    toast(err instanceof Error ? err.message : '加载飞书绑定失败', 'err');
    feishuBindings.value = [];
  } finally {
    feishuLoading.value = false;
  }
}

function bindingOpenId(b: Record<string, unknown>): string {
  return String(b.open_id || b.openId || '');
}

function bindingMeta(b: Record<string, unknown>): string {
  const parts: string[] = [];
  if (b.tenant_key) parts.push(String(b.tenant_key));
  if (b.bound_at) parts.push(String(b.bound_at).slice(0, 19).replace('T', ' '));
  return parts.join(' · ');
}

async function submitPasswordChange() {
  if (changingPwd.value) return;
  if (!pwdForm.old_password || !pwdForm.new_password) {
    toast('请填写原密码和新密码', 'warn');
    return;
  }
  if (pwdForm.new_password !== pwdForm.confirm) {
    toast('两次输入的新密码不一致', 'warn');
    return;
  }
  changingPwd.value = true;
  try {
    await apiFetch('/me/password', {
      method: 'POST',
      body: { old_password: pwdForm.old_password, new_password: pwdForm.new_password },
    });
    toast('密码已修改，请妥善保管新密码', 'ok');
    pwdForm.old_password = '';
    pwdForm.new_password = '';
    pwdForm.confirm = '';
    showAccountModal.value = false;
  } catch (err) {
    toast(err instanceof Error ? err.message : '修改密码失败', 'err');
  } finally {
    changingPwd.value = false;
  }
}

async function unbindFeishu(item: Record<string, unknown>) {
  const openId = bindingOpenId(item);
  const label = openId || '该飞书绑定';
  if (!window.confirm(`确定解除飞书绑定「${label}」？`)) return;
  unbindingOpenId.value = openId || '*';
  try {
    const qs = openId ? `?open_id=${encodeURIComponent(openId)}` : '';
    await apiFetch(`/feishu/binding${qs}`, { method: 'DELETE' });
    toast('已解除飞书绑定', 'ok');
    await loadFeishuBindings();
  } catch (err) {
    toast(err instanceof Error ? err.message : '解除飞书绑定失败', 'err');
  } finally {
    unbindingOpenId.value = '';
  }
}

const ROLE_LABELS: Record<string, string> = { admin: '管理员', supervisor: '项目督导', editor: '社工', viewer: '只读' };
const roleLabel = computed(() => ROLE_LABELS[String(session.user?.role || '')] || '成员');
const THEME_OPTIONS: Array<{ value: ThemeMode; label: string }> = [
  { value: 'light', label: '柔白' },
  { value: 'warm', label: '暖纸' },
  { value: 'dark', label: '暗色' },
];
function setTheme(mode: ThemeMode) {
  applyTheme(mode);
  toast(`已切换为${themeLabel()}主题`, 'ok');
}

const finderQuery = ref('');
const finderOpen = ref(false);
const finderAsyncItems = ref<LocatorItem[]>([]);
const finderSearching = ref(false);

const finderSyncItems = computed(() =>
  searchFeaturesSync(finderQuery.value, {
    isAdmin: isAdmin.value,
    activeUnitId: session.activeUnitId,
    projects: session.projects,
  }),
);
const finderResults = computed(() => {
  const seen = new Set<string>();
  return [...finderSyncItems.value, ...finderAsyncItems.value].filter((it) => {
    if (seen.has(it.id)) return false;
    seen.add(it.id);
    return true;
  }).slice(0, 7);
});

async function onFinderSubmit() {
  const q = finderQuery.value.trim();
  if (!q) return;
  finderOpen.value = true;
  finderSearching.value = true;
  try {
    finderAsyncItems.value = await locateFeaturesAndDocs(q, {
      isAdmin: isAdmin.value,
      activeUnitId: session.activeUnitId,
      projects: session.projects,
    });
    if (finderResults.value.length === 1) {
      await pickFinderItem(finderResults.value[0]);
    }
  } finally {
    finderSearching.value = false;
  }
}

async function pickFinderItem(item: LocatorItem) {
  finderOpen.value = false;
  finderQuery.value = '';
  finderAsyncItems.value = [];
  await executeLocatorItem(item, router);
}

function askCopilotFromFinder() {
  const q = finderQuery.value.trim();
  finderOpen.value = false;
  session.copilotOpen = true;
  if (q) toast(`可以在右侧问 AI 小搭档「${q}」`, 'info');
}

function onFinderOutside(ev: MouseEvent) {
  const t = ev.target as HTMLElement | null;
  if (!t?.closest('.topbar-finder')) finderOpen.value = false;
  if (!t?.closest('.user-menu-wrap')) userMenuOpen.value = false;
  if (!t?.closest('.notif-wrap')) notifOpen.value = false;
}

function onGlobalKeydown(ev: KeyboardEvent) {
  if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === 'k') {
    ev.preventDefault();
    searchInput.value?.focus();
    searchInput.value?.select();
    if (finderQuery.value.trim()) finderOpen.value = true;
  } else if (ev.key === 'Escape') {
    finderOpen.value = false;
    userMenuOpen.value = false;
    notifOpen.value = false;
  }
}

function onResize() {
  isNarrowViewport.value = window.innerWidth <= 768;
}

async function loadSuites() {
  try {
    const res = await miscApi.listTemplateSuites();
    if (Array.isArray(res?.suites) && res.suites.length) {
      suiteOptions.value = res.suites;
      if (!suiteOptions.value.includes(newProjSuite.value)) {
        newProjSuite.value = String(res.default || suiteOptions.value[0]);
      }
    }
  } catch {
    /* ignore */
  }
}

const pageTitle = computed(() => String(route.meta.title || '社工工作台'));

async function logout() {
  userMenuOpen.value = false;
  await authApi.logout();
  clearSession();
  router.replace('/login');
}

function onProposalPick(ev: Event) {
  const inp = ev.target as HTMLInputElement;
  newProjFile.value = inp.files?.[0] || null;
}

async function createProject() {
  if (creatingProj.value) return;
  creatingProj.value = true;
  try {
    if (newProjMode.value === 'docx') {
      if (!newProjFile.value) {
        toast('请先选择项目书（.docx / .pdf / .md）', 'warn');
        return;
      }
      const res = await v7Api.createProjectFromDocx(newProjFile.value, newProjSuite.value.trim() || '益嘉仁');
      showNewProj.value = false;
      newProjFile.value = null;
      await refreshProjects();
      const cnt = (res.created_units || []).length;
      toast(`已建项目并自动拆分 ${cnt} 项活动`, 'ok');
      router.push(`/projects/${encodeURIComponent(res.project.id)}`);
      return;
    }

    if (!newProjName.value.trim()) {
      toast('请输入项目名称', 'warn');
      return;
    }
    const p = await v7Api.createProject({
      name: newProjName.value.trim(),
      slug: newProjName.value.trim(),
      short_name: newProjShort.value.trim(),
      suite_id: newProjSuite.value.trim() || '益嘉仁',
      total_budget: Number(newProjBudget.value || 0),
    });
    showNewProj.value = false;
    newProjName.value = '';
    newProjShort.value = '';
    newProjBudget.value = 0;
    await refreshProjects();
    toast('已创建空白项目，请尽快补传项目书以拆分活动', 'warn');
    router.push(`/projects/${encodeURIComponent(p.id)}`);
  } catch (err) {
    toast(err instanceof Error ? err.message : '创建项目失败', 'err');
  } finally {
    creatingProj.value = false;
  }
}

async function refreshPending() {
  if (hasSwHost() && window.SW_HOST?.peekPendingFiles) {
    try {
      const res = await window.SW_HOST.peekPendingFiles();
      if (Array.isArray(res?.paths)) pendingFiles.value = res.paths;
      else if (Array.isArray(res)) pendingFiles.value = (res as unknown[]).map(String);
    } catch {
      /* ignore */
    }
  }
}

function onExternalFiles(ev: Event) {
  const detail = (ev as CustomEvent<{ paths?: string[] }>).detail;
  if (Array.isArray(detail?.paths) && detail.paths.length) {
    pendingFiles.value = Array.from(new Set([...pendingFiles.value, ...detail.paths]));
    toast(`收到 ${detail.paths.length} 个桌面待归档文件`, 'ok');
  } else {
    refreshPending();
  }
}

async function clearPending() {
  try {
    await window.SW_HOST?.clearPendingFiles?.();
    pendingFiles.value = [];
  } catch {
    /* ignore */
  }
}

watch(() => route.fullPath, () => {
  finderOpen.value = false;
  userMenuOpen.value = false;
  notifOpen.value = false;
});
watch(() => session.openNewProjectTick, () => {
  showNewProj.value = true;
});
watch(finderQuery, (val) => {
  if (!val.trim()) {
    finderAsyncItems.value = [];
  } else {
    finderOpen.value = true;
  }
});

onMounted(() => {
  refreshPending();
  loadSuites();
  void loadNotifications();
  notifTimer = window.setInterval(() => {
    if (!notifOpen.value) void loadNotifications();
  }, 60000);
  offDesktopEvent = onHostDesktopEvent((ev) => pushDesktopNotice(ev));
  window.addEventListener('sw-host:external-files', onExternalFiles);
  window.addEventListener('resize', onResize);
  window.addEventListener('click', onFinderOutside);
  window.addEventListener('keydown', onGlobalKeydown);
});
onUnmounted(() => {
  if (notifTimer != null) {
    window.clearInterval(notifTimer);
    notifTimer = null;
  }
  if (offDesktopEvent) {
    offDesktopEvent();
    offDesktopEvent = null;
  }
  window.removeEventListener('sw-host:external-files', onExternalFiles);
  window.removeEventListener('resize', onResize);
  window.removeEventListener('click', onFinderOutside);
  window.removeEventListener('keydown', onGlobalKeydown);
});
</script>

<template>
  <div class="app-shell">
    <aside class="sidebar">
      <div class="brand-row">
        <img :src="brandHeart" class="brand-logo" alt="社工工作台" />
        <div>
          <div class="brand-title">社工工作台</div>
          <div class="brand-sub">温柔陪跑 · 轻松出稿</div>
        </div>
      </div>

      <router-link class="nav-item" :class="{ active: route.path === '/dashboard' }" to="/dashboard">
        <svg class="nav-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 10.5 12 3l9 7.5"/><path d="M5 10v10h14V10"/></svg>
        <span>今日工作台</span>
      </router-link>
      <router-link class="nav-item" :class="{ active: route.path === '/calendar' }" to="/calendar">
        <svg class="nav-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="5" width="18" height="16" rx="2"/><path d="M16 3v4M8 3v4M3 10h18"/></svg>
        <span>活动日历</span>
      </router-link>

      <div class="nav-group-label">
        <span>我的项目 ({{ session.projects.length }})</span>
        <button v-if="canWrite" class="btn ghost sm" type="button" title="新建项目" @click="showNewProj = true">+</button>
      </div>
      <div class="stack" style="gap: 2px;">
        <router-link
          v-for="p in session.projects"
          :key="p.id"
          class="nav-item"
          :class="{ active: route.params.projectId === p.id }"
          :to="`/projects/${encodeURIComponent(p.id)}`"
        >
          <svg class="nav-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"/></svg>
          <span class="nav-ellipsis">{{ p.short_name || p.name }}</span>
          <span v-if="p.red_count" class="badge err">{{ p.red_count }}</span>
        </router-link>
        <div v-if="!session.projects.length" class="muted" style="padding: 4px 8px;">暂无项目</div>
      </div>

      <div class="nav-group-label"><span>常用工具</span></div>
      <div class="stack" style="gap: 2px;">
        <router-link class="nav-item" :class="{ active: route.path === '/people' }" to="/people">
          <svg class="nav-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="9" cy="8" r="3.5"/><path d="M3 19a6 6 0 0 1 12 0"/><path d="M16 11.5a3 3 0 1 0 0-6"/><path d="M18 19a5 5 0 0 0-3-4.6"/></svg>
          <span>居民通讯录</span>
        </router-link>
        <router-link class="nav-item" :class="{ active: route.path === '/kb' }" to="/kb">
          <svg class="nav-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/><path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2Z"/></svg>
          <span>政策与资料库</span>
        </router-link>
        <router-link v-if="isAdmin" class="nav-item" :class="{ active: route.path === '/templates' }" to="/templates">
          <svg class="nav-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/></svg>
          <span>模板与套系</span>
        </router-link>
        <router-link v-if="showMobileEntry" class="nav-item" to="/m/field">
          <svg class="nav-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="6" y="2" width="12" height="20" rx="2.5"/><path d="M12 18h.01"/></svg>
          <span>移动外勤模式</span>
        </router-link>
      </div>

      <router-link v-if="isAdmin" class="nav-item" :class="{ active: route.path === '/admin' }" to="/admin">
        <svg class="nav-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10Z"/></svg>
        <span>系统管理</span>
      </router-link>

      <div class="sidebar-foot user-menu-wrap">
        <button class="user-chip" type="button" @click="userMenuOpen = !userMenuOpen">
          <span class="user-avatar">{{ String(session.user?.username || '?').slice(0, 1).toUpperCase() }}</span>
          <span style="min-width: 0; flex: 1; text-align: left;">
            <span style="display: block; font-weight: 600; font-size: 12.5px;" class="nav-ellipsis">{{ session.user?.username }}</span>
            <span class="muted" style="display: block; font-size: 11px;">{{ roleLabel }}</span>
          </span>
          <span class="muted">▾</span>
        </button>
        <div v-if="userMenuOpen" class="user-menu-pop">
          <div class="muted" style="font-size: 11px; padding: 2px 8px;">界面主题</div>
          <div class="row" style="gap: 4px; padding: 0 6px 4px;">
            <button
              v-for="t in THEME_OPTIONS"
              :key="t.value"
              class="btn sm"
              :class="{ primary: session.theme === t.value }"
              type="button"
              @click="setTheme(t.value)"
            >
              {{ t.label }}
            </button>
          </div>
          <button class="more-menu-item" type="button" @click="userMenuOpen = false; openAccountModal()">修改密码与飞书绑定</button>
          <button class="more-menu-item" type="button" @click="userMenuOpen = false; session.showOnboarding = true">新手引导</button>
          <button class="more-menu-item danger" type="button" @click="logout">退出登录</button>
        </div>
      </div>
    </aside>

    <div class="main-col">
      <header class="topbar">
        <h1 class="topbar-title">{{ pageTitle }}</h1>
        <form class="topbar-finder" @submit.prevent="onFinderSubmit">
          <input
            ref="searchInput"
            v-model="finderQuery"
            type="search"
            placeholder="搜功能、项目、活动或知识库（Ctrl+K）"
            @focus="finderQuery.trim() && (finderOpen = true)"
          />
          <div v-if="finderOpen && finderQuery.trim()" class="finder-pop topbar-finder-pop">
            <button
              v-for="item in finderResults"
              :key="item.id"
              type="button"
              class="finder-item"
              @click="pickFinderItem(item)"
            >
              <div class="finder-item-top">
                <span>{{ item.title }}</span>
                <span class="badge brand" style="font-size: 10px; padding: 1px 5px;">{{ item.badge }}</span>
              </div>
              <div class="finder-item-sub">{{ item.subtitle }}</div>
            </button>
            <div v-if="finderSearching" class="muted" style="padding: 6px 8px; font-size: 11.5px;">正在查找活动与资料…</div>
            <div v-else-if="!finderResults.length" class="muted" style="padding: 6px 8px; font-size: 11.5px;">
              没找到直接入口，回车搜知识库或问 AI 小搭档
            </div>
            <button type="button" class="finder-item" style="border-top: 1px solid var(--border); margin-top: 2px;" @click="askCopilotFromFinder">
              <div class="finder-item-sub" style="color: var(--brand);">✦ 打开右侧 AI 小搭档继续问</div>
            </button>
          </div>
        </form>
        <div class="topbar-actions" style="position: relative;">
          <div class="notif-wrap">
            <button class="btn sm" type="button" title="站内通知" @click.stop="toggleNotif">
              🔔
              <span v-if="notifUnread > 0" class="notif-dot">{{ notifUnread > 99 ? '99+' : notifUnread }}</span>
            </button>
            <div v-if="notifOpen" class="notif-pop stack">
              <div class="row" style="justify-content: space-between;">
                <strong style="font-size: 13px;">
                  站内通知<span v-if="notifUnread" class="muted"> · {{ notifUnread }} 未读</span>
                </strong>
                <div class="row" style="gap: 4px;">
                  <button
                    class="btn ghost sm"
                    type="button"
                    :disabled="!notifUnread && notifItems.every((i) => Boolean(i.read_at))"
                    @click="markAllNotificationsRead"
                  >
                    全部已读
                  </button>
                  <button class="btn ghost sm" type="button" @click="notifOpen = false">×</button>
                </div>
              </div>
              <div v-if="notifLoading" class="muted" style="font-size: 12px; padding: 12px 0; text-align: center;">正在加载…</div>
              <div v-else-if="!notifItems.length" class="muted" style="font-size: 12px; padding: 12px 0; text-align: center;">
                暂无站内通知
              </div>
              <div v-else class="stack" style="gap: 6px;">
                <button
                  v-for="n in notifItems"
                  :key="n.id"
                  class="notif-item"
                  :class="{ unread: !n.read_at }"
                  type="button"
                  @click="openNotification(n)"
                >
                  <div class="row" style="justify-content: space-between; gap: 6px; flex-wrap: nowrap;">
                    <strong class="nav-ellipsis" style="font-size: 12.5px;">{{ n.title || '站内通知' }}</strong>
                    <span class="muted mono" style="font-size: 10.5px; flex: none;">{{ fmtNotifTime(n.created_at) }}</span>
                  </div>
                  <div v-if="n.body" class="muted" style="font-size: 11.5px; white-space: pre-wrap;">{{ n.body }}</div>
                  <div class="row" style="gap: 4px;">
                    <span v-if="!n.read_at" class="badge err" style="font-size: 10px;">未读</span>
                    <span v-if="n.kind" class="badge" style="font-size: 10px;">{{ n.kind }}</span>
                  </div>
                </button>
              </div>
            </div>
          </div>
          <TaskCenterPopover />
          <button
            class="btn sm"
            :class="{ primary: session.copilotOpen }"
            type="button"
            @click="session.copilotOpen = !session.copilotOpen"
          >
            ✦ AI 小搭档
          </button>
        </div>
      </header>

      <div v-if="pendingFiles.length" style="padding: 8px 18px; background: var(--warn-bg); border-bottom: 1px solid var(--border);" class="row">
        <span style="flex: 1; min-width: 200px;">
          桌面右键有 <b>{{ pendingFiles.length }}</b> 个待归档文件<span v-if="activeUnitId">，可一键投喂到当前活动收件箱。</span><span v-else>，进入任意活动后可直接投喂收件箱。</span>
        </span>
        <div class="row" style="gap: 6px;">
          <button
            v-if="activeUnitId"
            class="btn primary sm"
            type="button"
            :disabled="feedingPending"
            @click="feedPendingToActiveUnit"
          >
            {{ feedingPending ? '投喂中…' : '一键投喂到当前活动' }}
          </button>
          <button class="btn sm" type="button" @click="clearPending">清除提示</button>
        </div>
      </div>

      <main class="view-scroll">
        <router-view />
      </main>
    </div>

    <CopilotDock v-if="session.copilotOpen" />
    <OnboardingGuide v-if="session.showOnboarding" />

    <div v-if="showNewProj" class="modal-mask" @click.self="showNewProj = false">
      <div class="modal-box">
        <div class="card-head" style="margin: 0;">
          <h3 class="card-title">新建项目</h3>
          <button class="btn ghost sm" type="button" @click="showNewProj = false">×</button>
        </div>
        <div class="tabs" style="margin-bottom: 4px;">
          <button class="tab-btn" :class="{ active: newProjMode === 'docx' }" type="button" @click="newProjMode = 'docx'">
            上传项目书（推荐 · 自动拆活动）
          </button>
          <button class="tab-btn" :class="{ active: newProjMode === 'blank' }" type="button" @click="newProjMode = 'blank'">
            暂缺项目书（空白新建）
          </button>
        </div>

        <template v-if="newProjMode === 'docx'">
          <div class="muted" style="font-size: 12px;">上传项目申报书（.docx / .doc / .pdf / .md），自动识别项目周期、预算、量化指标并拆分活动清单。</div>
          <label class="field">
            <span>模板套系</span>
            <select v-model="newProjSuite">
              <option v-for="s in suiteOptions" :key="s" :value="s">{{ s }}</option>
            </select>
          </label>
          <label class="field">
            <span>选择项目书 *</span>
            <input type="file" accept=".docx,.doc,.pdf,.md" @change="onProposalPick" />
          </label>
        </template>
        <template v-else>
          <div style="padding: 8px 10px; background: var(--warn-bg); border-radius: 6px; font-size: 12px;">
            ⚠️ 新建项目应配套项目书；未上传前首页与项目空间将持续提醒补传，补传后可自动拆分活动。
          </div>
          <label class="field"><span>项目全称 *</span><input v-model="newProjName" placeholder="例如：A社区保障资金项目" /></label>
          <div class="form-grid">
            <label class="field"><span>侧栏简称</span><input v-model="newProjShort" placeholder="例如：A社区" /></label>
            <label class="field">
              <span>模板套系</span>
              <select v-model="newProjSuite">
                <option v-for="s in suiteOptions" :key="s" :value="s">{{ s }}</option>
              </select>
            </label>
            <label class="field"><span>总预算（元）</span><input v-model.number="newProjBudget" type="number" min="0" /></label>
          </div>
        </template>

        <div class="row" style="justify-content: flex-end;">
          <button class="btn" type="button" @click="showNewProj = false">取消</button>
          <button class="btn primary" type="button" :disabled="creatingProj" @click="createProject">
            {{ creatingProj ? '处理中…' : (newProjMode === 'docx' ? '上传并拆分活动' : '创建空白项目') }}
          </button>
        </div>
      </div>
    </div>

    <div v-if="showAccountModal" class="modal-mask" @click.self="showAccountModal = false">
      <div class="modal-box">
        <div class="card-head" style="margin: 0;">
          <h3 class="card-title">账号与飞书绑定</h3>
          <button class="btn ghost sm" type="button" @click="showAccountModal = false">×</button>
        </div>
        <div class="tabs" style="margin-bottom: 0;">
          <button class="tab-btn" :class="{ active: accountTab === 'password' }" type="button" @click="accountTab = 'password'">
            修改密码
          </button>
          <button
            class="tab-btn"
            :class="{ active: accountTab === 'feishu' }"
            type="button"
            @click="accountTab = 'feishu'; loadFeishuBindings()"
          >
            飞书绑定
          </button>
        </div>
        <template v-if="accountTab === 'password'">
          <label class="field">
            <span>原密码</span>
            <input v-model="pwdForm.old_password" type="password" autocomplete="current-password" />
          </label>
          <label class="field">
            <span>新密码</span>
            <input v-model="pwdForm.new_password" type="password" autocomplete="new-password" />
          </label>
          <label class="field">
            <span>确认新密码</span>
            <input v-model="pwdForm.confirm" type="password" autocomplete="new-password" @keyup.enter="submitPasswordChange" />
          </label>
          <div class="row" style="justify-content: flex-end;">
            <button class="btn" type="button" @click="showAccountModal = false">取消</button>
            <button class="btn primary" type="button" :disabled="changingPwd" @click="submitPasswordChange">
              {{ changingPwd ? '提交中…' : '确认修改' }}
            </button>
          </div>
        </template>
        <template v-else>
          <div class="muted" style="font-size: 12px;">在飞书中向机器人发送消息获取绑定链接后打开，即可绑定当前工作台账号。</div>
          <div v-if="feishuLoading" class="muted">正在加载飞书绑定…</div>
          <div v-else-if="!feishuBindings.length" class="muted">当前账号尚未绑定飞书</div>
          <div v-else class="stack" style="gap: 6px;">
            <div
              v-for="(b, i) in feishuBindings"
              :key="i"
              class="row"
              style="justify-content: space-between; gap: 8px; padding: 6px 8px; border-radius: 8px; background: var(--surface-2);"
            >
              <div style="min-width: 0; flex: 1;">
                <div class="mono nav-ellipsis" style="font-size: 12px;">{{ bindingOpenId(b) || '未知 open_id' }}</div>
                <div class="muted" style="font-size: 11px;">{{ bindingMeta(b) }}</div>
              </div>
              <button
                class="btn sm"
                type="button"
                :disabled="unbindingOpenId !== ''"
                @click="unbindFeishu(b)"
              >
                {{ unbindingOpenId !== '' ? '处理中…' : '解除绑定' }}
              </button>
            </div>
          </div>
        </template>
      </div>
    </div>

    <div v-if="desktopNotices.length" class="desktop-notice-stack">
      <div
        v-for="n in desktopNotices"
        :key="n.id"
        class="desktop-notice"
        :class="{ clickable: Boolean(n.route) }"
        @click="goDesktopNotice(n)"
      >
        <div style="min-width: 0; flex: 1;">
          <div style="font-weight: 650; font-size: 12.5px;">{{ n.title }}</div>
          <div v-if="n.body" class="muted" style="font-size: 11.5px;">{{ n.body }}</div>
          <div v-if="n.route" style="font-size: 11px; color: var(--brand); margin-top: 2px;">点击查看 →</div>
        </div>
        <button class="btn ghost sm" type="button" @click.stop="dismissDesktopNotice(n.id)">×</button>
      </div>
    </div>

    <div class="toasts">
      <div v-for="t in session.toasts" :key="t.id" class="toast" :class="t.kind">{{ t.message }}</div>
    </div>
  </div>
</template>

<style scoped>
.desktop-notice-stack {
  position: fixed;
  top: 12px;
  right: 16px;
  z-index: 85;
  width: min(360px, 92vw);
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.desktop-notice {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 10px 12px;
  border-radius: 12px;
  background: var(--surface);
  border: 1px solid var(--border);
  box-shadow: 0 12px 30px rgba(15, 23, 42, 0.18);
}
.desktop-notice.clickable {
  cursor: pointer;
  border-color: rgba(47, 125, 109, 0.35);
}
.desktop-notice.clickable:hover {
  background: var(--brand-soft);
}
.notif-wrap {
  position: relative;
}
.notif-dot {
  display: inline-block;
  margin-left: 3px;
  min-width: 16px;
  padding: 0 4px;
  border-radius: 999px;
  background: var(--err);
  color: #fff;
  font-size: 10px;
  font-weight: 700;
  line-height: 16px;
  text-align: center;
}
.notif-pop {
  position: absolute;
  top: 36px;
  right: 0;
  width: 340px;
  max-height: 420px;
  overflow-y: auto;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 10px;
  box-shadow: 0 8px 28px rgba(0, 0, 0, 0.12);
  padding: 10px;
  z-index: 60;
  gap: 8px;
}
.notif-item {
  display: flex;
  flex-direction: column;
  gap: 4px;
  width: 100%;
  padding: 8px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--bg);
  color: var(--text);
  text-align: left;
  cursor: pointer;
  font-size: 12px;
}
.notif-item:hover {
  background: var(--surface-2);
}
.notif-item.unread {
  border-color: rgba(185, 28, 28, 0.35);
  background: var(--err-bg);
}
</style>
