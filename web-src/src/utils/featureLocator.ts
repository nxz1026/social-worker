import type { Router } from 'vue-router';
import { notifyPet } from '@/api/swHost';
import { miscApi, v7Api, type ProjectSummary } from '@/api/v7';
import { session, toggleTheme, toast, triggerNavGuide, type WorkbenchStep } from '@/stores/session';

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

const STATIC_CATALOG: LocatorItem[] = [
  {
    id: 'dashboard',
    title: '今日工作台',
    subtitle: '查看待办、红黄灯提醒与活跃项目',
    badge: '页面',
    keywords: ['首页', '工作台', '待办', '红灯', '黄灯', '提醒', '总览', '驾驶舱'],
    route: '/dashboard',
  },
  {
    id: 'new-project',
    title: '新建项目 / 上传项目书',
    subtitle: '上传项目书后自动拆解指标与活动清单',
    badge: '操作',
    keywords: ['新建项目', '创建项目', '上传项目书', '项目书', '申报书', '拆活动', '建项目', '新项目'],
    action: 'new-project',
  },
  {
    id: 'step-pre',
    title: '活动前准备（计划书 / 通知 / 签到表）',
    subtitle: '填基本时间和地点，一键出齐备料文档',
    badge: '步骤①',
    keywords: ['活动前', '备料', '计划书', '方案', '活动通知', '通知', '签到表', '满意度调查表', '空问卷', '预备', '开活动前'],
    step: 'pre',
    highlightKey: 'pack',
    needsActiveUnit: true,
  },
  {
    id: 'doc-plan',
    title: '计划书',
    subtitle: '位于活动工作台 →「① 活动前准备」',
    badge: '文档',
    keywords: ['计划书', '活动计划', '方案书', '写计划'],
    step: 'pre',
    highlightKey: 'plan',
    needsActiveUnit: true,
  },
  {
    id: 'doc-notice',
    title: '活动通知',
    subtitle: '位于活动工作台 →「① 活动前准备」',
    badge: '文档',
    keywords: ['活动通知', '通知', '海报文字', '发通知'],
    step: 'pre',
    highlightKey: 'notice',
    needsActiveUnit: true,
  },
  {
    id: 'doc-signin',
    title: '签到表 / 满意度空表',
    subtitle: '位于活动工作台 →「① 活动前准备」',
    badge: '文档',
    keywords: ['签到表', '签到', '满意度', '问卷', '调查表'],
    step: 'pre',
    highlightKey: 'signin',
    needsActiveUnit: true,
  },
  {
    id: 'step-post',
    title: '活动后写简报 / 传照片 / 记速记',
    subtitle: '丢入现场照片或记两句反馈，一键生成带图简报',
    badge: '步骤②',
    keywords: ['活动后', '写简报', '简报', '传照片', '上传照片', '照片', '速记', '总结', '总结报告', '监督记录', '出稿', '写材料', '交差'],
    step: 'post',
    highlightKey: 'brief',
    needsActiveUnit: true,
  },
  {
    id: 'doc-brief',
    title: '活动简报',
    subtitle: '位于活动工作台 →「② 活动后写简报」',
    badge: '文档',
    keywords: ['简报', '新闻稿', '报道', '推文', '写简报'],
    step: 'post',
    highlightKey: 'brief',
    needsActiveUnit: true,
  },
  {
    id: 'doc-supervision',
    title: '监督记录',
    subtitle: '位于活动工作台 →「② 活动后写简报」',
    badge: '文档',
    keywords: ['监督记录', '督导记录', '监督', '评估表'],
    step: 'post',
    highlightKey: 'supervision',
    needsActiveUnit: true,
  },
  {
    id: 'doc-summary',
    title: '总结报告',
    subtitle: '位于活动工作台 →「② 活动后写简报」',
    badge: '文档',
    keywords: ['总结报告', '总结', '活动总结', '复盘'],
    step: 'post',
    highlightKey: 'summary',
    needsActiveUnit: true,
  },
  {
    id: 'step-finance',
    title: '报账与交差（决算表 / 发票明细）',
    subtitle: '拖入电子发票 PDF，自动汇总并核对经费',
    badge: '步骤③',
    keywords: ['报账', '报销', '决算', '决算表', '发票', '发票明细', '经费', '支出', '买东西', '物资', '核对', '多少钱', '金额'],
    step: 'finance',
    highlightKey: 'settlement',
    needsActiveUnit: true,
  },
  {
    id: 'export',
    title: '导出到桌面 / 导出压缩包',
    subtitle: '活动页右上角「导出」按钮，整项目在项目空间导出',
    badge: '操作',
    keywords: ['导出', '下载', '压缩包', 'zip', '打包', '验收包', '归档', '交材料', '导出到桌面'],
    highlightKey: 'export',
    needsActiveUnit: true,
  },
  {
    id: 'submit-review',
    title: '提交督导审阅',
    subtitle: '活动页右上角主按钮，有红灯需先处理完',
    badge: '操作',
    keywords: ['提交', '审阅', '督导', '审核', '通过', '驳回', '交差'],
    highlightKey: 'submit',
    needsActiveUnit: true,
  },
  {
    id: 'people',
    title: '人员通讯录',
    subtitle: '查看居民、志愿者与跟进记录（侧栏「更多工具」）',
    badge: '工具',
    keywords: ['通讯录', '人员', '居民', '名单', '电话', '手机号', '志愿者', '跟进', '走访', '联系人'],
    route: '/people',
  },
  {
    id: 'kb',
    title: '知识中心 / 政策法规',
    subtitle: '搜索机构文档、制度与政策资料（侧栏「更多工具」）',
    badge: '工具',
    keywords: ['知识库', '知识中心', '政策', '法规', '资料', '文件', '制度', '范文', '参考'],
    route: '/kb',
  },
  {
    id: 'templates',
    title: '模板与套系',
    subtitle: '查看与管理 Word / Excel 模板（侧栏「更多工具」）',
    badge: '工具',
    keywords: ['模板', '套系', 'word模板', 'excel模板', '格式', '表头', '表格模板'],
    route: '/templates',
  },
  {
    id: 'settings',
    title: '个人中心（密码 / 飞书绑定 / 模型）',
    subtitle: '修改本人密码、绑定飞书、配置 AI 模型或密钥',
    badge: '设置',
    keywords: ['个人中心', '设置', '改密码', '密码', '飞书', '绑定', 'api key', 'token', '模型', 'key', '账号', '凭据'],
    route: '/settings',
  },
  {
    id: 'admin',
    title: '系统管理（用户与权限）',
    subtitle: '管理员增删用户、重置密码、查看审计日志',
    badge: '管理',
    keywords: ['系统管理', '用户管理', '权限', '后台', '审计', '日志', '新建用户', 'admin', '管理员'],
    route: '/admin',
    adminOnly: true,
  },
  {
    id: 'theme',
    title: '切换柔白 / 暖纸护眼 / 暗色主题',
    subtitle: '右上角主题按钮，看久了可以切暖纸护眼',
    badge: '快捷',
    keywords: ['主题', '护眼', '暖纸', '暗色', '夜间', '皮肤', '颜色', '背景'],
    action: 'toggle-theme',
  },
  {
    id: 'onboarding',
    title: '重看 3 步新手引导',
    subtitle: '30 秒快速了解怎么选活动、丢材料、一键出稿',
    badge: '帮助',
    keywords: ['引导', '新手', '教程', '不会用', '怎么用', '帮助', '入门', '说明'],
    action: 'onboarding',
  },
];

