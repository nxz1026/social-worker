import { apiFetch, apiFetchBlob, setStoredToken } from './http';

function qs(params: Record<string, string | number | boolean | undefined | null>): string {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== '') p.set(k, String(v));
  }
  const s = p.toString();
  return s ? `?${s}` : '';
}

export type UserRole = 'admin' | 'supervisor' | 'editor' | 'viewer';

export interface UserInfo {
  id: number;
  username: string;
  real_name?: string;
  role: UserRole | string;
  projects?: Record<string, string> | string[];
}

export interface ProjectSummary {
  id: string;
  slug: string;
  name: string;
  short_name: string;
  suite_id: string;
  period_start: string;
  period_end: string;
  total_budget: number;
  status: string;
  has_proposal_doc?: boolean;
  proposal_warning?: string;
  unit_count?: number;
  approved_count?: number;
  red_count?: number;
  amber_count?: number;
  pending_inbox_count?: number;
  budget_execution_rate?: number;
  total_spent?: number;
  days_until_end?: number | null;
  ledger?: ProjectLedger;
}

export interface BudgetLine {
  id?: string;
  category: string;
  planned_amount: number;
  spent_amount?: number;
  remaining_amount?: number;
  execution_rate?: number;
  over_budget?: boolean;
}

export interface IndicatorItem {
  id?: string;
  name: string;
  unit_kind: string;
  target_units: number;
  target_sessions?: number;
  target_people: number;
  planned_budget?: number;
  created_units?: number;
  approved_units?: number;
  actual_people?: number;
  unit_rate?: number;
  people_rate?: number;
}

export interface ProjectLedger {
  project_id: string;
  total_budget: number;
  total_spent: number;
  total_remaining: number;
  budget_execution_rate: number;
  budget_lines: BudgetLine[];
  indicators: IndicatorItem[];
  days_until_end: number | null;
  warnings: string[];
}

export interface ServiceUnit {
  id: string;
  project_id: string;
  indicator_id: string | null;
  parent_unit_id: string | null;
  unit_kind: 'activity' | 'group' | 'group_session' | 'case' | string;
  seq_no: number;
  session_no: number | null;
  code: string;
  title: string;
  case_person_id: number | null;
  case_pseudonym: string;
  case_stage?: string;
  workflow_stage: string;
  workflow_note: string;
  workflow_by: string;
  occurred_date?: string;
  actual_count?: number | null;
  settled_amount?: number | null;
  facts_rev?: number;
  updated_at?: string;
  deleted_at?: string | null;
  na_deliverables?: string[];
  red_count?: number;
  amber_count?: number;
  pending_inbox_count?: number;
  workflow_at?: string;
}

export interface UnitFacts {
  unit_id: string;
  facts_rev: number;
  occurred_date: string;
  time_range: string;
  location: string;
  target_audience: string;
  leader_name: string;
  worker_names: string;
  expected_count: number | null;
  actual_count: number | null;
  volunteer_count: number | null;
  questionnaire_count: number | null;
  satisfaction_score: number | null;
  planned_budget: number | null;
  settled_amount: number | null;
  highlights: string[];
  plan_payload: Record<string, unknown>;
}

export interface UnitExpense {
  id?: string;
  budget_category: string;
  item_name: string;
  spec: string;
  quantity: number;
  unit_price: number;
  amount: number;
  merchant?: string;
  invoice_no?: string;
  invoice_date?: string;
  is_consumable?: boolean;
}

export interface AssetItem {
  id: string;
  orig_filename: string;
  media_kind: string;
  mime_type: string;
  byte_size: number;
  sha256: string;
  invoice_no: string;
  ocr_text: string;
  created_at?: string;
  extracted_meta: {
    collection_key?: string;
    matched_items?: string[];
    signed_for?: string;
    [k: string]: unknown;
  };
}

export interface DeliverableItem {
  id: string;
  deliverable_key: string;
  current_asset_id: string | null;
  signed_asset_id: string | null;
  source: string;
  review_status?: string;
  based_on_facts_rev: number | null;
  history_asset_ids: string[];
  updated_at?: string;
  created_at?: string;
}

export interface ReviewComment {
  id: string;
  unit_id: string;
  deliverable_key: string;
  author_id?: number | null;
  author_name: string;
  action: string;
  content: string;
  created_at: string;
}

export interface ProjectCatalogItem {
  id: string;
  slug: string;
  name: string;
  short_name: string;
  status: string;
}

export interface AgencyAiConfig {
  source: 'agency' | 'env' | 'none' | string;
  llm: {
    base_url: string;
    api_key?: string;
    has_api_key: boolean;
    model_id: string;
  };
}

