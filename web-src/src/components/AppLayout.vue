<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { authApi, miscApi, v7Api } from '@/api/v7';
import { hasSwHost, notifyPet } from '@/api/swHost';
import { canWrite, clearSession, isAdmin, refreshProjects, session, toast, toggleTheme } from '@/stores/session';
import CopilotDock from './CopilotDock.vue';

const route = useRoute();
const router = useRouter();
const searchText = ref('');
const showNewProj = ref(false);
const newProjMode = ref<'docx' | 'blank'>('docx');
const newProjFile = ref<File | null>(null);
const newProjName = ref('');
const newProjShort = ref('');
const newProjSuite = ref('益嘉仁');
const suiteOptions = ref<string[]>(['益嘉仁']);
const newProjBudget = ref(0);
const creatingProj = ref(false);
const pendingFiles = ref<string[]>([]);
const isNarrowViewport = ref(typeof window !== 'undefined' ? window.innerWidth <= 768 : false);
const showMobileEntry = computed(() => !hasSwHost() && isNarrowViewport.value);

function onResize() {
  isNarrowViewport.value = window.innerWidth <= 768;
}

async function loadSuites() {
  try {
    const res = await miscApi.listTemplateSuites();
    if (Array.isArray(res?.suites) && res.suites.length) {
      suiteOptions.value = res.suites;
      if (!suiteOptions.value.includes(newProjSuite.value)) {
        newProjSuite.value = String(res.default || suiteOptions.value[0]);
      }
    }
  } catch {
    /* ignore */
  }
}

const pageTitle = computed(() => String(route.meta.title || '社工工作台'));

function onSearch() {
  const q = searchText.value.trim();
  if (!q) return;
  router.push({ path: '/kb', query: { q } });
}

async function logout() {
  await authApi.logout();
  clearSession();
  router.replace('/login');
}

function onProposalPick(ev: Event) {
  const inp = ev.target as HTMLInputElement;
  newProjFile.value = inp.files?.[0] || null;
}

async function createProject() {
  if (creatingProj.value) return;
  creatingProj.value = true;
  try {
    if (newProjMode.value === 'docx') {
      if (!newProjFile.value) {
        toast('请先选择项目书（.docx / .pdf / .md）', 'warn');
        return;
      }
      notifyPet('thinking', '正在解析项目书…');
      const res = await v7Api.createProjectFromDocx(newProjFile.value, newProjSuite.value.trim() || '益嘉仁');
      showNewProj.value = false;
      newProjFile.value = null;
      await refreshProjects();
      const cnt = (res.created_units || []).length;
      toast(`已建项目并自动拆分 ${cnt} 项活动`, 'ok');
      notifyPet('celebrate', '项目书拆解完成！');
      router.push(`/projects/${encodeURIComponent(res.project.id)}`);
      return;
    }

    if (!newProjName.value.trim()) {
      toast('请输入项目名称', 'warn');
      return;
    }
    const p = await v7Api.createProject({
      name: newProjName.value.trim(),
      slug: newProjName.value.trim(),
      short_name: newProjShort.value.trim(),
      suite_id: newProjSuite.value.trim() || '益嘉仁',
      total_budget: Number(newProjBudget.value || 0),
    });
    showNewProj.value = false;
    newProjName.value = '';
    newProjShort.value = '';
    newProjBudget.value = 0;
    await refreshProjects();
    toast('已创建空白项目，请尽快补传项目书以拆分活动', 'warn');
    notifyPet('scold', '该项目缺少项目书，记得补传哦');
    router.push(`/projects/${encodeURIComponent(p.id)}`);
  } catch (err) {
    toast(err instanceof Error ? err.message : '创建项目失败', 'err');
    notifyPet('rescue', '项目书解析失败');
  } finally {
    creatingProj.value = false;
  }
}

async function refreshPending() {
  if (hasSwHost() && window.SW_HOST?.peekPendingFiles) {
    try {
      const res = await window.SW_HOST.peekPendingFiles();
      if (Array.isArray(res?.paths)) pendingFiles.value = res.paths;
      else if (Array.isArray(res)) pendingFiles.value = (res as unknown[]).map(String);
    } catch {
      /* ignore */
    }
  }
}

