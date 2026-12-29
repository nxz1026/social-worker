import { computed, ref } from 'vue';
import { v7Api } from '@/api/v7';
import { ApiError } from '@/api/http';
import { STORAGE_KEYS, getStored, setStored } from '@/stores/storage';

export type GenTaskStatus = 'running' | 'done' | 'error';

export interface GenTask {
  id: string;
  key?: string;
  serverJobId?: string;
  title: string;
  status: GenTaskStatus;
  message: string;
  startedAt: string;
  finishedAt?: string;
  filename?: string;
  downloadUrl?: string;
  unread: boolean;
}

const MAX_TASKS = 20;

function loadInitial(): GenTask[] {
  try {
    const raw = getStored(STORAGE_KEYS.TASKS);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    // 页面刷新后：有 serverJobId 的任务继续保留 running 状态并恢复轮询；纯前端任务标为中断
    return parsed.slice(0, MAX_TASKS).map((t: GenTask) => (
      t.status === 'running' && !t.serverJobId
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
    const serializable = genTasks.value.slice(0, MAX_TASKS).map((t) => {
      // 保留持久的服务端下载链接，仅丢弃临时 blob: URL
      if (t.downloadUrl && t.downloadUrl.startsWith('blob:')) {
        const { downloadUrl: _u, ...rest } = t;
        return rest;
      }
      return t;
    });
    setStored(STORAGE_KEYS.TASKS, JSON.stringify(serializable));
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

export function startGenTask(title: string, key?: string, serverJobId?: string): string {
  const id = `t_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`;
  const task: GenTask = {
    id,
    key,
    serverJobId,
    title,
    status: 'running',
    message: serverJobId ? '后台正在生成中，刷新页面不会中断…' : '正在生成中，可先处理其他工作…',
    startedAt: new Date().toISOString(),
    unread: false,
  };
  genTasks.value = [task, ...genTasks.value].slice(0, MAX_TASKS);
  persist();
  return id;
}

const activePolls = new Map<string, ReturnType<typeof setTimeout>>();

export function stopAllServerPolls() {
  for (const timer of activePolls.values()) {
    clearTimeout(timer);
  }
  activePolls.clear();
}

export function resumeServerTasks() {
  for (const t of genTasks.value) {
    if (t.status === 'running' && t.serverJobId) {
      pollServerPptJob(t.id, t.serverJobId);
    }
  }
}

export function pollServerPptJob(taskId: string, jobId: string, onDone?: (ok: boolean, msg: string) => void) {
  if (activePolls.has(jobId)) return;
  let failures = 0;

  const schedule = (delay: number) => {
    if (!activePolls.has(jobId)) return;
    activePolls.set(jobId, setTimeout(tick, delay));
  };

  const stop = () => {
    const timer = activePolls.get(jobId);
    if (timer) clearTimeout(timer);
    activePolls.delete(jobId);
  };

  const tick = async () => {
    if (!activePolls.has(jobId)) return;
    try {
      const meta = await v7Api.getPptJob(jobId);
      if (!activePolls.has(jobId)) return;
      if (meta.status === 'done') {
        const msg = String(meta.message || 'PPT 已生成完成');
        finishGenTask(taskId, {
          status: 'done',
          message: msg,
          filename: String(meta.filename || 'report.pptx'),
          downloadUrl: `/sw-api/api/v7/ppt/jobs/${encodeURIComponent(jobId)}/download`,
        });
        stop();
        onDone?.(true, msg);
        return;
      }
      if (meta.status === 'error') {
        const msg = String(meta.message || 'PPT 生成失败');
        finishGenTask(taskId, { status: 'error', message: msg });
        stop();
        onDone?.(false, msg);
        return;
      }
      failures = 0;
      schedule(2500);
    } catch (err) {
      if (!activePolls.has(jobId)) return;
      if (err instanceof ApiError && (err.status === 401 || err.status === 403 || err.status === 404)) {
        const msg = err.status === 404
          ? '服务端未找到该任务（可能已清理）'
          : '登录状态失效或无权访问，已停止轮询';
        finishGenTask(taskId, { status: 'error', message: msg });
        stop();
        onDone?.(false, msg);
        return;
      }
      failures += 1;
      if (failures >= 5) {
        const msg = '轮询任务连续失败，请稍后重试';
        finishGenTask(taskId, { status: 'error', message: msg });
        stop();
        onDone?.(false, msg);
        return;
      }
      const delay = failures === 1 ? 3500 : failures === 2 ? 7000 : 14000;
      schedule(delay);
    }
  };

  activePolls.set(jobId, setTimeout(tick, 0));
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
