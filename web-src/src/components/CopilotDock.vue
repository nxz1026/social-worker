<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue';
import { useRouter } from 'vue-router';
import { API_BASE, apiFetch, getStoredToken } from '@/api/http';
import { absApiUrl, openDeliverableInWps, sanitizeDownloadFilename, swHostCapabilities } from '@/api/swHost';
import { v7Api, type ServiceUnit } from '@/api/v7';
import { bumpUnitRefresh, clearSession, isAdmin, session, toast, triggerNavGuide } from '@/stores/session';
import { executeLocatorItem, isNavigationIntent, locateFeaturesAndDocs, type LocatorItem } from '@/utils/featureLocator';

const router = useRouter();

interface UnitPickerCard {
  type: 'unit_picker';
  targetItem: LocatorItem;
  selectedProjectId: string;
  units: ServiceUnit[];
  loadingUnits: boolean;
  error: string;
}

function makeUnitPickerCard(targetItem: LocatorItem): UnitPickerCard {
  return {
    type: 'unit_picker',
    targetItem,
    selectedProjectId: '',
    units: [],
    loadingUnits: false,
    error: '',
  };
}

async function selectPickerProject(card: Record<string, unknown>, projectId: string) {
  card.selectedProjectId = projectId;
  card.loadingUnits = true;
  card.error = '';
  card.units = [];
  try {
    const res = await v7Api.getProject(projectId);
    card.units = res.units || [];
  } catch (err) {
    card.error = err instanceof Error ? err.message : '加载活动列表失败';
  } finally {
    card.loadingUnits = false;
    scrollToBottom();
  }
}

function resetPickerProject(card: Record<string, unknown>) {
  card.selectedProjectId = '';
  card.units = [];
  card.error = '';
}

async function pickUnitForTarget(card: Record<string, unknown>, unit: ServiceUnit) {
  const target = card.targetItem as LocatorItem;
  await router.push(`/units/${encodeURIComponent(unit.id)}`);
  window.setTimeout(() => {
    triggerNavGuide({ step: target.step, highlightKey: target.highlightKey, message: target.title });
  }, 120);
  toast(`已打开「${unit.title}」→ ${target.title}`, 'ok');
}

function pushUnitPickerMessage(targetItem: LocatorItem) {
  const projects = session.projects || [];
  if (!projects.length) {
    messages.value.push({
      role: 'assistant',
      content: `想进行「${targetItem.title}」，但目前还没有项目，请先在左侧点击「+」新建项目。`,
    });
    scrollToBottom();
    return;
  }
  const pickerCard = makeUnitPickerCard(targetItem);
  messages.value.push({
    role: 'assistant',
    content: projects.length === 1
      ? `请先选择要进行「${targetItem.title}」的活动：`
      : `请先选择要进行「${targetItem.title}」的项目，再选择具体活动：`,
    cards: [pickerCard as unknown as Record<string, unknown>],
  });
  const reactiveCard = messages.value[messages.value.length - 1].cards?.[0];
  if (projects.length === 1 && reactiveCard) {
    selectPickerProject(reactiveCard, projects[0].id);
  }
  scrollToBottom();
}

watch(
  () => session.pendingUnitPicker.tick,
  () => {
    const item = session.pendingUnitPicker.item as LocatorItem | null;
    if (item) pushUnitPickerMessage(item);
  },
);

interface ChatMsg {
  role: 'user' | 'assistant';
  content: string;
  cards?: Array<Record<string, unknown>>;
}

const input = ref('');
const sending = ref(false);
const statusText = ref('');
const sessionId = ref('');
const bodyEl = ref<HTMLElement | null>(null);
const messages = ref<ChatMsg[]>([]);
let activeController: AbortController | null = null;
let unmounted = false;

interface CopilotSessionSummary {
  id: string;
  title?: string;
  updated_at?: string;
  created_at?: string;
  active_unit_id?: string;
  context?: { active_unit_id?: string };
}

const sessions = ref<CopilotSessionSummary[]>([]);
const sessionsOpen = ref(false);
const suggestions = ref<Array<{ label: string; prompt: string }>>([]);
const loadingSession = ref(false);

const currentSessionTitle = computed(() => {
  const hit = sessions.value.find((s) => s.id === sessionId.value);
  return hit?.title || '会话';
});

async function loadSessions() {
  try {
    const res = await apiFetch<{ items?: CopilotSessionSummary[] } | CopilotSessionSummary[]>('/copilot/sessions');
    sessions.value = Array.isArray(res) ? res : (res.items || []);
  } catch {
    /* ignore session list failure */
  }
}