export interface ProjectExpenseItem {
  id: string;
  project_id?: string;
  scope: 'project' | 'unit' | string;
  unit_id: string | null;
  unit_title: string;
  item_name: string;
  budget_category: string;
  amount: number;
  incurred_date: string;
  reimbursement_status: 'unclaimed' | 'submitted' | 'paid' | string;
  note: string;
  invoice_asset_id?: string | null;
}

export interface ProjectExpensesResponse {
  total_amount: number;
  by_status: { unclaimed: number; submitted: number; paid: number };
  count: number;
  items: ProjectExpenseItem[];
}

export interface ProposalPreview {
  filename: string;
  meta: {
    name: string;
    short_name: string;
    funder: string;
    leader_name: string;
    period_start: string;
    period_end: string;
    total_budget: number;
  };
  budget_lines: Array<Record<string, unknown>>;
  indicators: Array<Record<string, unknown>>;
  suggested_units: Array<{ title: string; seq_no?: number; planned_budget?: number; unit_kind?: string }>;
  warnings: string[];
}

export interface GenerateCatalogPayload {
  title?: string;
  project_code?: string;
  worker_names?: string;
  leader_name?: string;
  archiver?: string;
  archive_date?: string;
  force?: boolean;
  save_as_deliverable?: boolean;
}

export interface GenerateCatalogResult {
  ok: boolean;
  unit_id: string;
  filename: string;
  asset: AssetItem | null;
  deliverable: DeliverableItem | null;
  meta: {
    unit_id: string;
    project_id: string;
    suite_id: string;
    title: string;
    project_name: string;
    project_code: string;
    worker_names: string;
    leader_name: string;
    archiver: string;
    archive_date: string;
    archive_date_raw: string;
    item_count: number;
    archived_count: number;
    items: Array<{
      seq: number;
      name: string;
      key: string | null;
      archiver: string;
      remark: string;
      archived: boolean;
      na: boolean;
    }>;
  };
  download_url: string;
  asset_download_url?: string | null;
  preview_url?: string | null;
}

export interface SatisfactionEntry {
  file: string;
  page?: number | null;
  score: number | null;
  satisfied?: boolean | null;
  dims?: number[] | null;
  gains?: string[];
  opinion?: string;
  blank?: boolean;
  method?: string;
}

export interface SatisfactionResponse {
  unit_id: string;
  entries: SatisfactionEntry[];
  stats: Record<string, unknown>;
  detail_rows: Array<Record<string, string>>;
  facts: {
    actual_count: number | null;
    questionnaire_count: number | null;
    satisfaction_score: number | null;
    facts_rev?: number;
  };
  summary_deliverable: (DeliverableItem & { download_url?: string | null; preview_url?: string | null }) | null;
  warnings?: string[];
}

export interface ExportPackJob {
  job_id: string;
  project_id?: string;
  status: string;
  filename?: string;
  size_bytes?: number;
  error?: string;
  created_at?: string;
  finished_at?: string;
  download_url?: string;
}

export interface ProjectDeliverableChecklistItem {
  key: string;
  seq?: number;
  name?: string;
  export_dir?: string;
  deliverable?: Record<string, unknown> | null;
  asset?: AssetItem | Record<string, unknown> | null;
  status: string;
}

export interface AuditFinding {
  rule_code: string;
  level: 'red' | 'amber';
  title: string;
  detail: string;
  fingerprint?: string;
  item_name?: string;
  amount?: number;
  actions?: string[];
  dismissed_reason?: string;
}

export interface AuditReport {
  unit_id: string;
  red_lights: AuditFinding[];
  amber_lights: AuditFinding[];
  dismissed: AuditFinding[];
  can_submit_review: boolean;
  summary: { red_count: number; amber_count: number; dismissed_count: number };
}

export interface InboxItem {
  id: string;
  detected_kind: string;
  confidence: number;
  raw_text: string;
  status: string;
  asset_id: string | null;
  proposed_action: Record<string, unknown>;
  created_at: string;
}

export type CalendarItemKind = 'unit' | 'deadline' | 'followup';

export interface CalendarItem {
  id: string;
  kind: CalendarItemKind | string;
  title: string;
  date: string;
  project_id: string;
  project_name: string;
  status: string;
  route: string;
}

export interface CalendarResponse {
  total: number;
  items: CalendarItem[];
}

export interface IcsTokenResponse {
  token: string;
  ics_path: string;
}

export interface NotificationItem {
  id: number;
  kind: string;
  title: string;
  body: string;
  route: string;
  read_at: string;
  created_at: string;
}

export interface NotificationsResponse {
  unread_count: number;
  items: NotificationItem[];
}

export type ReportKind = 'quarterly' | 'midterm' | 'final' | 'progress_table' | 'media_list';