function onExternalFiles(ev: Event) {
  const detail = (ev as CustomEvent<{ paths?: string[] }>).detail;
  if (Array.isArray(detail?.paths) && detail.paths.length) {
    pendingFiles.value = Array.from(new Set([...pendingFiles.value, ...detail.paths]));
    toast(`收到 ${detail.paths.length} 个桌面待归档文件`, 'ok');
  } else {
    refreshPending();
  }
}

async function clearPending() {
  try {
    await window.SW_HOST?.clearPendingFiles?.();
    pendingFiles.value = [];
  } catch {
    /* ignore */
  }
}

onMounted(() => {
  refreshPending();
  loadSuites();
  window.addEventListener('sw-host:external-files', onExternalFiles);
  window.addEventListener('resize', onResize);
});
onUnmounted(() => {
  window.removeEventListener('sw-host:external-files', onExternalFiles);
  window.removeEventListener('resize', onResize);
});
</script>

<template>
  <div class="app-shell">
    <aside class="sidebar">
      <div class="brand-row">
        <span class="brand-mark">社</span>
        <div>
          <div class="brand-title">社工工作台</div>
          <div class="brand-sub">v7 三脉冲工作台</div>
        </div>
      </div>

      <router-link class="nav-item" :class="{ active: route.path === '/dashboard' }" to="/dashboard">
        <span>🏠</span><span>今日工作台</span>
      </router-link>

      <div class="nav-group-label">
        <span>我的项目 ({{ session.projects.length }})</span>
        <button v-if="canWrite" class="btn ghost sm" type="button" title="新建项目" @click="showNewProj = true">+</button>
      </div>
      <div class="stack" style="gap: 2px;">
        <router-link
          v-for="p in session.projects"
          :key="p.id"
          class="nav-item"
          :class="{ active: route.params.projectId === p.id }"
          :to="`/projects/${encodeURIComponent(p.id)}`"
        >
          <span>📁</span>
          <span class="nav-ellipsis">{{ p.short_name || p.name }}</span>
          <span v-if="p.red_count" class="badge err">{{ p.red_count }}</span>
        </router-link>
        <div v-if="!session.projects.length" class="muted" style="padding: 4px 8px;">暂无项目</div>
      </div>

      <div class="nav-group-label"><span>工作模块</span></div>
      <router-link class="nav-item" :class="{ active: route.path === '/people' }" to="/people">
        <span>👥</span><span>人员通讯录</span>
      </router-link>
      <router-link class="nav-item" :class="{ active: route.path === '/kb' }" to="/kb">
        <span>📚</span><span>知识中心</span>
      </router-link>
      <router-link class="nav-item" :class="{ active: route.path === '/templates' }" to="/templates">
        <span>🧩</span><span>模板与套系</span>
      </router-link>
      <router-link v-if="showMobileEntry" class="nav-item" to="/m/field">
        <span>📱</span><span>移动外勤模式</span>
      </router-link>

      <div class="nav-group-label"><span>管理与个人</span></div>
      <router-link class="nav-item" :class="{ active: route.path === '/settings' }" to="/settings">
        <span>⚙️</span><span>个人中心</span>
      </router-link>
      <router-link v-if="isAdmin" class="nav-item" :class="{ active: route.path === '/admin' }" to="/admin">
        <span>🛡️</span><span>系统管理</span>
      </router-link>

      <div class="sidebar-foot">
        <div style="min-width: 0;">
          <div style="font-weight: 600; font-size: 12.5px;" class="nav-ellipsis">{{ session.user?.username }}</div>
          <div class="muted" style="font-size: 11px;">{{ session.user?.role }}</div>
        </div>
        <button class="btn ghost sm" type="button" @click="logout">退出</button>
      </div>
    </aside>

    <div class="main-col">
      <header class="topbar">
        <h1 class="topbar-title">{{ pageTitle }}</h1>
        <form class="row" style="flex: 0 1 320px;" @submit.prevent="onSearch">
          <input v-model="searchText" type="search" placeholder="检索知识库 / 政策法规…" />
        </form>
        <div class="topbar-actions">
          <button
            class="btn sm"
            :class="{ primary: session.copilotOpen }"
            type="button"
            @click="session.copilotOpen = !session.copilotOpen"
          >
            ✦ AI 助手
          </button>
          <button class="btn ghost sm" type="button" @click="toggleTheme">
            {{ session.theme === 'dark' ? '☀️ 亮色' : '🌙 暗色' }}
          </button>
        </div>
      </header>

      <div v-if="pendingFiles.length" style="padding: 8px 18px; background: var(--warn-bg); border-bottom: 1px solid var(--border);" class="row">
        <span>桌面右键有 <b>{{ pendingFiles.length }}</b> 个待归档文件，进入任意活动后可直接投喂收件箱。</span>
        <button class="btn sm" type="button" @click="clearPending">清除提示</button>
      </div>

      <main class="view-scroll">
        <router-view />
      </main>
    </div>

    <CopilotDock v-if="session.copilotOpen" />

    <div v-if="showNewProj" class="modal-mask" @click.self="showNewProj = false">
      <div class="modal-box">
        <div class="card-head" style="margin: 0;">
          <h3 class="card-title">新建项目</h3>
          <button class="btn ghost sm" type="button" @click="showNewProj = false">×</button>
        </div>
        <div class="tabs" style="margin-bottom: 4px;">
          <button class="tab-btn" :class="{ active: newProjMode === 'docx' }" type="button" @click="newProjMode = 'docx'">
            上传项目书（推荐 · 自动拆活动）
          </button>
          <button class="tab-btn" :class="{ active: newProjMode === 'blank' }" type="button" @click="newProjMode = 'blank'">
            暂缺项目书（空白新建）
          </button>
        </div>

        <template v-if="newProjMode === 'docx'">
          <div class="muted" style="font-size: 12px;">上传项目申报书（.docx / .doc / .pdf / .md），自动识别项目周期、预算、量化指标并拆分活动清单。</div>
          <label class="field">
            <span>模板套系</span>
            <select v-model="newProjSuite">
              <option v-for="s in suiteOptions" :key="s" :value="s">{{ s }}</option>
            </select>
          </label>
          <label class="field">
            <span>选择项目书 *</span>
            <input type="file" accept=".docx,.doc,.pdf,.md" @change="onProposalPick" />
          </label>
        </template>
        <template v-else>
          <div style="padding: 8px 10px; background: var(--warn-bg); border-radius: 6px; font-size: 12px;">
            ⚠️ 新建项目应配套项目书；未上传前首页与项目空间将持续提醒补传，补传后可自动拆分活动。
          </div>
          <label class="field"><span>项目全称 *</span><input v-model="newProjName" placeholder="例如：A社区保障资金项目" /></label>
          <div class="form-grid">
            <label class="field"><span>侧栏简称</span><input v-model="newProjShort" placeholder="例如：A社区" /></label>
            <label class="field">
              <span>模板套系</span>
              <select v-model="newProjSuite">
                <option v-for="s in suiteOptions" :key="s" :value="s">{{ s }}</option>
              </select>
            </label>
            <label class="field"><span>总预算（元）</span><input v-model.number="newProjBudget" type="number" min="0" /></label>
          </div>
        </template>

        <div class="row" style="justify-content: flex-end;">
          <button class="btn" type="button" @click="showNewProj = false">取消</button>
          <button class="btn primary" type="button" :disabled="creatingProj" @click="createProject">
            {{ creatingProj ? '处理中…' : (newProjMode === 'docx' ? '上传并拆分活动' : '创建空白项目') }}
          </button>
        </div>
      </div>
    </div>

    <div class="toasts">
      <div v-for="t in session.toasts" :key="t.id" class="toast" :class="t.kind">{{ t.message }}</div>
    </div>
  </div>
</template>
