import { apiFetch } from './client';

export interface DatasourceDto {
  id: string;
  name: string;
  kind: 'MYSQL';
  host: string;
  port: number;
  database: string;
  username: string;
  status: 'CONNECTED' | 'ERROR';
  referencing_dataset_count: number;
  last_checked_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface DatasetFieldDto {
  id: string;
  table_id: string;
  physical_name: string;
  display_name: string;
  data_type: string;
  nullable: boolean;
  comment: string;
  business_description: string;
  is_query_allowed: boolean;
  sensitive_risk_reason: string | null;
  status: 'DRAFT' | 'ACTIVE' | 'NEEDS_REVALIDATION' | 'DISABLED';
}

export interface DatasetTableDto {
  id: string;
  dataset_id: string;
  version_id: string | null;
  physical_schema: string;
  physical_name: string;
  logical_name: string;
  display_name: string;
  object_type: 'SHEET' | 'TABLE' | 'VIEW';
  row_estimate: number;
  comment: string;
  active_revision: number;
  fields: DatasetFieldDto[];
}

export interface DatasetDto {
  id: string;
  name: string;
  description: string;
  source_type: 'EXCEL' | 'CSV' | 'MYSQL';
  datasource_id: string | null;
  active_version_id: string | null;
  active_version_label: string | null;
  schema_revision: number;
  semantic_revision: number;
  timezone: string;
  status: string;
  table_count: number;
  import_summary: Record<string, unknown> | null;
  created_at: string;
  updated_at: string;
  tables?: DatasetTableDto[];
}

export function listDatasets() {
  return apiFetch<{ items: DatasetDto[]; total: number }>('/datasets');
}

export function getDatasetDetail(datasetId: string) {
  return apiFetch<DatasetDto>(`/datasets/${encodeURIComponent(datasetId)}`);
}

export function deleteDataset(datasetId: string) {
  return apiFetch<{ deleted: boolean; dataset_id: string; preserved_datasource_id: string | null }>(
    `/datasets/${encodeURIComponent(datasetId)}`,
    { method: 'DELETE' }
  );
}

export function listDatasources() {
  return apiFetch<{ items: DatasourceDto[]; total: number }>('/datasources');
}

export interface MysqlTableColumnPreview {
  name: string;
  data_type: string;
  nullable: boolean;
  comment: string;
  is_primary_key: boolean;
}

export interface MysqlAvailableTableDto {
  name: string;
  object_type: string;
  row_estimate: number;
  comment?: string;
  column_count: number;
  columns?: MysqlTableColumnPreview[];
  foreign_keys?: Array<{ target_table: string; columns: string[]; target_columns: string[] }>;
}

export interface PreviewColumnDto {
  physical_name: string;
  display_name: string;
  data_type: string;
  nullable: boolean;
  sensitive_risk_reason?: string | null;
}

export interface PreviewValidationIssueDto {
  sheet: string;
  row_number: number | null;
  column: string | null;
  raw_value: string | null;
  expected_type: string | null;
  reason: string;
  message: string;
}

export function testDatasource(payload: {
  host: string;
  port: number;
  database: string;
  username: string;
  password: string;
}) {
  return apiFetch<{
    connected: boolean;
    server_version: string;
    available_tables: MysqlAvailableTableDto[];
  }>('/datasources/test', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function listDatasourceTables(datasourceId: string) {
  return apiFetch<{
    datasource_id: string;
    database: string;
    items: MysqlAvailableTableDto[];
  }>(`/datasources/${encodeURIComponent(datasourceId)}/tables`);
}

export function createDatasource(payload: {
  name: string;
  host: string;
  port: number;
  database: string;
  username: string;
  password: string;
}) {
  return apiFetch<DatasourceDto>('/datasources', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function deleteDatasource(datasourceId: string) {
  return apiFetch<{ deleted: boolean; datasource_id: string }>(
    `/datasources/${encodeURIComponent(datasourceId)}`,
    { method: 'DELETE' }
  );
}

export function createMysqlDataset(payload: {
  name: string;
  description?: string;
  datasource_id: string;
  selected_tables: string[];
  timezone?: string;
}) {
  return apiFetch<DatasetDto>('/datasets', {
    method: 'POST',
    body: JSON.stringify({
      ...payload,
      kind: 'MYSQL',
    }),
  });
}

export function previewDatasetFile(formData: FormData) {
  return apiFetch<{
    source_type: 'EXCEL' | 'CSV';
    detected_encoding: string | null;
    sheets: {
      name: string;
      hidden: boolean;
      selected_by_default: boolean;
      row_estimate: number;
      column_count: number;
      skipped_empty_rows: number;
      columns: PreviewColumnDto[];
      sample_rows: Record<string, unknown>[];
    }[];
    issues: PreviewValidationIssueDto[];
  }>('/datasets/preview', {
    method: 'POST',
    body: formData,
  });
}

export interface AsyncDatasetTaskResponse {
  task_id: string;
  status: 'QUEUED';
  task_type: string;
  async_mode: true;
  dataset_id?: string;
}

export function importDatasetFile(formData: FormData) {
  return apiFetch<(DatasetDto & { task_id: string }) | AsyncDatasetTaskResponse>('/datasets/import', {
    method: 'POST',
    body: formData,
  });
}

export function replaceDatasetFile(datasetId: string, formData: FormData) {
  return apiFetch<DatasetDto & { task_id: string; schema_diff: Record<string, unknown> }>(
    `/datasets/${encodeURIComponent(datasetId)}/replace`,
    {
      method: 'POST',
      body: formData,
    }
  );
}

export function refreshDatasetSchema(datasetId: string) {
  return apiFetch<DatasetDto & { task_id: string; schema_diff: Record<string, unknown> }>(
    `/datasets/${encodeURIComponent(datasetId)}/refresh`,
    { method: 'POST' }
  );
}

export function addMysqlTables(datasetId: string, selectedTables: string[]) {
  return apiFetch<DatasetDto>(`/datasets/${encodeURIComponent(datasetId)}/tables`, {
    method: 'POST',
    body: JSON.stringify({ selected_tables: selectedTables }),
  });
}