const NAV_INTENT_RE =
  /在哪|哪里|怎么找|入口|找不到|怎么用|在哪改|在哪看|在哪导|去哪|怎么新建|怎么上传|怎么写|怎么报销|怎么导|位置|怎么开/;

export function isNavigationIntent(text: string): boolean {
  const s = text.trim();
  if (!s || s.length > 48) return false;
  return NAV_INTENT_RE.test(s);
}

function normalizeQuery(raw: string): string {
  return raw
    .trim()
    .toLowerCase()
    .replace(/[？?！!。.,，\s]+/g, '')
    .replace(/(在哪里|在哪儿|在哪|怎么找|入口在哪|入口|找不到|去哪找|去哪|怎么用|怎么开|请问|帮我找|帮我看看)/g, '');
}

function inferStepFromText(q: string): WorkbenchStep | undefined {
  if (/计划书|通知|签到|满意度|活动前|备料/.test(q)) return 'pre';
  if (/简报|照片|速记|总结|监督|活动后/.test(q)) return 'post';
  if (/决算|发票|报销|报账|经费|支出/.test(q)) return 'finance';
  return undefined;
}

function scoreStaticItem(item: LocatorItem, rawLow: string, cleanQ: string): number {
  if (!rawLow && !cleanQ) return 0;
  let score = 0;
  const titleLow = item.title.toLowerCase();
  const subLow = item.subtitle.toLowerCase();
  if (cleanQ && titleLow.includes(cleanQ)) score += 10;
  if (cleanQ && subLow.includes(cleanQ)) score += 4;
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
    if (score > 0) {
      out.push({ score, item: it });
    }
  }

  for (const p of opts.projects || []) {
    const names = [p.short_name, p.name].filter(Boolean).map((s) => String(s).toLowerCase());
    if (names.some((n) => (cleanQ && n.includes(cleanQ)) || rawLow.includes(n))) {
      out.push({
        score: 12,
        item: {
          id: `proj-${p.id}`,
          title: p.short_name || p.name,
          subtitle: `打开项目空间 · ${p.unit_count || 0} 个活动`,
          badge: '项目',
          keywords: [],
          route: `/projects/${encodeURIComponent(p.id)}`,
        },
      });
    }
  }

  out.sort((a, b) => b.score - a.score);
  return out.slice(0, 6).map((x) => x.item);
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
    try {
      const dash = await v7Api.dashboard();
      const recent = Array.isArray(dash.recent_units) ? dash.recent_units : [];
      for (const u of recent) {
        const title = String(u.title || '').toLowerCase();
        if (title && (title.includes(cleanQ) || cleanQ.includes(title))) {
          extra.push({
            id: `unit-${u.id}`,
            title: String(u.title),
            subtitle: `打开活动工作台${inferredStep ? '（直达对应步骤）' : ''}`,
            badge: '活动',
            keywords: [],
            route: `/units/${encodeURIComponent(u.id)}`,
            step: inferredStep,
          });
          if (extra.length >= 2) break;
        }
      }
    } catch {
      /* ignore */
    }

    try {
      const kb = await miscApi.kbSearch(cleanQ);
      const rows = Array.isArray(kb.items) ? kb.items : Array.isArray(kb.results) ? kb.results : [];
      if (rows.length > 0) {
        const firstTitle = String(rows[0].title || rows[0].name || '相关文档');
        extra.push({
          id: `kb-${cleanQ}`,
          title: `知识中心找到 ${rows.length} 份资料`,
          subtitle: `包含「${firstTitle}」等文档`,
          badge: '知识库',
          keywords: [],
          route: `/kb?q=${encodeURIComponent(cleanQ)}`,
        });
      }
    } catch {
      /* ignore */
    }
  }

  const seen = new Set<string>();
  return [...base, ...extra].filter((it) => {
    if (seen.has(it.id)) return false;
    seen.add(it.id);
    return true;
  }).slice(0, 7);
}

