import { apiFetch, setStoredToken } from './http';

export interface UserInfo {
  id: number;
  username: string;
  role: 'admin' | 'editor' | 'viewer' | string;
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
  workflow_stage: string;
  workflow_note: string;
  workflow_by: string;
  occurred_date?: string;
  actual_count?: number | null;
  settled_amount?: number | null;
  facts_rev?: number;
  updated_at?: string;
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
  based_on_facts_rev: number | null;
  history_asset_ids: string[];
  updated_at?: string;
  created_at?: string;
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
  dismissAudit(unitId: string, ruleCode: string, fingerprint: string, reason = '已核实无误') {
    return apiFetch<{ audit: AuditReport }>(
      `/v7/units/${encodeURIComponent(unitId)}/audit/dismiss`,
      { method: 'POST', body: { rule_code: ruleCode, fingerprint, reason } },
    );
  },
  matchPhotos(unitId: string, targetItems?: string[]) {
    return apiFetch<{ match: Record<string, unknown>; audit: AuditReport }>(
      `/v7/units/${encodeURIComponent(unitId)}/audit/match-photos`,
      { method: 'POST', body: targetItems ? { target_items: targetItems, apply_tags: true } : { apply_tags: true } },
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
  getFeatures(): Promise<{ ppt_enabled: boolean; ai_tone_enabled: boolean }> {
    return apiFetch('/features');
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
  uploadDeliverableOverride(unitId: string, docKey: string, file: File) {
    const fd = new FormData();
    fd.append('file', file, file.name);
    return apiFetch(`/v7/units/${encodeURIComponent(unitId)}/deliverables/${encodeURIComponent(docKey)}/wps-sync`, { method: 'POST', body: fd });
  },
};

export const miscApi = {
  peopleList(q = '', filter = '') {
    const p = new URLSearchParams();
    if (q) p.set('q', q);
    if (filter === 'due') p.set('follow_due', 'true');
    else if (filter === 'overdue') p.set('overdue', '30');
    else if (filter) p.set('status', filter);
    p.set('limit', '50');
    return apiFetch<{ items: Array<Record<string, unknown>>; total?: number }>(`/people?${p.toString()}`);
  },
  revealPhone(personId: number) {
    return apiFetch<{ phone: string }>(`/people/${personId}/reveal`, { method: 'POST' });
  },
  addPersonNote(personId: number, content: string) {
    return apiFetch(`/people/${personId}/notes`, { method: 'POST', body: { content } });
  },
  kbSearch(q: string) {
    return apiFetch<{ items?: Array<Record<string, unknown>>; results?: Array<Record<string, unknown>> }>(
      `/kb/public/search?q=${encodeURIComponent(q)}`,
    );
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
  adminCreateUser(body: { username: string; password: string; real_name?: string; role: 'admin' | 'editor' | 'viewer' }) {
    return apiFetch<{ ok: boolean; id: number }>('/admin/users', { method: 'POST', body });
  },
  adminUpdateUser(
    uid: number,
    body: { username?: string; real_name?: string; role?: 'admin' | 'editor' | 'viewer'; enabled?: boolean; password?: string },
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
