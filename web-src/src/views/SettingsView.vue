<script setup lang="ts">
import { hasSwHost, swHostVersion } from '@/api/swHost';
import { session, toggleTheme } from '@/stores/session';
</script>

<template>
  <div class="stack">
    <div class="card stack" style="gap: 8px;">
      <h2 class="card-title" style="margin: 0;">账号与工作台偏好</h2>
      <div class="row"><span class="muted">当前账号：</span><strong>{{ session.user?.username }}</strong><span class="badge brand">{{ session.user?.role }}</span></div>
      <div class="row"><span class="muted">运行宿主：</span><strong>{{ hasSwHost() ? `Windows 桌面客户端${swHostVersion() ? ` v${swHostVersion()}` : ''} (${session.user ? 'SW_HOST 已就绪' : ''})` : '浏览器 / 飞书 WebView' }}</strong></div>
      <div class="row">
        <span class="muted">界面主题：</span>
        <button class="btn sm" type="button" @click="toggleTheme">切换为{{ session.theme === 'dark' ? '亮色' : '暗色' }}</button>
        <router-link class="btn sm" to="/m/field">体验飞书移动外勤视图</router-link>
      </div>
    </div>
  </div>
</template>
