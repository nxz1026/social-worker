export const LLM_TASK_BY_TPL = {
  '计划书': 'plan',
  '简报': 'brief',
  '总结报告': 'summary',
  '监督记录': 'supervision',
  '活动通知': 'notice',
};
export const REQUIRED_LLM_TASKS = ['plan', 'brief', 'summary', 'supervision'];

export { LLM_TASK_BY_TPL as llmTaskByTpl, REQUIRED_LLM_TASKS as requiredLlmTasks };

export const WF_LABELS: Record<string, { text: string; tone: 'muted' | 'warn' | 'err' | 'ok' }> = {
  draft: { text: '草稿中', tone: 'muted' },
  submitted: { text: '待督导审阅', tone: 'warn' },
  changes_requested: { text: '驳回待改', tone: 'err' },
  approved: { text: '已审通过', tone: 'ok' },
};

export const UNIT_KIND_LABELS: Record<string, string> = {
  activity: '社区活动',
  group: '连续小组',
  group_session: '小组分节',
  case: '专业个案',
};

export const BUDGET_CATEGORIES = ['活动物资费', '广告宣传费', '劳务费', '培训物资费', '其他费用'];

export const PULSE_PACKS = [
  { key: 'pre_pack', title: '① 生成活动前备料包', desc: '计划书 · 通知 · 带表头签到表/空问卷' },
  { key: 'post_pack', title: '② 出齐简报与总结', desc: '同源带图简报 · 监督记录 · 总结报告' },
  { key: 'finance_pack', title: '③ 生成决算并体检', desc: '决算表 · 发票明细表 · 红黄灯校验' },
] as const;
