import { computed, ref } from 'vue';

export type GenTaskStatus = 'running' | 'done' | 'error';

export interface GenTask {
  id: string;
  key?: string;
  title: string;
  status: GenTaskStatus;
  message: string;
  startedAt: string;
  finishedAt?: string;
  filename?: string;
  downloadUrl?: string;
  unread: boolean;
}

const STORAGE_KEY = 'sw_gen_tasks_v1';
const MAX_TASKS = 20;

function loadInitial(): GenTask[] {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    // 页面刷新后，先前未完成的任务无法再接收响应，标记为已中断
    return parsed.slice(0, MAX_TASKS).map((t: GenTask) => (
      t.status === 'running'
        ? { ...t, status: 'error' as const, message: t.message || '页面刷新导致任务中断' }
        : t
    ));
  } catch {
    return [];
  }
}

export const genTasks = ref<GenTask[]>(loadInitial());

function persist() {
  try {
    const serializable = genTasks.value.slice(0, MAX_TASKS).map(({ downloadUrl: _u, ...rest }) => rest);
    localStorage.setItem(STORAGE_KEY, JSON.stringify(serializable));
  } catch {
    // ignore storage quota errors
  }
}

export const runningTaskCount = computed(() => genTasks.value.filter((t) => t.status === 'running').length);
export const unreadTaskCount = computed(() => genTasks.value.filter((t) => t.unread && t.status !== 'running').length);

export function isTaskRunning(key?: string): boolean {
  if (!key) return runningTaskCount.value > 0;
  return genTasks.value.some((t) => t.status === 'running' && t.key === key);
}

export function startGenTask(title: string, key?: string): string {
  const id = `t_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`;
  const task: GenTask = {
    id,
    key,
    title,
    status: 'running',
    message: '正在生成中，可先处理其他工作…',
    startedAt: new Date().toISOString(),
    unread: false,
  };
  genTasks.value = [task, ...genTasks.value].slice(0, MAX_TASKS);
  persist();
  return id;
}

export function finishGenTask(
  id: string,
  result: {
    status: 'done' | 'error';
    message: string;
    filename?: string;
    downloadUrl?: string;
  },
) {
  const idx = genTasks.value.findIndex((t) => t.id === id);
  if (idx === -1) return;
  genTasks.value[idx] = {
    ...genTasks.value[idx],
    status: result.status,
    message: result.message,
    filename: result.filename,
    downloadUrl: result.downloadUrl,
    finishedAt: new Date().toISOString(),
    unread: true,
  };
  persist();
}

export function markAllTasksRead() {
  let changed = false;
  genTasks.value = genTasks.value.map((t) => {
    if (t.unread) {
      changed = true;
      return { ...t, unread: false };
    }
    return t;
  });
  if (changed) persist();
}

export function clearFinishedTasks() {
  genTasks.value = genTasks.value.filter((t) => t.status === 'running');
  persist();
}
