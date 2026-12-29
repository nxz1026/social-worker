<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue';
import { apiDownloadUrl } from '@/api/http';
import { miscApi, type PeopleImportReport } from '@/api/v7';
import { canWrite, isAdmin, toast } from '@/stores/session';
import BaseModal from '@/components/BaseModal.vue';

const CATEGORY_OPTIONS = [
  { value: 'resident', label: '居民' },
  { value: 'staff', label: '工作人员' },
  { value: 'volunteer', label: '志愿者' },
  { value: 'partner', label: '合作单位' },
  { value: 'grid_member', label: '网格员' },
];

const q = ref('');
const filter = ref('');
const items = ref<Array<Record<string, unknown>>>([]);
const revealed = ref<Record<number, string>>({});
const loading = ref(false);
let listSeq = 0;
let editSeq = 0;
let detailSeq = 0;

function str(v: unknown): string {
  return v === null || v === undefined ? '' : String(v);
}

function num(v: unknown): number {
  const n = Number(v);
  return Number.isFinite(n) ? n : 0;
}

async function load() {
  const seq = ++listSeq;
  loading.value = true;
  try {
    const res = await miscApi.peopleList(q.value.trim(), filter.value);
    if (seq !== listSeq) return;
    items.value = res.items || [];
    const aliveIds = new Set(items.value.map((p) => num(p.id)));
    const nextRev: Record<number, string> = {};
    for (const [k, v] of Object.entries(revealed.value)) {
      const id = Number(k);
      if (aliveIds.has(id)) nextRev[id] = v;
    }
    revealed.value = nextRev;
  } catch (err) {
    if (seq !== listSeq) return;
    toast(err instanceof Error ? err.message : '加载通讯录失败', 'err');
  } finally {
    if (seq === listSeq) loading.value = false;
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

async function copyText(text: string, okMsg = '已复制') {
  if (!text) return;
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      toast(okMsg, 'ok');
      return;
    }
    throw new Error('clipboard unavailable');
  } catch {
    try {
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand('copy');
      ta.remove();
      if (ok) {
        toast(okMsg, 'ok');
        return;
      }
    } catch {
      /* ignore */
    }
    toast('复制失败，请手动复制', 'warn');
  }
}

async function exportCsv() {
  try {
    await apiDownloadUrl('/people/export?status=active', 'people-export.csv');
    toast('已开始导出 CSV', 'ok');
  } catch (err) {
    toast(err instanceof Error ? err.message : '导出失败', 'err');
  }
}

// ---------------- 新增 / 编辑弹窗 ----------------
const showForm = ref(false);
const editingId = ref<number | null>(null);
const editLoading = ref(false);
const saving = ref(false);
const phoneMaskedHint = ref('');
const phone2MaskedHint = ref('');
const form = reactive({
  name: '',
  category: 'resident',
  phone: '',
  phone2: '',
  address_building: '',
  address_detail: '',
  org: '',
  position: '',
  traits: '',
  tags: '',
  projects: '',
  next_follow_at: '',
});

function resetForm() {
  form.name = '';
  form.category = 'resident';
  form.phone = '';
  form.phone2 = '';
  form.address_building = '';
  form.address_detail = '';
  form.org = '';
  form.position = '';
  form.traits = '';
  form.tags = '';
  form.projects = '';
  form.next_follow_at = '';
  phoneMaskedHint.value = '';
  phone2MaskedHint.value = '';
}

function fillForm(d: Record<string, unknown>) {
  form.name = str(d.name);
  form.category = str(d.category) || 'resident';
  form.phone = '';
  form.phone2 = '';
  phoneMaskedHint.value = str(d.phone_masked);
  phone2MaskedHint.value = str(d.phone2_masked);
  form.address_building = str(d.address_building);
  form.address_detail = str(d.address_detail);
  form.org = str(d.org);
  form.position = str(d.position);
  form.traits = str(d.traits);
  form.tags = Array.isArray(d.tags) ? (d.tags as unknown[]).map(String).join('、') : str(d.tags);
  form.projects = Array.isArray(d.projects) ? (d.projects as unknown[]).map(String).join(', ') : str(d.projects);
  form.next_follow_at = str(d.next_follow_at).slice(0, 10);
}

