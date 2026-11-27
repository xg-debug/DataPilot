export type DatasetSourceType = 'EXCEL' | 'CSV' | 'MYSQL';
export type DatasetStatus = 'AVAILABLE' | 'IMPORTING' | 'REPLACING' | 'CONNECTION_ERROR' | 'NEEDS_REPAIR' | 'DELETED';

export type SemanticStatus = 'DRAFT' | 'ACTIVE' | 'NEEDS_REVALIDATION' | 'DISABLED';
export type FeedbackStatus = 'PENDING' | 'RESOLVED' | 'CLOSED';
export type FeedbackResolutionType = 'FIXED' | 'NO_FIX_NEEDED';
export type TaskStatus = 'QUEUED' | 'RUNNING' | 'SUCCEEDED' | 'FAILED' | 'CANCELLED';

export interface MySQLDatasource {
  id: string;
  name: string;
  host: string;
  port: number;
  database: string;
  username: string;
  status: 'CONNECTED' | 'ERROR';
  lastCheckedAt: string;
}

export interface DatasetField {
  id: string;
  tableId: string;
  physicalName: string;
  displayName: string;
  dataType: string;
  nullable: boolean;
  comment: string;
  businessDescription: string;
  isQueryAllowed: boolean;
  sensitiveRiskReason?: string;
  status: SemanticStatus;
}

export interface DatasetTable {
  id: string;
  datasetId: string;
  physicalName: string;
  displayName: string;
  objectType: 'TABLE' | 'VIEW' | 'SHEET';
  rowEstimate: number;
  comment: string;
  fields: DatasetField[];
}

export interface Dataset {
  id: string;
  name: string;
  description: string;
  sourceType: DatasetSourceType;
  datasourceId?: string;
  activeVersionLabel?: string; // e.g., "v2" for Excel/CSV
  schemaRevision: number;
  semanticRevision: number;
  tableCount: number;
  status: DatasetStatus;
  updatedAt: string;
  timezone: string;
  tables: DatasetTable[];
  schemaDiffNote?: string;
}

export interface SemanticTerm {
  id: string;
  datasetId: string;
  name: string;
  aliases: string[];
  description: string;
  targetType: 'METRIC' | 'FIELD' | 'NONE';
  targetName?: string;
  status: SemanticStatus;
}

export interface SemanticMetric {
  id: string;
  datasetId: string;
  name: string;
  description: string;
  tableName: string;
  aggregation: 'SUM' | 'COUNT' | 'COUNT_DISTINCT' | 'AVG' | 'MAX' | 'MIN';
  fieldName?: string;
  filtersSummary: string;
  defaultTimeField?: string;
  status: SemanticStatus;
  affectedReason?: string;
}

export interface TableRelation {
  id: string;
  datasetId: string;
  leftTable: string;
  leftField: string;
  rightTable: string;
  rightField: string;
  cardinality: '1:N' | 'N:1' | '1:1' | 'N:M';
  source: 'PK_FK' | 'AI_CANDIDATE' | 'MANUAL';
  riskWarning?: string;
  status: SemanticStatus;
}

export interface SqlExample {
  id: string;
  datasetId: string;
  question: string;
  sqlText: string;
  dialect: 'postgresql' | 'mysql';
  businessNote: string;
  dependencies: string[];
  humanConfirmed: boolean;
  status: SemanticStatus;
}

export type ChartKind = 'table' | 'bar' | 'line' | 'pie' | 'kpi';

export interface QueryResultSnapshot {
  id: string;
  rowCount: number;
  previewLimit: number;
  hasFullSnapshot: boolean;
  executedAt: string;
  sourceMode: 'EXCEL_VERSION' | 'MYSQL_REQUERY' | 'SAVED_SNAPSHOT';
  datasetVersionLabel?: string;
  columns: { key: string; title: string; type: 'text' | 'number' | 'date' }[];
  rows: Record<string, string | number>[];
  recommendedChart: ChartKind;
  sqlRedacted: string;
  basis: {
    metrics: string[];
    dimensions: string[];
    filters: string[];
    timeRange: string;
    tables: string[];
    relations: string[];
    isTemporaryMetric?: boolean;
  };
}

export interface ClarificationPrompt {
  id: string;
  questionText: string;
  options: string[];
  reason: 'AMBIGUOUS_METRIC' | 'AMBIGUOUS_TIME' | 'JOIN_RISK';
  answeredText?: string;
}

export interface QueryTurn {
  id: string;
  sessionId: string;
  turnIndex: number;
  question: string;
  createdAt: string;
  planVersion: number;
  patchBadge?: string;
  status: 'SUCCEEDED' | 'WAITING_CLARIFICATION' | 'RUNNING' | 'FAILED' | 'CANCELLED' | 'EMPTY';
  currentStageLabel?: string;
  errorSummary?: string;
  clarification?: ClarificationPrompt;
  result?: QueryResultSnapshot;
}

export interface QuerySession {
  id: string;
  title: string;
  datasetId: string;
  datasetName: string;
  datasetSourceType: DatasetSourceType;
  createdAt: string;
  updatedAt: string;
  turns: QueryTurn[];
}

export interface SavedAnalysis {
  id: string;
  title: string;
  description: string;
  datasetId: string;
  datasetName: string;
  datasetSourceType: DatasetSourceType;
  status: 'NORMAL' | 'NEEDS_REPAIR' | 'LAST_RUN_FAILED' | 'DATASOURCE_DELETED';
  lastSuccessAt: string;
  dataUpdatedAt: string;
  lastRunError?: string;
  definition: {
    metrics: string[];
    dimensions: string[];
    filters: string[];
    timeRange: string;
    orderBy: string;
  };
  snapshot?: QueryResultSnapshot;
}

export interface QueryFeedback {
  id: string;
  datasetId: string;
  datasetName: string;
  sessionId: string;
  turnId: string;
  planVersion: number;
  question: string;
  feedbackType: 'accurate' | 'inaccurate';
  reasonType: string;
  comment: string;
  status: FeedbackStatus;
  resolutionType?: FeedbackResolutionType;
  resolutionNote?: string;
  createdAt: string;
  resolvedAt?: string;
  closedAt?: string;
  reopenedAt?: string;
  historyNotes: string[];
}

export interface BackgroundTask {
  id: string;
  title: string;
  taskType: 'IMPORT_DATASET' | 'REPLACE_DATASET' | 'REFRESH_SCHEMA' | 'EXPORT_RESULT' | 'BUILD_EMBEDDINGS';
  datasetName: string;
  status: TaskStatus;
  progress: number;
  stageMessage: string;
  createdAt: string;
  updatedAt: string;
  detailMeta?: string;
  errorMessage?: string;
}

export interface PendingTodo {
  id: string;
  severity: 'error' | 'warning' | 'info';
  title: string;
  description: string;
  targetPath: string;
  actionLabel: string;
}
