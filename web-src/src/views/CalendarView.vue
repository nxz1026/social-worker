<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue';
import { useRouter } from 'vue-router';
import { v7Api, type CalendarItem } from '@/api/v7';
import { toast } from '@/stores/session';

const router = useRouter();
const loading = ref(true);
const errMsg = ref('');
const items = ref<CalendarItem[]>([]);
const viewMode = ref<'month' | 'agenda'>('month');
const copyingIcs = ref(false);
const now = new Date();
const cursor = ref(new Date(now.getFullYear(), now.getMonth(), 1));

const weekdays = ['周一', '周二', '周三', '周四', '周五', '周六', '周日'];

const KIND_META: Record<string, { label: string; tone: 'unit' | 'deadline' | 'followup' }> = {
  unit: { label: '活动', tone: 'unit' },
  deadline: { label: '结项截止', tone: 'deadline' },
  followup: { label: '居民回访', tone: 'followup' },
};

function kindMeta(kind: string) {
  return KIND_META[kind] || { label: kind || '事项', tone: 'unit' as const };
}

function pad2(n: number): string {
  return String(n).padStart(2, '0');
}

function ymd(d: Date): string {
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
}

const monthLabel = computed(() => `${cursor.value.getFullYear()} 年 ${cursor.value.getMonth() + 1} 月`);
const rangeStart = computed(() => ymd(new Date(cursor.value.getFullYear(), cursor.value.getMonth(), 1)));
const rangeEnd = computed(() => ymd(new Date(cursor.value.getFullYear(), cursor.value.getMonth() + 1, 0)));

const itemsByDate = computed(() => {
  const map: Record<string, CalendarItem[]> = {};
  for (const it of items.value) {
    const date = String(it.date || '').slice(0, 10);
    if (!date) continue;
    if (!map[date]) map[date] = [];
    map[date].push(it);
  }
  return map;
});

interface MonthCell {
  key: string;
  date: string;
  day: number | null;
  items: CalendarItem[];
  today: boolean;
}

const monthCells = computed<MonthCell[]>(() => {
  const y = cursor.value.getFullYear();
  const m = cursor.value.getMonth();
  const first = new Date(y, m, 1);
  const daysInMonth = new Date(y, m + 1, 0).getDate();
  const leading = (first.getDay() + 6) % 7;
  const todayStr = ymd(new Date());
  const cells: MonthCell[] = [];
  for (let i = 0; i < leading; i += 1) {
    cells.push({ key: `blank-${i}`, date: '', day: null, items: [], today: false });
  }
  for (let d = 1; d <= daysInMonth; d += 1) {
    const date = `${y}-${pad2(m + 1)}-${pad2(d)}`;
    cells.push({ key: date, date, day: d, items: itemsByDate.value[date] || [], today: date === todayStr });
  }
  while (cells.length % 7 !== 0) {
    cells.push({ key: `blank-tail-${cells.length}`, date: '', day: null, items: [], today: false });
  }
  return cells;
});

const agendaGroups = computed(() =>
  Object.keys(itemsByDate.value)
    .sort()
    .map((date) => ({ date, items: itemsByDate.value[date] })),
);

let loadSeq = 0;

async function load() {
  const seq = ++loadSeq;
  loading.value = true;
  errMsg.value = '';
  try {
    const res = await v7Api.calendar(rangeStart.value, rangeEnd.value);
    if (seq !== loadSeq) return;
    items.value = res.items || [];
  } catch (err) {
    if (seq !== loadSeq) return;
    errMsg.value = err instanceof Error ? err.message : '加载日历失败';
    items.value = [];
  } finally {
    if (seq === loadSeq) loading.value = false;
  }
}

function shiftMonth(delta: number) {
  cursor.value = new Date(cursor.value.getFullYear(), cursor.value.getMonth() + delta, 1);
}

function goToday() {
  const t = new Date();
  cursor.value = new Date(t.getFullYear(), t.getMonth(), 1);
}

