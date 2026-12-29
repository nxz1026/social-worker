<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue';
import { miscApi, v7Api } from '@/api/v7';
import { toast } from '@/stores/session';

const q = ref('');
const items = ref<Array<Record<string, unknown>>>([]);
const phones = ref<Record<number, string>>({});
const noteDraft = ref<Record<number, string>>({});
const filterMode = ref<'due' | ''>('due');
const loading = ref(false);

const recordingId = ref<number | null>(null);
let mediaRecorder: MediaRecorder | null = null;
let activeStream: MediaStream | null = null;
let audioChunks: Blob[] = [];
let loadSeq = 0;

function stopStream() {
  if (activeStream) {
    activeStream.getTracks().forEach(t => t.stop());
    activeStream = null;
  }
}

async function load() {
  const seq = ++loadSeq;
  loading.value = true;
  try {
    const res = await miscApi.peopleList(q.value.trim(), filterMode.value);
    if (seq !== loadSeq) return;
    items.value = res.items || [];
  } catch (err) {
    if (seq !== loadSeq) return;
    toast(err instanceof Error ? err.message : '加载失败', 'err');
  } finally {
    if (seq === loadSeq) loading.value = false;
  }
}

async function unlockAndCall(id: number) {
  try {
    const res = await miscApi.revealPhone(id);
    phones.value = { ...phones.value, [id]: res.phone };
  } catch (err) {
    toast(err instanceof Error ? err.message : '无权解锁号码', 'err');
  }
}

async function addVisitNote(id: number) {
  const txt = (noteDraft.value[id] || '').trim();
  if (!txt) return;
  try {
    await miscApi.addPersonNote(id, txt);
    noteDraft.value = { ...noteDraft.value, [id]: '' };
    toast('走访记录已保存', 'ok');
  } catch (err) {
    toast(err instanceof Error ? err.message : '保存失败', 'err');
  }
}

async function startRecording(id: number) {
  if (recordingId.value !== null) {
    toast('请等待当前录音完成', 'warn');
    return;
  }
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    toast('当前浏览器不支持录音', 'warn');
    return;
  }
  let stream: MediaStream | null = null;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    activeStream = stream;
    mediaRecorder = new MediaRecorder(stream);
    audioChunks = [];
    mediaRecorder.ondataavailable = (e) => {
      if (e.data.size > 0) audioChunks.push(e.data);
    };
    mediaRecorder.onstop = async () => {
      const blob = new Blob(audioChunks, { type: 'audio/webm' });
      stream?.getTracks().forEach(t => t.stop());
      if (activeStream === stream) activeStream = null;
      mediaRecorder = null;
      recordingId.value = null;
      try {
        const res = await v7Api.transcribeAudio(blob, 'visit.webm');
        if (res.text) {
          const existing = noteDraft.value[id] || '';
          noteDraft.value = { ...noteDraft.value, [id]: existing ? existing + ' ' + res.text : res.text };
          toast('语音已转写', 'ok');
        } else {
          toast('未识别到语音内容', 'warn');
        }
      } catch (err) {
        toast(err instanceof Error ? err.message : '语音转写失败', 'warn');
      }
    };
    recordingId.value = id;
    mediaRecorder.start();
  } catch (err) {
    if (stream) stream.getTracks().forEach(t => t.stop());
    if (activeStream === stream) activeStream = null;
    toast(err instanceof Error ? err.message : '无法访问麦克风', 'warn');
    recordingId.value = null;
  }
}

function stopRecording() {
  if (mediaRecorder && mediaRecorder.state !== 'inactive') {
    mediaRecorder.stop();
  }
}

onMounted(load);
onUnmounted(() => {
  if (mediaRecorder) {
    mediaRecorder.onstop = null;
    if (mediaRecorder.state !== 'inactive') {
      try {
        mediaRecorder.stop();
      } catch {
        /* ignore */
      }
    }
    mediaRecorder = null;
  }
  stopStream();
  recordingId.value = null;
});
</script>

<template>
  <div class="stack">
    <!-- 搜索 + 筛选 -->
    <form class="row" style="gap: 8px;" @submit.prevent="load">
      <input v-model="q" style="flex: 1;" placeholder="姓名 / 楼栋 / 尾号 4 位" />
      <button class="btn primary sm" type="submit" :disabled="loading">
        {{ loading ? '搜索中…' : '搜索' }}
      </button>
    </form>

    <div class="row" style="gap: 8px;">
      <button
        class="btn sm"
        :class="{ primary: filterMode === 'due' }"
        type="button"
        @click="filterMode = 'due'; load()"
      >
        待回访
      </button>
      <button
        class="btn sm"
        :class="{ primary: filterMode === '' }"
        type="button"
        @click="filterMode = ''; load()"
      >
        全部居民
      </button>
    </div>

    <!-- 居民列表 -->
    <div v-for="p in items" :key="String(p.id)" class="card stack" style="gap: 8px;">
      <div class="row" style="justify-content: space-between;">
        <div>
          <strong>{{ p.name }}</strong>
          <span class="muted" style="margin-left: 6px;">{{ p.address_building || p.community || '' }}</span>
        </div>
        <div style="text-align: right; font-size: 12px;">
          <div v-if="p.phone_masked" class="muted">{{ p.phone_masked }}</div>
          <div v-if="p.next_follow_at" class="muted">下次回访 {{ String(p.next_follow_at).slice(0, 10) }}</div>
        </div>
      </div>

      <div class="row" style="justify-content: flex-end;">
        <a v-if="phones[Number(p.id)]" class="btn primary sm" :href="`tel:${phones[Number(p.id)]}`">
          拨打 {{ phones[Number(p.id)] }}
        </a>
        <button v-else class="btn sm" type="button" @click="unlockAndCall(Number(p.id))">
          解锁拨号
        </button>
      </div>

      <!-- 随手记走访 -->
      <div class="row" style="gap: 6px;">
        <input
          v-model="noteDraft[Number(p.id)]"
          style="flex: 1;"
          placeholder="随手记一条走访互动…"
        />
        <button
          class="btn sm"
          type="button"
          :class="{ danger: recordingId === Number(p.id) }"
          :disabled="recordingId !== null && recordingId !== Number(p.id)"
          @click="recordingId === Number(p.id) ? stopRecording() : startRecording(Number(p.id))"
        >
          {{ recordingId === Number(p.id) ? '⏹ 停止' : '🎤' }}
        </button>
        <button class="btn sm" type="button" @click="addVisitNote(Number(p.id))">保存</button>
      </div>
    </div>

    <div v-if="!items.length && !loading" class="card muted" style="text-align: center;">
      暂无待回访或匹配居民
    </div>
  </div>
</template>