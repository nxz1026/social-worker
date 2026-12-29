<script setup lang="ts">
import { onMounted, ref } from 'vue';
import { v7Api } from '@/api/v7';
import { canReview, toast } from '@/stores/session';

interface TodoItem {
  priority: string;
  kind: string;
  project_id: string;
  project_name: string;
  unit_id: string;
  title: string;
  detail: string;
}

interface ServiceUnit {
  id: string;
  seq_no: number;
  title: string;
  occurred_date?: string;
}

const todos = ref<TodoItem[]>([]);
const recentUnits = ref<ServiceUnit[]>([]);
const summary = ref<{ project_count: number; unit_count: number; approved_count: number; todo_count: number }>({
  project_count: 0,
  unit_count: 0,
  approved_count: 0,
  todo_count: 0,
});
const loading = ref(false);

async function load() {
  loading.value = true;
  try {
    const res = await v7Api.dashboard();
    todos.value = res.todos || [];
    recentUnits.value = res.recent_units || [];
    if (res.summary) {
      summary.value = {
        project_count: res.summary.project_count || 0,
        unit_count: res.summary.unit_count || 0,
        approved_count: res.summary.approved_count || 0,
        todo_count: res.summary.todo_count || 0,
      };
    }
  } catch (err) {
    toast(err instanceof Error ? err.message : '加载失败', 'err');
  } finally {
    loading.value = false;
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
    <!-- 紧凑统计栏 -->
    <div class="row" style="gap: 8px;">
      <div class="card" style="flex: 1; text-align: center; padding: 10px 6px;">
        <div style="font-size: 18px; font-weight: 600;">{{ summary.project_count }}</div>
        <div class="muted" style="font-size: 12px;">项目数</div>
      </div>
      <div class="card" style="flex: 1; text-align: center; padding: 10px 6px;">
        <div style="font-size: 18px; font-weight: 600;">{{ summary.unit_count }}</div>
        <div class="muted" style="font-size: 12px;">活动数</div>
      </div>
      <div class="card" style="flex: 1; text-align: center; padding: 10px 6px;">
        <div style="font-size: 18px; font-weight: 600; color: var(--brand);">{{ summary.todo_count }}</div>
        <div class="muted" style="font-size: 12px;">待办数</div>
      </div>
      <button class="btn sm" style="align-self: flex-start;" :disabled="loading" @click="load">
        {{ loading ? '刷新中…' : '刷新' }}
      </button>
    </div>

    <!-- 待办列表 -->
    <div v-for="(t, i) in todos" :key="i" class="card stack" style="gap: 8px;">
      <div class="row" style="justify-content: space-between;">
        <strong>{{ t.title }}</strong>
        <span class="badge" :class="t.priority === 'high' ? 'err' : 'warn'">
          {{ t.priority === 'high' ? '紧急' : '待办' }}
        </span>
      </div>
      <div class="muted">{{ t.project_name }} · {{ t.detail }}</div>
      <div class="row">
        <router-link v-if="t.unit_id" class="btn primary sm" :to="`/m/units/${encodeURIComponent(t.unit_id)}`">
          📷 去现场采
        </router-link>
        <button
          v-if="canReview && t.kind === 'pending_review' && t.unit_id"
          class="btn sm"
          type="button"
          @click="quickApprove(t.unit_id)"
        >
          一键通过
        </button>
      </div>
    </div>

    <div v-if="!todos.length && !loading" class="card muted" style="text-align: center;">
      暂无待办与待审事项
    </div>

    <!-- 近期活动 · 快捷采集 -->
    <div v-if="recentUnits.length" class="stack" style="gap: 8px; margin-top: 4px;">
      <div style="font-size: 13px; font-weight: 600;">近期活动 · 快捷采集</div>
      <div
        v-for="u in recentUnits"
        :key="u.id"
        class="card row"
        style="gap: 8px; cursor: pointer;"
        @click="$router.push(`/m/units/${encodeURIComponent(u.id)}`)"
      >
        <span class="badge">{{ u.seq_no }}</span>
        <div style="flex: 1; min-width: 0;">
          <div style="overflow: hidden; text-overflow: ellipsis; white-space: nowrap;">{{ u.title }}</div>
          <div v-if="u.occurred_date" class="muted" style="font-size: 12px;">{{ u.occurred_date }}</div>
        </div>
      </div>
    </div>
  </div>
</template>