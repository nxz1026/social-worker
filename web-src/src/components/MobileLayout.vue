<script setup lang="ts">
import { useRoute } from 'vue-router';
import { session, toggleTheme } from '@/stores/session';

const route = useRoute();
</script>

<template>
  <div class="mobile-shell">
    <header class="mobile-top">
      <div class="row" style="gap: 6px;">
        <span class="brand-mark" style="width: 24px; height: 24px; font-size: 12px; border-radius: 6px;">社</span>
        <strong>{{ route.meta.title || '外勤工作台' }}</strong>
      </div>
      <div class="row" style="gap: 4px;">
        <button class="btn ghost sm" type="button" @click="toggleTheme">
          {{ session.theme === 'dark' ? '☀️' : '🌙' }}
        </button>
        <router-link class="btn ghost sm" to="/dashboard">桌面版</router-link>
      </div>
    </header>

    <main class="mobile-body">
      <router-view />
    </main>

    <nav class="mobile-tabs">
      <router-link class="mobile-tab" :class="{ active: route.path.startsWith('/m/field') || route.path.startsWith('/m/units') }" to="/m/field">
        <span class="mobile-tab-ico">📷</span><span>现场采</span>
      </router-link>
      <router-link class="mobile-tab" :class="{ active: route.path.startsWith('/m/copilot') }" to="/m/copilot">
        <span class="mobile-tab-ico">✦</span><span>AI 副驾</span>
      </router-link>
      <router-link class="mobile-tab" :class="{ active: route.path.startsWith('/m/people') }" to="/m/people">
        <span class="mobile-tab-ico">👥</span><span>查居民</span>
      </router-link>
      <router-link class="mobile-tab" :class="{ active: route.path.startsWith('/m/todos') }" to="/m/todos">
        <span class="mobile-tab-ico">✅</span><span>待办审阅</span>
      </router-link>
    </nav>

    <div class="toasts">
      <div v-for="t in session.toasts" :key="t.id" class="toast" :class="t.kind">{{ t.message }}</div>
    </div>
  </div>
</template>
