<script setup lang="ts">
import { ref } from 'vue';
import { apiDownloadUrl } from '@/api/http';
import { toast } from '@/stores/session';
import { clearFinishedTasks, genTasks, markAllTasksRead, runningTaskCount, unreadTaskCount } from '@/stores/tasks';

const showTasks = ref(false);
function toggleTasks() {
  showTasks.value = !showTasks.value;
  if (showTasks.value) markAllTasksRead();
}
function fmtTaskTime(iso?: string) {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  return d.toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false, month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' });
}
const downloadedTaskIds = ref<Record<string, boolean>>({});
async function downloadTaskFile(taskId: string, url?: string, name?: string) {
  if (!url) return;
  try {
    // 去掉 /sw-api/api 前缀以复用 apiDownloadUrl（自动携带 x-token）
    const rel = url.startsWith('/sw-api/api') ? url.slice('/sw-api/api'.length) : url;
    await apiDownloadUrl(rel, name || 'download');
    downloadedTaskIds.value = { ...downloadedTaskIds.value, [taskId]: true };
    toast(`已下载：${name || '文件'}（默认保存至系统 Downloads 文件夹）`, 'ok');
    setTimeout(() => {
      const next = { ...downloadedTaskIds.value };
      delete next[taskId];
      downloadedTaskIds.value = next;
    }, 4000);
  } catch (err) {
    toast(err instanceof Error ? err.message : '下载失败，请稍后重试', 'err');
  }
}

function openDownloadsFolder() {
  const host = (window as unknown as { SW_HOST?: { revealInExplorer?: (opts: { path?: string; openFile?: boolean }) => Promise<unknown> } }).SW_HOST;
  if (typeof host?.revealInExplorer === 'function') {
    void host.revealInExplorer({ path: 'downloads', openFile: false }).catch(() => {
      toast('打开文件夹失败，请按 Ctrl + J 查看下载记录', 'warn');
    });
    return;
  }
  toast('浏览器安全限制无法直接拉起资源管理器，请按 Ctrl + J 打开下载目录', 'warn');
}
</script>

<template>
  <div style="position: relative;">
    <button
      class="btn sm"
      :class="{ primary: runningTaskCount > 0 }"
      type="button"
      title="生成任务中心（PPT / 文档生成状态与下载）"
      @click="toggleTasks"
    >
      {{ runningTaskCount > 0 ? `⏳ 生成中 (${runningTaskCount})` : '🔔 任务' }}
      <span v-if="unreadTaskCount > 0" class="badge warn" style="margin-left: 4px; padding: 0 5px; font-size: 10px;">
        {{ unreadTaskCount }}
      </span>
    </button>
    <div
      v-if="showTasks"
      style="position: absolute; top: 38px; right: 0; width: 340px; max-height: 420px; overflow-y: auto; background: var(--surface); border: 1px solid var(--border); border-radius: 10px; box-shadow: 0 8px 28px rgba(0,0,0,.12); padding: 10px; z-index: 60;"
      class="stack"
    >
      <div class="row" style="justify-content: space-between;">
        <strong style="font-size: 13px;">生成任务中心</strong>
        <div class="row" style="gap: 4px;">
          <button class="btn ghost sm" type="button" @click="clearFinishedTasks">清空已完成</button>
          <button class="btn ghost sm" type="button" @click="showTasks = false">×</button>
        </div>
      </div>
      <div v-if="!genTasks.length" class="muted" style="font-size: 12px; padding: 12px 0; text-align: center;">
        暂无生成任务记录
      </div>
      <div
        v-for="t in genTasks"
        :key="t.id"
        style="padding: 8px; border: 1px solid var(--border); border-radius: 8px; background: var(--bg); font-size: 12px;"
        class="stack"
      >
        <div class="row" style="justify-content: space-between; gap: 6px;">
          <strong style="word-break: break-all;">{{ t.title }}</strong>
          <span
            class="badge"
            :class="t.status === 'done' ? 'ok' : (t.status === 'error' ? 'warn' : 'brand')"
          >
            {{ t.status === 'done' ? '已完成' : (t.status === 'error' ? '失败' : '生成中') }}
          </span>
        </div>
        <div class="muted">{{ t.message }}</div>
        <div class="row" style="justify-content: space-between; align-items: center;">
          <span class="muted mono" style="font-size: 11px;">{{ fmtTaskTime(t.finishedAt || t.startedAt) }} BJT</span>
          <div class="row" style="gap: 4px;">
            <button
              v-if="t.status === 'done' && t.downloadUrl"
              class="btn sm"
              :class="downloadedTaskIds[t.id] ? '' : 'primary'"
              type="button"
              style="padding: 2px 8px; font-size: 11px;"
              @click="downloadTaskFile(t.id, t.downloadUrl, t.filename)"
            >
              {{ downloadedTaskIds[t.id] ? '已触发下载 ✓' : '下载' }}
            </button>
            <button
              v-if="t.status === 'done' && t.downloadUrl"
              class="btn ghost sm"
              type="button"
              style="padding: 2px 6px; font-size: 11px;"
              title="打开下载所在文件夹"
              @click="openDownloadsFolder"
            >
              打开文件夹
            </button>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>