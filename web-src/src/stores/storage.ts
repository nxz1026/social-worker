export const STORAGE_KEYS = {
  TOKEN: 'sw_token',
  THEME: 'sw_theme',
  TASKS: 'sw_gen_tasks_v1',
} as const;

export function projectLocalDirKey(projectId: string): string {
  return `sw_project_local_dir:${projectId}`;
}

export function getStored(key: string): string {
  try {
    return localStorage.getItem(key) || '';
  } catch {
    return '';
  }
}

export function setStored(key: string, val: string): void {
  try {
    if (val) localStorage.setItem(key, val);
    else localStorage.removeItem(key);
  } catch {
    /* ignore */
  }
}

export function removeStored(key: string): void {
  try {
    localStorage.removeItem(key);
  } catch {
    /* ignore */
  }
}