import { apiFetch } from './client';
import type { DatasetFieldDto } from './datasets';

export type SemanticStatusDto = 'DRAFT' | 'ACTIVE' | 'NEEDS_REVALIDATION' | 'DISABLED';

export interface SemanticTermDto {
  id: string;
  dataset_id: string;
  name: string;
  aliases: string[];
  description: string;
  target_type: string | null;
  target_id: string | null;
  status: SemanticStatusDto;
  affected_reason: string | null;
  revision: number;
}

export type FormulaTypeDto = 'SIMPLE' | 'MULTIPLICATIVE' | 'ADDITIVE' | 'RATIO';

export interface MetricFactorDto {
  name: string;
  label: string;
  kind: 'column' | 'ratio';
  column_field_id?: string | null;
  numerator_field_id?: string | null;
  denominator_field_id?: string | null;
}

export interface MetricDecompositionDto {
  total_field_id: string;
  factors: MetricFactorDto[];
}

export interface AttributionDimensionDto {
  field_id: string;
  label: string;
  perspective: 'goods' | 'place' | 'user' | 'business' | 'other';
}

export interface SemanticMetricDto {
  id: string;
  dataset_id: string;
  name: string;
  description: string;
  table_id: string;
  aggregation: 'SUM' | 'COUNT' | 'COUNT_DISTINCT' | 'AVG' | 'MAX' | 'MIN';
  field_id: string | null;
  filters: { field_id: string; op: string; value?: unknown }[];
  formula_type?: FormulaTypeDto;
  decomposition?: MetricDecompositionDto | null;
  attribution_dimensions?: AttributionDimensionDto[];
  default_time_field_id: string | null;
  status: SemanticStatusDto;
  affected_reason: string | null;
  revision: number;
}

export interface SemanticRuleDto {
  id: string;
  dataset_id: string;
  table_id: string;
  name: string;
  description: string;
  filter_spec: { field_id: string; op: string; value?: unknown }[];
  status: SemanticStatusDto;
  affected_reason: string | null;
  revision: number;
  created_at?: string;
  updated_at?: string;
}

export interface MetricFormulaDraftResponse {
  table_id: string;
  metric_name: string;
  field_id: string;
  aggregation: string;
  formula_type: FormulaTypeDto;
  decomposition: MetricDecompositionDto;
  attribution_dimensions: AttributionDimensionDto[];
  status: SemanticStatusDto;
}

export interface TableRelationDto {
  id: string;
  dataset_id: string;
  left_table_id: string;
  right_table_id: string;
  join_keys: { left_field_id: string; right_field_id: string }[];
  cardinality: '1:1' | '1:N' | 'N:1' | 'N:M';
  source: 'PK_FK' | 'AI_CANDIDATE' | 'MANUAL';
  risk_warning: string | null;
  status: SemanticStatusDto;
  affected_reason: string | null;
  revision: number;
}

export interface SqlExampleDto {
  id: string;
  dataset_id: string;
  question: string;
  sql_text: string;
  dialect: 'postgresql' | 'mysql';
  business_note: string;
  dependency_field_ids: string[];
  human_confirmed: boolean;
  confirmed_at: string | null;
  status: SemanticStatusDto;
  affected_reason: string | null;
}

export interface SemanticsOverviewDto {
  dataset_id: string;
  schema_revision: number;
  semantic_revision: number;
  fields_total: number;
  fields_active: number;
  fields_draft: number;
  fields_forbidden: number;
  terms_count?: Record<string, number>;
  metrics_count?: Record<string, number>;
  relations_count?: Record<string, number>;
  examples_count?: Record<string, number>;
  [key: string]: unknown;
}

export function getSemanticsOverview(datasetId: string) {
  return apiFetch<SemanticsOverviewDto>(
    `/datasets/${encodeURIComponent(datasetId)}/semantics/overview`
  );
}

