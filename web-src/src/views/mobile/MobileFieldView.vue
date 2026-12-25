<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue';
import { useRoute } from 'vue-router';
import { v7Api, type AssetItem, type ServiceUnit } from '@/api/v7';
import { refreshProjects, session, toast } from '@/stores/session';

const CTX_KEY = 'sw_mobile_ctx_v7';
const FOUR_HOURS_MS = 4 * 3600 * 1000;

const route = useRoute();
const selectedProjectId = ref('');
const selectedUnitId = ref('');
const units = ref<ServiceUnit[]>([]);
const staleContext = ref(false);
const noteText = ref('');
const uploading = ref(false);
const recording = ref(false);
const lastUploadedAssets = ref<AssetItem[]>([]);
const expenseTags = ref<string[]>([]);
const fileInput = ref<HTMLInputElement | null>(null);
let mediaRecorder: MediaRecorder | null = null;
let audioChunks: Blob[] = [];

const currentUnit = computed(() => units.value.find((u) => u.id === selectedUnitId.value) || null);

function saveCtx() {
  try {
    localStorage.setItem(CTX_KEY, JSON.stringify({
      projectId: selectedProjectId.value,
      unitId: selectedUnitId.value,
      ts: Date.now(),
    }));
    staleContext.value = false;
  } catch {
    /* ignore */
  }
}

async function loadUnits(pid: string) {
  if (!pid) {
    units.value = [];
    return;
  }
  try {
    const res = await v7Api.getProject(pid);
    units.value = res.units || [];
    if (!selectedUnitId.value && units.value.length) {
      selectedUnitId.value = units.value[0].id;
    }
    if (selectedUnitId.value) await loadUnitMeta(selectedUnitId.value);
  } catch {
    /* ignore */
  }
}

async function loadUnitMeta(uid: string) {
  if (!uid) return;
  try {
    const ws = await v7Api.getUnit(uid);
    expenseTags.value = (ws.expenses || [])
      .filter((e) => !e.is_consumable && e.item_name)
      .map((e) => e.item_name);
    session.activeUnitId = uid;
  } catch {
    /* ignore */
  }
}

async function onPickPhotos(ev: Event) {
  const input = ev.target as HTMLInputElement;
  if (!input.files?.length || !selectedUnitId.value) return;
  uploading.value = true;
  try {
    const res = await v7Api.uploadInbox(selectedUnitId.value, Array.from(input.files), '', true);
    const ws = await v7Api.getUnit(selectedUnitId.value);
    const newAids = new Set(res.items.map((it) => it.asset_id).filter(Boolean));
    lastUploadedAssets.value = (ws.assets || []).filter((a) => newAids.has(a.id) && a.media_kind === 'photo');
    toast(`已上传并智能分拣 ${res.items.length} 项`, 'ok');
    saveCtx();
  } catch (err) {
    toast(err instanceof Error ? err.message : '上传失败', 'err');
  } finally {
    uploading.value = false;
    input.value = '';
  }
}

async function toggleTag(asset: AssetItem, tag: string) {
  const cur = new Set(asset.extracted_meta?.matched_items || []);
  if (cur.has(tag)) cur.delete(tag);
  else cur.add(tag);
  try {
    const upd = await v7Api.updateAssetTags(asset.id, Array.from(cur));
    asset.extracted_meta = upd.extracted_meta;
    toast('已更新物资标签', 'ok');
  } catch (err) {
    toast(err instanceof Error ? err.message : '更新失败', 'err');
  }
}

async function submitNote() {
  if (!selectedUnitId.value || !noteText.value.trim()) return;
  try {
    await v7Api.uploadInbox(selectedUnitId.value, [], noteText.value.trim(), true);
    noteText.value = '';
    toast('现场速记已入账', 'ok');
    saveCtx();
  } catch (err) {
    toast(err instanceof Error ? err.message : '提交速记失败', 'err');
  }
}

async function toggleVoice() {
  if (recording.value && mediaRecorder) {
    mediaRecorder.stop();
    recording.value = false;
    return;
  }
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    audioChunks = [];
    mediaRecorder = new MediaRecorder(stream);
    mediaRecorder.ondataavailable = (e) => {
      if (e.data.size > 0) audioChunks.push(e.data);
    };
    mediaRecorder.onstop = async () => {
      stream.getTracks().forEach((t) => t.stop());
      const blob = new Blob(audioChunks, { type: 'audio/webm' });
      try {
        const res = await v7Api.transcribeAudio(blob, 'field.webm');
        if (res.text) {
          noteText.value = (noteText.value ? noteText.value + '\n' : '') + res.text;
          toast('语音已转写，请核对后提交', 'ok');
        }
      } catch (err) {
        toast(err instanceof Error ? err.message : '语音转写暂不可用', 'warn');
      }
    };
    mediaRecorder.start();
    recording.value = true;
  } catch {
    toast('无法访问麦克风，请检查浏览器/飞书权限', 'warn');
  }
}

