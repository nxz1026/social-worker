<script setup lang="ts">
import { onMounted, ref, watch } from 'vue';
import { useRoute } from 'vue-router';
import { miscApi, type KbDocDetail, type KbDocItem } from '@/api/v7';
import { canWrite, toast } from '@/stores/session';

const CATEGORY_CHIPS = [
  { key: '', label: '全部' },
  { key: '政策法规', label: '政策法规' },
  { key: '机构范例', label: '机构范例' },
  { key: '操作规范', label: '操作规范' },
];
const UPLOAD_CATEGORIES = ['政策法规', '机构范例', '操作规范', '其他'];

const route = useRoute();
const q = ref(String(route.query.q || ''));
const category = ref('');
const docs = ref<KbDocItem[]>([]);
const total = ref(0);
const loading = ref(false);
const searching = ref(false);
const searchQuery = ref('');
const searchResults = ref<Array<Record<string, unknown>>>([]);

const detailOpen = ref(false);
const detailLoading = ref(false);
const detail = ref<KbDocDetail | null>(null);

const uploadOpen = ref(false);
const uploadFile = ref<File | null>(null);
const uploadCategory = ref('政策法规');
const uploading = ref(false);
const deletingToken = ref('');

async function loadDocs() {
  loading.value = true;
  try {
    const res = await miscApi.kbPublicDocs({ category: category.value, limit: 50 });
    docs.value = res.items || [];
    total.value = res.total ?? docs.value.length;
  } catch (err) {
    toast(err instanceof Error ? err.message : '加载资料列表失败', 'err');
  } finally {
    loading.value = false;
  }
}

async function search() {
  const keyword = q.value.trim();
  if (!keyword) {
    searchQuery.value = '';
    searchResults.value = [];
    await loadDocs();
    return;
  }
  searching.value = true;
  try {
    const res = await miscApi.kbSearch(keyword);
    const list = res.items || res.results || [];
    searchResults.value = list;
    searchQuery.value = keyword;
  } catch (err) {
    toast(err instanceof Error ? err.message : '检索失败', 'err');
  } finally {
    searching.value = false;
  }
}

function clearSearch() {
  q.value = '';
  searchQuery.value = '';
  searchResults.value = [];
}

async function openDoc(item: KbDocItem) {
  detailOpen.value = true;
  detailLoading.value = true;
  detail.value = null;
  try {
    detail.value = await miscApi.kbPublicDoc(item.token);
  } catch (err) {
    toast(err instanceof Error ? err.message : '加载文档正文失败', 'err');
    detailOpen.value = false;
  } finally {
    detailLoading.value = false;
  }
}

function openUpload() {
  uploadFile.value = null;
  uploadCategory.value = category.value || '政策法规';
  uploadOpen.value = true;
}

function onUploadPick(ev: Event) {
  const inp = ev.target as HTMLInputElement;
  uploadFile.value = inp.files?.[0] || null;
}

async function submitUpload() {
  if (!uploadFile.value) {
    toast('请先选择要上传的文档', 'warn');
    return;
  }
  if (uploading.value) return;
  uploading.value = true;
  try {
    await miscApi.kbPublicUpload(uploadFile.value, uploadCategory.value);
    toast('文档已上传并收入资料库', 'ok');
    uploadOpen.value = false;
    uploadFile.value = null;
    await loadDocs();
  } catch (err) {
    toast(err instanceof Error ? err.message : '上传失败', 'err');
  } finally {
    uploading.value = false;
  }
}

async function deleteDoc(item: KbDocItem) {
  if (!item.token) return;
  if (!window.confirm(`确定删除文档「${item.name || item.token}」？`)) return;
  deletingToken.value = item.token;
  try {
    await miscApi.kbPublicDelete(item.token);
    toast('文档已删除', 'ok');
    if (detail.value?.token === item.token) {
      detailOpen.value = false;
      detail.value = null;
    }
    await loadDocs();
  } catch (err) {
    toast(err instanceof Error ? err.message : '删除失败', 'err');
  } finally {
    deletingToken.value = '';
  }
}

function searchSnippet(r: Record<string, unknown>): string {
  return String(r.text || r.snippet || r.content || '暂无摘要');
}

watch(category, () => {
  void loadDocs();
});

watch(
  () => route.query.q,
  (nextQ) => {
    const val = String(nextQ || '');
    if (val !== q.value) {
      q.value = val;
      if (val.trim()) void search();
    }
  },
);

onMounted(() => {
  void loadDocs();
  if (q.value.trim()) void search();
});
</script>

