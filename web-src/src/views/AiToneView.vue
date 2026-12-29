<script setup lang="ts">
import { computed, onMounted, ref } from 'vue';
import { v7Api } from '@/api/v7';
import {
  aiToneApi,
  type AiToneDocType,
  type AiToneDetectResult,
  type AiToneEvalResult,
  type AiToneRewriteResult,
  type AiToneRule,
} from '@/api/aiTone';
import { isAdmin, toast } from '@/stores/session';

const featureState = ref<'checking' | 'enabled' | 'disabled' | 'error'>('checking');
const activeTab = ref<'feed' | 'corpus' | 'trial' | 'snapshots'>('feed');

const DOC_TYPES: Array<{ value: AiToneDocType; label: string }> = [
  { value: 'brief', label: '简报' },
  { value: 'plan', label: '计划书' },
  { value: 'summary', label: '总结报告' },
  { value: 'supervision', label: '监督记录' },
  { value: 'notice', label: '通知' },
  { value: 'case_record', label: '个案记录' },
];

function docTypeLabel(v: string) {
  return DOC_TYPES.find((d) => d.value === v)?.label || v;
}

/* 投喂：改前 → 改后 */
const feedDocType = ref<AiToneDocType>('brief');
const feedBefore = ref('');
const feedAfter = ref('');
const feedSubmitting = ref(false);

async function submitExample() {
  if (feedSubmitting.value) return;
  if (!feedBefore.value.trim() || !feedAfter.value.trim()) {
    toast('请同时填写「改前」与「改后」文本', 'warn');
    return;
  }
  feedSubmitting.value = true;
  try {
    await aiToneApi.feedExample(feedDocType.value, feedBefore.value.trim(), feedAfter.value.trim());
    toast('已提交「改前 → 改后」投喂', 'ok');
    feedBefore.value = '';
    feedAfter.value = '';
    await loadCorpus();
  } catch (err) {
    toast(err instanceof Error ? err.message : '投喂失败', 'err');
  } finally {
    feedSubmitting.value = false;
  }
}

/* 投喂：规则 */
const ruleName = ref('');
const ruleKind = ref<'ban' | 'prefer'>('ban');
const rulePattern = ref('');
const ruleAdvice = ref('');
const ruleSubmitting = ref(false);

async function submitRule() {
  if (ruleSubmitting.value) return;
  if (!ruleName.value.trim() || !rulePattern.value.trim()) {
    toast('请填写规则名称与词 / 正则', 'warn');
    return;
  }
  ruleSubmitting.value = true;
  try {
    await aiToneApi.feedRule({
      name: ruleName.value.trim(),
      kind: ruleKind.value,
      pattern: rulePattern.value.trim(),
      advice: ruleAdvice.value.trim() || undefined,
    });
    toast(`已提交「${ruleKind.value === 'ban' ? '禁用词' : '偏好表达'}」规则`, 'ok');
    ruleName.value = '';
    rulePattern.value = '';
    ruleAdvice.value = '';
    await loadCorpus();
  } catch (err) {
    toast(err instanceof Error ? err.message : '规则投喂失败', 'err');
  } finally {
    ruleSubmitting.value = false;
  }
}

/* 投喂：优秀范文 */
const exemplarName = ref('');
const exemplarDocType = ref<AiToneDocType>('brief');
const exemplarText = ref('');
const exemplarSubmitting = ref(false);

async function submitExemplar() {
  if (exemplarSubmitting.value) return;
  if (!exemplarName.value.trim() || !exemplarText.value.trim()) {
    toast('请填写范文名称并粘贴正文', 'warn');
    return;
  }
  exemplarSubmitting.value = true;
  try {
    await aiToneApi.feedExemplar({
      name: exemplarName.value.trim(),
      doc_type: exemplarDocType.value,
      text: exemplarText.value.trim(),
    });
    toast('优秀范文已投喂，画像提取中…', 'ok');
    exemplarName.value = '';
    exemplarText.value = '';
    await loadCorpus();
  } catch (err) {
    toast(err instanceof Error ? err.message : '范文投喂失败', 'err');
  } finally {
    exemplarSubmitting.value = false;
  }
}

/* 语料库 */
const corpusLoading = ref(false);
const corpus = ref<{
  examples: any[];
  custom_rules: any[];
  style_profiles: any[];
  snapshots: any[];
}>({ examples: [], custom_rules: [], style_profiles: [], snapshots: [] });

