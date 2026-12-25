<script setup lang="ts">
import { onMounted, ref } from 'vue';
import { v7Api } from '@/api/v7';
import { isAdmin, toast } from '@/stores/session';

const todos = ref<Array<{ priority: string; kind: string; project_id: string; project_name: string; unit_id: string; title: string; detail: string }>>([]);

async function load() {
  try {
    const res = await v7Api.dashboard();
    todos.value = res.todos || [];
  } catch {
    /* ignore */
  }
}

async function quickApprove(unitId: string) {
  try {
    await v7Api.workflow(unitId, 'approve', '移动端审阅通过');
    toast('已通过', 'ok');
    await load();
  } catch (err) {
    toast(err instanceof Error ? err.message : '审批失败', 'err');
  }
}

onMounted(load);
</script>

<template>
  <div class="stack">
    <div v-for="(t, i) in todos" :key="i" class="card stack" style="gap: 8px;">
      <div class="row" style="justify-content: space-between;">
        <strong>{{ t.title }}</strong>
        <span class="badge" :class="t.priority === 'high' ? 'err' : 'warn'">{{ t.priority === 'high' ? '紧急' : '待办' }}</span>
      </div>
      <div class="muted">{{ t.project_name }} · {{ t.detail }}</div>
      <div class="row">
        <router-link v-if="t.unit_id" class="btn sm" :to="`/m/units/${encodeURIComponent(t.unit_id)}`">去现场补料</router-link>
        <router-link v-if="t.unit_id" class="btn sm" :to="`/units/${encodeURIComponent(t.unit_id)}`">看工作台</router-link>
        <button v-if="isAdmin && t.kind === 'pending_review' && t.unit_id" class="btn primary sm" type="button" @click="quickApprove(t.unit_id)">
          一键通过
        </button>
      </div>
    </div>
    <div v-if="!todos.length" class="card muted" style="text-align: center;">暂无待办与待审事项</div>
  </div>
</template>
