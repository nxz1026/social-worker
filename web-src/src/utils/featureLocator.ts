import type { Router } from 'vue-router';
import { miscApi, v7Api, type ProjectSummary } from '@/api/v7';
import { requestUnitPicker, session, toggleTheme, toast, triggerNavGuide, type WorkbenchStep } from '@/stores/session';

export interface LocatorItem {
  id: string;
  title: string;
  subtitle: string;
  badge: string;
  keywords: string[];
  route?: string;
  step?: WorkbenchStep;
  highlightKey?: string;
  needsActiveUnit?: boolean;
  action?: 'new-project' | 'toggle-theme' | 'onboarding' | 'open-copilot';
  adminOnly?: boolean;
}

const loc = (
  id: string, title: string, subtitle: string, badge: string, keywords: string[], extra: Partial<LocatorItem>,
): LocatorItem => ({ id, title, subtitle, badge, keywords, ...extra });

const STATIC_CATALOG: LocatorItem[] = [
  loc('dashboard', '今日工作台', '查看待办、红黄灯提醒与活跃项目', '页面', ['首页', '工作台', '待办', '红灯', '黄灯', '提醒', '总览', '驾驶舱'], { route: '/dashboard' }),
  loc('new-project', '新建项目 / 上传项目书', '上传项目书后自动拆解指标与活动清单', '操作', ['新建项目', '创建项目', '上传项目书', '项目书', '申报书', '拆活动', '建项目', '新项目'], { action: 'new-project' }),
  loc('step-pre', '活动前准备（计划书 / 通知 / 签到表）', '填基本时间和地点，一键出齐备料文档', '步骤①', ['活动前', '备料', '计划书', '方案', '活动通知', '通知', '签到表', '满意度调查表', '空问卷', '预备', '开活动前'], { step: 'pre', highlightKey: 'pack', needsActiveUnit: true }),
  loc('doc-plan', '计划书', '位于活动工作台 →「① 活动前准备」', '文档', ['计划书', '活动计划', '方案书', '写计划'], { step: 'pre', highlightKey: 'plan', needsActiveUnit: true }),
  loc('doc-notice', '活动通知', '位于活动工作台 →「① 活动前准备」', '文档', ['活动通知', '通知', '海报文字', '发通知'], { step: 'pre', highlightKey: 'notice', needsActiveUnit: true }),
  loc('doc-signin', '签到表 / 满意度空表', '位于活动工作台 →「① 活动前准备」', '文档', ['签到表', '签到', '满意度', '问卷', '调查表'], { step: 'pre', highlightKey: 'signin', needsActiveUnit: true }),
  loc('step-post', '活动后写简报 / 传照片 / 记速记', '丢入现场照片或记两句反馈，一键生成带图简报', '步骤②', ['活动后', '写简报', '简报', '传照片', '上传照片', '照片', '速记', '总结', '总结报告', '监督记录', '出稿', '写材料', '交差'], { step: 'post', highlightKey: 'brief', needsActiveUnit: true }),
  loc('doc-brief', '活动简报', '位于活动工作台 →「② 活动后写简报」', '文档', ['简报', '新闻稿', '报道', '推文', '写简报'], { step: 'post', highlightKey: 'brief', needsActiveUnit: true }),
  loc('doc-supervision', '监督记录', '位于活动工作台 →「② 活动后写简报」', '文档', ['监督记录', '督导记录', '监督', '评估表'], { step: 'post', highlightKey: 'supervision', needsActiveUnit: true }),
  loc('doc-summary', '总结报告', '位于活动工作台 →「② 活动后写简报」', '文档', ['总结报告', '总结', '活动总结', '复盘'], { step: 'post', highlightKey: 'summary', needsActiveUnit: true }),
  loc('step-finance', '报账与交差（决算表 / 发票明细）', '拖入电子发票 PDF，自动汇总并核对经费', '步骤③', ['报账', '报销', '决算', '决算表', '发票', '发票明细', '经费', '支出', '买东西', '物资', '核对', '多少钱', '金额'], { step: 'finance', highlightKey: 'settlement', needsActiveUnit: true }),
  loc('export', '导出到桌面 / 导出压缩包', '活动页右上角「导出」按钮，整项目在项目空间导出', '操作', ['导出', '下载', '压缩包', 'zip', '打包', '验收包', '归档', '交材料', '导出到桌面'], { highlightKey: 'export', needsActiveUnit: true }),
  loc('submit-review', '提交督导审阅', '活动页右上角主按钮，有红灯需先处理完', '操作', ['提交', '审阅', '督导', '审核', '通过', '驳回', '交差'], { highlightKey: 'submit', needsActiveUnit: true }),
  loc('people', '居民通讯录', '查看居民、志愿者与跟进记录（侧栏常用工具）', '工具', ['通讯录', '人员', '居民', '名单', '电话', '手机号', '志愿者', '跟进', '走访', '联系人'], { route: '/people' }),
  loc('kb', '政策与资料库', '搜索机构文档、制度与政策资料（侧栏常用工具）', '工具', ['知识库', '知识中心', '政策', '法规', '资料', '文件', '制度', '范文', '参考'], { route: '/kb' }),
  loc('templates', '模板与套系', '查看与管理 Word / Excel 模板（仅管理员可见）', '工具', ['模板', '套系', 'word模板', 'excel模板', '格式', '表头', '表格模板'], { route: '/templates', adminOnly: true }),
  loc('admin', '系统管理（用户与权限）', '管理员增删用户、重置密码、查看审计日志', '管理', ['系统管理', '用户管理', '权限', '后台', '审计', '日志', '新建用户', 'admin', '管理员'], { route: '/admin', adminOnly: true }),
  loc('theme', '切换柔白 / 暖纸护眼 / 暗色主题', '右上角主题按钮，看久了可以切暖纸护眼', '快捷', ['主题', '护眼', '暖纸', '暗色', '夜间', '皮肤', '颜色', '背景'], { action: 'toggle-theme' }),
  loc('onboarding', '重看 3 步新手引导', '30 秒快速了解怎么选活动、丢材料、一键出稿', '帮助', ['引导', '新手', '教程', '不会用', '怎么用', '帮助', '入门', '说明'], { action: 'onboarding' }),
];

