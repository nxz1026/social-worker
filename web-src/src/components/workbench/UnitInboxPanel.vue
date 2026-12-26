<script setup lang="ts">
import { ref } from 'vue';
import type { AssetItem, InboxItem } from '@/api/v7';

defineProps<{
  pending: InboxItem[];
  assetById: Record<string, AssetItem>;
  busy: string;
}>();

const emit = defineEmits<{
  (e: 'submit-note', text: string): void;
  (e: 'upload-files', files: File[]): void;
  (e: 'resolve', inboxId: string, decision: 'apply' | 'dismiss'): void;
}>();

const dragging = ref(false);
const noteInput = ref('');
const fileInput = ref<HTMLInputElement | null>(null);

function onDrop(ev: DragEvent) {
  dragging.value = false;
  if (ev.dataTransfer?.files?.length) emit('upload-files', Array.from(ev.dataTransfer.files));
}

function onPick(ev: Event) {
  const inp = ev.target as HTMLInputElement;
  if (inp.files?.length) emit('upload-files', Array.from(inp.files));
  inp.value = '';
}

function onSubmitNote() {
  const txt = noteInput.value.trim();
  if (!txt) return;
  emit('submit-note', txt);
  noteInput.value = '';
}
</script>

<template>
  <section
    class="dropzone stack"
    :class="{ dragging }"
    style="gap: 10px;"
    @dragover.prevent="dragging = true"
    @dragleave.prevent="dragging = false"
    @drop.prevent="onDrop"
  >
    <div class="row" style="justify-content: space-between;">
      <div>
        <strong>📥 统一混合投喂口</strong>
        <span class="muted" style="margin-left: 8px;">直接拖入现场照片、电子发票 PDF、签字照或录音，系统自动 OCR 分拣</span>
      </div>
      <div class="row">
        <input ref="fileInput" type="file" multiple hidden @change="onPick" />
        <button class="btn primary sm" type="button" :disabled="busy === 'inbox'" @click="fileInput?.click()">
          {{ busy === 'inbox' ? '正在分拣…' : '+ 选择多文件' }}
        </button>
      </div>
    </div>

    <form class="row" @submit.prevent="onSubmitNote">
      <input v-model="noteInput" style="flex: 1;" placeholder="随手记一句现场实到人数、居民反馈或亮点，自动提炼写入事实卡…" />
      <button class="btn sm" type="submit">投喂速记</button>
    </form>

    <div v-if="pending.length" class="stack" style="gap: 6px;">
      <div class="muted"><b>待确认收件箱（{{ pending.length }} 项）</b></div>
      <div
        v-for="item in pending"
        :key="item.id"
        class="row"
        style="justify-content: space-between; background: var(--surface); padding: 8px 10px; border-radius: 8px; border: 1px solid var(--border);"
      >
        <div>
          <span class="badge brand">{{ item.detected_kind }}</span>
          <span style="margin-left: 6px;">{{ item.raw_text || assetById[item.asset_id || '']?.orig_filename || item.id }}</span>
        </div>
        <div class="row" style="gap: 6px;">
          <button class="btn primary sm" type="button" @click="emit('resolve', item.id, 'apply')">采纳入账</button>
          <button class="btn sm" type="button" @click="emit('resolve', item.id, 'dismiss')">忽略</button>
        </div>
      </div>
    </div>
  </section>
</template>