function normalizeRoute(raw: string): string {
  let target = String(raw || '').trim();
  if (!target) return '';
  if (target.startsWith('#')) target = target.slice(1);
  if (/^https?:\/\//i.test(target)) {
    try {
      const parsed = new URL(target);
      target = (parsed.hash || '').replace(/^#/, '') || `${parsed.pathname}${parsed.search}`;
    } catch {
      /* ignore malformed url */
    }
  }
  if (!target.startsWith('/')) target = `/${target}`;
  return target;
}

function openItem(item: CalendarItem) {
  const target = normalizeRoute(item.route);
  if (!target) return;
  void router.push(target).catch(() => undefined);
}

async function copyIcsLink() {
  if (copyingIcs.value) return;
  copyingIcs.value = true;
  try {
    const res = await v7Api.calendarIcsToken();
    const full = `${window.location.origin}/sw-api${res.ics_path}`;
    try {
      await navigator.clipboard.writeText(full);
      toast('已复制日历订阅链接，可粘贴到手机/飞书/Google 日历订阅', 'ok');
    } catch {
      window.prompt('请复制日历订阅链接：', full);
    }
  } catch (err) {
    toast(err instanceof Error ? err.message : '获取日历订阅链接失败', 'err');
  } finally {
    copyingIcs.value = false;
  }
}

watch(cursor, load);
onMounted(load);
</script>

<template>
  <div class="stack">
    <section class="card stack" style="gap: 10px;">
      <div class="row" style="justify-content: space-between;">
        <div>
          <h2 class="card-title" style="font-size: 17px;">跨项目活动日历</h2>
          <div class="muted">按日期聚合活动排期、结项截止日与居民待回访</div>
        </div>
        <div class="row" style="gap: 6px;">
          <button class="btn sm primary" type="button" :disabled="copyingIcs" @click="copyIcsLink">
            {{ copyingIcs ? '获取中…' : '📅 复制日历订阅链接 (.ics)' }}
          </button>
        </div>
      </div>
      <div class="muted" style="font-size: 12px;">
        复制后可粘贴到手机系统日历、飞书日历或 Google 日历中添加只读订阅（.ics 自动同步更新）。
      </div>
      <div class="row" style="justify-content: space-between; gap: 8px;">
        <div class="row" style="gap: 6px;">
          <button class="btn sm" type="button" @click="shiftMonth(-1)">← 上月</button>
          <button class="btn sm" type="button" @click="goToday">回到本月</button>
          <button class="btn sm" type="button" @click="shiftMonth(1)">下月 →</button>
          <strong style="font-size: 15px; margin-left: 4px;">{{ monthLabel }}</strong>
        </div>
        <div class="row" style="gap: 6px;">
          <button class="btn sm" :class="{ primary: viewMode === 'month' }" type="button" @click="viewMode = 'month'">月视图</button>
          <button class="btn sm" :class="{ primary: viewMode === 'agenda' }" type="button" @click="viewMode = 'agenda'">列表议程</button>
          <button class="btn ghost sm" type="button" @click="load">↻ 刷新</button>
        </div>
      </div>
      <div class="row" style="gap: 12px; font-size: 12px;">
        <span class="row" style="gap: 4px;"><i class="legend-dot unit"></i>活动</span>
        <span class="row" style="gap: 4px;"><i class="legend-dot deadline"></i>结项截止</span>
        <span class="row" style="gap: 4px;"><i class="legend-dot followup"></i>居民待回访</span>
      </div>
    </section>

    <div v-if="errMsg" class="light-box red">{{ errMsg }}</div>

    <section v-if="viewMode === 'month'" class="card" style="padding: 0; overflow: hidden;">
      <div class="cal-weekdays">
        <div v-for="w in weekdays" :key="w">{{ w }}</div>
      </div>
      <div class="cal-grid">
        <div
          v-for="cell in monthCells"
          :key="cell.key"
          class="cal-cell"
          :class="{ blank: !cell.day, today: cell.today }"
        >
          <template v-if="cell.day">
            <div class="cal-day">{{ cell.day }}</div>
            <div class="stack" style="gap: 3px;">
              <button
                v-for="it in cell.items"
                :key="it.id"
                class="cal-item"
                :class="kindMeta(it.kind).tone"
                type="button"
                :title="`${it.title}${it.project_name ? ' · ' + it.project_name : ''}`"
                @click="openItem(it)"
              >
                <span class="cal-item-dot"></span>
                <span class="nav-ellipsis">{{ it.title }}</span>
              </button>
            </div>
          </template>
        </div>
      </div>
      <div v-if="loading" class="muted" style="padding: 14px; text-align: center;">正在加载日历…</div>
    </section>

    <section v-else class="card stack" style="gap: 12px;">
      <div v-if="loading" class="muted">正在加载日历…</div>
      <div v-else-if="!agendaGroups.length" class="muted">本月暂无活动、结项截止或回访安排。</div>
      <div v-for="g in agendaGroups" :key="g.date" class="agenda-day">
        <div class="agenda-date">{{ g.date }}</div>
        <div class="stack" style="gap: 6px;">
          <button
            v-for="it in g.items"
            :key="it.id"
            class="agenda-item"
            type="button"
            @click="openItem(it)"
          >
            <span
              class="badge"
              :class="kindMeta(it.kind).tone === 'deadline' ? 'err' : (kindMeta(it.kind).tone === 'followup' ? 'ok' : 'brand')"
            >
              {{ kindMeta(it.kind).label }}
            </span>
            <strong>{{ it.title }}</strong>
            <span v-if="it.project_name" class="muted">{{ it.project_name }}</span>
            <span v-if="it.status" class="muted" style="margin-left: auto;">{{ it.status }}</span>
          </button>
        </div>
      </div>
    </section>
  </div>
</template>

<style scoped>
.legend-dot {
  display: inline-block;
  width: 9px;
  height: 9px;
  border-radius: 50%;
}
.legend-dot.unit { background: var(--brand); }
.legend-dot.deadline { background: var(--err); }
.legend-dot.followup { background: var(--ok); }

.cal-weekdays {
  display: grid;
  grid-template-columns: repeat(7, minmax(0, 1fr));
  background: var(--surface-2);
  border-bottom: 1px solid var(--border);
  font-size: 12px;
  color: var(--muted);
  text-align: center;
}
.cal-weekdays > div {
  padding: 8px 4px;
  border-right: 1px solid var(--border);
}
.cal-weekdays > div:last-child { border-right: none; }

.cal-grid {
  display: grid;
  grid-template-columns: repeat(7, minmax(0, 1fr));
}
.cal-cell {
  min-height: 104px;
  padding: 6px;
  border-right: 1px solid var(--border);
  border-bottom: 1px solid var(--border);
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}
.cal-cell:nth-child(7n) { border-right: none; }
.cal-cell.blank { background: var(--surface-2); opacity: 0.55; }
.cal-cell.today { background: var(--brand-soft); }
.cal-day {
  font-size: 12px;
  font-weight: 650;
  color: var(--muted);
}
.cal-cell.today .cal-day { color: var(--brand); }

.cal-item {
  display: flex;
  align-items: center;
  gap: 4px;
  width: 100%;
  padding: 3px 5px;
  border: none;
  border-radius: 5px;
  font-size: 11px;
  line-height: 1.35;
  text-align: left;
  cursor: pointer;
  min-width: 0;
  font-weight: 550;
}
.cal-item:hover { filter: brightness(0.96); }
.cal-item.unit { background: var(--brand-soft); color: var(--brand); }
.cal-item.deadline { background: var(--err-bg); color: var(--err); }
.cal-item.followup { background: var(--ok-bg); color: var(--ok); }
.cal-item-dot {
  flex: none;
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
}

.agenda-day {
  display: grid;
  grid-template-columns: 96px minmax(0, 1fr);
  gap: 10px;
  align-items: start;
}
.agenda-date {
  font-size: 12.5px;
  font-weight: 650;
  color: var(--muted);
  padding-top: 6px;
}
.agenda-item {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  padding: 8px 10px;
  border: 1px solid var(--border);
  border-radius: 9px;
  background: var(--surface);
  color: var(--text);
  font-size: 12.5px;
  text-align: left;
  cursor: pointer;
}
.agenda-item:hover { background: var(--surface-2); }

@media (max-width: 760px) {
  .cal-cell { min-height: 76px; padding: 4px; }
  .agenda-day { grid-template-columns: 1fr; gap: 4px; }
  .agenda-date { padding-top: 0; }
}
</style>