const NAV_INTENT_RE =
  /在哪|哪里|怎么找|入口|找不到|怎么用|在哪改|在哪看|在哪导|去哪|怎么新建|怎么上传|怎么写|怎么报销|怎么导|位置|怎么开/;

export function isNavigationIntent(text: string): boolean {
  const s = text.trim();
  return Boolean(s) && s.length <= 48 && NAV_INTENT_RE.test(s);
}

const normalizeQuery = (raw: string) =>
  raw.trim().toLowerCase().replace(/[？?！!。.,，\s]+/g, '').replace(/(在哪里|在哪儿|在哪|怎么找|入口在哪|入口|找不到|去哪找|去哪|怎么用|怎么开|请问|帮我找|帮我看看)/g, '');

function inferStepFromText(q: string): WorkbenchStep | undefined {
  if (/计划书|通知|签到|满意度|活动前|备料/.test(q)) return 'pre';
  if (/简报|照片|速记|总结|监督|活动后/.test(q)) return 'post';
  if (/决算|发票|报销|报账|经费|支出/.test(q)) return 'finance';
  return undefined;
}

function scoreStaticItem(item: LocatorItem, rawLow: string, cleanQ: string): number {
  let score = 0;
  if (cleanQ && item.title.toLowerCase().includes(cleanQ)) score += 10;
  if (cleanQ && item.subtitle.toLowerCase().includes(cleanQ)) score += 4;
  for (const kw of item.keywords) {
    const kl = kw.toLowerCase();
    if (cleanQ && kl === cleanQ) score += 16;
    else if (cleanQ && (kl.includes(cleanQ) || cleanQ.includes(kl))) score += 8;
    else if (rawLow.includes(kl)) score += 6;
  }
  return score;
}

