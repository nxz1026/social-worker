import { computed, reactive } from 'vue';
import { getStoredToken, setStoredToken } from '@/api/http';
import { authApi, v7Api, type ProjectSummary, type UserInfo } from '@/api/v7';
import { revokeAllPreviewUrls } from '@/api/blobPreview';
import { resumeServerTasks, stopAllServerPolls } from '@/stores/tasks';
import { refreshOfflineCount, setOfflineOwnerUserId } from '@/utils/mobileOfflineQueue';

export interface ToastItem {
  id: number;
  message: string;
  kind: 'info' | 'ok' | 'err' | 'warn';
}

let toastSeq = 0;

export type ThemeMode = 'light' | 'warm' | 'dark';
export type WorkbenchStep = 'pre' | 'post' | 'finance' | 'all';

export const ONBOARDING_KEY = 'sw_onboarding_done_v1';
const MORE_TOOLS_KEY = 'sw_more_tools_open';

function readInitialTheme(): ThemeMode {
  if (typeof localStorage === 'undefined') return 'light';
  const saved = localStorage.getItem('sw_theme');
  return saved === 'warm' || saved === 'dark' ? saved : 'light';
}

function readInitialOnboarding(): boolean {
  if (typeof localStorage === 'undefined') return false;
  return localStorage.getItem(ONBOARDING_KEY) !== '1';
}

function readMoreToolsOpen(): boolean | null {
  if (typeof localStorage === 'undefined') return null;
  const saved = localStorage.getItem(MORE_TOOLS_KEY);
  if (saved === '1') return true;
  if (saved === '0') return false;
  return null;
}

export const session = reactive({
  token: getStoredToken(),
  user: null as UserInfo | null,
  ready: false,
  loginError: '',
  theme: readInitialTheme() as ThemeMode,
  projects: [] as ProjectSummary[],
  copilotOpen: typeof window !== 'undefined' ? window.innerWidth >= 1680 : false,
  copilotWide: false,
  activeUnitId: '',
  unitRefreshTick: 0,
  unitRefreshTarget: '',
  openNewProjectTick: 0,
  showOnboarding: readInitialOnboarding(),
  moreToolsOpen: readMoreToolsOpen() as boolean | null,
  navGuide: {
    step: undefined as WorkbenchStep | undefined,
    highlightKey: '',
    message: '',
    tick: 0,
  },
  pendingUnitPicker: {
    item: null as unknown,
    tick: 0,
  },
  toasts: [] as ToastItem[],
});

export function requestUnitPicker(item: unknown): void {
  session.pendingUnitPicker.item = item;
  session.pendingUnitPicker.tick += 1;
  session.copilotOpen = true;
}

export function triggerNavGuide(opts: { step?: WorkbenchStep; highlightKey?: string; message?: string }): void {
  session.navGuide.step = opts.step;
  session.navGuide.highlightKey = opts.highlightKey || '';
  session.navGuide.message = opts.message || '';
  session.navGuide.tick += 1;
}

export function markOnboardingDone(): void {
  session.showOnboarding = false;
  try {
    localStorage.setItem(ONBOARDING_KEY, '1');
  } catch {
    /* ignore */
  }
}

export function setMoreToolsOpen(open: boolean): void {
  session.moreToolsOpen = open;
  try {
    localStorage.setItem(MORE_TOOLS_KEY, open ? '1' : '0');
  } catch {
    /* ignore */
  }
}

export const isAdmin = computed(() => session.user?.role === 'admin');
export const isSupervisor = computed(() => session.user?.role === 'supervisor');
export const canReview = computed(() => session.user?.role === 'admin' || session.user?.role === 'supervisor');
export const canWrite = computed(
  () => session.user?.role === 'admin' || session.user?.role === 'supervisor' || session.user?.role === 'editor',
);

export function toast(message: string, kind: ToastItem['kind'] = 'info'): void {
  const id = ++toastSeq;
  session.toasts.push({ id, message, kind });
  window.setTimeout(() => {
    const idx = session.toasts.findIndex((t) => t.id === id);
    if (idx >= 0) session.toasts.splice(idx, 1);
  }, 3600);
}

export function applyTheme(mode: ThemeMode = session.theme): void {
  session.theme = mode;
  if (mode === 'light') {
    document.documentElement.removeAttribute('data-theme');
  } else {
    document.documentElement.setAttribute('data-theme', mode);
  }
  try {
    localStorage.setItem('sw_theme', mode);
  } catch {
    /* ignore */
  }
}

export function toggleTheme(): void {
  const order: ThemeMode[] = ['light', 'warm', 'dark'];
  const next = order[(order.indexOf(session.theme) + 1) % order.length];
  applyTheme(next);
}

export function themeLabel(): string {
  if (session.theme === 'warm') return '暖纸';
  if (session.theme === 'dark') return '暗色';
  return '柔白';
}

export function themeIcon(): string {
  if (session.theme === 'warm') return '📖';
  if (session.theme === 'dark') return '🌙';
  return '☀️';
}

export function bumpUnitRefresh(unitId: string): void {
  session.unitRefreshTarget = unitId;
  session.unitRefreshTick += 1;
}

export async function refreshProjects(): Promise<void> {
  if (!session.user) return;
  try {
    const res = await v7Api.listProjects();
    session.projects = res.items || [];
  } catch {
    /* ignore */
  }
}

export async function hydrateSession(): Promise<boolean> {
  const tok = getStoredToken();
  session.token = tok;
  if (!tok) {
    session.user = null;
    session.ready = true;
    return false;
  }
  try {
    session.user = await authApi.me();
    setOfflineOwnerUserId(session.user?.id ?? null);
    await refreshOfflineCount(session.user?.id ?? null);
    await refreshProjects();
    resumeServerTasks();
    session.ready = true;
    return true;
  } catch {
    session.token = '';
    session.user = null;
    setOfflineOwnerUserId(null);
    await refreshOfflineCount(null);
    setStoredToken('');
    session.ready = true;
    return false;
  }
}

export function clearSession(errMsg = ''): void {
  stopAllServerPolls();
  revokeAllPreviewUrls();
  setOfflineOwnerUserId(null);
  void refreshOfflineCount(null);
  session.token = '';
  session.user = null;
  session.projects = [];
  session.loginError = errMsg;
  setStoredToken('');
}
