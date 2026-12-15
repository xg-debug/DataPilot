import { apiFetch } from './client';

export interface QueryFeedbackItem {
  id: string;
  dataset_id: string | null;
  dataset_name?: string | null;
  session_id: string | null;
  turn_id: string | null;
  execution_id: string | null;
  plan_version_id: string | null;
  question: string;
  sql_redacted: string;
  feedback_type: 'accurate' | 'inaccurate';
  reason_type: string | null;
  comment: string;
  status: 'PENDING' | 'RESOLVED' | 'CLOSED';
  resolution_type: 'FIXED' | 'NO_FIX_NEEDED' | null;
  resolution_note: string | null;
  resolved_at: string | null;
  closed_at: string | null;
  reopened_at: string | null;
  history: Array<Record<string, unknown>>;
  created_at: string;
  updated_at: string;
}

export async function submitQueryFeedback(
  queryId: string,
  payload: {
    execution_id: string | null;
    feedback_type: 'accurate' | 'inaccurate';
    reason_type?: string;
    comment?: string;
  }
): Promise<QueryFeedbackItem> {
  return apiFetch(`/api/v1/query/${queryId}/feedback`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export async function listAllFeedback(params?: {
  status?: string;
  dataset_id?: string;
}): Promise<{ items: QueryFeedbackItem[]; total: number }> {
  const search = new URLSearchParams();
  if (params?.status) search.set('status', params.status);
  if (params?.dataset_id) search.set('dataset_id', params.dataset_id);
  const qs = search.toString();
  return apiFetch(`/api/v1/feedback${qs ? `?${qs}` : ''}`);
}

export async function listDatasetFeedback(
  datasetId: string
): Promise<{ dataset_id: string; items: QueryFeedbackItem[]; total: number }> {
  return apiFetch(`/api/v1/datasets/${datasetId}/feedback`);
}

export async function patchFeedbackStatus(
  feedbackId: string,
  payload: {
    action: 'resolve' | 'close' | 'reopen';
    resolution_type?: 'FIXED' | 'NO_FIX_NEEDED';
    resolution_note?: string;
  }
): Promise<QueryFeedbackItem> {
  return apiFetch(`/api/v1/feedback/${feedbackId}`, {
    method: 'PATCH',
    body: JSON.stringify(payload),
  });
}