async function loadSuggestions() {
  try {
    const res = await apiFetch<{ items?: Array<{ label?: string; prompt?: string }> }>('/copilot/suggestions');
    suggestions.value = (res.items || [])
      .filter((s) => Boolean(s.prompt))
      .map((s) => ({ label: String(s.label || s.prompt || ''), prompt: String(s.prompt || '') }));
  } catch {
    /* ignore suggestions failure */
  }
}

function newSession() {
  abortActiveStream();
  sessionId.value = '';
  messages.value = [];
  statusText.value = '';
  sessionsOpen.value = false;
  void (async () => {
    try {
      const created = await apiFetch<CopilotSessionSummary>('/copilot/sessions', { method: 'POST', body: {} });
      if (created?.id) {
        sessionId.value = created.id;
        await loadSessions();
      }
    } catch {
      /* 允许离线时先保留空会话，首次发送再创建 */
    }
  })();
}

async function switchSession(id: string) {
  if (!id) return;
  sessionsOpen.value = false;
  if (id === sessionId.value) return;
  abortActiveStream();
  loadingSession.value = true;
  try {
    const res = await apiFetch<
      CopilotSessionSummary & {
        messages?: Array<{ role: string; content?: string; cards?: Array<Record<string, unknown>> }>;
      }
    >(`/copilot/sessions/${encodeURIComponent(id)}`);
    sessionId.value = res.id || id;
    messages.value = (res.messages || [])
      .filter((m) => m.role === 'user' || m.role === 'assistant')
      .map((m) => ({
        role: m.role as 'user' | 'assistant',
        content: m.content || '',
        cards: Array.isArray(m.cards) ? m.cards : [],
      }));
    const ctxUnit = res.context?.active_unit_id || res.active_unit_id || '';
    if (ctxUnit) session.activeUnitId = ctxUnit;
    statusText.value = '';
    scrollToBottom();
  } catch (err) {
    toast(err instanceof Error ? err.message : '加载历史会话失败', 'err');
  } finally {
    loadingSession.value = false;
  }
}

async function deleteSession(id: string) {
  if (!id) return;
  if (!window.confirm('确定删除该会话？')) return;
  try {
    await apiFetch(`/copilot/sessions/${encodeURIComponent(id)}`, { method: 'DELETE' });
    if (id === sessionId.value) {
      abortActiveStream();
      sessionId.value = '';
      messages.value = [];
      statusText.value = '';
    }
    await loadSessions();
    toast('会话已删除', 'ok');
  } catch (err) {
    toast(err instanceof Error ? err.message : '删除会话失败', 'err');
  }
}

onMounted(() => {
  void loadSessions();
  void loadSuggestions();
});

function abortActiveStream() {
  if (activeController) {
    try {
      activeController.abort();
    } catch {
      /* ignore */
    }
    activeController = null;
  }
}

onUnmounted(() => {
  unmounted = true;
  abortActiveStream();
});

function scrollToBottom() {
  nextTick(() => {
    if (bodyEl.value) bodyEl.value.scrollTop = bodyEl.value.scrollHeight;
  });
}

async function handleCard(card: Record<string, unknown>) {
  if (card.type === 'ui_refresh' && typeof card.unit_id === 'string') {
    bumpUnitRefresh(card.unit_id);
  }
}

async function executeLocalFsCard(card: Record<string, unknown>) {
  if (card.type !== 'local_fs' || !window.SW_HOST) return;
  card.error = '';
  try {
    if (card.action === 'save_file' && window.SW_HOST.saveFileToLocal) {
      const res = await window.SW_HOST.saveFileToLocal({
        downloadUrl: absApiUrl(String(card.download_url || '')),
        destDir: String(card.dest_dir || 'desktop'),
        filename: sanitizeDownloadFilename(String(card.filename || 'file')),
      });
      card.result = res ?? { ok: true };
    } else if (card.action === 'list_dir' && window.SW_HOST.listLocalDir) {
      const res = await window.SW_HOST.listLocalDir({ dirPath: String(card.dest_dir || 'desktop') });
      card.result = res ?? { ok: true };
    } else {
      throw new Error('桌面宿主不支持此本地操作');
    }
  } catch (err) {
    card.error = err instanceof Error ? err.message : String(err);
  }
}

async function confirmAction(actionId: string, decision: 'confirm' | 'cancel') {
  try {
    await apiFetch(`/copilot/actions/${encodeURIComponent(actionId)}/confirm`, {
      method: 'POST',
      body: { decision },
    });
    toast(decision === 'confirm' ? '已执行确认动作' : '已取消操作', 'ok');
  } catch (err) {
    toast(err instanceof Error ? err.message : '操作失败', 'err');
  }
}