const pendingExamples = computed(() =>
  corpus.value.examples.filter((e) => e.status === 'pending'),
);
const nonPendingExamples = computed(() =>
  corpus.value.examples.filter((e) => e.status !== 'pending'),
);

async function loadCorpus() {
  corpusLoading.value = true;
  try {
    const res = await aiToneApi.getCorpus();
    corpus.value = {
      examples: res.examples || [],
      custom_rules: res.custom_rules || [],
      style_profiles: res.style_profiles || [],
      snapshots: res.snapshots || [],
    };
  } catch (err) {
    toast(err instanceof Error ? err.message : '加载语料库失败', 'err');
  } finally {
    corpusLoading.value = false;
  }
}

async function reviewExample(id: string, status: 'active' | 'archived') {
  try {
    await aiToneApi.reviewCorpus({ target: 'example', id, status });
    toast(status === 'active' ? '样例已采纳生效' : '样例已归档忽略', 'ok');
    await loadCorpus();
  } catch (err) {
    toast(err instanceof Error ? err.message : '操作失败', 'err');
  }
}

async function toggleRule(rule: AiToneRule) {
  try {
    await aiToneApi.reviewCorpus({
      target: 'rule',
      id: rule.id,
      enabled: !rule.enabled,
    });
    toast(rule.enabled ? '规则已停用' : '规则已启用', 'ok');
    await loadCorpus();
  } catch (err) {
    toast(err instanceof Error ? err.message : '操作失败', 'err');
  }
}

/* 在线试炼 */
const trialDocType = ref<AiToneDocType>('brief');
const trialText = ref('');
const trialDetecting = ref(false);
const trialRewriting = ref(false);
const detectResult = ref<AiToneDetectResult | null>(null);
const rewriteResult = ref<AiToneRewriteResult | null>(null);

async function runDetect() {
  if (trialDetecting.value) return;
  if (!trialText.value.trim()) {
    toast('请先粘贴要试炼的文本', 'warn');
    return;
  }
  trialDetecting.value = true;
  rewriteResult.value = null;
  try {
    detectResult.value = await aiToneApi.detect(trialText.value.trim(), trialDocType.value);
  } catch (err) {
    toast(err instanceof Error ? err.message : '检测失败', 'err');
  } finally {
    trialDetecting.value = false;
  }
}

async function runRewrite() {
  if (trialRewriting.value) return;
  if (!trialText.value.trim()) {
    toast('请先粘贴要试炼的文本', 'warn');
    return;
  }
  trialRewriting.value = true;
  detectResult.value = null;
  try {
    rewriteResult.value = await aiToneApi.rewrite(trialText.value.trim(), trialDocType.value);
  } catch (err) {
    toast(err instanceof Error ? err.message : '改写失败', 'err');
  } finally {
    trialRewriting.value = false;
  }
}

/* 评测 */
const evalRunning = ref(false);
const evalResult = ref<AiToneEvalResult | null>(null);

async function runEval(runLlm: boolean) {
  if (evalRunning.value) return;
  evalRunning.value = true;
  try {
    evalResult.value = await aiToneApi.runEval(runLlm);
    toast(runLlm ? '含 LLM 改写评测完成' : '规则评测完成', 'ok');
  } catch (err) {
    toast(err instanceof Error ? err.message : '评测失败', 'err');
  } finally {
    evalRunning.value = false;
  }
}

/* 快照 */
const rollbackRunning = ref(false);

async function rollback(snapshotId: string, reason?: string) {
  const ok = window.confirm(`确定回滚到该版本？\n原因：${reason || '未注明'}\n\n此操作将覆盖当前语料。`);
  if (!ok || rollbackRunning.value) return;
  rollbackRunning.value = true;
  try {
    await aiToneApi.rollbackSnapshot(snapshotId);
    toast('已回滚到该版本', 'ok');
    await loadCorpus();
  } catch (err) {
    toast(err instanceof Error ? err.message : '回滚失败', 'err');
  } finally {
    rollbackRunning.value = false;
  }
}

onMounted(async () => {
  try {
    const feat = await v7Api.getFeatures();
    if (feat.ai_tone_enabled === false) {
      featureState.value = 'disabled';
    } else {
      featureState.value = 'enabled';
      await loadCorpus();
    }
  } catch (err) {
    /* 异常默认开启，按工单要求 */
    featureState.value = 'enabled';
    await loadCorpus();
  }
});
</script>

