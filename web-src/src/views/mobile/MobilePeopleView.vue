<script setup lang="ts">
import { onMounted, ref } from 'vue';
import { miscApi } from '@/api/v7';
import { toast } from '@/stores/session';

const q = ref('');
const items = ref<Array<Record<string, unknown>>>([]);
const phones = ref<Record<number, string>>({});
const noteDraft = ref<Record<number, string>>({});

async function load() {
  try {
    const res = await miscApi.peopleList(q.value.trim(), q.value.trim() ? '' : 'due');
    items.value = res.items || [];
  } catch {
    /* ignore */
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

onMounted(load);
</script>

<template>
  <div class="stack">
    <form class="row" @submit.prevent="load">
      <input v-model="q" style="flex: 1;" placeholder="姓名 / 楼栋 / 尾号 4 位" />
      <button class="btn primary sm" type="submit">搜</button>
    </form>

    <div v-for="p in items" :key="String(p.id)" class="card stack" style="gap: 8px;">
      <div class="row" style="justify-content: space-between;">
        <div>
          <strong>{{ p.name }}</strong>
          <span class="muted" style="margin-left: 6px;">{{ p.address_building || '' }}</span>
        </div>
        <a v-if="phones[Number(p.id)]" class="btn primary sm" :href="`tel:${phones[Number(p.id)]}`">
          拨打 {{ phones[Number(p.id)] }}
        </a>
        <button v-else class="btn sm" type="button" @click="unlockAndCall(Number(p.id))">
          解锁拨号
        </button>
      </div>
      <div class="row" style="gap: 6px;">
        <input v-model="noteDraft[Number(p.id)]" style="flex: 1;" placeholder="随手记一条走访互动…" />
        <button class="btn sm" type="button" @click="addVisitNote(Number(p.id))">保存</button>
      </div>
    </div>

    <div v-if="!items.length" class="card muted" style="text-align: center;">暂无待回访或匹配居民</div>
  </div>
</template>
