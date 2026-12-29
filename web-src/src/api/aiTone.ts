import { apiFetch } from './http';

export type AiToneDocType = 'brief' | 'plan' | 'summary' | 'supervision' | 'notice' | 'case_record';

export interface AiToneExample {
  id: string;
  doc_type: AiToneDocType;
  before: string;
  after: string;
  status?: 'pending' | 'active' | 'archived';
  source?: string;
  created_at?: string;
}

export interface AiToneRule {
  id: string;
  name: string;
  kind: 'ban' | 'prefer';
  pattern: string;
  advice?: string;
  weight?: number;
  doc_types?: AiToneDocType[];
  enabled?: boolean;
  status?: string;
  created_at?: string;
}

export interface AiToneStyleProfile {
  id: string;
  name: string;
  doc_type: AiToneDocType;
  avg_sent_len?: number;
  para_count?: number;
  verbs?: string[];
  created_at?: string;
}

export interface AiToneSnapshot {
  id: string;
  reason?: string;
  created_at?: string;
  example_count?: number;
  rule_count?: number;
}

export interface AiToneCorpus {
  examples: AiToneExample[];
  custom_rules: AiToneRule[];
  style_profiles: AiToneStyleProfile[];
  snapshots: AiToneSnapshot[];
}

export interface AiToneEvalResult {
  total?: number;
  avg_before_score?: number;
  avg_after_score?: number;
  rollback_rate?: number;
  items?: Array<{
    id?: string;
    before?: string;
    after?: string;
    before_score?: number;
    after_score?: number;
    rolled_back?: boolean;
  }>;
}

export interface AiToneFinding {
  rule: string;
  level?: string;
  weight?: number;
  line?: number;
  excerpt?: string;
  advice?: string;
}

export interface AiToneDetectResult {
  doc_type?: string;
  hanzi_count?: number;
  issue_count?: number;
  weighted_score?: number;
  score?: number;
  findings?: AiToneFinding[];
  metrics?: {
    sent_cv?: number;
    sect_cv?: number;
    head_per_1k?: number;
    avg_sent_len?: number;
    long_sent_count?: number;
  };
}

export interface AiToneRewriteResult {
  doc_type?: string;
  original?: string;
  rewritten?: string;
  guardrail_reverted?: boolean;
  reverted_reasons?: string[];
  before_report?: AiToneDetectResult;
  after_report?: AiToneDetectResult;
}

export const aiToneApi = {
  getCorpus(): Promise<AiToneCorpus> {
    return apiFetch<AiToneCorpus>('/materials/ai-tone/corpus');
  },
  feedExample(docType: AiToneDocType, before: string, after: string): Promise<{ ok?: boolean; example?: AiToneExample }> {
    return apiFetch('/materials/ai-tone/feed/example', { method: 'POST', body: { doc_type: docType, before, after } });
  },
  feedRule(rule: {
    name: string;
    kind: 'ban' | 'prefer';
    pattern: string;
    advice?: string;
    weight?: number;
    doc_types?: AiToneDocType[];
  }): Promise<{ ok?: boolean; rule?: AiToneRule }> {
    return apiFetch('/materials/ai-tone/feed/rule', { method: 'POST', body: rule });
  },
  feedExemplar(body: { name: string; doc_type: AiToneDocType; text: string }): Promise<{ ok?: boolean; profile?: AiToneStyleProfile }> {
    return apiFetch('/materials/ai-tone/feed/exemplar', { method: 'POST', body });
  },
  reviewCorpus(body: { target: 'example' | 'rule'; id: string; status?: string; enabled?: boolean }): Promise<{ ok?: boolean }> {
    return apiFetch('/materials/ai-tone/corpus/review', { method: 'POST', body });
  },
  rollbackSnapshot(snapshotId: string): Promise<{ ok?: boolean; snapshot?: AiToneSnapshot }> {
    return apiFetch('/materials/ai-tone/corpus/rollback', { method: 'POST', body: { snapshot_id: snapshotId } });
  },
  runEval(runLlm: boolean): Promise<AiToneEvalResult> {
    return apiFetch('/materials/ai-tone/eval', { method: 'POST', body: { run_llm: runLlm } });
  },
  detect(text: string, docType: AiToneDocType): Promise<AiToneDetectResult> {
    return apiFetch('/materials/ai-tone/detect', { method: 'POST', body: { text, doc_type: docType } });
  },
  rewrite(text: string, docType: AiToneDocType): Promise<AiToneRewriteResult> {
    return apiFetch('/materials/ai-tone/rewrite', { method: 'POST', body: { text, doc_type: docType } });
  },
};