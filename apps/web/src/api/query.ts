import { ApiError, apiFetch, getAuthAccessToken, refreshAuthAccessToken } from './client';

export interface QuerySessionSummary {
  id: string;
  dataset_id: string;
  dataset_name?: string | null;
  title: string;
  created_at: string;
  updated_at: string;
}

export interface ClarificationOption {
  label: string;
  value: string;
  payload?: Record<string, unknown>;
}

export interface QueryClarificationPayload {
  turn_id: string;
  attempt_id: string;
  clarification_id: string;
  clarification_type: string;
  question: string;
  options: ClarificationOption[];
  status: string;
}

export interface DiagnosisNode {
  node_id: string;
  level: number;
  node_type: 'metric' | 'factor' | 'dimension_slice';
  name: string;
  label: string;
  dimension_field_id?: string | null;
  dimension_label?: string | null;
  base_value: number;
  curr_value: number;
  delta: number;
  delta_pct: number | null;
  contribution: number;
  contribution_pct: number;
  is_primary_driver: boolean;
  sql_redacted: string;
  execution_id: string;
  children: DiagnosisNode[];
}

export interface DiagnosisTreePayload {
  metric_id: string;
  metric_name: string;
  formula_type: string;
  method: string;
  base_period: string;
  curr_period: string;
  sql_count: number;
  max_depth_reached: number;
  summary: string;
  root: DiagnosisNode;
}

export interface SandboxSummaryPayload {
  analysis_kind: string;
  summary: string;
  input_rows: number;
  output_rows: number;
  duration_ms: number;
}

export interface QueryTraceDto {
  trace_id: string;
  turn_id: string;
  attempt_id: string | null;
  routed_agent: string;
  intent: Record<string, unknown>;
  model_tier_usage: Record<string, unknown>;
  retrieved_evidence: Record<string, unknown>;
  node_statuses: Record<string, { status: string; detail?: string | null }>;
  diagnosis_tree: DiagnosisTreePayload | null;
  sandbox_summary: SandboxSummaryPayload | null;
  total_duration_ms: number | null;
}

export interface QueryAnswer {
  kind: string;
  text: string;
  suggestions?: string[];
  needs_tables?: boolean;
  missing_concepts?: string[];
  evidence?: {
    facts: Array<{ label: string; value: string }>;
    truncated: boolean;
    preview_only: boolean;
  };
}

export interface QueryResultPayload {
  answer?: QueryAnswer | null;
  turn_id: string;
  attempt_id?: string;
  execution_id?: string | null;
  result_id: string;
  status: string;
  row_count: number;
  schema: Array<{ name: string; label: string; type: string }>;
  preview_rows: Array<Record<string, unknown>>;
  chart_recommendation?: {
    chart_type: string;
    x_field: string | null;
    y_fields: string[];
    empty?: boolean;
  } | null;
  sql_redacted: string;
  duration_ms?: number | null;
  plan_version: number;
  is_temporary_metric: boolean;
  basis?: string[];
  diagnosis_tree?: DiagnosisTreePayload | null;
  sandbox_summary?: SandboxSummaryPayload | null;
}

export type PlanPatchOpType =
  | 'add_filter'
  | 'replace_filter'
  | 'remove_filter'
  | 'replace_time_range'
  | 'add_dimension'
  | 'remove_dimension'
  | 'replace_metric'
  | 'replace_sort'
  | 'replace_limit'
  | 'reset_plan';

export interface PlanPatchOp {
  op: PlanPatchOpType;
  target_id?: string | null;
  value?: unknown;
}

export interface PlanPatch {
  base_plan_version: number;
  operations: PlanPatchOp[];
}

export interface QueryPlanVersionSnapshot {
  id: string;
  version_no: number;
  plan: Record<string, unknown>;
  is_temporary_metric: boolean;
  schema_revision: number;
  semantic_revision: number;
  created_at: string;
}

export interface QueryStreamHandlers {
  onStage?: (data: { turn_id: string; attempt_id: string; stage: string; progress: number }) => void;
  onClarification?: (data: QueryClarificationPayload) => void;
  onAttributionNode?: (data: { turn_id: string; attempt_id: string; node: DiagnosisNode }) => void;
  onSandboxCompleted?: (data: {
    turn_id: string;
    attempt_id: string;
    sandbox_summary: SandboxSummaryPayload;
  }) => void;
  onTraceSummary?: (data: QueryTraceDto) => void;
  onResult?: (data: QueryResultPayload) => void;
  onDelta?: (data: { turn_id: string; text: string }) => void | Promise<void>;
  onAnswer?: (data: { turn_id: string; answer: QueryAnswer }) => void;
  onCancelled?: (data: { turn_id: string; attempt_id?: string; status: string }) => void;
  onError?: (data: { turn_id?: string; error_code: string; message: string }) => void;
}