export interface GenerateReportBody {
  report_kind: ReportKind;
  date_start?: string;
  date_end?: string;
  title?: string;
  save_as_deliverable?: boolean;
}

export interface BlobDownloadResult {
  blob: Blob;
  filename: string;
  contentType: string;
  headers: Headers;
}

export type CaseStage = 'intake' | 'assessment' | 'plan' | 'intervention' | 'evaluation' | 'closed';

export interface GroupAttendanceMatrix {
  group_unit_id: string;
  group_title: string;
  sessions: Array<{ id: string; session_no: number; title: string }>;
  members: Array<{ person_id: number; name: string }>;
  matrix: Array<{
    person_id: number;
    name: string;
    marks: boolean[];
    present_count: number;
    attendance_rate: number;
  }>;
  avg_attendance_rate: number;
}

export interface UnitWorkspace {
  project: ProjectSummary;
  unit: ServiceUnit;
  profile: {
    unit_kind: string;
    packs: Record<string, string[]>;
    deliverables: Array<Record<string, unknown>>;
  };
  facts: UnitFacts;
  notes: Array<{ id: string; source: string; author: string; content: string; created_at: string }>;
  expenses: UnitExpense[];
  photo_slots: Array<{ id: string; doc_key: string; slot_role: string; slot_seq: number; asset_id: string; caption: string; matched_items: string[] }>;
  participants: Array<{ person_id: number; role: string; attended: boolean; note: string }>;
  deliverables: DeliverableItem[];
  assets: AssetItem[];
  inbox_pending: InboxItem[];
  review_comments?: ReviewComment[];
  audit: AuditReport;
}

export const authApi = {
  async login(username: string, password: string, clientType = 'web') {
    const res = await apiFetch<{
      token: string;
      username: string;
      role: string;
      client_type?: string;
      ttl_hours?: number;
      user?: UserInfo;
    }>('/login', {
      method: 'POST',
      body: { username, password, client_type: clientType },
      noAuthRedirect: true,
    });
    if (res.token) setStoredToken(res.token);
    return res;
  },
  me() {
    return apiFetch<UserInfo>('/me');
  },
  logout() {
    return apiFetch('/logout', { method: 'POST', noAuthRedirect: true }).catch(() => ({}));
  },
};