export function searchFeaturesSync(
  query: string,
  opts: { isAdmin: boolean; activeUnitId?: string; projects?: ProjectSummary[] },
): LocatorItem[] {
  const rawLow = query.trim().toLowerCase();
  const cleanQ = normalizeQuery(query);
  if (!rawLow) return [];

  const out: Array<{ score: number; item: LocatorItem }> = [];
  for (const it of STATIC_CATALOG) {
    if (it.adminOnly && !opts.isAdmin) continue;
    const score = scoreStaticItem(it, rawLow, cleanQ);
    if (score > 0) out.push({ score, item: it });
  }
  for (const p of opts.projects || []) {
    const names = [p.short_name, p.name].filter(Boolean).map((s) => String(s).toLowerCase());
    if (names.some((n) => (cleanQ && n.includes(cleanQ)) || rawLow.includes(n))) {
      out.push({ score: 12, item: loc(`proj-${p.id}`, p.short_name || p.name, `打开项目空间 · ${p.unit_count || 0} 个活动`, '项目', [], { route: `/projects/${encodeURIComponent(p.id)}` }) });
    }
  }
  return out.sort((a, b) => b.score - a.score).slice(0, 6).map((x) => x.item);
}

export async function locateFeaturesAndDocs(
  query: string,
  opts: { isAdmin: boolean; activeUnitId?: string; projects?: ProjectSummary[] },
): Promise<LocatorItem[]> {
  const base = searchFeaturesSync(query, opts);
  const rawLow = query.trim().toLowerCase();
  const cleanQ = normalizeQuery(query);
  const extra: LocatorItem[] = [];
  const inferredStep = inferStepFromText(rawLow);

  if (cleanQ.length >= 2) {
    const [dashRes, kbRes] = await Promise.allSettled([
      v7Api.dashboard(),
      miscApi.kbSearch(cleanQ),
    ]);
    if (dashRes.status === 'fulfilled') {
      const dash = dashRes.value;
      for (const u of Array.isArray(dash.recent_units) ? dash.recent_units : []) {
        const title = String(u.title || '').toLowerCase();
        if (title && (title.includes(cleanQ) || cleanQ.includes(title))) {
          extra.push(loc(`unit-${u.id}`, String(u.title), `打开活动工作台${inferredStep ? '（直达对应步骤）' : ''}`, '活动', [], { route: `/units/${encodeURIComponent(u.id)}`, step: inferredStep }));
          if (extra.length >= 2) break;
        }
      }
    }
    if (kbRes.status === 'fulfilled') {
      const kb = kbRes.value;
      const rows = Array.isArray(kb.items) ? kb.items : Array.isArray(kb.results) ? kb.results : [];
      if (rows.length > 0) {
        extra.push(loc(`kb-${cleanQ}`, `知识中心找到 ${rows.length} 份资料`, `包含「${String(rows[0].title || rows[0].name || '相关文档')}」等文档`, '知识库', [], { route: `/kb?q=${encodeURIComponent(cleanQ)}` }));
      }
    }
  }

  const seen = new Set<string>();
  return [...base, ...extra].filter((it) => (seen.has(it.id) ? false : (seen.add(it.id), true))).slice(0, 7);
}

export async function executeLocatorItem(item: LocatorItem, router: Router): Promise<void> {
  if (item.action === 'new-project') { session.openNewProjectTick += 1; return; }
  if (item.action === 'toggle-theme') { toggleTheme(); toast('已切换界面主题', 'ok'); return; }
  if (item.action === 'onboarding') { session.showOnboarding = true; return; }
  if (item.action === 'open-copilot') { session.copilotOpen = true; return; }

  const guide = (step?: WorkbenchStep, highlightKey?: string) =>
    window.setTimeout(() => triggerNavGuide({ step, highlightKey, message: item.title }), 120);

  if (item.route) {
    await router.push(item.route);
    if (item.step || item.highlightKey) guide(item.step, item.highlightKey);
    return;
  }
  if (item.needsActiveUnit) {
    if (session.activeUnitId) {
      const target = `/units/${encodeURIComponent(session.activeUnitId)}`;
      if (router.currentRoute.value.path !== target) await router.push(target);
      guide(item.step, item.highlightKey);
      toast(`已定位到「${item.title}」`, 'ok');
      return;
    }
    requestUnitPicker(item);
  }
}