export async function createQuerySession(datasetId: string, title?: string): Promise<QuerySessionSummary> {
  return apiFetch<QuerySessionSummary>('/api/v1/sessions', {
    method: 'POST',
    body: JSON.stringify({ dataset_id: datasetId, title }),
  });
}

export async function listQuerySessions(): Promise<{ items: QuerySessionSummary[] }> {
  return apiFetch<{ items: QuerySessionSummary[] }>('/api/v1/sessions');
}

export interface QuerySessionTurnDto {
  answer?: QueryAnswer | null;
  id: string;
  question: string;
  parent_turn_id: string | null;
  status: string;
  created_at: string;
  plan_version: number | null;
  is_temporary_metric: boolean;
  plan_summary: Record<string, unknown> | null;
  clarification: {
    id: string;
    clarification_type: string;
    question_text: string;
    options: ClarificationOption[];
    answer_text: string | null;
    status: string;
  } | null;
  diagnosis_tree?: DiagnosisTreePayload | null;
  sandbox_summary?: SandboxSummaryPayload | null;
  result: {
    result_id: string;
    execution_id: string | null;
    row_count: number;
    schema: Array<{ name: string; label: string; type: string }>;
    preview_rows: Array<Record<string, unknown>>;
    chart_recommendation?: {
      chart_type: string;
      x_field: string | null;
      y_fields: string[];
      empty?: boolean;
    } | null;
    sql_redacted: string;
    duration_ms: number | null;
  } | null;
}

export interface QuerySessionDetailDto extends QuerySessionSummary {
  turns: QuerySessionTurnDto[];
}

export async function getQuerySessionDetail(sessionId: string): Promise<QuerySessionDetailDto> {
  return apiFetch<QuerySessionDetailDto>(`/api/v1/sessions/${sessionId}`);
}

export async function deleteQuerySession(sessionId: string): Promise<{ deleted: boolean; session_id: string }> {
  return apiFetch<{ deleted: boolean; session_id: string }>(`/api/v1/sessions/${sessionId}`, {
    method: 'DELETE',
  });
}

async function consumePostSse(
  path: string,
  body: Record<string, unknown>,
  handlers: QueryStreamHandlers,
  signal?: AbortSignal
): Promise<void> {
  const execute = async (tokenOverride?: string | null): Promise<Response> => {
    const token = tokenOverride !== undefined ? tokenOverride : getAuthAccessToken();
    const headers = new Headers({
      'Content-Type': 'application/json',
      Accept: 'text/event-stream',
    });
    if (token) {
      headers.set('Authorization', `Bearer ${token}`);
    }
    return fetch(path, {
      method: 'POST',
      credentials: 'include',
      headers,
      body: JSON.stringify(body),
      signal,
    });
  };

  let resp = await execute();
  if (resp.status === 401) {
    const newToken = await refreshAuthAccessToken();
    if (newToken) {
      resp = await execute(newToken);
    }
  }

  if (!resp.ok) {
    let errBody: Record<string, unknown> = {};
    try {
      errBody = (await resp.json()) as Record<string, unknown>;
    } catch {
      // ignore non-json
    }
    const err = (errBody.error ?? {}) as Record<string, unknown>;
    throw new ApiError({
      status: resp.status,
      code: String(err.code ?? 'REQUEST_FAILED'),
      message: String(err.message ?? `请求失败 (${resp.status})`),
    });
  }

  const reader = resp.body?.getReader();
  if (!reader) throw new Error('未收到回复，请重试。');
  let terminal = false;

  const decoder = new TextDecoder('utf-8');
  let buffer = '';

  const dispatchBlock = async (block: string) => {
    if (signal?.aborted) return;
    const lines = block.split('\n');
    let eventName = 'message';
    const dataParts: string[] = [];
    for (const line of lines) {
      if (line.startsWith('event:')) {
        eventName = line.slice(6).trim();
      } else if (line.startsWith('data:')) {
        dataParts.push(line.slice(5).trim());
      }
    }
    if (!dataParts.length) return;
    if (['result', 'answer', 'error', 'cancelled', 'clarification'].includes(eventName)) terminal = true;
    const data = JSON.parse(dataParts.join('\n')) as Record<string, unknown>;
    if (eventName === 'stage') handlers.onStage?.(data as never);
    else if (eventName === 'clarification') handlers.onClarification?.(data as never);
    else if (eventName === 'attribution.node') handlers.onAttributionNode?.(data as never);
    else if (eventName === 'sandbox.completed') handlers.onSandboxCompleted?.(data as never);
    else if (eventName === 'trace.summary') handlers.onTraceSummary?.(data as never);
    else if (eventName === 'result') handlers.onResult?.(data as never);
    else if (eventName === 'answer.delta') await handlers.onDelta?.(data as never);
    else if (eventName === 'answer') handlers.onAnswer?.(data as never);
    else if (eventName === 'cancelled') handlers.onCancelled?.(data as never);
    else if (eventName === 'error') handlers.onError?.(data as never);
  };

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    buffer = buffer.replace(/\r\n/g, '\n');
    let sepIdx = buffer.indexOf('\n\n');
    while (sepIdx !== -1) {
      const block = buffer.slice(0, sepIdx).trim();
      buffer = buffer.slice(sepIdx + 2);
      if (block) await dispatchBlock(block);
      sepIdx = buffer.indexOf('\n\n');
    }
  }
  buffer += decoder.decode();
  if (buffer.trim()) {
    await dispatchBlock(buffer.trim());
  }
  if (!terminal && !signal?.aborted) throw new Error('回复中断，请重新提问。');
}

