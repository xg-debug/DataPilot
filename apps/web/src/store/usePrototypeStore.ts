import { create } from 'zustand';
import {
  SEED_ANALYSES,
  SEED_DATASETS,
  SEED_DATASOURCES,
  SEED_FEEDBACKS,
  SEED_METRICS,
  SEED_RELATIONS,
  SEED_SESSIONS,
  SEED_SQL_EXAMPLES,
  SEED_TASKS,
  SEED_TERMS,
} from '../mock/seedData';
import type {
  BackgroundTask,
  Dataset,
  FeedbackResolutionType,
  MySQLDatasource,
  QueryFeedback,
  QuerySession,
  QueryTurn,
  SavedAnalysis,
  SemanticMetric,
  SemanticStatus,
  SemanticTerm,
  SqlExample,
  TableRelation,
} from '../types/domain';

interface AuthState {
  isAuthenticated: boolean;
  email: string;
  accountStatus: 'ACTIVE' | 'PENDING_EMAIL';
}

interface PrototypeStore {
  auth: AuthState;
  datasources: MySQLDatasource[];
  datasets: Dataset[];
  terms: SemanticTerm[];
  metrics: SemanticMetric[];
  relations: TableRelation[];
  sqlExamples: SqlExample[];
  sessions: QuerySession[];
  activeSessionId: string;
  analyses: SavedAnalysis[];
  feedbacks: QueryFeedback[];
  tasks: BackgroundTask[];

  // Auth actions (P-01)
  loginDemo: (email: string) => void;
  registerPending: (email: string) => void;
  activateEmail: () => void;
  logout: () => void;

  // Datasource & Dataset actions (P-02 / P-08 / P-09)
  createDatasource: (conn: Omit<MySQLDatasource, 'id' | 'lastCheckedAt' | 'status'>) => MySQLDatasource;
  deleteDatasource: (datasourceId: string) => { ok: boolean; errorCode?: string; message?: string; refCount?: number };
  addDataset: (dataset: Dataset, taskNote: string) => void;
  deleteDataset: (datasetId: string) => void;
  replaceExcelDataset: (datasetId: string, simulateFailure: boolean) => { ok: boolean; newVersion?: string; message: string };
  refreshMySQLSchema: (datasetId: string) => string;

  // Semantics actions (FR-03)
  updateFieldPermission: (datasetId: string, fieldId: string, isAllowed: boolean) => void;
  batchConfirmLowRiskFields: (datasetId: string, fieldIds: string[]) => number;
  addTerm: (term: Omit<SemanticTerm, 'id'>) => void;
  setTermStatus: (termId: string, status: SemanticStatus) => void;
  addMetric: (metric: Omit<SemanticMetric, 'id'>) => void;
  setMetricStatus: (metricId: string, status: SemanticStatus) => void;
  setRelationStatus: (relationId: string, status: SemanticStatus) => void;
  confirmSqlExample: (exampleId: string) => void;

  // Query Session & Turns (P-03 / P-04 / FR-04)
  setActiveSession: (sessionId: string) => void;
  createSession: (datasetId: string, initialTitle?: string) => QuerySession | null;
  deleteSession: (sessionId: string) => void;
  startTurn: (sessionId: string, question: string) => { ok: boolean; turn?: QueryTurn; error?: string };
  answerClarification: (sessionId: string, turnId: string, answerText: string) => QueryTurn | null;
  updateTurnProgress: (sessionId: string, turnId: string, patch: Partial<QueryTurn>) => void;
  cancelTurn: (sessionId: string, turnId: string) => void;

  // Export (P-05)
  createExportTask: (params: {
    datasetName: string;
    format: 'CSV' | 'XLSX';
    scope: 'FULL_RESULT' | 'CURRENT_VIEW';
    sourceLabel: string;
    rowCount: number;
  }) => BackgroundTask;

  // Analyses (P-07 / D-08)
  saveAnalysis: (params: {
    title: string;
    description: string;
    dataset: Dataset;
    turn: QueryTurn;
  }) => { created: SavedAnalysis; hadDuplicateName: boolean };
  rerunAnalysisOfficial: (analysisId: string, simulateFailure: boolean) => { ok: boolean; message: string };
  saveAsAnalysis: (sourceId: string, newTitle: string, overrideTimeRange: string, overrideFilter: string) => SavedAnalysis | null;
  deleteAnalysis: (analysisId: string) => void;