function openCreate() {
  editingId.value = null;
  resetForm();
  showForm.value = true;
}

async function openEdit(p: Record<string, unknown>) {
  const id = num(p.id);
  const seq = ++editSeq;
  editingId.value = id;
  resetForm();
  editLoading.value = true;
  showForm.value = true;
  try {
    const d = await miscApi.peopleDetail(id);
    if (seq !== editSeq) return;
    fillForm(d);
  } catch {
    if (seq === editSeq) fillForm(p);
  } finally {
    if (seq === editSeq) editLoading.value = false;
  }
}

async function savePerson() {
  if (saving.value) return;
  const name = form.name.trim();
  if (!name) {
    toast('请输入姓名', 'warn');
    return;
  }
  const payload: Record<string, unknown> = {
    name,
    category: form.category,
    address_building: form.address_building.trim(),
    address_detail: form.address_detail.trim(),
    org: form.org.trim(),
    position: form.position.trim(),
    traits: form.traits.trim(),
    tags: form.tags.split(/[,，、;；\s]+/).map((s) => s.trim()).filter(Boolean),
    projects: form.projects.split(/[,，、;；]+/).map((s) => s.trim()).filter(Boolean),
    next_follow_at: form.next_follow_at || null,
  };
  if (form.phone.trim()) payload.phone = form.phone.trim();
  else if (editingId.value === null) payload.phone = '';
  if (form.phone2.trim()) payload.phone2 = form.phone2.trim();
  else if (editingId.value === null) payload.phone2 = '';
  saving.value = true;
  try {
    if (editingId.value !== null) {
      await miscApi.peopleUpdate(editingId.value, payload);
      toast('居民信息已更新', 'ok');
    } else {
      await miscApi.peopleCreate(payload);
      toast('已新增居民', 'ok');
    }
    showForm.value = false;
    await load();
  } catch (err) {
    toast(err instanceof Error ? err.message : '保存失败', 'err');
  } finally {
    saving.value = false;
  }
}

// ---------------- 右侧详情抽屉 ----------------
const drawerOpen = ref(false);
const detailLoading = ref(false);
const detail = ref<Record<string, unknown> | null>(null);
const detailRevealedPhone = ref('');
const detailRevealedPhone2 = ref('');
const noteText = ref('');
const noteNextFollow = ref('');
const addingNote = ref(false);

const detailNotes = computed<Array<Record<string, unknown>>>(() => {
  const raw = detail.value?.notes;
  return Array.isArray(raw) ? (raw as Array<Record<string, unknown>>) : [];
});

async function openDetail(id: number) {
  const seq = ++detailSeq;
  drawerOpen.value = true;
  detailLoading.value = true;
  detail.value = null;
  detailRevealedPhone.value = '';
  detailRevealedPhone2.value = '';
  noteText.value = '';
  noteNextFollow.value = '';
  try {
    const d = await miscApi.peopleDetail(id);
    if (seq !== detailSeq) return;
    detail.value = d;
  } catch (err) {
    if (seq !== detailSeq) return;
    toast(err instanceof Error ? err.message : '加载详情失败', 'err');
    drawerOpen.value = false;
  } finally {
    if (seq === detailSeq) detailLoading.value = false;
  }
}

async function revealInDrawer() {
  const id = num(detail.value?.id);
  if (!id) return;
  try {
    const res = await miscApi.revealPhone(id) as { phone: string; phone2?: string };
    detailRevealedPhone.value = res.phone || '';
    detailRevealedPhone2.value = res.phone2 || '';
    revealed.value = { ...revealed.value, [id]: res.phone || '' };
    toast('已留审计日志并显示号码', 'info');
  } catch (err) {
    toast(err instanceof Error ? err.message : '无权查看完整号码', 'err');
  }
}

