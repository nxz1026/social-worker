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
  draft: { text: '编辑中', tone: 'muted' },
  submitted: { text: '等待督导看稿', tone: 'warn' },
  changes_requested: { text: '待补充修改', tone: 'err' },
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
  { key: 'pre_pack', title: '① 活动前备料', desc: '计划书 · 通知 · 签到表/空问卷' },
  { key: 'post_pack', title: '② 活动后出稿', desc: '带图简报 · 监督记录 · 总结报告' },
  { key: 'finance_pack', title: '③ 月底报账核对', desc: '决算表 · 发票明细 · 贴心核验' },
] as const;
