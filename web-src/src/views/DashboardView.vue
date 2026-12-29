<script setup lang="ts">
import { computed, onMounted, ref } from 'vue';
import { v7Api, type ProjectSummary, type ServiceUnit } from '@/api/v7';
import { WF_LABELS } from '@/api/constants';
import { canReview, canWrite, session } from '@/stores/session';

const loading = ref(true);
const errMsg = ref('');
const summary = ref({
  project_count: 0,
  unit_count: 0,
  approved_count: 0,
  todo_count: 0,
  total_budget: 0,
  total_spent: 0,
});
const projects = ref<ProjectSummary[]>([]);
const todos = ref<Array<{ priority: string; kind: string; project_id: string; project_name: string; unit_id: string; title: string; detail: string }>>([]);
const recent = ref<ServiceUnit[]>([]);

const reviewTodos = computed(() => todos.value.filter((t) => t.kind === 'pending_review'));

function openNewProject() {
  session.openNewProjectTick += 1;
}

async function load() {
  loading.value = true;
  errMsg.value = '';
  try {
    const data = await v7Api.dashboard();
    summary.value = data.summary;
    projects.value = data.projects || [];
    todos.value = data.todos || [];
    recent.value = data.recent_units || [];
    session.projects = projects.value;
  } catch (err) {
    errMsg.value = err instanceof Error ? err.message : '加载首页失败';
  } finally {
    loading.value = false;
  }
}

onMounted(load);
</script>