export function updateDatasetField(
  datasetId: string,
  fieldId: string,
  payload: Partial<{
    display_name: string;
    business_description: string;
    is_query_allowed: boolean;
    status: SemanticStatusDto;
  }>
) {
  return apiFetch<DatasetFieldDto>(
    `/datasets/${encodeURIComponent(datasetId)}/fields/${encodeURIComponent(fieldId)}`,
    { method: 'PATCH', body: JSON.stringify(payload) }
  );
}

export function batchConfirmFields(datasetId: string, fieldIds: string[]) {
  return apiFetch<{
    confirmed_count: number;
    confirmed_ids: string[];
    skipped_sensitive_ids: string[];
  }>(`/datasets/${encodeURIComponent(datasetId)}/fields/batch-confirm`, {
    method: 'POST',
    body: JSON.stringify({ field_ids: fieldIds }),
  });
}

export function listTerms(datasetId: string) {
  return apiFetch<{ dataset_id: string; items: SemanticTermDto[]; total: number }>(
    `/datasets/${encodeURIComponent(datasetId)}/terms`
  );
}

export function createTerm(
  datasetId: string,
  payload: {
    name: string;
    aliases?: string[];
    description?: string;
    target_type?: 'METRIC' | 'FIELD' | 'TABLE' | 'NONE';
    target_id?: string;
    status?: SemanticStatusDto;
  }
) {
  return apiFetch<SemanticTermDto>(`/datasets/${encodeURIComponent(datasetId)}/terms`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function updateTerm(datasetId: string, termId: string, payload: Record<string, unknown>) {
  return apiFetch<SemanticTermDto>(
    `/datasets/${encodeURIComponent(datasetId)}/terms/${encodeURIComponent(termId)}`,
    { method: 'PATCH', body: JSON.stringify(payload) }
  );
}

export function listMetrics(datasetId: string) {
  return apiFetch<{ dataset_id: string; items: SemanticMetricDto[]; total: number }>(
    `/datasets/${encodeURIComponent(datasetId)}/metrics`
  );
}

export function createMetric(datasetId: string, payload: Record<string, unknown>) {
  return apiFetch<SemanticMetricDto>(`/datasets/${encodeURIComponent(datasetId)}/metrics`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function updateMetric(datasetId: string, metricId: string, payload: Record<string, unknown>) {
  return apiFetch<SemanticMetricDto>(
    `/datasets/${encodeURIComponent(datasetId)}/metrics/${encodeURIComponent(metricId)}`,
    { method: 'PATCH', body: JSON.stringify(payload) }
  );
}

export function listRelations(datasetId: string) {
  return apiFetch<{ dataset_id: string; items: TableRelationDto[]; total: number }>(
    `/datasets/${encodeURIComponent(datasetId)}/relations`
  );
}

export function createRelation(datasetId: string, payload: Record<string, unknown>) {
  return apiFetch<TableRelationDto>(`/datasets/${encodeURIComponent(datasetId)}/relations`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function updateRelation(
  datasetId: string,
  relationId: string,
  payload: Record<string, unknown>
) {
  return apiFetch<TableRelationDto>(
    `/datasets/${encodeURIComponent(datasetId)}/relations/${encodeURIComponent(relationId)}`,
    { method: 'PATCH', body: JSON.stringify(payload) }
  );
}

export function listSqlExamples(datasetId: string) {
  return apiFetch<{ dataset_id: string; items: SqlExampleDto[]; total: number }>(
    `/datasets/${encodeURIComponent(datasetId)}/sql-examples`
  );
}

export function createSqlExample(datasetId: string, payload: Record<string, unknown>) {
  return apiFetch<SqlExampleDto>(`/datasets/${encodeURIComponent(datasetId)}/sql-examples`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function updateSqlExample(
  datasetId: string,
  exampleId: string,
  payload: Record<string, unknown>
) {
  return apiFetch<SqlExampleDto>(
    `/datasets/${encodeURIComponent(datasetId)}/sql-examples/${encodeURIComponent(exampleId)}`,
    { method: 'PATCH', body: JSON.stringify(payload) }
  );
}

export function deleteTerm(datasetId: string, termId: string) {
  return apiFetch<{ deleted: boolean; id?: string }>(
    `/datasets/${encodeURIComponent(datasetId)}/terms/${encodeURIComponent(termId)}`,
    { method: 'DELETE' }
  );
}

export function deleteMetric(datasetId: string, metricId: string) {
  return apiFetch<{ deleted: boolean; id?: string }>(
    `/datasets/${encodeURIComponent(datasetId)}/metrics/${encodeURIComponent(metricId)}`,
    { method: 'DELETE' }
  );
}

export function deleteRelation(datasetId: string, relationId: string) {
  return apiFetch<{ deleted: boolean; id?: string }>(
    `/datasets/${encodeURIComponent(datasetId)}/relations/${encodeURIComponent(relationId)}`,
    { method: 'DELETE' }
  );
}

export function deleteSqlExample(datasetId: string, exampleId: string) {
  return apiFetch<{ deleted: boolean; id?: string }>(
    `/datasets/${encodeURIComponent(datasetId)}/sql-examples/${encodeURIComponent(exampleId)}`,
    { method: 'DELETE' }
  );
}

export function draftMetricFormula(
  datasetId: string,
  payload: { table_id: string; metric_name?: string; total_field_id?: string | null }
) {
  return apiFetch<MetricFormulaDraftResponse>(
    `/datasets/${encodeURIComponent(datasetId)}/metrics/draft-formula`,
    { method: 'POST', body: JSON.stringify(payload) }
  );
}

export function stageSqlExampleFromTurn(
  datasetId: string,
  payload: { turn_id: string; business_note?: string }
) {
  return apiFetch<SqlExampleDto>(
    `/datasets/${encodeURIComponent(datasetId)}/sql-examples/stage-from-turn`,
    { method: 'POST', body: JSON.stringify(payload) }
  );
}

export function confirmSqlExample(
  datasetId: string,
  exampleId: string,
  payload?: { business_note?: string; question?: string }
) {
  return apiFetch<SqlExampleDto>(
    `/datasets/${encodeURIComponent(datasetId)}/sql-examples/${encodeURIComponent(exampleId)}/confirm`,
    { method: 'POST', body: payload ? JSON.stringify(payload) : undefined }
  );
}

export function listRules(datasetId: string) {
  return apiFetch<{ dataset_id: string; items: SemanticRuleDto[]; total: number }>(
    `/datasets/${encodeURIComponent(datasetId)}/rules`
  );
}

export function createRule(
  datasetId: string,
  payload: {
    table_id: string;
    name: string;
    description?: string;
    filter_spec: { field_id: string; op: string; value?: unknown }[];
    status?: SemanticStatusDto;
  }
) {
  return apiFetch<SemanticRuleDto>(`/datasets/${encodeURIComponent(datasetId)}/rules`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function updateRule(
  datasetId: string,
  ruleId: string,
  payload: Record<string, unknown>
) {
  return apiFetch<SemanticRuleDto>(
    `/datasets/${encodeURIComponent(datasetId)}/rules/${encodeURIComponent(ruleId)}`,
    { method: 'PATCH', body: JSON.stringify(payload) }
  );
}

export function deleteRule(datasetId: string, ruleId: string) {
  return apiFetch<{ deleted: boolean; id?: string }>(
    `/datasets/${encodeURIComponent(datasetId)}/rules/${encodeURIComponent(ruleId)}`,
    { method: 'DELETE' }
  );
}

export function syncSemanticEmbeddings(datasetId: string) {
  return apiFetch<{ indexed_count: number; dataset_id: string }>(
    `/datasets/${encodeURIComponent(datasetId)}/semantics/sync-embeddings`,
    { method: 'POST' }
  );
}