watch(selectedProjectId, (pid) => {
  selectedUnitId.value = '';
  loadUnits(pid);
});
watch(selectedUnitId, (uid) => {
  if (uid) {
    loadUnitMeta(uid);
    saveCtx();
  }
});

onMounted(async () => {
  if (!session.projects.length) await refreshProjects();
  const routeUid = String(route.params.unitId || '');
  if (routeUid) {
    try {
      const ws = await v7Api.getUnit(routeUid);
      selectedProjectId.value = ws.project.id;
      await loadUnits(ws.project.id);
      selectedUnitId.value = routeUid;
      return;
    } catch {
      /* ignore */
    }
  }
  try {
    const raw = JSON.parse(localStorage.getItem(CTX_KEY) || '{}');
    if (raw.projectId) {
      selectedProjectId.value = raw.projectId;
      await loadUnits(raw.projectId);
      if (raw.unitId) selectedUnitId.value = raw.unitId;
      if (raw.ts && Date.now() - Number(raw.ts) > FOUR_HOURS_MS) {
        staleContext.value = true;
      }
      return;
    }
  } catch {
    /* ignore */
  }
  if (session.projects.length) {
    selectedProjectId.value = session.projects[0].id;
  }
});
</script>

<template>
  <div class="stack">
    <div v-if="staleContext" class="light-box amber">
      <strong>⚠️ 已超过 4 小时未确认归属活动</strong>
      <div class="muted">请先核对下方项目与活动名称，避免把现场照片传串。</div>
    </div>

    <section class="card stack" style="gap: 10px;">
      <label class="field">
        <span>当前项目</span>
        <select v-model="selectedProjectId">
          <option v-for="p in session.projects" :key="p.id" :value="p.id">{{ p.short_name || p.name }}</option>
        </select>
      </label>
      <label class="field">
        <span>当前活动 / 服务单元</span>
        <select v-model="selectedUnitId">
          <option v-for="u in units" :key="u.id" :value="u.id">{{ String(u.seq_no).padStart(2, '0') }} · {{ u.title }}</option>
        </select>
      </label>
    </section>

    <section class="card stack" style="gap: 10px;">
      <input ref="fileInput" type="file" accept="image/*,application/pdf" multiple capture="environment" hidden @change="onPickPhotos" />
      <button class="btn primary lg block" type="button" :disabled="uploading || !selectedUnitId" @click="fileInput?.click()">
        {{ uploading ? '正在上传并智能分拣…' : '📷 拍照 / 选相册多图上传' }}
      </button>
      <div v-if="currentUnit" class="muted">上传后自动压缩、OCR 识别横幅/票据并归入「{{ currentUnit.title }}」</div>
    </section>

    <section v-if="lastUploadedAssets.length && expenseTags.length" class="card stack" style="gap: 8px;">
      <strong>顺手标记报销物资（1 秒点选，无需 AI 猜图）</strong>
      <div v-for="a in lastUploadedAssets" :key="a.id" class="row" style="justify-content: space-between; border-bottom: 1px solid var(--border); padding-bottom: 6px;">
        <span class="nav-ellipsis" style="max-width: 140px; font-size: 12px;">{{ a.orig_filename }}</span>
        <div class="row" style="gap: 4px;">
          <button
            v-for="tag in expenseTags"
            :key="tag"
            type="button"
            class="pill-toggle"
            :class="{ active: (a.extracted_meta?.matched_items || []).includes(tag) }"
            @click="toggleTag(a, tag)"
          >
            {{ tag }}
          </button>
        </div>
      </div>
    </section>

    <section class="card stack" style="gap: 10px;">
      <strong>现场速记（文字 / 语音）</strong>
      <textarea v-model="noteText" rows="3" placeholder="例如：今天实到 28 位居民，张阿姨反馈剪纸特别解压…" />
      <div class="row" style="justify-content: space-between;">
        <button class="btn sm" :class="{ danger: recording }" type="button" @click="toggleVoice">
          {{ recording ? '⏹ 停止录音并转写' : '🎤 按住/点击语音转写' }}
        </button>
        <button class="btn primary sm" type="button" :disabled="!selectedUnitId || !noteText.trim()" @click="submitNote">
          提交速记
        </button>
      </div>
    </section>
  </div>
</template>