export const v7Api = {
  dashboard() {
    return apiFetch<{
      summary: { project_count: number; unit_count: number; approved_count: number; todo_count: number; total_budget: number; total_spent: number };
      projects: ProjectSummary[];
      todos: Array<{ priority: string; kind: string; project_id: string; project_name: string; unit_id: string; title: string; detail: string }>;
      recent_units: ServiceUnit[];
    }>('/v7/dashboard');
  },
  listProjects() {
    return apiFetch<{ total: number; items: ProjectSummary[] }>('/v7/projects');
  },
  createProject(body: Record<string, unknown>) {
    return apiFetch<ProjectSummary>('/v7/projects', { method: 'POST', body });
  },
  createProjectFromDocx(file: File, suiteId = '') {
    const fd = new FormData();
    fd.append('file', file);
    return apiFetch<{
      project: ProjectSummary;
      indicators?: IndicatorItem[];
      created_units?: ServiceUnit[];
      warnings: string[];
    }>(
      `/v7/projects/from-docx${suiteId ? `?suite_id=${encodeURIComponent(suiteId)}` : ''}`,
      { method: 'POST', body: fd },
    );
  },
  uploadProjectProposal(projectId: string, file: File) {
    const fd = new FormData();
    fd.append('file', file);
    return apiFetch<{
      project: ProjectSummary;
      indicators?: IndicatorItem[];
      created_units?: ServiceUnit[];
      warnings: string[];
    }>(`/v7/projects/${encodeURIComponent(projectId)}/proposal`, { method: 'POST', body: fd });
  },
  deleteUnitAsset(unitId: string, assetId: string) {
    return apiFetch<{ ok: boolean; asset_id: string; audit: AuditReport }>(
      `/v7/units/${encodeURIComponent(unitId)}/assets/${encodeURIComponent(assetId)}`,
      { method: 'DELETE' },
    );
  },
  getProject(id: string) {
    return apiFetch<{
      project: ProjectSummary;
      budget_lines: BudgetLine[];
      indicators: IndicatorItem[];
      project_deliverables: Array<Record<string, unknown>>;
      ledger: ProjectLedger;
      units: ServiceUnit[];
    }>(`/v7/projects/${encodeURIComponent(id)}`);
  },
  updateProject(id: string, body: Record<string, unknown>) {
    return apiFetch(`/v7/projects/${encodeURIComponent(id)}`, { method: 'PATCH', body });
  },
  createUnit(projectId: string, body: Record<string, unknown>) {
    return apiFetch<{ unit?: ServiceUnit; group?: ServiceUnit; sessions?: ServiceUnit[] }>(
      `/v7/projects/${encodeURIComponent(projectId)}/units`,
      { method: 'POST', body },
    );
  },
  getUnit(unitId: string) {
    return apiFetch<UnitWorkspace>(`/v7/units/${encodeURIComponent(unitId)}`);
  },
  updateUnit(unitId: string, body: Record<string, unknown>) {
    return apiFetch<{ unit: ServiceUnit }>(`/v7/units/${encodeURIComponent(unitId)}`, { method: 'PATCH', body });
  },
  patchFacts(unitId: string, body: Record<string, unknown>) {
    return apiFetch<{ facts: UnitFacts; changed: boolean; audit: AuditReport; expenses: UnitExpense[] }>(
      `/v7/units/${encodeURIComponent(unitId)}/facts`,
      { method: 'PATCH', body },
    );
  },
  addNote(unitId: string, content: string, source = 'web') {
    return apiFetch(`/v7/units/${encodeURIComponent(unitId)}/notes`, { method: 'POST', body: { content, source } });
  },
  putParticipants(unitId: string, items: Array<{ person_id: number; role?: string; attended?: boolean }>) {
    return apiFetch(`/v7/units/${encodeURIComponent(unitId)}/participants`, { method: 'PUT', body: { items } });
  },
  removeParticipant(unitId: string, personId: number) {
    return apiFetch<{ ok: boolean }>(
      `/v7/units/${encodeURIComponent(unitId)}/participants/${encodeURIComponent(String(personId))}`,
      { method: 'DELETE' },
    );
  },
  workflow(unitId: string, action: 'submit' | 'approve' | 'reject' | 'reopen', comment = '') {
    return apiFetch<{ unit: ServiceUnit; audit?: AuditReport }>(
      `/v7/units/${encodeURIComponent(unitId)}/workflow`,
      { method: 'POST', body: { action, comment } },
    );
  },
  uploadInbox(unitId: string, files: File[], rawText = '', autoApply = false) {
    const fd = new FormData();
    for (const f of files) fd.append('files', f);
    if (rawText) fd.append('raw_text', rawText);
    fd.append('auto_apply', autoApply ? 'true' : 'false');
    return apiFetch<{ items: InboxItem[]; audit: AuditReport }>(
      `/v7/units/${encodeURIComponent(unitId)}/inbox`,
      { method: 'POST', body: fd },
    );
  },
  resolveInbox(inboxId: string, decision: 'apply' | 'dismiss') {
    return apiFetch<{ item: InboxItem; audit: AuditReport }>(
      `/v7/inbox/${encodeURIComponent(inboxId)}/resolve`,
      { method: 'POST', body: { decision } },
    );
  },
  runPack(
    unitId: string,
    packKind: string,
    opts: {
      force_overwrite_keys?: string[];
      de_ai?: boolean;
      use_llm?: boolean;
      dry_run?: boolean;
      style?: string;
      keys?: string[];
    } = {},
  ) {
    return apiFetch<{ result: Record<string, unknown>; audit: AuditReport }>(
      `/v7/units/${encodeURIComponent(unitId)}/packs/${encodeURIComponent(packKind)}`,
      { method: 'POST', body: opts },
    );
  },
  rollbackDeliverable(unitId: string, key: string, opts: { force?: boolean; reason?: string } = {}) {
    return apiFetch(`/v7/units/${encodeURIComponent(unitId)}/deliverables/${encodeURIComponent(key)}/rollback`, {
      method: 'POST',
      body: opts,
    });
  },
  generateUnitCatalog(unitId: string, body: GenerateCatalogPayload = {}) {
    return apiFetch<GenerateCatalogResult>(`/v7/units/${encodeURIComponent(unitId)}/catalog`, {
      method: 'POST',
      body,
    });
  },
  getUnitSatisfaction(unitId: string) {
    return apiFetch<SatisfactionResponse>(`/v7/units/${encodeURIComponent(unitId)}/satisfaction`);
  },
  putUnitSatisfaction(unitId: string, entries: SatisfactionEntry[], opts: { auto_fill?: boolean; force_fill?: boolean } = {}) {
    return apiFetch<SatisfactionResponse & { ok: boolean; audit: AuditReport }>(
      `/v7/units/${encodeURIComponent(unitId)}/satisfaction`,
      { method: 'PUT', body: { entries, ...opts } },
    );
  },
  scanUnitSatisfaction(
    unitId: string,
    body: { asset_id?: string; use_vlm?: boolean; overwrite_manual?: boolean; auto_fill?: boolean; force_fill?: boolean } = {},
  ) {
    return apiFetch<SatisfactionResponse & { ok: boolean; page_count: number; valid_count: number; blank_count: number; audit: AuditReport }>(
      `/v7/units/${encodeURIComponent(unitId)}/satisfaction/scan`,
      { method: 'POST', body },
    );
  },
  fillUnitSatisfaction(unitId: string, force = false) {
    return apiFetch<{ ok: boolean; unit_id: string; filename: string; download_url: string | null; preview_url: string | null; stats: Record<string, unknown> }>(
      `/v7/units/${encodeURIComponent(unitId)}/satisfaction/fill`,
      { method: 'POST', body: { force } },
    );
  },
  scanUnitSignin(unitId: string, body: { asset_id?: string; apply_to_facts?: boolean } = {}) {
    return apiFetch<{ ok: boolean; unit_id: string; page_count: number; per_page_counts: number[]; detected_count: number; method: string; facts_updated: boolean; audit: AuditReport }>(
      `/v7/units/${encodeURIComponent(unitId)}/signin/scan`,
      { method: 'POST', body },
    );
  },
  dismissAudit(unitId: string, ruleCode: string, fingerprint: string, reason = '已核实无误') {
    return apiFetch<{ audit: AuditReport }>(
      `/v7/units/${encodeURIComponent(unitId)}/audit/dismiss`,
      { method: 'POST', body: { rule_code: ruleCode, fingerprint, reason } },
    );
  },
  updateAssetTags(assetId: string, matchedItems: string[], collectionKey?: string) {
    return apiFetch<AssetItem>(`/v7/assets/${encodeURIComponent(assetId)}/tags`, {
      method: 'PATCH',
      body: collectionKey ? { matched_items: matchedItems, collection_key: collectionKey } : { matched_items: matchedItems },
    });
  },
  transcribeAudio(file: Blob, filename = 'voice.webm') {
    const fd = new FormData();
    fd.append('file', file, filename);
    return apiFetch<{ ok: boolean; text: string }>('/sw/transcribe', { method: 'POST', body: fd });
  },
  getFeatures(): Promise<{ ppt_enabled: boolean; ai_tone_enabled: boolean; image_gen_enabled?: boolean }> {
    return apiFetch('/features');
  },
  generateUnitImage(
    unitId: string,
    body: {
      scene?: 'poster' | 'cover' | 'illustration';
      style?: 'warm_community' | 'modern_poster' | 'paper_cut' | 'watercolor';
      size?: '1024x1024' | '1024x1536' | '1536x1024';
      prompt?: string;
      model?: string;
    },
  ) {
    return apiFetch<{
      asset: AssetItem;
      model: string;
      size: string;
      prompt: string;
      revised_prompt: string;
      preview_url: string;
      download_url: string;
    }>(`/v7/units/${encodeURIComponent(unitId)}/ai-image`, { method: 'POST', body });
  },
  previewPpt(projectId: string, body: Record<string, unknown>) {
    return apiFetch(`/v7/projects/${encodeURIComponent(projectId)}/ppt/preview`, { method: 'POST', body });
  },
  planPpt(projectId: string, body: Record<string, unknown>) {
    return apiFetch(`/v7/projects/${encodeURIComponent(projectId)}/ppt/plan`, { method: 'POST', body });
  },
  submitPptJob(projectId: string, body: Record<string, unknown>) {
    return apiFetch<{ job_id: string; status: string }>(`/v7/projects/${encodeURIComponent(projectId)}/ppt/jobs`, { method: 'POST', body });
  },
  getPptJob(jobId: string) {
    return apiFetch<Record<string, unknown>>(`/v7/ppt/jobs/${encodeURIComponent(jobId)}`);
  },
  listUnits(projectId: string, includeDeleted = false) {
    const qs = includeDeleted ? '?include_deleted=true' : '';
    return apiFetch<{ total: number; items: ServiceUnit[] }>(
      `/v7/projects/${encodeURIComponent(projectId)}/units${qs}`,
    );
  },
  deleteUnit(unitId: string) {
    return apiFetch<{ ok: boolean; unit?: ServiceUnit }>(`/v7/units/${encodeURIComponent(unitId)}`, { method: 'DELETE' });
  },
  restoreUnit(unitId: string) {
    return apiFetch<{ ok: boolean; unit?: ServiceUnit }>(`/v7/units/${encodeURIComponent(unitId)}/restore`, { method: 'POST' });
  },
  batchWorkflow(
    projectId: string,
    unitIds: string[],
    action: 'submit' | 'approve' | 'reject' | 'reopen',
    comment = '',
  ) {
    return apiFetch<{ succeeded: string[]; failed: Array<{ unit_id: string; error: string }> }>(
      `/v7/projects/${encodeURIComponent(projectId)}/units/batch-workflow`,
      { method: 'POST', body: { unit_ids: unitIds, action, comment } },
    );
  },
  addReviewComment(unitId: string, content: string, deliverableKey = '') {
    return apiFetch<{ comment: ReviewComment; review_comments: ReviewComment[] }>(
      `/v7/units/${encodeURIComponent(unitId)}/review-comments`,
      { method: 'POST', body: { content, deliverable_key: deliverableKey } },
    );
  },
  uploadUnitDeliverable(unitId: string, key: string, file: File, slot: 'primary' | 'signed' = 'primary') {
    const fd = new FormData();
    fd.append('file', file, file.name);
    fd.append('slot', slot);
    return apiFetch<{ ok: boolean; asset: AssetItem; deliverable: DeliverableItem; audit: AuditReport }>(
      `/v7/units/${encodeURIComponent(unitId)}/deliverables/${encodeURIComponent(key)}/upload`,
      { method: 'POST', body: fd },
    );
  },
  setUnitDeliverableStatus(unitId: string, key: string, status: 'active' | 'na') {
    return apiFetch<{ ok: boolean; unit: ServiceUnit; deliverable: DeliverableItem }>(
      `/v7/units/${encodeURIComponent(unitId)}/deliverables/${encodeURIComponent(key)}/status`,
      { method: 'PATCH', body: { status } },
    );
  },
  uploadProjectDeliverable(projectId: string, key: string, file: File) {
    const fd = new FormData();
    fd.append('file', file, file.name);
    return apiFetch<{ ok: boolean; asset: AssetItem; deliverable: DeliverableItem }>(
      `/v7/projects/${encodeURIComponent(projectId)}/deliverables/${encodeURIComponent(key)}/upload`,
      { method: 'POST', body: fd },
    );
  },
  deleteProjectDeliverable(projectId: string, key: string) {
    return apiFetch<{ ok: boolean }>(
      `/v7/projects/${encodeURIComponent(projectId)}/deliverables/${encodeURIComponent(key)}`,
      { method: 'DELETE' },
    );
  },
  setProjectDeliverableStatus(projectId: string, key: string, status: 'active' | 'na') {
    return apiFetch<{ ok: boolean; deliverable: DeliverableItem }>(
      `/v7/projects/${encodeURIComponent(projectId)}/deliverables/${encodeURIComponent(key)}/status`,
      { method: 'PATCH', body: { status } },
    );
  },
  batchResolveInbox(unitId: string, decision: 'apply' | 'dismiss', inboxIds?: string[]) {
    return apiFetch<{ resolved_count: number; errors: Array<Record<string, unknown>>; audit: AuditReport }>(
      `/v7/units/${encodeURIComponent(unitId)}/inbox/batch-resolve`,
      { method: 'POST', body: inboxIds ? { decision, inbox_ids: inboxIds } : { decision } },
    );
  },
  createExportPackJob(projectId: string, body?: { date_start?: string; date_end?: string; unit_ids?: string[] }) {
    return apiFetch<ExportPackJob>(
      `/v7/projects/${encodeURIComponent(projectId)}/export-pack/jobs`,
      { method: 'POST', body: body || {} },
    );
  },
  getExportPackJob(projectId: string, jobId: string) {
    return apiFetch<ExportPackJob>(
      `/v7/projects/${encodeURIComponent(projectId)}/export-pack/jobs/${encodeURIComponent(jobId)}`,
    );
  },
  listProjectExpenses(projectId: string) {
    return apiFetch<ProjectExpensesResponse>(`/v7/projects/${encodeURIComponent(projectId)}/expenses`);
  },
  createProjectExpense(
    projectId: string,
    body: {
      item_name: string;
      budget_category: string;
      amount: number;
      incurred_date?: string;
      reimbursement_status?: 'unclaimed' | 'submitted' | 'paid';
      note?: string;
    },
  ) {
    return apiFetch<{ expense: ProjectExpenseItem }>(
      `/v7/projects/${encodeURIComponent(projectId)}/expenses`,
      { method: 'POST', body },
    );
  },
  updateProjectExpense(
    projectId: string,
    expenseId: string,
    body: {
      item_name?: string;
      budget_category?: string;
      amount?: number;
      incurred_date?: string;
      reimbursement_status?: 'unclaimed' | 'submitted' | 'paid';
      note?: string;
    },
  ) {
    return apiFetch<{ expense: ProjectExpenseItem; scope?: string }>(
      `/v7/projects/${encodeURIComponent(projectId)}/expenses/${encodeURIComponent(expenseId)}`,
      { method: 'PATCH', body },
    );
  },
  deleteProjectExpense(projectId: string, expenseId: string) {
    return apiFetch<{ ok: boolean }>(
      `/v7/projects/${encodeURIComponent(projectId)}/expenses/${encodeURIComponent(expenseId)}`,
      { method: 'DELETE' },
    );
  },
  parseProposal(file: File) {
    const fd = new FormData();
    fd.append('file', file, file.name);
    return apiFetch<ProposalPreview>('/v7/projects/parse-proposal', { method: 'POST', body: fd });
  },
  uploadDeliverableOverride(unitId: string, docKey: string, file: File) {
    const fd = new FormData();
    fd.append('file', file, file.name);
    return apiFetch(`/v7/units/${encodeURIComponent(unitId)}/deliverables/${encodeURIComponent(docKey)}/wps-sync`, { method: 'POST', body: fd });
  },
  calendar(dateStart = '', dateEnd = '') {
    return apiFetch<CalendarResponse>(`/v7/calendar${qs({ date_start: dateStart, date_end: dateEnd })}`);
  },
  calendarIcsToken() {
    return apiFetch<IcsTokenResponse>('/v7/calendar/ics-token');
  },
  notifications(limit = 30, unreadOnly = false) {
    return apiFetch<NotificationsResponse>(`/notifications?limit=${limit}&unread_only=${unreadOnly}`);
  },
  markNotificationsRead(body: { ids?: number[]; all?: boolean }) {
    return apiFetch<{ ok: boolean }>('/notifications/read', { method: 'POST', body });
  },
  generateProjectReport(projectId: string, body: GenerateReportBody) {
    return apiFetchBlob(`/v7/projects/${encodeURIComponent(projectId)}/reports/generate`, {
      method: 'POST',
      body,
    });
  },
  createUnitSession(unitId: string, body: { title?: string; occurred_date?: string }) {
    return apiFetch<{ session: ServiceUnit; synced_members?: number }>(
      `/v7/units/${encodeURIComponent(unitId)}/sessions`,
      { method: 'POST', body },
    );
  },
  getAttendanceMatrix(unitId: string) {
    return apiFetch<GroupAttendanceMatrix>(
      `/v7/units/${encodeURIComponent(unitId)}/attendance-matrix?format=json`,
    );
  },
  downloadAttendanceMatrix(unitId: string) {
    return apiFetchBlob(`/v7/units/${encodeURIComponent(unitId)}/attendance-matrix?format=xlsx`);
  },
  setCaseStage(unitId: string, caseStage: CaseStage) {
    return apiFetch<{ unit: ServiceUnit }>(`/v7/units/${encodeURIComponent(unitId)}`, {
      method: 'PATCH',
      body: { case_stage: caseStage },
    });
  },
};