<template>
  <div class="stack">
    <form class="card row" style="flex-wrap: wrap; gap: 8px;" @submit.prevent="search">
      <input v-model="q" style="flex: 1; min-width: 200px;" placeholder="检索政策法规、机构范例或操作规范…" />
      <button class="btn primary sm" type="submit" :disabled="searching">{{ searching ? '搜索中…' : '搜索' }}</button>
      <button v-if="searchQuery" class="btn sm" type="button" @click="clearSearch">清除搜索</button>
      <button v-if="canWrite" class="btn sm" type="button" @click="openUpload">+ 上传文档</button>
    </form>

    <div class="row" style="gap: 6px; flex-wrap: wrap;">
      <button
        v-for="c in CATEGORY_CHIPS"
        :key="c.key"
        type="button"
        class="chip-btn"
        :class="{ active: category === c.key }"
        @click="category = c.key"
      >
        {{ c.label }}
      </button>
    </div>

    <template v-if="searchQuery">
      <div class="row" style="justify-content: space-between;">
        <strong>检索结果：{{ searchQuery }}</strong>
        <span class="muted" style="font-size: 12px;">{{ searchResults.length }} 条</span>
      </div>
      <div class="stack">
        <div v-for="(r, i) in searchResults" :key="i" class="card">
          <div style="font-weight: 650; margin-bottom: 4px;">{{ r.title || r.source || `结果 #${i + 1}` }}</div>
          <div class="muted" style="white-space: pre-wrap;">{{ searchSnippet(r) }}</div>
        </div>
        <div v-if="!searchResults.length && !searching" class="card muted">没有找到匹配内容</div>
      </div>
    </template>

    <template v-else>
      <div class="row" style="justify-content: space-between;">
        <strong>统一机构资料中心</strong>
        <span class="muted" style="font-size: 12px;">共 {{ total }} 篇</span>
      </div>
      <div v-if="loading" class="card muted" style="text-align: center;">正在加载资料列表…</div>
      <div v-else class="stack">
        <div
          v-for="doc in docs"
          :key="doc.token"
          class="card stack"
          style="gap: 6px; cursor: pointer;"
          @click="openDoc(doc)"
        >
          <div class="row" style="justify-content: space-between; gap: 8px;">
            <div class="row" style="gap: 6px; min-width: 0; flex: 1;">
              <strong class="nav-ellipsis">{{ doc.name || doc.filename || doc.token }}</strong>
              <span class="badge brand">{{ doc.category || '未分类' }}</span>
              <span v-if="doc.source_kind" class="badge muted">{{ doc.source_kind }}</span>
            </div>
            <div class="row" style="gap: 6px; flex-shrink: 0;">
              <span class="muted" style="font-size: 11.5px;">{{ (doc.archived_at || '').slice(0, 10) }}</span>
              <button
                v-if="canWrite"
                class="btn ghost sm"
                type="button"
                style="color: var(--err);"
                :disabled="deletingToken === doc.token"
                @click.stop="deleteDoc(doc)"
              >
                {{ deletingToken === doc.token ? '删除中…' : '删除' }}
              </button>
            </div>
          </div>
          <div v-if="doc.summary" class="muted" style="font-size: 12.5px;">{{ doc.summary }}</div>
          <div v-if="doc.filename" class="muted mono" style="font-size: 11.5px;">{{ doc.filename }}</div>
        </div>
        <div v-if="!docs.length" class="card muted" style="text-align: center;">该分类下暂无资料</div>
      </div>
    </template>

    <!-- 文档正文弹窗 -->
    <div v-if="detailOpen" class="modal-mask" @click.self="detailOpen = false">
      <div class="modal-box" style="max-width: 760px;">
        <div class="card-head" style="margin: 0;">
          <h3 class="card-title">{{ detail?.name || '文档正文' }}</h3>
          <button class="btn ghost sm" type="button" @click="detailOpen = false">×</button>
        </div>
        <div v-if="detailLoading" class="muted" style="padding: 20px; text-align: center;">正在加载正文…</div>
        <template v-else-if="detail">
          <div class="row" style="gap: 6px; flex-wrap: wrap;">
            <span class="badge brand">{{ detail.category || '未分类' }}</span>
            <span v-if="detail.source_kind" class="badge muted">{{ detail.source_kind }}</span>
            <span v-if="detail.uploaded_by" class="muted" style="font-size: 12px;">上传：{{ detail.uploaded_by }}</span>
            <span v-if="detail.created_at" class="muted" style="font-size: 12px;">{{ String(detail.created_at).slice(0, 16).replace('T', ' ') }}</span>
          </div>
          <div
            style="white-space: pre-wrap; line-height: 1.7; font-size: 13px; max-height: 62vh; overflow-y: auto; padding: 10px; border-radius: 8px; background: var(--surface-2);"
          >{{ detail.body || '（正文为空）' }}</div>
        </template>
      </div>
    </div>

    <!-- 上传文档弹窗 -->
    <div v-if="uploadOpen" class="modal-mask" @click.self="uploadOpen = false">
      <div class="modal-box">
        <div class="card-head" style="margin: 0;">
          <h3 class="card-title">上传文档到资料中心</h3>
          <button class="btn ghost sm" type="button" @click="uploadOpen = false">×</button>
        </div>
        <label class="field">
          <span>分类</span>
          <select v-model="uploadCategory">
            <option v-for="c in UPLOAD_CATEGORIES" :key="c" :value="c">{{ c }}</option>
          </select>
        </label>
        <label class="field">
          <span>选择文件 *</span>
          <input type="file" accept=".md,.txt,.pdf,.doc,.docx,.xls,.xlsx,.ppt,.pptx,.csv,.png,.jpg,.jpeg,.webp" @change="onUploadPick" />
        </label>
        <div class="muted" style="font-size: 12px;">上传后将归入统一机构资料中心，供全机构检索与复用。</div>
        <div class="row" style="justify-content: flex-end;">
          <button class="btn" type="button" @click="uploadOpen = false">取消</button>
          <button class="btn primary" type="button" :disabled="uploading || !uploadFile" @click="submitUpload">
            {{ uploading ? '上传中…' : '上传' }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>
