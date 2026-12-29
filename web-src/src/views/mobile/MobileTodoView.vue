<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue';
import { fetchAuthenticatedPreviewUrl, revokePreviewUrl } from '@/api/blobPreview';
import { v7Api, type UnitWorkspace } from '@/api/v7';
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

const reviewOpen = ref(false);
const reviewLoading = ref(false);
const reviewBusy = ref(false);
const reviewUnitId = ref('');
const reviewTitle = ref('');
const reviewData = ref<UnitWorkspace | null>(null);
const reviewComment = ref('');
const reviewError = ref('');
const reviewPreviewUrls = ref<Record<string, string>>({});

const reviewPhotos = computed(() =>
  (reviewData.value?.assets || []).filter((a) => a.media_kind === 'photo'),
);
const reviewActualCount = computed(() => {
  const factsCount = reviewData.value?.facts?.actual_count;
  if (factsCount !== null && factsCount !== undefined) return factsCount;
  return (reviewData.value?.participants || []).filter((p) => p.attended).length;
});
const reviewRedCount = computed(() => reviewData.value?.audit?.red_lights?.length || 0);
const reviewAmberCount = computed(() => reviewData.value?.audit?.amber_lights?.length || 0);

function revokeReviewUrls() {
  for (const id of Object.keys(reviewPreviewUrls.value)) {
    revokePreviewUrl(id);
  }
  reviewPreviewUrls.value = {};
}

async function openReview(unitId: string) {
  if (!unitId) return;
  revokeReviewUrls();
  reviewOpen.value = true;
  reviewLoading.value = true;
  reviewError.value = '';
  reviewUnitId.value = unitId;
  reviewTitle.value = '';
  reviewData.value = null;
  reviewComment.value = '';
  try {
    const ws = await v7Api.getUnit(unitId);
    reviewData.value = ws;
    reviewTitle.value = ws.unit.title;
    const photos = (ws.assets || []).filter((a) => a.media_kind === 'photo');
    await Promise.all(
      photos.map(async (a) => {
        try {
          const url = await fetchAuthenticatedPreviewUrl(a.id);
          reviewPreviewUrls.value = { ...reviewPreviewUrls.value, [a.id]: url };
        } catch {
          /* ignore single preview error */
        }
      }),
    );
  } catch (err) {
    reviewError.value = err instanceof Error ? err.message : '加载审阅速览失败';
  } finally {
    reviewLoading.value = false;
  }
}

function closeReview() {
  reviewOpen.value = false;
  revokeReviewUrls();
  reviewData.value = null;
  reviewError.value = '';
  reviewBusy.value = false;
}

async function submitReview(action: 'approve' | 'reject') {
  if (!reviewUnitId.value || reviewBusy.value) return;
  reviewBusy.value = true;
  try {
    const comment = reviewComment.value.trim() || (action === 'approve' ? '移动端审阅通过' : '移动端审阅退回修改');
    await v7Api.workflow(reviewUnitId.value, action, comment);
    toast(action === 'approve' ? '已通过' : '已退回修改', 'ok');
    closeReview();
    await load();
  } catch (err) {
    toast(err instanceof Error ? err.message : '审批失败', 'err');
  } finally {
    reviewBusy.value = false;
  }
}

onMounted(load);
onUnmounted(() => {
  revokeReviewUrls();
});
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
          @click="openReview(t.unit_id)"
        >
          审阅速览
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

    <!-- 移动审阅速览卡 -->
    <div v-if="reviewOpen" class="modal-mask" @click.self="closeReview">
      <div class="modal-box" style="max-width: 560px;">
        <div class="card-head" style="margin: 0;">
          <h3 class="card-title">移动审阅速览卡</h3>
          <button class="btn ghost sm" type="button" @click="closeReview">×</button>
        </div>
        <div v-if="reviewLoading" class="muted" style="padding: 20px; text-align: center;">正在加载活动速览…</div>
        <div v-else-if="reviewError" class="light-box red">{{ reviewError }}</div>
        <template v-else-if="reviewData">
          <div>
            <strong>{{ reviewTitle || reviewData.unit.title }}</strong>
            <div class="muted" style="font-size: 12px;">{{ reviewData.project?.short_name || reviewData.project?.name }}</div>
          </div>
          <div class="row" style="gap: 8px;">
            <div class="card" style="flex: 1; text-align: center; padding: 10px 6px;">
              <div style="font-size: 18px; font-weight: 600;">{{ reviewActualCount }}</div>
              <div class="muted" style="font-size: 12px;">实到人数</div>
            </div>
            <div class="card" style="flex: 1; text-align: center; padding: 10px 6px;">
              <div style="font-size: 18px; font-weight: 600; color: var(--err);">{{ reviewRedCount }}</div>
              <div class="muted" style="font-size: 12px;">红灯</div>
            </div>
            <div class="card" style="flex: 1; text-align: center; padding: 10px 6px;">
              <div style="font-size: 18px; font-weight: 600; color: var(--warn);">{{ reviewAmberCount }}</div>
              <div class="muted" style="font-size: 12px;">黄灯</div>
            </div>
          </div>
          <div v-if="reviewPhotos.length" class="stack" style="gap: 6px;">
            <div class="muted" style="font-size: 12px; font-weight: 600;">现场照（{{ reviewPhotos.length }}）</div>
            <div style="display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 6px;">
              <img
                v-for="ph in reviewPhotos.slice(0, 9)"
                :key="ph.id"
                :src="reviewPreviewUrls[ph.id] || ''"
                :alt="ph.orig_filename"
                style="width: 100%; aspect-ratio: 1; object-fit: cover; border-radius: 8px; border: 1px solid var(--border); background: var(--surface-2);"
              />
            </div>
          </div>
          <div v-else class="muted" style="font-size: 12px;">暂无现场照片</div>
          <label class="field">
            <span>批注（可选）</span>
            <textarea v-model="reviewComment" rows="3" placeholder="填写通过说明或退回修改意见…" />
          </label>
          <div class="row" style="justify-content: flex-end;">
            <button class="btn danger sm" type="button" :disabled="reviewBusy" @click="submitReview('reject')">
              退回修改
            </button>
            <button class="btn primary sm" type="button" :disabled="reviewBusy" @click="submitReview('approve')">
              {{ reviewBusy ? '处理中…' : '通过' }}
            </button>
          </div>
        </template>
      </div>
    </div>
  </div>
</template>