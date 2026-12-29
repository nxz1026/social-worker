<script setup lang="ts">
import { onMounted, ref } from 'vue';
import { miscApi } from '@/api/v7';
import { toast } from '@/stores/session';

const q = ref('');
const filter = ref('');
const items = ref<Array<Record<string, unknown>>>([]);
const revealed = ref<Record<number, string>>({});

async function load() {
  try {
    const res = await miscApi.peopleList(q.value.trim(), filter.value);
    items.value = res.items || [];
  } catch (err) {
    toast(err instanceof Error ? err.message : '加载通讯录失败', 'err');
  }
}

async function reveal(id: number) {
  try {
    const res = await miscApi.revealPhone(id);
    revealed.value = { ...revealed.value, [id]: res.phone };
    toast('已留审计日志并显示号码', 'info');
  } catch (err) {
    toast(err instanceof Error ? err.message : '无权查看完整号码', 'err');
  }
}

onMounted(load);
</script>

<template>
  <div class="stack">
    <div class="card row">
      <input v-model="q" style="flex: 1;" placeholder="搜姓名、楼栋、标签或电话尾号 4 位…" @keyup.enter="load" />
      <select v-model="filter" style="width: 150px;" @change="load">
        <option value="">全部在册</option>
        <option value="due">待跟进</option>
        <option value="overdue">超30天未联系</option>
      </select>
      <button class="btn primary sm" type="button" @click="load">查询</button>
    </div>

    <div class="card" style="padding: 0; overflow: hidden;">
      <table class="tbl">
        <thead><tr><th>姓名</th><th>类别</th><th>楼栋</th><th>联系电话</th><th>操作</th></tr></thead>
        <tbody>
          <tr v-for="p in items" :key="String(p.id)">
            <td><strong>{{ p.name }}</strong></td>
            <td><span class="badge">{{ p.category_label || p.category || '居民' }}</span></td>
            <td>{{ p.address_building || '—' }}</td>
            <td class="mono">{{ revealed[Number(p.id)] || p.phone_masked || (p.phone_tail4 ? '****' + p.phone_tail4 : '—') }}</td>
            <td><button class="btn sm" type="button" @click="reveal(Number(p.id))">解锁号码</button></td>
          </tr>
          <tr v-if="!items.length"><td colspan="5" class="muted" style="text-align: center; padding: 20px;">暂无匹配人员</td></tr>
        </tbody>
      </table>
    </div>
  </div>
</template>