async function submitVisitNote() {
  const id = num(detail.value?.id);
  const content = noteText.value.trim();
  if (!id || !content || addingNote.value) return;
  addingNote.value = true;
  try {
    await miscApi.addPersonNote(id, content, noteNextFollow.value ? { next_follow_at: noteNextFollow.value } : {});
    noteText.value = '';
    noteNextFollow.value = '';
    toast('走访记录已保存', 'ok');
    detail.value = await miscApi.peopleDetail(id);
    await load();
  } catch (err) {
    toast(err instanceof Error ? err.message : '保存走访记录失败', 'err');
  } finally {
    addingNote.value = false;
  }
}

// ---------------- CSV / Excel 导入 ----------------
const showImport = ref(false);
const importFile = ref<File | null>(null);
const importProjects = ref('');
const importOnDup = ref<'skip' | 'create'>('skip');
const importPreview = ref<PeopleImportReport | null>(null);
const importBusy = ref(false);

function openImport() {
  importFile.value = null;
  importProjects.value = '';
  importOnDup.value = 'skip';
  importPreview.value = null;
  showImport.value = true;
}

function onImportPick(ev: Event) {
  const inp = ev.target as HTMLInputElement;
  importFile.value = inp.files?.[0] || null;
  importPreview.value = null;
}

async function previewImport() {
  if (!importFile.value) {
    toast('请先选择 CSV / Excel 文件', 'warn');
    return;
  }
  if (importBusy.value) return;
  importBusy.value = true;
  try {
    const res = await miscApi.peopleImport(importFile.value, {
      projects: importProjects.value.trim(),
      dry_run: true,
      on_duplicate: importOnDup.value,
    });
    importPreview.value = res;
    toast(`预览完成：可新增 ${res.created ?? 0} 人，跳过 ${res.skipped ?? 0} 人`, 'info');
  } catch (err) {
    toast(err instanceof Error ? err.message : '预览失败', 'err');
  } finally {
    importBusy.value = false;
  }
}

async function submitImport() {
  if (!importFile.value) {
    toast('请先选择 CSV / Excel 文件', 'warn');
    return;
  }
  if (importBusy.value) return;
  importBusy.value = true;
  try {
    const res = await miscApi.peopleImport(importFile.value, {
      projects: importProjects.value.trim(),
      dry_run: false,
      on_duplicate: importOnDup.value,
    });
    importPreview.value = res;
    const errCount = (res.errors || []).length;
    toast(`导入完成：新增 ${res.created ?? 0} 人，跳过 ${res.skipped ?? 0} 人${errCount ? `，错误 ${errCount} 条` : ''}`, errCount ? 'warn' : 'ok');
    importFile.value = null;
    await load();
  } catch (err) {
    toast(err instanceof Error ? err.message : '导入失败', 'err');
  } finally {
    importBusy.value = false;
  }
}

onMounted(load);
</script>