<template>
  <div class="stack">
    <template v-if="featureState === 'checking'">
      <div class="card muted">正在检查「说人话（去 AI 味）」模块状态…</div>
    </template>

    <template v-else-if="featureState === 'disabled'">
      <div class="card">
        <div class="card-head" style="margin: 0;">
          <h2 class="card-title">模块已关闭</h2>
        </div>
        <div class="stack" style="gap: 8px;">
          <div class="muted">说人话（去 AI 味）模块当前已关闭（可通过环境变量 <code>SW_ENABLE_AI_TONE=1</code> 开启），主线业务不受影响。</div>
          <div class="muted" style="font-size: 11.5px;">如需检测、改写或训练语料库，请联系管理员开启后刷新页面。</div>
        </div>
      </div>
    </template>

    <template v-else>
      <div class="tabs" style="margin-bottom: 12px;">
        <button class="tab-btn" :class="{ active: activeTab === 'feed' }" type="button" @click="activeTab = 'feed'">投喂训练</button>
        <button class="tab-btn" :class="{ active: activeTab === 'corpus' }" type="button" @click="activeTab = 'corpus'">待审与语料库</button>
        <button class="tab-btn" :class="{ active: activeTab === 'trial' }" type="button" @click="activeTab = 'trial'">在线试炼与评测</button>
        <button class="tab-btn" :class="{ active: activeTab === 'snapshots' }" type="button" @click="activeTab = 'snapshots'">版本快照与回滚</button>
      </div>

      <!-- 投喂训练 -->
      <div v-show="activeTab === 'feed'" class="stack">
        <div class="card stack" style="gap: 12px;">
          <div class="card-head" style="margin: 0;">
            <h2 class="card-title">改前 → 改后 对比样例</h2>
            <span class="muted">让模型学会「你」的文风</span>
          </div>
          <div class="form-grid">
            <label class="field">
              <span>文书类型</span>
              <select v-model="feedDocType">
                <option v-for="dt in DOC_TYPES" :key="dt.value" :value="dt.value">{{ dt.label }}</option>
              </select>
            </label>
          </div>
          <label class="field">
            <span>改前文本（AI 味或旧稿）</span>
            <textarea v-model="feedBefore" rows="4" placeholder="粘贴一段待修改的文本…" style="resize: vertical;"></textarea>
          </label>
          <label class="field">
            <span>改后文本（你满意的人工改写）</span>
            <textarea v-model="feedAfter" rows="4" placeholder="粘贴你满意的人工改写版本…" style="resize: vertical;"></textarea>
          </label>
          <div class="row" style="justify-content: flex-end;">
            <button class="btn primary" type="button" :disabled="feedSubmitting" @click="submitExample">
              {{ feedSubmitting ? '提交中…' : '提交投喂' }}
            </button>
          </div>
        </div>

        <div class="card stack" style="gap: 12px;">
          <div class="card-head" style="margin: 0;">
            <h2 class="card-title">禁用词 / 偏好表达规则</h2>
            <span class="muted">自定义「不准用」或「建议用」的词或正则</span>
          </div>
          <div class="form-grid">
            <label class="field">
              <span>规则名称</span>
              <input v-model="ruleName" placeholder="例如：套话「赋能」" />
            </label>
            <label class="field">
              <span>类型</span>
              <select v-model="ruleKind">
                <option value="ban">禁用词（ban）</option>
                <option value="prefer">偏好表达（prefer）</option>
              </select>
            </label>
          </div>
          <label class="field">
            <span>词或正则</span>
            <input v-model="rulePattern" placeholder="例如：赋能|抓手|闭环" />
          </label>
          <label class="field">
            <span>修改建议（可选）</span>
            <input v-model="ruleAdvice" placeholder="例如：用「支持」「帮助」替代" />
          </label>
          <div class="row" style="justify-content: flex-end;">
            <button class="btn primary" type="button" :disabled="ruleSubmitting" @click="submitRule">
              {{ ruleSubmitting ? '提交中…' : '提交规则' }}
            </button>
          </div>
        </div>

        <div class="card stack" style="gap: 12px;">
          <div class="card-head" style="margin: 0;">
            <h2 class="card-title">优秀范文画像提取</h2>
            <span class="muted">从你满意的范文中沉淀均句长、段落数、具体动词</span>
          </div>
          <div class="form-grid">
            <label class="field">
              <span>范文名称</span>
              <input v-model="exemplarName" placeholder="例如：2025Q3 简报优秀样例" />
            </label>
            <label class="field">
              <span>文书类型</span>
              <select v-model="exemplarDocType">
                <option v-for="dt in DOC_TYPES" :key="dt.value" :value="dt.value">{{ dt.label }}</option>
              </select>
            </label>
          </div>
          <label class="field">
            <span>范文正文</span>
            <textarea v-model="exemplarText" rows="6" placeholder="粘贴一篇你满意的范文全文…" style="resize: vertical;"></textarea>
          </label>
          <div class="row" style="justify-content: flex-end;">
            <button class="btn primary" type="button" :disabled="exemplarSubmitting" @click="submitExemplar">
              {{ exemplarSubmitting ? '提取中…' : '提取画像' }}
            </button>
          </div>
          <div v-if="corpus.style_profiles.length" class="stack" style="gap: 8px;">
            <div class="muted">已沉淀画像：</div>
            <div v-for="p in corpus.style_profiles" :key="p.id" class="card" style="padding: 10px 12px; background: var(--surface-2);">
              <div class="row" style="gap: 12px; margin-bottom: 4px;">
                <strong>{{ p.name }}</strong>
                <span class="badge">{{ docTypeLabel(p.doc_type) }}</span>
              </div>
              <div class="muted" style="font-size: 11.5px;">
                均句长 {{ p.avg_sent_len || '?' }} 字 · {{ p.para_count || '?' }} 段 · 常用动词：{{ (p.verbs || []).slice(0, 6).join('、') || '—' }}
              </div>
            </div>
          </div>
        </div>
      </div>

      <!-- 待审与语料库 -->
      <div v-show="activeTab === 'corpus'" class="stack">
        <div v-if="pendingExamples.length" class="card stack" style="gap: 10px; border-color: var(--warn); background: var(--warn-bg);">
          <div class="card-head" style="margin: 0;">
            <h2 class="card-title" style="color: var(--warn);">待采纳候选样例 ({{ pendingExamples.length }})</h2>
            <button class="btn sm" type="button" :disabled="corpusLoading" @click="loadCorpus">刷新</button>
          </div>
          <div v-for="ex in pendingExamples" :key="ex.id" class="card" style="padding: 12px; background: var(--surface);">
            <div class="row" style="gap: 12px; margin-bottom: 8px;">
              <span class="badge warn">待审</span>
              <span class="badge">{{ docTypeLabel(ex.doc_type) }}</span>
              <span v-if="ex.source" class="muted">来源：{{ ex.source }}</span>
            </div>
            <div style="font-size: 12.5px; line-height: 1.5;">
              <div style="margin-bottom: 4px;"><strong>改前：</strong><span class="muted" style="white-space: pre-wrap;">{{ ex.before }}</span></div>
              <div><strong>改后：</strong><span style="white-space: pre-wrap;">{{ ex.after }}</span></div>
            </div>
            <div class="row" style="gap: 8px; margin-top: 8px; justify-content: flex-end;">
              <template v-if="isAdmin">
                <button class="btn sm primary" type="button" @click="reviewExample(ex.id, 'active')">采纳生效</button>
                <button class="btn sm ghost" type="button" @click="reviewExample(ex.id, 'archived')">归档忽略</button>
              </template>
              <span v-else class="muted" style="font-size: 12px;">全局规则审核与回滚仅限管理员</span>
            </div>
          </div>
        </div>
        <div v-else class="card muted">当前无待采纳候选样例。</div>

        <div class="card stack" style="gap: 10px;">
          <div class="card-head" style="margin: 0;">
            <h2 class="card-title">已投喂样例与自定义规则</h2>
            <button class="btn sm" type="button" :disabled="corpusLoading" @click="loadCorpus">刷新</button>
          </div>
          <div v-if="corpusLoading" class="muted">加载中…</div>
          <template v-else>
            <table v-if="nonPendingExamples.length || corpus.custom_rules.length" class="tbl">
              <thead>
                <tr>
                  <th>类型</th>
                  <th>名称 / 内容</th>
                  <th>状态</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="ex in nonPendingExamples" :key="ex.id">
                  <td><span class="badge brand">样例</span></td>
                  <td>
                    <div style="font-size: 11.5px; line-height: 1.4;">
                      <div class="muted">改前：{{ (ex.before || '').slice(0, 60) }}{{ (ex.before || '').length > 60 ? '…' : '' }}</div>
                      <div>改后：{{ (ex.after || '').slice(0, 60) }}{{ (ex.after || '').length > 60 ? '…' : '' }}</div>
                    </div>
                  </td>
                  <td><span :class="['badge', ex.status === 'active' ? 'ok' : 'warn']">{{ ex.status }}</span></td>
                  <td>—</td>
                </tr>
                <tr v-for="rule in corpus.custom_rules" :key="rule.id">
                  <td>
                    <span :class="['badge', rule.kind === 'ban' ? 'err' : 'ok']">{{ rule.kind === 'ban' ? '禁用' : '偏好' }}</span>
                  </td>
                  <td>
                    <div style="font-size: 11.5px; line-height: 1.4;">
                      <div><strong>{{ rule.name }}</strong></div>
                      <div class="muted mono">{{ rule.pattern }}</div>
                      <div v-if="rule.advice" class="muted">建议：{{ rule.advice }}</div>
                    </div>
                  </td>
                  <td>
                    <span :class="['badge', rule.enabled ? 'ok' : 'warn']">{{ rule.enabled ? '已启用' : '已停用' }}</span>
                  </td>
                  <td>
                    <button v-if="isAdmin" class="btn sm ghost" type="button" @click="toggleRule(rule)">
                      {{ rule.enabled ? '停用' : '启用' }}
                    </button>
                    <span v-else class="muted">仅管理员</span>
                  </td>
                </tr>
              </tbody>
            </table>
            <div v-else class="muted">暂无已投喂样例或自定义规则。</div>
          </template>
        </div>
      </div>

      <!-- 在线试炼与评测 -->
      <div v-show="activeTab === 'trial'" class="stack">
        <div class="card stack" style="gap: 12px;">
          <div class="card-head" style="margin: 0;">
            <h2 class="card-title">在线试炼</h2>
            <span class="muted">规则体检 (0 Token) 或试跑去 AI 味改写</span>
          </div>
          <div class="form-grid">
            <label class="field">
              <span>文书类型</span>
              <select v-model="trialDocType">
                <option v-for="dt in DOC_TYPES" :key="dt.value" :value="dt.value">{{ dt.label }}</option>
              </select>
            </label>
          </div>
          <label class="field">
            <span>粘贴要试炼的文本</span>
            <textarea v-model="trialText" rows="6" placeholder="粘贴一段简报、总结或个案记录…" style="resize: vertical;"></textarea>
          </label>
          <div class="row" style="gap: 10px;">
            <button class="btn primary" type="button" :disabled="trialDetecting || trialRewriting" @click="runDetect">
              {{ trialDetecting ? '体检中…' : '规则体检 (0 Token)' }}
            </button>
            <button class="btn" type="button" :disabled="trialDetecting || trialRewriting" @click="runRewrite">
              {{ trialRewriting ? '改写中…' : '试跑去 AI 味改写' }}
            </button>
          </div>

          <div v-if="detectResult" class="card" style="padding: 12px; background: var(--surface-2);">
            <div class="stack" style="gap: 8px;">
              <div class="row" style="gap: 12px;">
                <span>得分：<strong>{{ detectResult.weighted_score ?? detectResult.score ?? '?' }}</strong></span>
                <span class="badge">{{ detectResult.issue_count ?? '?' }} 处命中</span>
              </div>
              <div v-if="detectResult.findings?.length" class="stack" style="gap: 6px;">
                <div class="muted">命中规则：</div>
                <div v-for="(f, idx) in detectResult.findings" :key="idx" style="font-size: 11.5px;">
                  · [{{ f.rule }}] 行 {{ f.line }}：「{{ f.excerpt }}」{{ f.advice ? '→ ' + f.advice : '' }}
                </div>
              </div>
              <div v-if="detectResult.metrics" class="muted" style="font-size: 11.5px;">
                平均句长 {{ detectResult.metrics.avg_sent_len || '?' }} · 长难句 {{ detectResult.metrics.long_sent_count || '?' }}
              </div>
            </div>
          </div>

          <div v-if="rewriteResult" class="card" style="padding: 12px; background: var(--surface-2);">
            <div class="stack" style="gap: 8px;">
              <div class="row" style="gap: 12px;">
                <span>改写后得分：<strong>{{ rewriteResult.after_report?.weighted_score ?? rewriteResult.after_report?.score ?? '?' }}</strong></span>
                <span v-if="rewriteResult.guardrail_reverted" class="badge err">事实护栏回退</span>
                <span v-else class="badge ok">改写成功</span>
              </div>
              <div v-if="rewriteResult.reverted_reasons?.length" class="muted" style="font-size: 11.5px;">回退原因：{{ rewriteResult.reverted_reasons.join('；') }}</div>
              <div style="font-size: 12.5px; line-height: 1.5;">
                <div class="muted" style="margin-bottom: 4px;">改后：</div>
                <div style="white-space: pre-wrap;">{{ rewriteResult.rewritten }}</div>
              </div>
            </div>
          </div>
        </div>

        <div class="card stack" style="gap: 12px;">
          <div class="card-head" style="margin: 0;">
            <h2 class="card-title">10 题黄金评测集</h2>
            <span class="muted">跑规则评测 (0 Token) 或含 LLM 改写评测</span>
          </div>
          <div class="row" style="gap: 10px;">
            <button class="btn primary" type="button" :disabled="evalRunning" @click="runEval(false)">
              {{ evalRunning ? '评测中…' : '跑规则评测 (0 Token)' }}
            </button>
            <button class="btn" type="button" :disabled="evalRunning" @click="runEval(true)">
              {{ evalRunning ? '评测中…' : '含 LLM 改写评测' }}
            </button>
          </div>
          <div v-if="evalResult" class="stack" style="gap: 8px;">
            <div class="row" style="gap: 12px;">
              <span>平均改前分：<strong>{{ evalResult.avg_before_score ?? '?' }}</strong></span>
              <span>平均改后分：<strong>{{ evalResult.avg_after_score ?? '?' }}</strong></span>
              <span>回退率：<strong>{{ evalResult.rollback_rate != null ? (evalResult.rollback_rate * 100).toFixed(1) : '?' }}%</strong></span>
            </div>
            <table v-if="evalResult.items?.length" class="tbl">
              <thead>
                <tr>
                  <th>#</th>
                  <th>改前分</th>
                  <th>改后分</th>
                  <th>回退</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(item, idx) in evalResult.items" :key="item.id || idx">
                  <td>{{ idx + 1 }}</td>
                  <td>{{ item.before_score ?? '?' }}</td>
                  <td>{{ item.after_score ?? '?' }}</td>
                  <td><span :class="['badge', item.rolled_back ? 'err' : 'ok']">{{ item.rolled_back ? '是' : '否' }}</span></td>
                </tr>
              </tbody>
            </table>
            <div v-else class="muted">评测集暂无可展示明细。</div>
          </div>
        </div>
      </div>

      <!-- 版本快照与回滚 -->
      <div v-show="activeTab === 'snapshots'" class="stack">
        <div v-if="!isAdmin" class="muted" style="font-size: 12px; margin-bottom: 8px;">全局规则审核与回滚仅限管理员</div>
        <div class="card stack" style="gap: 10px;">
          <div class="card-head" style="margin: 0;">
            <h2 class="card-title">版本快照</h2>
            <button class="btn sm" type="button" :disabled="corpusLoading" @click="loadCorpus">刷新</button>
          </div>
          <div v-if="corpus.snapshots.length" class="stack" style="gap: 8px;">
            <div v-for="snap in corpus.snapshots" :key="snap.id" class="card" style="padding: 12px; background: var(--surface-2);">
              <div class="row" style="gap: 12px; margin-bottom: 6px;">
                <strong>{{ snap.reason || '未注明原因' }}</strong>
                <span class="muted">{{ snap.created_at || '?' }}</span>
              </div>
              <div class="muted" style="font-size: 11.5px; margin-bottom: 8px;">
                样例 {{ snap.example_count ?? '?' }} 条 · 规则 {{ snap.rule_count ?? '?' }} 条
              </div>
              <div class="row" style="justify-content: flex-end;">
                <button v-if="isAdmin" class="btn sm ghost" type="button" :disabled="rollbackRunning" @click="rollback(snap.id, snap.reason)">
                  回滚到此版本
                </button>
                <span v-else class="muted" style="font-size: 12px;">仅管理员</span>
              </div>
            </div>
          </div>
          <div v-else class="muted">暂无快照。</div>
        </div>
      </div>
    </template>
  </div>
</template>