async function authorizeDir(card: Record<string, unknown>) {
  const dir = String((card.result as Record<string, unknown>)?.suggestedDir || card.dest_dir || '');
  if (!dir || !window.SW_HOST?.authorizeLocalDir) return;
  try {
    await window.SW_HOST.authorizeLocalDir(dir);
    toast('已授权目录，正在重试…', 'ok');
    await executeLocalFsCard(card);
  } catch (err) {
    toast(err instanceof Error ? err.message : '授权失败', 'err');
  }
}

async function openCardFile(card: Record<string, unknown>) {
  try {
    if (card.asset_id) {
      await openDeliverableInWps({
        unitId: String(card.unit_id || session.activeUnitId || ''),
        projectId: String(card.project_id || ''),
        deliverableKey: String(card.task || card.deliverable_key || 'brief'),
        assetId: String(card.asset_id),
        filename: String(card.filename || '文档.docx'),
      });
      return;
    }
    throw new Error('缺少文件标识');
  } catch (err) {
    toast(err instanceof Error ? err.message : '无法打开本地 WPS', 'warn');
  }
}

async function send(preset?: string, forceLlm = false) {
  const text = (preset ?? input.value).trim();
  if (!text || sending.value) return;
  abortActiveStream();
  input.value = '';
  messages.value.push({ role: 'user', content: text });

  // 本地 0ms 识别「某某功能 / 某某文档在哪里」，直接给直达按钮或先让用户选项目/活动
  if (!forceLlm && isNavigationIntent(text)) {
    const items = await locateFeaturesAndDocs(text, {
      isAdmin: isAdmin.value,
      activeUnitId: session.activeUnitId,
      projects: session.projects,
    });
    if (items.length > 0) {
      const top = items[0];
      if (top.needsActiveUnit && !session.activeUnitId) {
        pushUnitPickerMessage(top);
        return;
      }
      messages.value.push({
        role: 'assistant',
        content: '帮你找到了对应的入口，点一下就能直达：',
        cards: [{ type: 'nav_guide', items, query: text }],
      });
      scrollToBottom();
      return;
    }
  }

  const aiMsg: ChatMsg = { role: 'assistant', content: '', cards: [] };
  messages.value.push(aiMsg);
  sending.value = true;
  statusText.value = '正在思考…';
  scrollToBottom();

  const controller = new AbortController();
  activeController = controller;
  try {
    const tok = getStoredToken();
    const res = await fetch(`${API_BASE}/copilot/chat`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        ...(tok ? { 'x-token': tok } : {}),
      },
      body: JSON.stringify({
        message: text,
        session_id: sessionId.value,
        active_unit_id: session.activeUnitId || undefined,
        stream: true,
        client_capabilities: swHostCapabilities(),
      }),
      signal: controller.signal,
    });
    if (res.status === 401) {
      clearSession('登录已失效，请重新登录');
      void router.replace('/login');
      throw new Error('登录已失效，请重新登录');
    }
    if (!res.ok || !res.body) {
      throw new Error(`对话请求失败 (${res.status})`);
    }
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';

    const processBlock = async (block: string) => {
      const lines = block.split(/\r?\n/);
      let ev = 'message';
      let dataStr = '';
      for (const ln of lines) {
        if (ln.startsWith('event:')) ev = ln.slice(6).trim();
        else if (ln.startsWith('data:')) dataStr += ln.slice(5).trim();
      }
      if (!dataStr) return;
      try {
        const payload = JSON.parse(dataStr) as Record<string, unknown>;
        if (ev === 'session' && typeof payload.session_id === 'string') {
          sessionId.value = payload.session_id;
        } else if (ev === 'status' || ev === 'tool_start') {
          statusText.value = String(payload.message || payload.label || '正在处理…');
        } else if (ev === 'delta') {
          aiMsg.content += String(payload.text || payload.delta || '');
          scrollToBottom();
        } else if (ev === 'card') {
          const idx = (aiMsg.cards || []).length;
          aiMsg.cards = [...(aiMsg.cards || []), payload];
          const reactiveCard = aiMsg.cards[idx];
          await handleCard(reactiveCard);
          scrollToBottom();
        } else if (ev === 'done') {
          if (!aiMsg.content && typeof payload.reply === 'string') {
            aiMsg.content = payload.reply;
          }
          if (typeof payload.active_unit_id === 'string' && payload.active_unit_id) {
            session.activeUnitId = payload.active_unit_id;
          }
          statusText.value = '';
        } else if (ev === 'error') {
          aiMsg.content += `\n⚠️ ${String(payload.message || '执行出错')}`;
          statusText.value = '';
        }
      } catch {
        /* ignore malformed frame */
      }
    };

    while (!controller.signal.aborted) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const blocks = buffer.split(/\r?\n\r?\n/);
      buffer = blocks.pop() || '';
      for (const block of blocks) {
        if (controller.signal.aborted) break;
        await processBlock(block);
      }
    }
    if (!controller.signal.aborted) {
      buffer += decoder.decode();
      if (buffer.trim()) await processBlock(buffer);
    }
  } catch (err) {
    if (controller.signal.aborted || unmounted) {
      return;
    }
    aiMsg.content = err instanceof Error ? err.message : '对话失败';
  } finally {
    if (activeController === controller) {
      activeController = null;
      if (!unmounted) {
        sending.value = false;
        statusText.value = '';
        scrollToBottom();
        void loadSessions();
      }
    }
  }
}
</script>

