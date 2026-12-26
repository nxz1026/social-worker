<script setup lang="ts">
import { nextTick, ref } from 'vue';
import { useRouter } from 'vue-router';
import { API_BASE, apiFetch, getStoredToken } from '@/api/http';
import { notifyPet, openDeliverableInWps, swHostCapabilities } from '@/api/swHost';
import { bumpUnitRefresh, isAdmin, session, toast } from '@/stores/session';
import { executeLocatorItem, isNavigationIntent, locateFeaturesAndDocs, type LocatorItem } from '@/utils/featureLocator';

const router = useRouter();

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

function scrollToBottom() {
  nextTick(() => {
    if (bodyEl.value) bodyEl.value.scrollTop = bodyEl.value.scrollHeight;
  });
}

async function handleCard(card: Record<string, unknown>) {
  if (card.type === 'ui_refresh' && typeof card.unit_id === 'string') {
    bumpUnitRefresh(card.unit_id);
  }
  if (card.type === 'local_fs' && window.SW_HOST) {
    try {
      if (card.action === 'save_file' && window.SW_HOST.saveFileToLocal) {
        const res = await window.SW_HOST.saveFileToLocal({
          downloadUrl: card.download_url,
          destDir: card.dest_dir || 'desktop',
          filename: card.filename || 'file',
        });
        card.result = res;
      } else if (card.action === 'list_dir' && window.SW_HOST.listLocalDir) {
        const res = await window.SW_HOST.listLocalDir({ dirPath: card.dest_dir || 'desktop' });
        card.result = res;
      } else if (card.action === 'upload_file' && window.SW_HOST.uploadLocalFile) {
        const res = await window.SW_HOST.uploadLocalFile({
          project: card.project || '',
          activity: card.activity || '',
          localPath: card.local_path || card.filename || '',
          sub: card.sub,
        });
        card.result = res;
      }
    } catch (err) {
      card.error = err instanceof Error ? err.message : String(err);
    }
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
    await handleCard(card);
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
    if (window.SW_HOST?.openFile && card.download_url) {
      await window.SW_HOST.openFile({
        url: String(card.download_url),
        filename: String(card.filename || '文档.docx'),
        project: String(card.project || ''),
        activity: String(card.activity || ''),
        relPath: String(card.rel_path || ''),
        watchForSync: true,
      });
      return;
    }
    throw new Error('缺少文件标识或桌面宿主未就绪');
  } catch (err) {
    toast(err instanceof Error ? err.message : '无法打开本地 WPS', 'warn');
  }
}

async function send(preset?: string, forceLlm = false) {
  const text = (preset ?? input.value).trim();
  if (!text || sending.value) return;
  input.value = '';
  messages.value.push({ role: 'user', content: text });

  // 本地 0ms 识别「某某功能 / 某某文档在哪里」，直接给直达按钮
  if (!forceLlm && isNavigationIntent(text)) {
    const items = await locateFeaturesAndDocs(text, {
      isAdmin: isAdmin.value,
      activeUnitId: session.activeUnitId,
      projects: session.projects,
    });
    if (items.length > 0) {
      messages.value.push({
        role: 'assistant',
        content: '帮你找到了对应的入口，点一下就能直达：',
        cards: [{ type: 'nav_guide', items, query: text }],
      });
      notifyPet('celebrate', '找到入口啦，点一下直达 ✨');
      scrollToBottom();
      return;
    }
  }

  const aiMsg: ChatMsg = { role: 'assistant', content: '', cards: [] };
  messages.value.push(aiMsg);
  sending.value = true;
  statusText.value = '正在思考…';
  notifyPet('thinking', '正在帮你想点子…');
  scrollToBottom();

  let hadError = false;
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
    });
    if (!res.ok || !res.body) {
      throw new Error(`对话请求失败 (${res.status})`);
    }
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const blocks = buffer.split('\n\n');
      buffer = blocks.pop() || '';
      for (const block of blocks) {
        const lines = block.split('\n');
        let ev = 'message';
        let dataStr = '';
        for (const ln of lines) {
          if (ln.startsWith('event:')) ev = ln.slice(6).trim();
          else if (ln.startsWith('data:')) dataStr += ln.slice(5).trim();
        }
        if (!dataStr) continue;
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
            hadError = true;
            aiMsg.content += `\n⚠️ ${String(payload.message || '执行出错')}`;
            statusText.value = '';
          }
        } catch {
          /* ignore malformed frame */
        }
      }
    }
    if (!hadError) {
      notifyPet('celebrate', '想好啦，快看看 ✨');
    } else {
      notifyPet('idle');
    }
  } catch (err) {
    aiMsg.content = err instanceof Error ? err.message : '对话失败';
    notifyPet('idle');
  } finally {
    sending.value = false;
    statusText.value = '';
    scrollToBottom();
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
        <button class="btn ghost sm" type="button" @click="session.copilotWide = !session.copilotWide">
          {{ session.copilotWide ? '收窄' : '加宽' }}
        </button>
        <button class="btn ghost sm" type="button" @click="session.copilotOpen = false">×</button>
      </div>
    </div>

    <div ref="bodyEl" class="cp-body">
      <div v-if="!messages.length" class="stack" style="gap: 8px; padding-top: 16px;">
        <div class="muted">找不到功能直接问我，也能帮你改人数、出简报或查提醒：</div>
        <button class="btn sm" style="justify-content: flex-start;" type="button" @click="send('写简报和传照片在哪里？')">
          写简报和传照片在哪里？
        </button>
        <button class="btn sm" style="justify-content: flex-start;" type="button" @click="send('我今天有哪些红灯或待处理事项？')">
          查看今日待办与提醒
        </button>
        <button v-if="session.activeUnitId" class="btn sm" style="justify-content: flex-start;" type="button" @click="send('帮我出一套活动后交差包')">
          一键生成当前活动简报与总结
        </button>
      </div>

      <div v-for="(m, i) in messages" :key="i" class="cp-msg" :class="m.role">
        <div v-if="m.content">{{ m.content }}</div>
        <div v-for="(c, ci) in (m.cards || [])" :key="ci" class="cp-card" style="margin-top: 6px;">
          <template v-if="c.type === 'nav_guide'">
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
            <div v-else class="muted">已下发至桌面宿主处理</div>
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
