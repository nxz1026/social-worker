<script setup lang="ts">
import { onMounted, ref } from 'vue';
import { miscApi } from '@/api/v7';

const tab = ref<'users' | 'audit'>('users');
const users = ref<Array<Record<string, unknown>>>([]);
const audits = ref<Array<Record<string, unknown>>>([]);

onMounted(async () => {
  try {
    const [u, a] = await Promise.all([miscApi.adminUsers(), miscApi.adminAudit()]);
    users.value = u.items || u.users || [];
    audits.value = a.items || [];
  } catch {
    /* ignore */
  }
});
</script>

<template>
  <div class="stack">
    <div class="card">
      <div class="tabs" style="margin: 0;">
        <button class="tab-btn" :class="{ active: tab === 'users' }" type="button" @click="tab = 'users'">用户与权限 ({{ users.length }})</button>
        <button class="tab-btn" :class="{ active: tab === 'audit' }" type="button" @click="tab = 'audit'">审计日志 ({{ audits.length }})</button>
      </div>
    </div>

    <div v-if="tab === 'users'" class="card" style="padding: 0; overflow: hidden;">
      <table class="tbl">
        <thead><tr><th>ID</th><th>用户名</th><th>角色</th><th>状态</th></tr></thead>
        <tbody>
          <tr v-for="u in users" :key="String(u.id)">
            <td>{{ u.id }}</td>
            <td><strong>{{ u.username }}</strong></td>
            <td><span class="badge brand">{{ u.role }}</span></td>
            <td><span class="badge" :class="u.enabled !== false ? 'ok' : 'err'">{{ u.enabled !== false ? '启用' : '禁用' }}</span></td>
          </tr>
        </tbody>
      </table>
    </div>

    <div v-else class="card" style="padding: 0; overflow: hidden;">
      <table class="tbl">
        <thead><tr><th>时间</th><th>动作</th><th>项目</th><th>目标</th></tr></thead>
        <tbody>
          <tr v-for="(a, i) in audits" :key="i">
            <td class="muted">{{ String(a.ts || a.created_at || '').slice(0, 19).replace('T', ' ') }}</td>
            <td>{{ a.action }}</td>
            <td>{{ a.project || '—' }}</td>
            <td class="mono">{{ a.target || '—' }}</td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>
</template>