<template>
  <aside class="copilot-dock" :class="{ wide: session.copilotWide }">
    <div class="cp-head">
      <div class="row" style="gap: 6px;">
        <strong>✦ AI 小搭档</strong>
        <span v-if="session.activeUnitId" class="badge brand">当前活动</span>
      </div>
      <div class="row" style="gap: 4px;">
        <div class="more-menu-wrap">
          <button class="btn ghost sm" type="button" title="切换会话" @click="sessionsOpen = !sessionsOpen">
            {{ currentSessionTitle }} ▾
          </button>
          <div
            v-if="sessionsOpen"
            class="more-menu-pop"
            style="min-width: 240px; max-height: 320px; overflow-y: auto;"
          >
            <button class="more-menu-item" type="button" @click="newSession">＋ 新建会话</button>
            <div v-if="!sessions.length" class="muted" style="padding: 6px 10px; font-size: 12px;">暂无历史会话</div>
            <div v-for="s in sessions" :key="s.id" class="row" style="gap: 2px;">
              <button
                class="more-menu-item"
                :style="{ flex: 1, fontWeight: s.id === sessionId ? 600 : 400 }"
                type="button"
                @click="switchSession(s.id)"
              >
                <span class="nav-ellipsis" style="max-width: 170px;">{{ s.title || '未命名会话' }}</span>
                <span v-if="s.id === sessionId" class="badge brand" style="font-size: 10px;">当前</span>
              </button>
              <button class="btn ghost sm" type="button" title="删除会话" @click="deleteSession(s.id)">×</button>
            </div>
          </div>
        </div>
        <button class="btn ghost sm" type="button" @click="session.copilotWide = !session.copilotWide">
          {{ session.copilotWide ? '收窄' : '加宽' }}
        </button>
        <button class="btn ghost sm" type="button" @click="session.copilotOpen = false">×</button>
      </div>
    </div>

    <div ref="bodyEl" class="cp-body">
      <div v-if="loadingSession" class="muted">正在加载历史会话…</div>
      <div v-if="!messages.length" class="stack" style="gap: 8px; padding-top: 16px;">
        <div class="muted">找不到功能直接问我，也能帮你改人数、出简报或查提醒：</div>
        <template v-if="suggestions.length">
          <button
            v-for="(s, si) in suggestions"
            :key="si"
            class="btn sm"
            style="justify-content: flex-start; text-align: left;"
            type="button"
            @click="send(s.prompt)"
          >
            {{ s.label }}
          </button>
        </template>
        <template v-else>
          <button class="btn sm" style="justify-content: flex-start;" type="button" @click="send('写简报和传照片在哪里？')">
            写简报和传照片在哪里？
          </button>
          <button class="btn sm" style="justify-content: flex-start;" type="button" @click="send('我今天有哪些红灯或待处理事项？')">
            查看今日待办与提醒
          </button>
          <button v-if="session.activeUnitId" class="btn sm" style="justify-content: flex-start;" type="button" @click="send('帮我出一套活动后交差包')">
            一键生成当前活动简报与总结
          </button>
        </template>
      </div>

      <div v-for="(m, i) in messages" :key="i" class="cp-msg" :class="m.role">
        <div v-if="m.content">{{ m.content }}</div>
        <div v-for="(c, ci) in (m.cards || [])" :key="ci" class="cp-card" style="margin-top: 6px;">
          <template v-if="c.type === 'unit_picker'">
            <div class="stack" style="gap: 6px;">
              <template v-if="!c.selectedProjectId">
                <div class="muted" style="font-size: 11.5px;">第一步：选择项目</div>
                <button
                  v-for="p in session.projects"
                  :key="p.id"
                  type="button"
                  class="finder-item"
                  style="border: 1px solid var(--border); background: var(--surface);"
                  @click="selectPickerProject(c, p.id)"
                >
                  <div class="finder-item-top">
                    <span>{{ p.short_name || p.name }}</span>
                    <span class="badge brand" style="font-size: 10px; padding: 1px 6px;">选活动 →</span>
                  </div>
                  <div class="finder-item-sub">{{ p.unit_count || 0 }} 个活动</div>
                </button>
              </template>
              <template v-else>
                <div class="row" style="justify-content: space-between;">
                  <span class="muted" style="font-size: 11.5px;">第二步：选择具体活动</span>
                  <button
                    v-if="session.projects.length > 1"
                    class="btn ghost sm"
                    style="font-size: 11px; padding: 2px 6px;"
                    type="button"
                    @click="resetPickerProject(c)"
                  >
                    ← 换个项目
                  </button>
                </div>
                <div v-if="c.loadingUnits" class="muted" style="font-size: 12px;">正在加载活动列表…</div>
                <div v-else-if="c.error" style="color: var(--err); font-size: 12px;">{{ c.error }}</div>
                <div v-else-if="!(c.units as ServiceUnit[]).length" class="muted" style="font-size: 12px;">
                  该项目下暂无活动，请先进入项目空间新建活动或上传项目书。
                </div>
                <button
                  v-for="u in (c.units as ServiceUnit[])"
                  :key="u.id"
                  type="button"
                  class="finder-item"
                  style="border: 1px solid var(--border); background: var(--surface);"
                  @click="pickUnitForTarget(c, u)"
                >
                  <div class="finder-item-top">
                    <span>{{ u.title }}</span>
                    <span class="badge brand" style="font-size: 10px; padding: 1px 6px;">直达 →</span>
                  </div>
                  <div class="finder-item-sub">{{ u.occurred_date || '暂未填日期' }}</div>
                </button>
              </template>
            </div>
          </template>
          <template v-else-if="c.type === 'nav_guide'">
            <div class="stack" style="gap: 6px;">
              <button
                v-for="item in (c.items as LocatorItem[])"
                :key="item.id"
                type="button"
                class="finder-item"
                style="border: 1px solid var(--border); background: var(--surface);"
                @click="executeLocatorItem(item, router)"
              >
                <div class="finder-item-top">
                  <span>{{ item.title }}</span>
                  <span class="badge brand" style="font-size: 10px; padding: 1px 6px;">直达 →</span>
                </div>
                <div class="finder-item-sub">{{ item.subtitle }}</div>
              </button>
              <button
                class="btn ghost sm"
                style="align-self: flex-start; font-size: 11px; padding: 2px 6px;"
                type="button"
                @click="send(String(c.query || ''), true)"
              >
                仍然让 AI 帮我处理
              </button>
            </div>
          </template>
          <template v-else-if="c.type === 'ui_refresh'">
            <div class="badge ok">已同步刷新活动信息</div>
          </template>
          <template v-else-if="c.type === 'confirm'">
            <div><b>待确认：</b>{{ c.summary }}</div>
            <div class="row">
              <button class="btn primary sm" type="button" @click="confirmAction(String(c.action_id), 'confirm')">确认执行</button>
              <button class="btn sm" type="button" @click="confirmAction(String(c.action_id), 'cancel')">取消</button>
            </div>
          </template>
          <template v-else-if="c.type === 'artifact'">
            <div><b>{{ c.title || c.filename }}</b></div>
            <div class="row">
              <button class="btn primary sm" type="button" @click="openCardFile(c)">用 WPS 打开</button>
            </div>
          </template>
          <template v-else-if="c.type === 'local_fs'">
            <div><b>本地协作：</b>{{ c.filename || c.dest_dir }}</div>
            <div v-if="(c.result as any)?.needsAuth" class="row">
              <button class="btn primary sm" type="button" @click="authorizeDir(c)">授权此目录并执行</button>
            </div>
            <div v-else-if="c.error" style="color: var(--err);">{{ c.error }}</div>
            <div v-else-if="!c.result" class="row">
              <button class="btn primary sm" type="button" @click="executeLocalFsCard(c)">确认在本地执行</button>
            </div>
            <div v-else class="muted">已交由桌面宿主处理</div>
          </template>
        </div>
      </div>

      <div v-if="statusText" class="muted">{{ statusText }}</div>
    </div>

    <form class="cp-foot" @submit.prevent="send()">
      <input v-model="input" :disabled="sending" placeholder="问「简报在哪」，或说「把实到人数改为 32」…" />
      <button class="btn primary sm" type="submit" :disabled="sending">发送</button>
    </form>
  </aside>
</template>
