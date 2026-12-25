import { computed, reactive } from 'vue';
import { getStoredToken, setStoredToken } from '@/api/http';
import { authApi, v7Api, type ProjectSummary, type UserInfo } from '@/api/v7';

export interface ToastItem {
  id: number;
  message: string;
  kind: 'info' | 'ok' | 'err' | 'warn';
}

let toastSeq = 0;

export const session = reactive({
  token: getStoredToken(),
  user: null as UserInfo | null,
  ready: false,
  loginError: '',
  theme: (typeof localStorage !== 'undefined' && localStorage.getItem('sw_theme') === 'dark' ? 'dark' : 'light') as 'light' | 'dark',
  projects: [] as ProjectSummary[],
  copilotOpen: typeof window !== 'undefined' ? window.innerWidth >= 1280 : false,
  copilotWide: false,
  activeUnitId: '',
  unitRefreshTick: 0,
  unitRefreshTarget: '',
  toasts: [] as ToastItem[],
});

export const isAdmin = computed(() => session.user?.role === 'admin');
export const canWrite = computed(() => session.user?.role === 'admin' || session.user?.role === 'editor');

export function toast(message: string, kind: ToastItem['kind'] = 'info'): void {
  const id = ++toastSeq;
  session.toasts.push({ id, message, kind });
  window.setTimeout(() => {
    const idx = session.toasts.findIndex((t) => t.id === id);
    if (idx >= 0) session.toasts.splice(idx, 1);
  }, 3600);
}

export function toggleTheme(): void {
  session.theme = session.theme === 'dark' ? 'light' : 'dark';
  if (session.theme === 'dark') {
    document.documentElement.setAttribute('data-theme', 'dark');
  } else {
    document.documentElement.removeAttribute('data-theme');
  }
  try {
    localStorage.setItem('sw_theme', session.theme);
  } catch {
    /* ignore */
  }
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
    await refreshProjects();
    session.ready = true;
    return true;
  } catch {
    session.token = '';
    session.user = null;
    setStoredToken('');
    session.ready = true;
    return false;
  }
}

export function clearSession(errMsg = ''): void {
  session.token = '';
  session.user = null;
  session.projects = [];
  session.loginError = errMsg;
  setStoredToken('');
}
