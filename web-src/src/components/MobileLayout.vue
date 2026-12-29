<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { authApi, v7Api } from '@/api/v7';
import { clearSession, session, themeIcon, themeLabel, toggleTheme, toast } from '@/stores/session';
import {
  flushOfflineDrafts,
  mobileOfflineCount,
  refreshOfflineCount,
  setOfflineOwnerUserId,
  type MobileOfflineDraft,
} from '@/utils/mobileOfflineQueue';

const route = useRoute();
const router = useRouter();
const menuOpen = ref(false);
const baseUrl = import.meta.env.BASE_URL || '/app/';
const brandHeart = `${baseUrl}mascot/brand-heart.png`;

const userBadge = computed(() => {
  const name = session.user?.username || '我';
  return name.slice(0, 1).toUpperCase();
});

const roleText = computed(() => {
  const r = session.user?.role || '';
  if (r === 'admin') return '管理员';
  if (r === 'supervisor') return '项目督导';
  if (r === 'editor') return '社工';
  return '只读';
});

let autoFlushing = false;

async function uploadOfflineDraft(d: MobileOfflineDraft): Promise<void> {
  if (d.kind === 'file') {
    if (!d.blob) throw new Error('离线文件数据已丢失，请重新拍摄上传');
    const f = new File([d.blob], d.fileName || 'offline.jpg', { type: d.fileType || 'image/jpeg' });
    await v7Api.uploadInbox(d.unitId, [f], '', true);
  } else if (d.kind === 'note' && d.rawText) {
    await v7Api.uploadInbox(d.unitId, [], d.rawText, true);
  }
}

async function onOnline() {
  const uid = session.user?.id ?? null;
  if (!uid) return;
  const cnt = await refreshOfflineCount(uid);
  if (cnt <= 0) {
    toast('网络已恢复', 'info');
    return;
  }
  if (autoFlushing) return;
  autoFlushing = true;
  try {
    const res = await flushOfflineDrafts(uploadOfflineDraft, uid);
    await refreshOfflineCount(uid);
    toast(
      `网络已恢复，已自动续传 ${res.sent} 项${res.failed ? `，失败 ${res.failed} 项` : ''}`,
      res.failed ? 'warn' : 'ok',
    );
  } catch (err) {
    toast(err instanceof Error ? err.message : '离线材料自动续传失败', 'warn');
  } finally {
    autoFlushing = false;
  }
}

async function doLogout() {
  menuOpen.value = false;
  await authApi.logout();
  clearSession('');
  router.replace('/login');
}

function goOfflineQueue() {
  menuOpen.value = false;
  router.push('/m/field');
}

function goDesktop() {
  menuOpen.value = false;
  router.push('/dashboard');
}

watch(
  () => session.user?.id,
  (uid) => {
    setOfflineOwnerUserId(uid ?? null);
    void refreshOfflineCount(uid ?? null);
  },
  { immediate: true },
);

onMounted(() => {
  void refreshOfflineCount(session.user?.id ?? null);
  window.addEventListener('online', onOnline);
});

onUnmounted(() => {
  window.removeEventListener('online', onOnline);
});
</script>

<template>
  <div class="mobile-shell">
    <header class="mobile-top">
      <div class="row" style="gap: 8px; min-width: 0;">
        <img :src="brandHeart" class="mobile-top-logo" alt="社工工作台" />
        <strong class="nav-ellipsis">{{ route.meta.title || '现场采集' }}</strong>
      </div>
      <div class="row" style="gap: 6px; flex-shrink: 0;">
        <button
          class="btn ghost sm"
          type="button"
          :title="`当前主题：${themeLabel()}（点击切换）`"
          @click="toggleTheme"
        >
          {{ themeIcon() }}
        </button>
        <button
          class="btn sm"
          type="button"
          style="min-width: 34px; padding: 4px 10px; border-radius: 999px;"
          @click="menuOpen = !menuOpen"
        >
          {{ userBadge }} · 我的
        </button>
      </div>

      <div v-if="menuOpen" class="mobile-menu-backdrop" @click="menuOpen = false" />
      <div v-if="menuOpen" class="mobile-menu-pop">
        <div class="mobile-menu-head">
          <strong>{{ session.user?.username || '未登录' }}</strong>
          <span class="muted" style="font-size: 12px;">{{ roleText }} · 室外采集器</span>
        </div>
        <button class="more-menu-item" type="button" @click="goOfflineQueue">
          <span>📤 离线待传队列</span>
          <span v-if="mobileOfflineCount > 0" class="badge warn" style="margin-left: auto;">{{ mobileOfflineCount }}</span>
        </button>
        <button class="more-menu-item" type="button" @click="goDesktop">
          <span>🖥 切换到桌面工作台</span>
        </button>
        <button class="more-menu-item danger" type="button" @click="doLogout">
          <span>退出登录</span>
        </button>
      </div>
    </header>

    <main class="mobile-body">
      <router-view />
    </main>

    <nav class="mobile-tabs">
      <router-link
        class="mobile-tab"
        :class="{ active: route.path.startsWith('/m/field') || route.path.startsWith('/m/units') }"
        to="/m/field"
      >
        <span class="mobile-tab-ico">
          📷
          <span v-if="mobileOfflineCount > 0" class="mobile-tab-badge">{{ mobileOfflineCount > 99 ? '99+' : mobileOfflineCount }}</span>
        </span>
        <span>现场采</span>
      </router-link>
      <router-link class="mobile-tab" :class="{ active: route.path.startsWith('/m/todos') }" to="/m/todos">
        <span class="mobile-tab-ico">📋</span>
        <span>活动待办</span>
      </router-link>
      <router-link class="mobile-tab" :class="{ active: route.path.startsWith('/m/people') }" to="/m/people">
        <span class="mobile-tab-ico">👥</span>
        <span>居民走访</span>
      </router-link>
    </nav>

    <div class="toasts">
      <div v-for="t in session.toasts" :key="t.id" class="toast" :class="t.kind">{{ t.message }}</div>
    </div>
  </div>
</template>
