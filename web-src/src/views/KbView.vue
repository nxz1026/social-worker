<script setup lang="ts">
import { onMounted, ref, watch } from 'vue';
import { useRoute } from 'vue-router';
import { miscApi } from '@/api/v7';
import { toast } from '@/stores/session';

const route = useRoute();
const q = ref(String(route.query.q || ''));
const loading = ref(false);
const results = ref<Array<Record<string, unknown>>>([]);

async function search() {
  if (!q.value.trim()) return;
  loading.value = true;
  try {
    const res = await miscApi.kbSearch(q.value.trim());
    results.value = res.items || res.results || [];
  } catch (err) {
    toast(err instanceof Error ? err.message : '检索失败', 'err');
  } finally {
    loading.value = false;
  }
}

watch(
  () => route.query.q,
  (nextQ) => {
    const val = String(nextQ || '');
    if (val !== q.value) {
      q.value = val;
      if (val.trim()) search();
    }
  },
);
onMounted(() => {
  if (q.value) search();
});
</script>

<template>
  <div class="stack">
    <form class="card row" @submit.prevent="search">
      <input v-model="q" style="flex: 1;" placeholder="检索政策法规、社区治理案例或项目资料…" />
      <button class="btn primary sm" type="submit" :disabled="loading">{{ loading ? '检索中…' : '语义检索' }}</button>
    </form>

    <div class="stack">
      <div v-for="(r, i) in results" :key="i" class="card">
        <div style="font-weight: 650; margin-bottom: 4px;">{{ r.title || r.source || `结果 #${i + 1}` }}</div>
        <div class="muted" style="white-space: pre-wrap;">{{ r.snippet || r.content || r.text || JSON.stringify(r) }}</div>
      </div>
      <div v-if="!results.length && !loading" class="card muted">输入关键词后点击检索（基于 pgvector 语义检索）</div>
    </div>
  </div>
</template>