<template>
  <div class="stack">
    <div class="card row" style="flex-wrap: wrap; gap: 8px;">
      <input v-model="q" style="flex: 1; min-width: 180px;" placeholder="搜姓名、楼栋、标签或电话尾号 4 位…" @keyup.enter="load" />
      <select v-model="filter" style="width: 150px;" @change="load">
        <option value="">全部在册</option>
        <option value="due">待跟进</option>
        <option value="overdue">超30天未联系</option>
      </select>
      <button class="btn primary sm" type="button" :disabled="loading" @click="load">{{ loading ? '查询中…' : '查询' }}</button>
      <button v-if="canWrite" class="btn sm" type="button" @click="openCreate">+ 新增居民</button>
      <button v-if="canWrite" class="btn sm" type="button" @click="openImport">导入 CSV/Excel</button>
      <button v-if="isAdmin" class="btn sm" type="button" @click="exportCsv">导出 CSV</button>
    </div>

    <div class="card" style="padding: 0; overflow: hidden;">
      <table class="tbl">
        <thead><tr><th>姓名</th><th>类别</th><th>楼栋</th><th>联系电话</th><th>下次跟进</th><th>操作</th></tr></thead>
        <tbody>
          <tr v-for="p in items" :key="String(p.id)" style="cursor: pointer;" @click="openDetail(Number(p.id))">
            <td><strong>{{ p.name }}</strong></td>
            <td><span class="badge">{{ p.category_label || p.category || '居民' }}</span></td>
            <td>{{ p.address_building || '—' }}</td>
            <td class="mono">{{ revealed[Number(p.id)] || p.phone_masked || (p.phone_tail4 ? '****' + p.phone_tail4 : '—') }}</td>
            <td>{{ p.next_follow_at || '—' }}</td>
            <td style="white-space: nowrap;">
              <button class="btn sm" type="button" @click.stop="reveal(Number(p.id))">解锁号码</button>
              <button v-if="canWrite" class="btn sm" type="button" style="margin-left: 4px;" @click.stop="openEdit(p)">编辑</button>
            </td>
          </tr>
          <tr v-if="!items.length"><td colspan="6" class="muted" style="text-align: center; padding: 20px;">暂无匹配人员</td></tr>
        </tbody>
      </table>
    </div>

    <!-- 新增 / 编辑居民弹窗 -->
    <BaseModal
      :open="showForm"
      :title="editingId !== null ? '编辑居民' : '新增居民'"
      max-width="640px"
      @close="showForm = false"
    >
      <div class="form-grid">
        <label class="field"><span>姓名 *</span><input v-model="form.name" maxlength="50" /></label>
        <label class="field">
          <span>类别</span>
          <select v-model="form.category">
            <option v-for="c in CATEGORY_OPTIONS" :key="c.value" :value="c.value">{{ c.label }}</option>
          </select>
        </label>
        <label class="field">
          <span>联系电话</span>
          <input v-model="form.phone" :placeholder="editingId !== null && phoneMaskedHint ? `留空保持 ${phoneMaskedHint}` : '手机号'" />
        </label>
        <label class="field">
          <span>备用电话</span>
          <input v-model="form.phone2" :placeholder="editingId !== null && phone2MaskedHint ? `留空保持 ${phone2MaskedHint}` : '可选'" />
        </label>
        <label class="field"><span>楼栋</span><input v-model="form.address_building" /></label>
        <label class="field"><span>下次跟进</span><input v-model="form.next_follow_at" type="date" /></label>
        <label class="field"><span>单位</span><input v-model="form.org" /></label>
        <label class="field"><span>岗位</span><input v-model="form.position" /></label>
      </div>
      <label class="field"><span>详细住址</span><input v-model="form.address_detail" /></label>
      <div class="form-grid">
        <label class="field"><span>标签（逗号分隔）</span><input v-model="form.tags" placeholder="如：独居、骨干" /></label>
        <label class="field"><span>所属项目（逗号分隔）</span><input v-model="form.projects" placeholder="留空表示公共库" /></label>
      </div>
      <label class="field"><span>特征备注</span><textarea v-model="form.traits" rows="2" /></label>
      <template #footer>
        <button class="btn" type="button" @click="showForm = false">取消</button>
        <button class="btn primary" type="button" :disabled="saving || editLoading" @click="savePerson">
          {{ saving ? '保存中…' : (editLoading ? '加载中…' : '保存') }}
        </button>
      </template>
    </BaseModal>

    <!-- 右侧详情抽屉 -->
    <div v-if="drawerOpen" class="people-drawer-mask" @click.self="drawerOpen = false">
      <aside class="people-drawer">
        <div class="card-head" style="margin: 0;">
          <h3 class="card-title">{{ detailLoading ? '加载中…' : (detail?.name || '居民详情') }}</h3>
          <button class="btn ghost sm" type="button" @click="drawerOpen = false">×</button>
        </div>
        <div v-if="detailLoading" class="muted" style="padding: 20px; text-align: center;">正在加载居民资料…</div>
        <template v-else-if="detail">
          <div class="stack" style="gap: 6px;">
            <div class="row" style="gap: 6px; flex-wrap: wrap;">
              <span class="badge brand">{{ detail.category_label || detail.category || '居民' }}</span>
              <span class="badge">{{ detail.status_label || detail.status || '在册' }}</span>
              <span v-if="detail.address_building" class="badge muted">{{ detail.address_building }}</span>
            </div>
            <div class="muted" style="font-size: 12px;">
              {{ detail.address_detail || '未填写详细住址' }}
              <span v-if="detail.org"> · {{ detail.org }}</span>
              <span v-if="detail.position"> · {{ detail.position }}</span>
            </div>
            <div v-if="Array.isArray(detail.tags) && (detail.tags as unknown[]).length" class="row" style="gap: 4px; flex-wrap: wrap;">
              <span v-for="t in (detail.tags as unknown[])" :key="String(t)" class="badge">{{ t }}</span>
            </div>
            <div v-if="detail.traits" class="muted" style="font-size: 12px; white-space: pre-wrap;">{{ detail.traits }}</div>
            <div class="muted" style="font-size: 12px;">
              下次跟进：{{ detail.next_follow_at || '未设置' }} · 最后联系：{{ detail.last_contact_at || '—' }}
            </div>
          </div>

          <section class="light-box" style="gap: 6px;">
            <div class="row" style="justify-content: space-between; gap: 8px; flex-wrap: wrap;">
              <strong style="font-size: 13px;">联系电话</strong>
              <div class="row" style="gap: 6px;">
                <button v-if="!detailRevealedPhone" class="btn sm" type="button" @click="revealInDrawer">解锁号码</button>
                <button v-if="detailRevealedPhone" class="btn primary sm" type="button" @click="copyText(detailRevealedPhone, '已复制电话号码')">一键复制</button>
              </div>
            </div>
            <div class="mono">{{ detailRevealedPhone || detail.phone_masked || (detail.phone_tail4 ? '****' + detail.phone_tail4 : '—') }}</div>
            <div v-if="detailRevealedPhone2" class="row" style="justify-content: space-between; gap: 8px;">
              <span class="mono">{{ detailRevealedPhone2 }}</span>
              <button class="btn ghost sm" type="button" @click="copyText(detailRevealedPhone2, '已复制备用电话')">复制</button>
            </div>
          </section>

          <section class="stack" style="gap: 8px;">
            <strong style="font-size: 13px;">历史走访记录（{{ detailNotes.length }}）</strong>
            <div v-if="!detailNotes.length" class="muted" style="font-size: 12px;">暂无走访记录</div>
            <div v-else class="stack" style="gap: 6px; max-height: 240px; overflow-y: auto;">
              <div
                v-for="n in detailNotes"
                :key="String(n.id)"
                style="padding: 7px 10px; border-left: 3px solid var(--brand); background: var(--surface-2); border-radius: 6px;"
              >
                <div style="white-space: pre-wrap; font-size: 12.5px;">{{ n.content }}</div>
                <div class="muted" style="font-size: 11px; margin-top: 2px;">
                  {{ n.noted_at || n.created_at || '' }}<span v-if="n.author_name"> · {{ n.author_name }}</span>
                </div>
              </div>
            </div>
          </section>

          <section v-if="canWrite" class="stack" style="gap: 6px;">
            <strong style="font-size: 13px;">新增走访记录</strong>
            <textarea v-model="noteText" rows="3" placeholder="记录本次走访情况、需求或反馈…" />
            <div class="row" style="gap: 8px;">
              <label class="field" style="flex: 1;">
                <span>下次跟进日期</span>
                <input v-model="noteNextFollow" type="date" />
              </label>
              <button class="btn primary sm" type="button" style="align-self: flex-end;" :disabled="addingNote || !noteText.trim()" @click="submitVisitNote">
                {{ addingNote ? '保存中…' : '保存记录' }}
              </button>
            </div>
          </section>
        </template>
      </aside>
    </div>

    <!-- CSV / Excel 导入弹窗 -->
    <BaseModal :open="showImport" title="导入 CSV / Excel" max-width="680px" @close="showImport = false">
      <div class="form-grid">
        <label class="field">
          <span>选择文件（.csv / .xlsx）</span>
          <input type="file" accept=".csv,.xlsx,.xlsm" @change="onImportPick" />
        </label>
        <label class="field">
          <span>默认归属项目（逗号分隔，可选）</span>
          <input v-model="importProjects" placeholder="留空表示公共库" />
        </label>
        <label class="field">
          <span>重复记录处理</span>
          <select v-model="importOnDup">
            <option value="skip">跳过重复</option>
            <option value="create">仍然新增</option>
          </select>
        </label>
      </div>
      <div class="muted" style="font-size: 12px;">第一行应为表头，至少包含「姓名」列；先预览再确认写入。</div>
      <div class="row" style="justify-content: flex-end;">
        <button class="btn sm" type="button" :disabled="importBusy || !importFile" @click="previewImport">
          {{ importBusy ? '处理中…' : '预览导入' }}
        </button>
        <button class="btn primary sm" type="button" :disabled="importBusy || !importFile" @click="submitImport">
          {{ importBusy ? '处理中…' : '确认导入' }}
        </button>
      </div>
      <div v-if="importPreview" class="stack" style="gap: 8px; border-top: 1px solid var(--border); padding-top: 10px;">
        <div class="row" style="gap: 6px; flex-wrap: wrap;">
          <span class="badge brand">总计 {{ importPreview.total ?? 0 }}</span>
          <span class="badge ok">{{ importPreview.dry_run ? '可新增' : '已新增' }} {{ importPreview.created ?? 0 }}</span>
          <span class="badge">跳过 {{ importPreview.skipped ?? 0 }}</span>
          <span class="badge" :class="(importPreview.errors || []).length ? 'err' : 'muted'">
            错误 {{ (importPreview.errors || []).length }}
          </span>
        </div>
        <div v-if="(importPreview.errors || []).length" class="light-box red" style="font-size: 12px;">
          <div v-for="(e, i) in (importPreview.errors || []).slice(0, 10)" :key="i">
            第 {{ e.row }} 行{{ e.name ? `（${e.name}）` : '' }}：{{ e.message }}
          </div>
        </div>
        <div v-if="(importPreview.preview || []).length" class="stack" style="gap: 4px; max-height: 200px; overflow-y: auto;">
          <div class="muted" style="font-size: 12px; font-weight: 600;">预览明细（最多 50 条）</div>
          <div
            v-for="row in importPreview.preview"
            :key="String(row.row)"
            class="row"
            style="justify-content: space-between; gap: 8px; padding: 5px 8px; border-radius: 6px; background: var(--surface-2); font-size: 12px;"
          >
            <span>{{ row.name }} · {{ row.category }}</span>
            <span class="muted">{{ row.phone_masked || '—' }} · {{ row.building || '—' }}</span>
          </div>
        </div>
      </div>
    </BaseModal>
  </div>
</template>

<style scoped>
.people-drawer-mask {
  position: fixed;
  inset: 0;
  z-index: 65;
  background: rgba(15, 23, 42, 0.35);
  display: flex;
  justify-content: flex-end;
}
.people-drawer {
  width: min(460px, 94vw);
  height: 100%;
  overflow-y: auto;
  background: var(--surface);
  border-left: 1px solid var(--border);
  box-shadow: -12px 0 36px rgba(0, 0, 0, 0.18);
  padding: 16px;
  display: flex;
  flex-direction: column;
  gap: 14px;
}
</style>