  // Feedback (P-06)
  submitFeedback: (params: {
    datasetId: string;
    datasetName: string;
    sessionId: string;
    turnId: string;
    planVersion: number;
    question: string;
    feedbackType: 'accurate' | 'inaccurate';
    reasonType: string;
    comment: string;
  }) => QueryFeedback;
  resolveFeedback: (id: string, resolutionType: FeedbackResolutionType, resolutionNote: string) => void;
  closeFeedback: (id: string) => void;
  reopenFeedback: (id: string) => void;
}

const nowStr = () => {
  const d = new Date();
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(
    d.getMinutes()
  )}:${pad(d.getSeconds())}`;
};

export const usePrototypeStore = create<PrototypeStore>((set, get) => ({
  auth: {
    isAuthenticated: true,
    email: 'analyst@datapilot.local',
    accountStatus: 'ACTIVE',
  },
  datasources: SEED_DATASOURCES,
  datasets: SEED_DATASETS,
  terms: SEED_TERMS,
  metrics: SEED_METRICS,
  relations: SEED_RELATIONS,
  sqlExamples: SEED_SQL_EXAMPLES,
  sessions: SEED_SESSIONS,
  activeSessionId: SEED_SESSIONS[0].id,
  analyses: SEED_ANALYSES,
  feedbacks: SEED_FEEDBACKS,
  tasks: SEED_TASKS,

  loginDemo: (email) =>
    set({
      auth: { isAuthenticated: true, email, accountStatus: 'ACTIVE' },
    }),

  registerPending: (email) =>
    set({
      auth: { isAuthenticated: false, email, accountStatus: 'PENDING_EMAIL' },
    }),

  activateEmail: () =>
    set((state) => ({
      auth: { ...state.auth, isAuthenticated: true, accountStatus: 'ACTIVE' },
    })),

  logout: () =>
    set((state) => ({
      auth: { ...state.auth, isAuthenticated: false },
    })),

  createDatasource: (conn) => {
    const created: MySQLDatasource = {
      ...conn,
      id: `conn_${Date.now()}`,
      status: 'CONNECTED',
      lastCheckedAt: nowStr(),
    };
    set((state) => ({ datasources: [created, ...state.datasources] }));
    return created;
  },

  deleteDatasource: (datasourceId) => {
    const activeRefs = get().datasets.filter(
      (ds) => ds.datasourceId === datasourceId && ds.status !== 'DELETED'
    );
    if (activeRefs.length > 0) {
      return {
        ok: false,
        errorCode: 'DATASOURCE_IN_USE',
        refCount: activeRefs.length,
        message: `该 MySQL 连接仍被 ${activeRefs.length} 个数据集引用（${activeRefs
          .map((d) => d.name)
          .join('、')}），依据 P-09 规则禁止删除。请先删除关联数据集后再试。`,
      };
    }
    set((state) => ({
      datasources: state.datasources.filter((c) => c.id !== datasourceId),
    }));
    return { ok: true };
  },

  addDataset: (dataset, taskNote) => {
    const t: BackgroundTask = {
      id: `task_${Date.now()}`,
      title: `导入数据集：${dataset.name}`,
      taskType: 'IMPORT_DATASET',
      datasetName: dataset.name,
      status: 'SUCCEEDED',
      progress: 100,
      stageMessage: taskNote,
      createdAt: nowStr(),
      updatedAt: nowStr(),
      detailMeta: `${dataset.tableCount} 张表/视图已授权可用`,
    };
    set((state) => ({
      datasets: [dataset, ...state.datasets],
      tasks: [t, ...state.tasks],
    }));
  },

  deleteDataset: (datasetId) => {
    const target = get().datasets.find((d) => d.id === datasetId);
    if (!target) return;
    const t: BackgroundTask = {
      id: `task_del_${Date.now()}`,
      title: `清理已删除数据集敏感资产：${target.name}`,
      taskType: 'IMPORT_DATASET',
      datasetName: target.name,
      status: 'SUCCEEDED',
      progress: 100,
      stageMessage: '已解除连接引用（不删除共享 MySQL 连接），已清理结果快照与敏感 SQL 参数',
      createdAt: nowStr(),
      updatedAt: nowStr(),
    };
    set((state) => ({
      datasets: state.datasets.filter((d) => d.id !== datasetId),
      analyses: state.analyses.map((a) =>
        a.datasetId === datasetId
          ? {
              ...a,
              status: 'DATASOURCE_DELETED',
              snapshot: undefined,
              dataUpdatedAt: '数据源已删除，快照已按生命周期清理',
            }
          : a
      ),
      sessions: state.sessions.map((s) =>
        s.datasetId === datasetId
          ? {
              ...s,
              turns: s.turns.map((turn) => ({ ...turn, result: undefined })),
            }
          : s
      ),
      tasks: [t, ...state.tasks],
    }));
  },

  replaceExcelDataset: (datasetId, simulateFailure) => {
    const ds = get().datasets.find((d) => d.id === datasetId);
    if (!ds) return { ok: false, message: '数据集不存在' };
    const currentVer = ds.activeVersionLabel || 'v1';
    const nextNum = Number(currentVer.replace('v', '')) + 1;
    const nextVer = `v${Number.isNaN(nextNum) ? 2 : nextNum}`;

    if (simulateFailure) {
      const failTask: BackgroundTask = {
        id: `task_rep_${Date.now()}`,
        title: `替换数据集：${ds.name} (${currentVer} → ${nextVer})`,
        taskType: 'REPLACE_DATASET',
        datasetName: ds.name,
        status: 'FAILED',
        progress: 65,
        stageMessage: `严格校验失败（第 142 行 pay_amount='待定' 类型异常），已保留原版本 ${currentVer} 可继续问数`,
        createdAt: nowStr(),
        updatedAt: nowStr(),
        errorMessage: 'TYPE_CONVERSION_ERROR: 第 142 行 字段 pay_amount 期望 DECIMAL(12,2)',
      };
      set((state) => ({ tasks: [failTask, ...state.tasks] }));
      return {
        ok: false,
        message: `新文件严格校验失败，已回滚临时表。原物理版本 ${currentVer} 不受影响，仍可正常问数！`,
      };
    }

    const okTask: BackgroundTask = {
      id: `task_rep_${Date.now()}`,
      title: `原子替换数据集：${ds.name} (${currentVer} → ${nextVer})`,
      taskType: 'REPLACE_DATASET',
      datasetName: ds.name,
      status: 'SUCCEEDED',
      progress: 100,
      stageMessage: `Copy-on-Write 切换至 ${nextVer} 成功；已在飞查询继续绑定 ${currentVer} 直至完成`,
      createdAt: nowStr(),
      updatedAt: nowStr(),
    };
    set((state) => ({
      datasets: state.datasets.map((d) =>
        d.id === datasetId
          ? {
              ...d,
              activeVersionLabel: nextVer,
              schemaRevision: d.schemaRevision + 1,
              updatedAt: nowStr(),
              schemaDiffNote: `已原子切换至物理版本 ${nextVer}（在飞旧查询安全释放后回收 ${currentVer}）`,
            }
          : d
      ),
      tasks: [okTask, ...state.tasks],
    }));
    return {
      ok: true,
      newVersion: nextVer,
      message: `已成功原子切换至物理版本 ${nextVer}！正在执行中的旧查询将继续使用 ${currentVer}。`,
    };
  },

  refreshMySQLSchema: (datasetId) => {
    const ds = get().datasets.find((d) => d.id === datasetId);
    if (!ds) return '未找到数据集';
    const t: BackgroundTask = {
      id: `task_ref_${Date.now()}`,
      title: `刷新 MySQL Schema：${ds.name}`,
      taskType: 'REFRESH_SCHEMA',
      datasetName: ds.name,
      status: 'SUCCEEDED',
      progress: 100,
      stageMessage: 'Schema Diff 完成：仅标记受影响语义资产为“需修复”，未受影响配置保持可用',
      createdAt: nowStr(),
      updatedAt: nowStr(),
    };
    set((state) => ({
      datasets: state.datasets.map((d) =>
        d.id === datasetId
          ? {
              ...d,
              schemaRevision: d.schemaRevision + 1,
              updatedAt: nowStr(),
              schemaDiffNote: '最近一次 Schema 刷新完成，结构与权限校验已同步',
            }
          : d
      ),
      tasks: [t, ...state.tasks],
    }));
    return '已刷新源库 Schema 元数据（未自动修改任何正式指标定义）';
  },

  updateFieldPermission: (datasetId, fieldId, isAllowed) =>
    set((state) => ({
      datasets: state.datasets.map((d) =>
        d.id !== datasetId
          ? d
          : {
              ...d,
              semanticRevision: d.semanticRevision + 1,
              tables: d.tables.map((t) => ({
                ...t,
                fields: t.fields.map((f) =>
                  f.id === fieldId
                    ? { ...f, isQueryAllowed: isAllowed, status: 'ACTIVE' }
                    : f
                ),
              })),
            }
      ),
    })),

  batchConfirmLowRiskFields: (datasetId, fieldIds) => {
    let count = 0;
    set((state) => ({
      datasets: state.datasets.map((d) =>
        d.id !== datasetId
          ? d
          : {
              ...d,
              semanticRevision: d.semanticRevision + 1,
              tables: d.tables.map((t) => ({
                ...t,
                fields: t.fields.map((f) => {
                  if (fieldIds.includes(f.id) && !f.sensitiveRiskReason) {
                    count += 1;
                    return { ...f, status: 'ACTIVE' };
                  }
                  return f;
                }),
              })),
            }
      ),
    }));
    return count;
  },

  addTerm: (term) =>
    set((state) => ({
      terms: [{ ...term, id: `term_${Date.now()}` }, ...state.terms],
    })),

  setTermStatus: (termId, status) =>
    set((state) => ({
      terms: state.terms.map((t) => (t.id === termId ? { ...t, status } : t)),
    })),

  addMetric: (metric) =>
    set((state) => ({
      metrics: [{ ...metric, id: `met_${Date.now()}` }, ...state.metrics],
    })),

  setMetricStatus: (metricId, status) =>
    set((state) => ({
      metrics: state.metrics.map((m) =>
        m.id === metricId ? { ...m, status, affectedReason: undefined } : m
      ),
      analyses:
        status === 'ACTIVE'
          ? state.analyses.map((a) =>
              a.status === 'NEEDS_REPAIR' ? { ...a, status: 'NORMAL' } : a
            )
          : state.analyses,
    })),

  setRelationStatus: (relationId, status) =>
    set((state) => ({
      relations: state.relations.map((r) => (r.id === relationId ? { ...r, status } : r)),
    })),

  confirmSqlExample: (exampleId) =>
    set((state) => ({
      sqlExamples: state.sqlExamples.map((e) =>
        e.id === exampleId ? { ...e, humanConfirmed: true, status: 'ACTIVE' } : e
      ),
    })),

  setActiveSession: (sessionId) => set({ activeSessionId: sessionId }),

  createSession: (datasetId, initialTitle) => {
    const ds = get().datasets.find((d) => d.id === datasetId);
    if (!ds || ds.status !== 'AVAILABLE') return null;
    const created: QuerySession = {
      id: `sess_${Date.now()}`,
      title: initialTitle || `${ds.name} · 新问数会话`,
      datasetId: ds.id,
      datasetName: ds.name,
      datasetSourceType: ds.sourceType,
      createdAt: nowStr(),
      updatedAt: nowStr(),
      turns: [],
    };
    set((state) => ({
      sessions: [created, ...state.sessions],
      activeSessionId: created.id,
    }));
    return created;
  },

  deleteSession: (sessionId) =>
    set((state) => {
      const remaining = state.sessions.filter((s) => s.id !== sessionId);
      return {
        sessions: remaining,
        activeSessionId:
          state.activeSessionId === sessionId ? remaining[0]?.id ?? '' : state.activeSessionId,
      };
    }),

  startTurn: (sessionId, question) => {
    const session = get().sessions.find((s) => s.id === sessionId);
    if (!session) return { ok: false, error: '会话不存在' };
    // P-03: 同一会话禁止并发 RUNNING 查询
    const hasRunning = session.turns.some((t) => t.status === 'RUNNING');
    if (hasRunning) {
      return {
        ok: false,
        error: 'SESSION_QUERY_IN_PROGRESS: 当前会话有查询正在进行，请等待完成或先取消后再提交（已为您保留输入草稿）。',
      };
    }

    const nextIdx = session.turns.length + 1;
    const newTurn: QueryTurn = {
      id: `turn_${Date.now()}`,
      sessionId,
      turnIndex: nextIdx,
      question,
      createdAt: nowStr(),
      planVersion: nextIdx,
      status: 'RUNNING',
      currentStageLabel: '已收到问题，正在连接实时流…',
    };

    set((state) => ({
      sessions: state.sessions.map((s) =>
        s.id === sessionId
          ? {
              ...s,
              updatedAt: nowStr(),
              title: s.turns.length === 0 ? question.slice(0, 22) : s.title,
              turns: [...s.turns, newTurn],
            }
          : s
      ),
    }));

    return { ok: true, turn: newTurn };
  },

  answerClarification: (sessionId, turnId, answerText) => {
    let updatedTurn: QueryTurn | null = null;
    set((state) => ({
      sessions: state.sessions.map((s) => {
        if (s.id !== sessionId) return s;
        return {
          ...s,
          updatedAt: nowStr(),
          turns: s.turns.map((t) => {
            if (t.id !== turnId || !t.clarification) return t;
            updatedTurn = {
              ...t,
              status: 'RUNNING',
              currentStageLabel: '已接收澄清口径，正在继续查询…',
              clarification: { ...t.clarification, answeredText: answerText },
            };
            return updatedTurn;
          }),
        };
      }),
    }));
    return updatedTurn;
  },

  updateTurnProgress: (sessionId, turnId, patch) =>
    set((state) => ({
      sessions: state.sessions.map((s) =>
        s.id !== sessionId
          ? s
          : {
              ...s,
              turns: s.turns.map((t) => (t.id === turnId ? { ...t, ...patch } : t)),
            }
      ),
    })),

  cancelTurn: (sessionId, turnId) =>
    set((state) => ({
      sessions: state.sessions.map((s) =>
        s.id !== sessionId
          ? s
          : {
              ...s,
              turns: s.turns.map((t) =>
                t.id === turnId
                  ? {
                      ...t,
                      status: 'CANCELLED',
                      currentStageLabel: '用户已主动取消本次查询',
                      result: undefined,
                    }
                  : t
              ),
            }
      ),
    })),

  createExportTask: ({ datasetName, format, scope, sourceLabel, rowCount }) => {
    const task: BackgroundTask = {
      id: `task_exp_${Date.now()}`,
      title: `导出 ${format}（${scope === 'FULL_RESULT' ? '完整查询结果' : '当前展示数据'}）`,
      taskType: 'EXPORT_RESULT',
      datasetName,
      status: 'SUCCEEDED',
      progress: 100,
      stageMessage: `导出文件已写入私有对象存储 · ${rowCount} 行 · ${sourceLabel}`,
      createdAt: nowStr(),
      updatedAt: nowStr(),
      detailMeta: `格式: ${format} | 范围: ${
        scope === 'FULL_RESULT' ? '完整结果' : '当前展示'
      } | 溯源: ${sourceLabel}`,
    };
    set((state) => ({ tasks: [task, ...state.tasks] }));
    return task;
  },

  saveAnalysis: ({ title, description, dataset, turn }) => {
    const trimmed = title.trim();
    const hadDuplicateName = get().analyses.some((a) => a.title === trimmed);
    const created: SavedAnalysis = {
      id: `ana_${Date.now()}`,
      title: trimmed,
      description: description || turn.question,
      datasetId: dataset.id,
      datasetName: dataset.name,
      datasetSourceType: dataset.sourceType,
      status: 'NORMAL',
      lastSuccessAt: nowStr(),
      dataUpdatedAt:
        dataset.sourceType === 'MYSQL'
          ? `${nowStr()} (MySQL 实时快照)`
          : `${dataset.updatedAt} (Excel ${dataset.activeVersionLabel || 'v1'})`,
      definition: {
        metrics: turn.result?.basis.metrics || ['自定义查询指标'],
        dimensions: turn.result?.basis.dimensions || [],
        filters: turn.result?.basis.filters || [],
        timeRange: turn.result?.basis.timeRange || '默认统计周期',
        orderBy: '默认降序',
      },
      snapshot: turn.result,
    };
    set((state) => ({ analyses: [created, ...state.analyses] }));
    return { created, hadDuplicateName };
  },

  rerunAnalysisOfficial: (analysisId, simulateFailure) => {
    const target = get().analyses.find((a) => a.id === analysisId);
    if (!target) return { ok: false, message: '分析不存在' };
    if (target.status === 'DATASOURCE_DELETED') {
      return { ok: false, message: '数据源已删除，分析不可运行。' };
    }
    if (target.status === 'NEEDS_REPAIR') {
      return { ok: false, message: '依赖语义或 Schema 已失效，请先前往语义管理修复后再运行。' };
    }

    if (simulateFailure) {
      set((state) => ({
        analyses: state.analyses.map((a) =>
          a.id === analysisId
            ? {
                ...a,
                status: 'LAST_RUN_FAILED',
                lastRunError: `${nowStr()} 重跑超时（QUERY_TIMEOUT）：已保留上一次成功快照`,
              }
            : a
        ),
      }));
      return {
        ok: false,
        message: '本次重跑失败，已按 D-08 规则保留上一次成功结果快照与历史生成时间！',
      };
    }

    const updatedTime = nowStr();
    set((state) => ({
      analyses: state.analyses.map((a) =>
        a.id === analysisId
          ? {
              ...a,
              status: 'NORMAL',
              lastSuccessAt: updatedTime,
              lastRunError: undefined,
              snapshot: a.snapshot
                ? {
                    ...a.snapshot,
                    executedAt: updatedTime,
                    rows: a.snapshot.rows.map((r) => ({
                      ...r,
                      ...(typeof r.gmv === 'number' ? { gmv: Math.round(r.gmv * 1.03) } : {}),
                    })),
                  }
                : undefined,
            }
          : a
      ),
    }));
    return { ok: true, message: '按原正式定义重跑成功，已原子更新最近成功快照与运行时间。' };
  },

  saveAsAnalysis: (sourceId, newTitle, overrideTimeRange, overrideFilter) => {
    const src = get().analyses.find((a) => a.id === sourceId);
    if (!src) return null;
    const created: SavedAnalysis = {
      ...src,
      id: `ana_${Date.now()}`,
      title: newTitle.trim(),
      status: 'NORMAL',
      lastSuccessAt: nowStr(),
      lastRunError: undefined,
      definition: {
        ...src.definition,
        timeRange: overrideTimeRange,
        filters: overrideFilter ? [overrideFilter] : src.definition.filters,
      },
    };
    set((state) => ({ analyses: [created, ...state.analyses] }));
    return created;
  },

  deleteAnalysis: (analysisId) =>
    set((state) => ({
      analyses: state.analyses.filter((a) => a.id !== analysisId),
    })),

  submitFeedback: (params) => {
    const created: QueryFeedback = {
      id: `fb_${Date.now()}`,
      ...params,
      status: 'PENDING',
      createdAt: nowStr(),
      historyNotes: [`${nowStr()} 用户提交反馈（关联 QueryPlan v${params.planVersion}）`],
    };
    set((state) => ({ feedbacks: [created, ...state.feedbacks] }));
    return created;
  },

  resolveFeedback: (id, resolutionType, resolutionNote) =>
    set((state) => ({
      feedbacks: state.feedbacks.map((f) =>
        f.id === id
          ? {
              ...f,
              status: 'RESOLVED',
              resolutionType,
              resolutionNote,
              resolvedAt: nowStr(),
              historyNotes: [
                ...f.historyNotes,
                `${nowStr()} 已处理（${
                  resolutionType === 'FIXED' ? '已修正' : '无需修正'
                }）：${resolutionNote}`,
              ],
            }
          : f
      ),
    })),

  closeFeedback: (id) =>
    set((state) => ({
      feedbacks: state.feedbacks.map((f) =>
        f.id === id
          ? {
              ...f,
              status: 'CLOSED',
              closedAt: nowStr(),
              historyNotes: [...f.historyNotes, `${nowStr()} 归档为已关闭`],
            }
          : f
      ),
    })),

  reopenFeedback: (id) =>
    set((state) => ({
      feedbacks: state.feedbacks.map((f) =>
        f.id === id
          ? {
              ...f,
              status: 'PENDING',
              reopenedAt: nowStr(),
              historyNotes: [...f.historyNotes, `${nowStr()} 已关闭条目被重新打开为待处理（保留旧结论）`],
            }
          : f
      ),
    })),
}));