<template>
  <div class="stack">
    <div v-if="errMsg" class="light-box red">{{ errMsg }}</div>

    <div class="grid-4">
      <div class="card">
        <div class="muted">在手项目</div>
        <div class="kpi-num">{{ summary.project_count }}</div>
      </div>
      <div class="card">
        <div class="muted">全部活动</div>
        <div class="kpi-num">{{ summary.unit_count }}</div>
        <div class="muted">已审通过 {{ summary.approved_count }}</div>
      </div>
      <div class="card">
        <div class="muted">待处理事项</div>
        <div class="kpi-num" :style="{ color: summary.todo_count ? 'var(--warn)' : 'var(--ok)' }">
          {{ summary.todo_count }}
        </div>
      </div>
      <div class="card">
        <div class="muted">预算总支出</div>
        <div class="kpi-num">¥{{ summary.total_spent.toFixed(0) }}</div>
        <div class="muted">总预算 ¥{{ summary.total_budget.toFixed(0) }}</div>
      </div>
    </div>

    <section v-if="canReview" class="card" style="border-color: rgba(47, 125, 109, 0.35); background: var(--brand-soft);">
      <div class="card-head">
        <h2 class="card-title">📝 待我审阅（{{ reviewTodos.length }}）</h2>
        <span class="badge brand">{{ session.user?.role === 'supervisor' ? '项目督导' : '管理员' }}审阅队列</span>
      </div>
      <div v-if="loading" class="muted">加载中…</div>
      <div v-else-if="!reviewTodos.length" class="muted">当前没有等待你审阅的稿件。</div>
      <div v-else class="stack" style="gap: 8px;">
        <div
          v-for="(t, idx) in reviewTodos"
          :key="`review-${idx}`"
          class="row"
          style="justify-content: space-between; padding: 8px 10px; border: 1px solid var(--border); border-radius: 9px; background: var(--surface);"
        >
          <div>
            <div class="row" style="gap: 6px;">
              <span class="badge warn">待审阅</span>
              <strong>{{ t.title }}</strong>
            </div>
            <div class="muted">{{ t.project_name }} · {{ t.detail || '已提交督导审阅' }}</div>
          </div>
          <router-link class="btn primary sm" :to="`/units/${encodeURIComponent(t.unit_id)}`">去审阅 →</router-link>
        </div>
      </div>
    </section>

    <section class="card">
      <div class="card-head">
        <h2 class="card-title">需要你立即处理</h2>
        <button class="btn ghost sm" type="button" @click="load">↻ 刷新</button>
      </div>
      <div v-if="loading" class="muted">加载中…</div>
      <div v-else-if="!todos.length" class="muted">暂无红灯、驳回或待确认收件箱事项，一切清爽！</div>
      <div v-else class="stack" style="gap: 8px;">
        <div
          v-for="(t, idx) in todos"
          :key="idx"
          class="row"
          style="justify-content: space-between; padding: 8px 10px; border: 1px solid var(--border); border-radius: 9px;"
        >
          <div>
            <div class="row" style="gap: 6px;">
              <span class="badge" :class="t.priority === 'high' ? 'err' : 'warn'">
                {{ t.priority === 'high' ? '紧急' : '待办' }}
              </span>
              <strong>{{ t.title }}</strong>
            </div>
            <div class="muted">{{ t.project_name }} · {{ t.detail }}</div>
          </div>
          <router-link
            class="btn sm"
            :to="t.unit_id ? `/units/${encodeURIComponent(t.unit_id)}` : `/projects/${encodeURIComponent(t.project_id)}`"
          >
            去处理 →
          </router-link>
        </div>
      </div>
    </section>

    <section class="stack" style="gap: 10px;">
      <h2 class="card-title">活跃项目</h2>
      <div v-if="!loading && projects.length === 0" class="card stack" style="gap: 10px; text-align: center; padding: 28px 18px; border-style: dashed;">
        <div style="font-size: 30px;">🌱</div>
        <h3 class="card-title" style="font-size: 16px;">还没有项目，从上传申报书开始</h3>
        <div class="muted" style="line-height: 1.7;">
          上传项目申报书（.docx / .pdf / .md），系统会自动解析项目信息、预算科目与量化指标，<br />
          并拆分出活动清单，马上就能开始排期与备料。
        </div>
        <div class="row" style="justify-content: center; margin-top: 4px;">
          <button v-if="canWrite" class="btn primary" type="button" @click="openNewProject">上传申报书新建项目</button>
          <span v-else class="muted">当前账号无新建项目权限，请联系管理员授予项目写权限。</span>
        </div>
      </div>
      <div v-else class="grid-cards">
        <div v-for="p in projects" :key="p.id" class="card stack" style="gap: 10px;">
          <div class="row" style="justify-content: space-between;">
            <div>
              <div style="font-weight: 700; font-size: 15px;">{{ p.short_name || p.name }}</div>
              <div class="muted">{{ p.suite_id }} 套系 · {{ p.period_start || '—' }} ~ {{ p.period_end || '—' }}</div>
            </div>
            <span v-if="p.red_count" class="badge err">红灯 {{ p.red_count }}</span>
            <span v-else-if="p.amber_count" class="badge warn">黄灯 {{ p.amber_count }}</span>
            <span v-else class="badge ok">健康</span>
          </div>

          <div>
            <div class="row" style="justify-content: space-between; font-size: 12px; margin-bottom: 4px;">
              <span>预算执行 {{ p.ledger?.budget_execution_rate ?? 0 }}%</span>
              <span>已支 ¥{{ (p.ledger?.total_spent ?? 0).toFixed(0) }} / ¥{{ (p.ledger?.total_budget ?? 0).toFixed(0) }}</span>
            </div>
            <div class="progress">
              <div :style="{ width: Math.min(100, p.ledger?.budget_execution_rate ?? 0) + '%' }"></div>
            </div>
          </div>

          <div class="row" style="justify-content: space-between;">
            <span class="muted">
              {{ p.unit_count || 0 }} 个活动 · 通过 {{ p.approved_count || 0 }}
              <template v-if="p.ledger?.days_until_end != null"> · 距结项 {{ p.ledger.days_until_end }} 天</template>
            </span>
            <router-link class="btn primary sm" :to="`/projects/${encodeURIComponent(p.id)}`">进入空间</router-link>
          </div>
        </div>
      </div>
    </section>

    <section v-if="recent.length" class="card">
      <h2 class="card-title" style="margin-bottom: 8px;">近期服务动态</h2>
      <table class="tbl">
        <thead>
          <tr><th>活动</th><th>编号</th><th>状态</th><th>操作</th></tr>
        </thead>
        <tbody>
          <tr v-for="u in recent" :key="u.id">
            <td><strong>{{ u.title }}</strong> <span class="muted">{{ (u as any).project_name }}</span></td>
            <td class="mono">{{ u.code || '—' }}</td>
            <td>
              <span class="badge" :class="WF_LABELS[u.workflow_stage]?.tone || 'muted'">
                {{ WF_LABELS[u.workflow_stage]?.text || u.workflow_stage }}
              </span>
            </td>
            <td><router-link class="btn sm" :to="`/units/${encodeURIComponent(u.id)}`">打开</router-link></td>
          </tr>
        </tbody>
      </table>
    </section>
  </div>
</template>
