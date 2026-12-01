import { apiFetch } from './client';

export interface WorkspaceDatasetItemDto {
  id: string;
  name: string;
  source_type: 'EXCEL' | 'CSV' | 'MYSQL' | string;
  status: string;
  updated_at: string;
}

export interface WorkspaceAnalysisItemDto {
  id: string;
  name: string;
  dataset_id: string | null;
  status: string;
  last_run_status: 'SUCCEEDED' | 'FAILED' | string;
  last_success_at: string | null;
  updated_at: string;
}

export interface WorkspacePendingItemDto {
  kind: string;
  id: string;
  title: string;
  status: string;
}

export interface WorkspaceSummaryDto {
  user_id: string;
  recent_datasets: WorkspaceDatasetItemDto[];
  recent_analyses: WorkspaceAnalysisItemDto[];
  pending_items: WorkspacePendingItemDto[];
}

export interface BackgroundTaskDto {
  id: string;
  owner_id: string;
  dataset_id: string | null;
  task_type: string;
  status: 'QUEUED' | 'RUNNING' | 'SUCCEEDED' | 'FAILED' | 'CANCELLED';
  progress: number;
  stage_message: string;
  error_code: string | null;
  error_message: string | null;
  result_json: Record<string, unknown> | null;
  created_at: string;
  updated_at: string;
}

export function getWorkspaceSummary() {
  return apiFetch<WorkspaceSummaryDto>('/workspace/summary');
}

export function listBackgroundTasks(status?: string) {
  const qs = status ? `?status=${encodeURIComponent(status)}` : '';
  return apiFetch<{ items: BackgroundTaskDto[]; total: number }>(`/tasks${qs}`);
}

export function getBackgroundTask(taskId: string) {
  return apiFetch<BackgroundTaskDto>(`/tasks/${encodeURIComponent(taskId)}`);
}

export function cancelBackgroundTask(taskId: string) {
  return apiFetch<BackgroundTaskDto>(`/tasks/${encodeURIComponent(taskId)}/cancel`, {
    method: 'POST',
  });
}