export async function streamQuery(
  payload: {
    session_id: string;
    dataset_id: string;
    question: string;
    base_plan_version?: number | null;
    client_request_id: string;
    plan_patch?: PlanPatch;
    table_ids?: string[];
    analysis_mode?: 'auto' | 'attribution' | 'pareto' | 'quantile';
  },
  handlers: QueryStreamHandlers,
  signal?: AbortSignal
): Promise<void> {
  return consumePostSse('/api/v1/query/stream', { ...payload, live_updates: true }, handlers, signal);
}

export async function getTurnPlanVersions(
  sessionId: string,
  turnId: string
): Promise<{ session_id: string; turn_id: string; items: QueryPlanVersionSnapshot[] }> {
  return apiFetch(`/api/v1/sessions/${sessionId}/turns/${turnId}/plans`);
}

export async function clarifyQuery(
  queryId: string,
  payload: {
    clarification_id: string;
    answer: string;
    selection?: Record<string, unknown>;
    base_plan_version: number;
    idempotency_key: string;
  },
  handlers: QueryStreamHandlers,
  signal?: AbortSignal
): Promise<void> {
  return consumePostSse(`/api/v1/query/${queryId}/clarify`, payload, handlers, signal);
}

export async function cancelQueryTurn(queryId: string): Promise<{ turn_id: string; status: string }> {
  return apiFetch<{ turn_id: string; status: string }>(`/api/v1/query/${queryId}/cancel`, {
    method: 'POST',
  });
}

export async function getQueryResult(resultId: string): Promise<QueryResultPayload> {
  return apiFetch<QueryResultPayload>(`/api/v1/results/${resultId}`);
}

export async function getQueryResultRows(
  resultId: string,
  offset = 0,
  limit = 50
): Promise<{
  result_id: string;
  total_rows: number;
  offset: number;
  limit: number;
  rows: Array<Record<string, unknown>>;
}> {
  return apiFetch(`/api/v1/results/${resultId}/rows?offset=${offset}&limit=${limit}`);
}

export async function getQueryResultSql(resultId: string): Promise<{
  result_id: string;
  execution_id: string;
  sql_redacted: string;
  duration_ms: number | null;
  rows_returned: number;
  read_only: boolean;
}> {
  return apiFetch(`/api/v1/results/${resultId}/sql`);
}

export interface ExportJobItem {
  export_id: string;
  task_id: string | null;
  result_id: string | null;
  dataset_id: string | null;
  format: 'CSV' | 'XLSX';
  scope: 'FULL_RESULT' | 'CURRENT_VIEW';
  source_mode: 'EXCEL_VERSION' | 'MYSQL_REQUERY' | 'SAVED_SNAPSHOT';
  source_dataset_version_id: string | null;
  export_executed_at: string;
  snapshot_id: string | null;
  is_complete_coverage: boolean;
  row_count: number;
  filename: string;
  object_key: string | null;
  download_url: string | null;
  requery_notice: string | null;
  status: string;
  created_at: string;
}

export async function exportQueryResult(
  resultId: string,
  payload: {
    format: 'CSV' | 'XLSX';
    scope: 'FULL_RESULT' | 'CURRENT_VIEW';
    source_mode: 'EXCEL_VERSION' | 'MYSQL_REQUERY' | 'SAVED_SNAPSHOT';
    snapshot_id?: string | null;
    expected_version?: string | null;
  }
): Promise<ExportJobItem> {
  return apiFetch(`/api/v1/results/${resultId}/export`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export async function listExportJobs(): Promise<{ items: ExportJobItem[]; total: number }> {
  return apiFetch('/api/v1/exports');
}

export async function getExportJob(exportId: string): Promise<ExportJobItem> {
  return apiFetch(`/api/v1/exports/${exportId}`);
}

export async function getQueryTurnTrace(turnId: string): Promise<QueryTraceDto> {
  return apiFetch<QueryTraceDto>(`/api/v1/query/turns/${turnId}/trace`);
}
