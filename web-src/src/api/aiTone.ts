import { apiFetch } from './http';

export type AiToneDocType = 'brief' | 'plan' | 'summary' | 'supervision' | 'notice' | 'case_record';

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

export interface AiToneRewriteDocxResult extends AiToneRewriteResult {
  unit_id?: string;
  deliverable_key?: string;
  asset_id?: string;
}

export const aiToneApi = {
  detect(text: string, docType: AiToneDocType): Promise<AiToneDetectResult> {
    return apiFetch('/materials/ai-tone/detect', { method: 'POST', body: { text, doc_type: docType } });
  },
  rewrite(text: string, docType: AiToneDocType): Promise<AiToneRewriteResult> {
    return apiFetch('/materials/ai-tone/rewrite', { method: 'POST', body: { text, doc_type: docType } });
  },
  rewriteDocx(
    unitId: string,
    deliverableKey: string,
    docType: AiToneDocType,
    enforceFacts = true,
  ): Promise<AiToneRewriteDocxResult> {
    return apiFetch('/materials/ai-tone/rewrite-docx', {
      method: 'POST',
      body: {
        unit_id: unitId,
        deliverable_key: deliverableKey,
        doc_type: docType,
        enforce_facts: enforceFacts,
      },
    });
  },
};