export async function executeLocatorItem(item: LocatorItem, router: Router): Promise<void> {
  if (item.action === 'new-project') {
    session.openNewProjectTick += 1;
    notifyPet('celebrate', '点这里传项目书就能建好啦～');
    return;
  }
  if (item.action === 'toggle-theme') {
    toggleTheme();
    toast('已切换界面主题', 'ok');
    return;
  }
  if (item.action === 'onboarding') {
    session.showOnboarding = true;
    return;
  }
  if (item.action === 'open-copilot') {
    session.copilotOpen = true;
    return;
  }

  if (item.route) {
    await router.push(item.route);
    if (item.step || item.highlightKey) {
      window.setTimeout(() => {
        triggerNavGuide({ step: item.step, highlightKey: item.highlightKey, message: item.title });
      }, 120);
    }
    notifyPet('celebrate', `带您找到「${item.title}」啦 ✨`);
    return;
  }

  if (item.needsActiveUnit) {
    if (session.activeUnitId) {
      const target = `/units/${encodeURIComponent(session.activeUnitId)}`;
      if (router.currentRoute.value.path !== target) {
        await router.push(target);
      }
      window.setTimeout(() => {
        triggerNavGuide({ step: item.step, highlightKey: item.highlightKey, message: item.title });
      }, 120);
      toast(`已定位到「${item.title}」`, 'ok');
      notifyPet('celebrate', `就在高亮的位置哦 ✨`);
      return;
    }

    const firstProj = session.projects[0];
    if (firstProj) {
      await router.push(`/projects/${encodeURIComponent(firstProj.id)}`);
      toast(`先点开一个活动，就能看到「${item.title}」`, 'info');
      notifyPet('thinking', '先在项目里点开一场活动吧～');
    } else {
      await router.push('/dashboard');
      toast(`先在左上角新建项目并打开活动，即可使用「${item.title}」`, 'info');
    }
  }
}
