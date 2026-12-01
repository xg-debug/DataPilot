import { apiFetch } from './client';
import type { QueryResultPayload } from './query';

export interface SavedAnalysisSummary {
  id: string;
  dataset_id: string | null;
  dataset_name?: string | null;
  name: string;
  description: string;
  plan_json: Record<string, unknown>;
  dependency_snapshot: Record<string, unknown>;
  latest_result_id: string | null;
  latest_snapshot?: Record<string, unknown> | null;
  last_success_at: string | null;
  last_run_status: 'SUCCEEDED' | 'FAILED';
  last_run_error_code?: string | null;
  last_run_error_message?: string | null;
  status: 'ACTIVE' | 'NEEDS_REPAIR' | 'DATASET_DELETED' | 'DELETED';
  duplicate_name_warning?: boolean;
  created_at: string;
  updated_at: string;
}

export async function listSavedAnalyses(): Promise<{ items: SavedAnalysisSummary[]; total: number }> {
  return apiFetch('/api/v1/analyses');
}

export async function createSavedAnalysis(payload: {
  name: string;
  description?: string;
  plan_json: Record<string, unknown>;
  query_result_id: string;
}): Promise<SavedAnalysisSummary> {
  return apiFetch('/api/v1/analyses', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export async function getSavedAnalysis(analysisId: string): Promise<SavedAnalysisSummary> {
  return apiFetch(`/api/v1/analyses/${analysisId}`);
}

export async function updateSavedAnalysis(
  analysisId: string,
  payload: { name?: string; description?: string }
): Promise<SavedAnalysisSummary> {
  return apiFetch(`/api/v1/analyses/${analysisId}`, {
    method: 'PATCH',
    body: JSON.stringify(payload),
  });
}

export async function deleteSavedAnalysis(
  analysisId: string
): Promise<{ deleted: boolean; analysis_id: string }> {
  return apiFetch(`/api/v1/analyses/${analysisId}`, {
    method: 'DELETE',
  });
}

export async function runSavedAnalysis(
  analysisId: string,
  payload: { mode: 'original' | 'temporary'; overrides?: Record<string, unknown> }
): Promise<{
  analysis_id: string;
  mode: 'original' | 'temporary';
  run_status: string;
  definition_updated: boolean;
  snapshot_updated: boolean;
  temporary_plan?: Record<string, unknown> | null;
  result: Partial<QueryResultPayload> & { result_id: string; executed_at: string };
}> {
  return apiFetch(`/api/v1/analyses/${analysisId}/run`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export async function saveAsSavedAnalysis(
  sourceAnalysisId: string,
  payload: {
    name: string;
    description?: string;
    plan_json: Record<string, unknown>;
    query_result_id: string;
  }
): Promise<SavedAnalysisSummary> {
  return apiFetch(`/api/v1/analyses/${sourceAnalysisId}/save-as`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}