export interface PeopleImportReport {
  total?: number;
  created?: number;
  skipped?: number;
  dry_run?: boolean;
  errors?: Array<{ row?: number; name?: string; message?: string }>;
  duplicates?: Array<{ row?: number; name?: string }>;
  preview?: Array<{
    row?: number;
    name?: string;
    category?: string;
    phone_masked?: string;
    building?: string;
    projects?: string[];
  }>;
}

export interface KbDocItem {
  token: string;
  name: string;
  category: string;
  source_kind?: string;
  summary?: string;
  archived_at?: string;
  filename?: string;
}

export interface KbDocDetail extends KbDocItem {
  body: string;
  uploaded_by?: string;
  created_at?: string;
}

export const miscApi = {
  peopleList(q = '', filter = '') {
    return apiFetch<{ items: Array<Record<string, unknown>>; total?: number }>(
      `/people${qs({
        q,
        follow_due: filter === 'due' ? 'true' : undefined,
        overdue: filter === 'overdue' ? 30 : undefined,
        status: filter && filter !== 'due' && filter !== 'overdue' ? filter : undefined,
        limit: 50,
      })}`,
    );
  },
  peopleDetail(personId: number) {
    return apiFetch<Record<string, unknown>>(`/people/${personId}`);
  },
  peopleCreate(body: Record<string, unknown>) {
    return apiFetch<Record<string, unknown>>('/people', { method: 'POST', body });
  },
  peopleUpdate(personId: number, body: Record<string, unknown>) {
    return apiFetch<Record<string, unknown>>(`/people/${personId}`, { method: 'PATCH', body });
  },
  peopleImport(
    file: File,
    opts: { projects?: string; dry_run?: boolean; on_duplicate?: 'skip' | 'create' } = {},
  ) {
    const fd = new FormData();
    fd.append('file', file);
    if (opts.projects) fd.append('projects', opts.projects);
    fd.append('dry_run', opts.dry_run === false ? 'false' : 'true');
    fd.append('on_duplicate', opts.on_duplicate || 'skip');
    return apiFetch<PeopleImportReport>('/people/import', { method: 'POST', body: fd });
  },
  revealPhone(personId: number) {
    return apiFetch<{ phone: string }>(`/people/${personId}/reveal`, { method: 'POST' });
  },
  addPersonNote(personId: number, content: string, extra: Record<string, unknown> = {}) {
    return apiFetch(`/people/${personId}/notes`, { method: 'POST', body: { content, ...extra } });
  },
  kbSearch(q: string) {
    return apiFetch<{ items?: Array<Record<string, unknown>>; results?: Array<Record<string, unknown>> }>(
      `/kb/public/search?q=${encodeURIComponent(q)}`,
    );
  },
  kbPublicDocs(params: { category?: string; source_kind?: string; q?: string; limit?: number } = {}) {
    return apiFetch<{ total: number; items: KbDocItem[] }>(
      `/kb/public/docs${qs({ category: params.category, source_kind: params.source_kind, q: params.q, limit: params.limit || 50 })}`,
    );
  },
  kbPublicDoc(token: string) {
    return apiFetch<KbDocDetail>(`/kb/public/doc/${encodeURIComponent(token)}`);
  },
  kbPublicUpload(file: File, category: string) {
    const fd = new FormData();
    fd.append('file', file);
    fd.append('category', category);
    return apiFetch<Record<string, unknown>>('/kb/public/upload', { method: 'POST', body: fd });
  },
  kbPublicDelete(token: string) {
    return apiFetch<{ ok?: boolean }>(`/kb/public/doc/${encodeURIComponent(token)}`, { method: 'DELETE' });
  },
  listTemplates(suite?: string) {
    const qs = suite ? `?suite=${encodeURIComponent(suite)}` : '';
    return apiFetch<Array<Record<string, unknown>> | { items?: Array<Record<string, unknown>>; suites?: Record<string, unknown> }>(`/templates${qs}`);
  },
  listTemplateSuites() {
    return apiFetch<{ suites?: string[]; default?: string }>('/template-suites').catch(
      () => ({} as { suites?: string[]; default?: string }),
    );
  },
  adminUsers() {
    return apiFetch<{ items?: Array<Record<string, unknown>>; users?: Array<Record<string, unknown>> }>('/admin/users');
  },
  adminProjectsCatalog() {
    return apiFetch<{ items: ProjectCatalogItem[] }>('/admin/projects-catalog');
  },
  adminGetAiConfig() {
    return apiFetch<AgencyAiConfig>('/admin/ai-config');
  },
  adminPutAiConfig(body: { base_url?: string; api_key?: string; model_id?: string }) {
    return apiFetch<AgencyAiConfig & { ok: boolean }>('/admin/ai-config', { method: 'PUT', body });
  },
  adminDeleteAiConfig() {
    return apiFetch<AgencyAiConfig & { ok: boolean }>('/admin/ai-config', { method: 'DELETE' });
  },
  adminCreateUser(body: {
    username: string;
    password: string;
    real_name?: string;
    role: UserRole;
    projects?: Record<string, 'readonly' | 'write'>;
  }) {
    return apiFetch<{ ok: boolean; id: number }>('/admin/users', { method: 'POST', body });
  },
  adminUpdateUser(
    uid: number,
    body: {
      username?: string;
      real_name?: string;
      role?: UserRole;
      enabled?: boolean;
      password?: string;
      projects?: Record<string, 'readonly' | 'write'>;
    },
  ) {
    return apiFetch<{ ok: boolean }>(`/admin/users/${uid}`, { method: 'PATCH', body });
  },
  adminDeleteUser(uid: number) {
    return apiFetch<{ ok: boolean; id: number; removed: boolean }>(`/admin/users/${uid}`, { method: 'DELETE' });
  },
  adminRevokeSessions(uid: number) {
    return apiFetch<{ ok: boolean; removed: number }>(`/admin/users/${uid}/sessions`, { method: 'DELETE' });
  },
  listKeys() {
    return apiFetch<{ total?: number; items?: Array<Record<string, unknown>> }>('/sw/keys');
  },
  createKey(body: { user: string; name: string; expires_days?: number | null; scopes?: string[] | null }) {
    return apiFetch<{ key: string; id: number; name: string; prefix: string; user: string; expires_at?: string | null }>(
      '/sw/keys',
      { method: 'POST', body },
    );
  },
  revealKey(keyId: number) {
    return apiFetch<{ id: number; key: string; prefix: string }>(`/sw/keys/${keyId}/reveal`, { method: 'POST' });
  },
  revokeKey(keyId: number) {
    return apiFetch<{ ok: boolean; id: number; revoked: boolean }>(`/sw/keys/${keyId}`, { method: 'DELETE' });
  },
  adminAudit(limit = 100) {
    return apiFetch<{ items?: Array<Record<string, unknown>> }>(`/admin/audit?limit=${limit}`);
  },
};
