import { TableScope } from '../../components/TableScope';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Alert,
  Button,
  Collapse,
  Dropdown,
  Empty,
  Input,
  Modal,
  Popconfirm,
  Radio,
  Select,
  Space,
  Spin,
  Table,
  Tag,
  Tooltip,
  Typography,
  message,
} from 'antd';
import {
  BookOutlined,
  CheckOutlined,
  CopyOutlined,
  DatabaseOutlined,
  DeleteOutlined,
  DislikeOutlined,
  DownloadOutlined,
  LikeOutlined,
  NodeIndexOutlined,
  PlusCircleOutlined,
  PlusOutlined,
  RightOutlined,
  SaveOutlined,
  SearchOutlined,
  SendOutlined,
  StopOutlined,
} from '@ant-design/icons';
import { listDatasets } from '../../api/datasets';
import {
  cancelQueryTurn,
  clarifyQuery,
  createQuerySession,
  deleteQuerySession,
  exportQueryResult,
  getQueryResultRows,
  getQueryResultSql,
  getQuerySessionDetail,
  getTurnPlanVersions,
  listQuerySessions,
  streamQuery,
  type ClarificationOption,
  type QueryClarificationPayload,
  type QueryResultPayload,
  type QuerySessionTurnDto,
  type QueryTraceDto,
} from '../../api/query';
import { createSavedAnalysis } from '../../api/analyses';
import { stageSqlExampleFromTurn } from '../../api/semantics';
import { submitQueryFeedback } from '../../api/feedback';
import { ApiError, downloadAuthenticatedFile } from '../../api/client';
import { DiagnosisTreeCard } from '../../components/DiagnosisTreeCard';
import { EChartView, normalizeChartColumns, type ChartKind } from '../../components/EChartView';
import { QueryTraceDrawer } from '../../components/QueryTraceDrawer';

const { Text } = Typography;

interface LocationAskState {
  sessionId?: string;
  datasetId?: string;
  initialQuestion?: string;
  startNew?: number;
}

const STARTER_PROMPTS = [
  '查看核心指标汇总与前 20 条记录',
  '按主要维度对比分析并排序',
  '查看近期核心指标变化趋势',
];

const TURN_STATUS_META: Record<string, { label: string; color: string } | undefined> = {
  WAITING_CLARIFICATION: { label: '待澄清', color: 'warning' },
  FAILED: { label: '查询失败', color: 'error' },
  CANCELLED: { label: '已取消', color: 'default' },
  RUNNING: { label: '分析中', color: 'processing' },
  QUEUED: { label: '排队中', color: 'processing' },
};

function makeUuid(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  return `req_${Date.now()}_${Math.random().toString(16).slice(2)}`;
}

function DataPilotAvatar({ size = 28 }: { size?: number }) {
  return (
    <div
      style={{
        width: size,
        height: size,
        borderRadius: size >= 32 ? 8 : 6,
        background: '#2563EB',
        color: '#FFFFFF',
        display: 'inline-flex',
        alignItems: 'center',
        justifyContent: 'center',
        fontWeight: 700,
        fontSize: size >= 32 ? 16 : 13.5,
        flexShrink: 0,
      }}
    >
      D
    </div>
  );
}

function ReplySteps({ steps, complete }: { steps: string[]; complete: boolean }) {
  const [collapsed, setCollapsed] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const open = complete ? expanded : !collapsed;
  const label = complete ? (open ? '收起分析过程' : '查看分析过程') : steps.at(-1) ?? '正在提交问题';
  return (
    <div className="dp-reply-steps">
      <button type="button" aria-expanded={open} onClick={() => complete ? setExpanded(!expanded) : setCollapsed(!collapsed)}>
        {complete ? <CheckOutlined /> : <span className="dp-step-pulse" />}
        <span role="status">{label}</span>
        <RightOutlined rotate={open ? 90 : 0} style={{ fontSize: 10 }} />
      </button>
      {open && steps.length > 0 && (
        <ol>{steps.slice(0, complete ? steps.length : -1).map((step, index) => (
          <li key={index}><CheckOutlined />{step}</li>
        ))}</ol>
      )}
    </div>
  );
}

function HistorySidebarIcon() {
  return (
    <svg width="18" height="18" viewBox="0 0 18 18" fill="none" aria-hidden="true">
      <rect x="2.25" y="3" width="13.5" height="12" rx="2.25" stroke="currentColor" strokeWidth="1.5" />
      <path d="M6.75 3.5V14.5" stroke="currentColor" strokeWidth="1.5" />
    </svg>
  );
}

export function QueryPage() {
  const location = useLocation();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const navState = (location.state as LocationAskState | null) || null;

  const [activeSessionId, setActiveSessionId] = useState<string | undefined>(navState?.sessionId);
  const [analysisMode, setAnalysisMode] = useState<'auto' | 'attribution' | 'pareto' | 'quantile'>('auto');
  const [questionInput, setQuestionInput] = useState('');

  // Shell & picker state
  const [historyOpen, setHistoryOpen] = useState(false);
  const [datasetPickerOpen, setDatasetPickerOpen] = useState(false);
  const [datasetSearch, setDatasetSearch] = useState('');
  const [historySearch, setHistorySearch] = useState('');

  // Streaming state
  const [isStreaming, setIsStreaming] = useState(false);
  const [pendingQuestion, setPendingQuestion] = useState('');
  const [steps, setSteps] = useState<string[]>([]);
  const [liveText, setLiveText] = useState('');
  const [completedSteps, setCompletedSteps] = useState<Record<string, string[]>>({});
  const addStep = useCallback((label: string) => {
    setSteps((previous) => previous.at(-1) === label ? previous : [...previous, label]);
  }, []);
  const [activeTurnId, setActiveTurnId] = useState<string | null>(null);
  const [liveClarification, setLiveClarification] = useState<QueryClarificationPayload | null>(null);
  const [clarifyCustomInput, setClarifyCustomInput] = useState('');
  const [streamError, setStreamError] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const autoSentKeyRef = useRef<string | null>(null);
  const messagesEndRef = useRef<HTMLDivElement | null>(null);

  // Per-result view & server pagination state
  const [chartKinds, setChartKinds] = useState<Record<string, ChartKind | 'table'>>({});
  const [pagedRowsMap, setPagedRowsMap] = useState<
    Record<string, { page: number; pageSize: number; rows: Array<Record<string, unknown>> }>
  >({});

  // Trace drawer state
  const [traceMap, setTraceMap] = useState<Record<string, QueryTraceDto>>({});
  const [traceTurnId, setTraceTurnId] = useState<string | null>(null);

  // Export modal
  const [exportTarget, setExportTarget] = useState<NonNullable<QuerySessionTurnDto['result']> | null>(null);
  const [exportFormat, setExportFormat] = useState<'CSV' | 'XLSX'>('XLSX');
  const [exportScope, setExportScope] = useState<'FULL_RESULT' | 'CURRENT_VIEW'>('FULL_RESULT');

  // Save analysis modal
  const [saveTarget, setSaveTarget] = useState<QuerySessionTurnDto | null>(null);
  const [saveName, setSaveName] = useState('');
  const [saveDesc, setSaveDesc] = useState('');

  // Feedback modal
  const [fbTarget, setFbTarget] = useState<{
    turnId: string;
    resultId?: string;
    executionId: string | null;
    type: 'accurate' | 'inaccurate';
  } | null>(null);
  const [fbReason, setFbReason] = useState('指标口径偏差');
  const [fbComment, setFbComment] = useState('');

  const datasetsQuery = useQuery({
    queryKey: ['datasets'],
    queryFn: () => listDatasets(),
  });

  const sessionsQuery = useQuery({
    queryKey: ['sessions'],
    queryFn: () => listQuerySessions(),
  });

  const availableDatasets = useMemo(
    () => (datasetsQuery.data?.items || []).filter((d) => d.status === 'AVAILABLE'),
    [datasetsQuery.data]
  );

  const filteredDatasets = useMemo(() => {
    const kw = datasetSearch.trim().toLowerCase();
    if (!kw) return availableDatasets;
    return availableDatasets.filter((d) => d.name.toLowerCase().includes(kw));
  }, [availableDatasets, datasetSearch]);

  const sessions = sessionsQuery.data?.items || [];

  const filteredSessions = useMemo(() => {
    const kw = historySearch.trim().toLowerCase();
    if (!kw) return sessions;
    return sessions.filter(
      (s) =>
        s.title.toLowerCase().includes(kw) ||
        (s.dataset_name || '').toLowerCase().includes(kw)
    );
  }, [sessions, historySearch]);

  // Sync navigation state changes
  useEffect(() => {
    if (navState?.startNew) {
      setActiveSessionId(undefined);
      setLiveClarification(null);
      setStreamError(null);
      setQuestionInput('');
    }
  }, [navState?.startNew]);

  useEffect(() => {
    if (navState?.sessionId) {
      setActiveSessionId(navState.sessionId);
    }
  }, [navState?.sessionId]);

  useEffect(() => {
    if (navState?.initialQuestion && !navState?.sessionId) {
      setQuestionInput(navState.initialQuestion);
      setDatasetPickerOpen(true);
    }
  }, [navState?.initialQuestion, navState?.sessionId]);

  const sessionDetailQuery = useQuery({
    queryKey: ['session', activeSessionId],
    queryFn: () => getQuerySessionDetail(activeSessionId!),
    enabled: Boolean(activeSessionId),
  });

  const [tableIds, setTableIds] = useState<string[]>([]);
  useEffect(() => { setAnalysisMode('auto'); setTableIds([]); }, [activeSessionId]);
  const currentSession = sessionDetailQuery.data;
  const currentDataset = (datasetsQuery.data?.items || []).find(
    (d) => d.id === currentSession?.dataset_id
  );
  const currentDatasetName = currentDataset?.name || currentSession?.dataset_name || '数据集';

  // Auto-scroll when turns or live stream state update
  useEffect(() => {
    if (activeSessionId) {
      messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' });
    }
  }, [activeSessionId, currentSession?.turns.length, isStreaming, liveClarification, streamError, steps.length]);

  useEffect(() => {
    if (!isStreaming && activeTurnId && steps.length && liveText && !streamError) {
      setCompletedSteps(old => ({ ...old, [activeTurnId]: steps }));
    }
  }, [isStreaming, activeTurnId, steps, liveText, streamError]);

  const createSessionMutation = useMutation({
    mutationFn: (dsId: string) => createQuerySession(dsId),
    onSuccess: (sess) => {
      setActiveSessionId(sess.id);
      setDatasetPickerOpen(false);
      setDatasetSearch('');
      setLiveClarification(null);
      setStreamError(null);
      void queryClient.invalidateQueries({ queryKey: ['sessions'] });
    },
    onError: (err) => {
      message.error(err instanceof ApiError ? err.message : '创建会话失败');
    },
  });

  const deleteSessionMutation = useMutation({
    mutationFn: (sid: string) => deleteQuerySession(sid),
    onSuccess: (_res, sid) => {
      message.success('会话已删除');
      if (activeSessionId === sid) {
        setActiveSessionId(undefined);
        setLiveClarification(null);
        setStreamError(null);
      }
      void queryClient.invalidateQueries({ queryKey: ['sessions'] });
      void queryClient.invalidateQueries({ queryKey: ['workspace-summary'] });
    },
    onError: (err) => {
      message.error(err instanceof ApiError ? err.message : '删除会话失败');
    },
  });

  const handleAsk = useCallback(
    async (explicitQuestion?: string) => {
      if (abortRef.current) return;
      const q = (explicitQuestion ?? questionInput).trim();
      if (!q) {
        message.warning('请输入分析问题');
        return;
      }
      if (!activeSessionId || !currentSession?.dataset_id) {
        setDatasetPickerOpen(true);
        return;
      }

      if (!explicitQuestion) {
        setQuestionInput('');
        setAnalysisMode('auto');
      }
      setStreamError(null);
      setLiveClarification(null);
      setIsStreaming(true);
      setActiveTurnId(null);
      setPendingQuestion(q);
      setLiveText('');
      setSteps([]);

      const restoreQuestion = () => {
        if (!explicitQuestion && !ctrl.signal.aborted) {
          setQuestionInput(q);
          setAnalysisMode(analysisMode);
        }
      };
      const ctrl = new AbortController();
      abortRef.current = ctrl;

      // Let the browser paint coalesced network chunks, without holding up long answers.
      let paintDeadline = 0;
      const animateReply = !window.matchMedia('(prefers-reduced-motion: reduce)').matches;
      const latestPlanVersion =
        currentSession.turns
          ?.map((t) => t.plan_version)
          .filter((v): v is number => typeof v === 'number')
          .at(-1) ?? null;

      try {
        await streamQuery(
          {
            session_id: activeSessionId,
            dataset_id: currentSession.dataset_id,
            question: q,
            table_ids: tableIds,
            analysis_mode: explicitQuestion ? 'auto' : analysisMode,
            base_plan_version: latestPlanVersion,
            client_request_id: makeUuid(),
          },
          {
            onDelta: async ({ turn_id, text }) => {
              setActiveTurnId(turn_id);
              setLiveText(old => old + text);
              if (!paintDeadline) paintDeadline = performance.now() + 450;
              if (animateReply && !document.hidden && performance.now() < paintDeadline) {
                await new Promise<void>(resolve => {
                  const fallback = window.setTimeout(resolve, 50);
                  requestAnimationFrame(() => { clearTimeout(fallback); resolve(); });
                });
              }
            },
            onStage: (ev) => {
              setActiveTurnId(ev.turn_id);
              addStep(ev.stage);
            },
            onClarification: (clar) => {
              setActiveTurnId(clar.turn_id);
              setLiveClarification(clar);
              addStep('等待补充条件');
            },
            onAttributionNode: (ev) => {
              setActiveTurnId(ev.turn_id);
              if (ev.node.node_type === 'factor') addStep('核对各因素对变化的贡献');
            },
            onSandboxCompleted: (ev) => {
              setActiveTurnId(ev.turn_id);
              addStep('核对统计结果');
            },
            onTraceSummary: (trace) => {
              setTraceMap((prev) => ({ ...prev, [trace.turn_id]: trace }));
            },
            onAnswer: ({ turn_id }) => {
              setActiveTurnId(turn_id);

            },
            onResult: (res: QueryResultPayload) => {
              setActiveTurnId(res.turn_id);
              setLiveClarification(null);

            },
            onCancelled: () => {
              setLiveText('');
            },
            onError: (err) => {
              restoreQuestion();
              setStreamError(err.message);
            },
          },
          ctrl.signal
        );
      } catch (err) {
        if ((err as Error).name !== 'AbortError') {
          restoreQuestion();
          setStreamError((err as Error).message);
        }
      } finally {
        await queryClient.invalidateQueries({ queryKey: ['session', activeSessionId] });
        if (abortRef.current === ctrl) {
          abortRef.current = null;
          setIsStreaming(false);
        }
        void queryClient.invalidateQueries({ queryKey: ['sessions'] });
      }
    },
    [questionInput, analysisMode, tableIds, activeSessionId, currentSession, queryClient, addStep]
  );

  // Trigger initial question from Workbench / Topbar once
  useEffect(() => {
    const initQ = navState?.initialQuestion;
    const initSess = navState?.sessionId;
    if (initQ && initSess && currentSession?.id === initSess && currentSession.turns.length === 0) {
      const guardKey = `${initSess}:${initQ}`;
      if (autoSentKeyRef.current !== guardKey) {
        autoSentKeyRef.current = guardKey;
        void handleAsk(initQ);
      }
    }
  }, [navState?.initialQuestion, navState?.sessionId, currentSession, handleAsk]);

  const handleAnswerClarification = async (
    clar: QueryClarificationPayload,
    option?: ClarificationOption
  ) => {
    const answerText = option ? option.label : clarifyCustomInput.trim();
    if (!answerText) {
      message.warning('请选择澄清选项或输入补充条件');
      return;
    }
    setStreamError(null);
    setIsStreaming(true);
    setActiveTurnId(clar.turn_id);
    setLiveClarification(null);
    setPendingQuestion(answerText);
    setLiveText('');
    setSteps(['应用补充条件']);

    const ctrl = new AbortController();
    abortRef.current = ctrl;

    const basePlanVersion =
      currentSession?.turns
        ?.find((t) => t.id === clar.turn_id)
        ?.plan_version ?? 1;

    try {
      await clarifyQuery(
        clar.turn_id,
        {
          clarification_id: clar.clarification_id,
          answer: answerText,
          selection: option?.payload,
          base_plan_version: basePlanVersion,
          idempotency_key: makeUuid(),
        },
        {
          onStage: (ev) => {
            addStep(ev.stage);
          },
          onClarification: (nextClar) => {
            setLiveClarification(nextClar);
          },
          onTraceSummary: (trace) => {
            setTraceMap((prev) => ({ ...prev, [trace.turn_id]: trace }));
          },
          onResult: () => {
            setLiveClarification(null);
            setClarifyCustomInput('');
          },
          onError: (err) => {
            setStreamError(err.message);
          },
        },
        ctrl.signal
      );
    } catch (err) {
      if ((err as Error).name !== 'AbortError') {
        setStreamError(err instanceof ApiError ? err.message : (err as Error).message);
      }
    } finally {
      if (activeSessionId) await queryClient.invalidateQueries({ queryKey: ['session', activeSessionId] });
      if (abortRef.current === ctrl) {
        abortRef.current = null;
        setIsStreaming(false);
      }
    }
  };

  const handleCancelStream = async () => {
    abortRef.current?.abort();
    setLiveText('');
    if (activeTurnId) {
      try {
        await cancelQueryTurn(activeTurnId);
      } catch {
        // ignore if already terminal
      }
    }
    message.info('已停止当前查询执行');
  };

  const handleLoadPage = async (resultId: string, page: number, pageSize: number) => {
    const offset = (page - 1) * pageSize;
    try {
      const res = await getQueryResultRows(resultId, offset, pageSize);
      setPagedRowsMap((prev) => ({
        ...prev,
        [resultId]: { page, pageSize, rows: res.rows },
      }));
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : '加载分页数据失败');
    }
  };

  const handleNewChatToolbarClick = () => {
    if (isStreaming) {
      message.warning('请先停止当前正在进行的查询');
      return;
    }
    if (activeSessionId) {
      setActiveSessionId(undefined);
      setLiveClarification(null);
      setStreamError(null);
      setQuestionInput('');
    } else {
      setDatasetPickerOpen(true);
    }
  };

  const stageExampleMutation = useMutation({
    mutationFn: (turnId: string) => {
      if (!currentSession?.dataset_id) throw new Error('缺少数据集上下文');
      return stageSqlExampleFromTurn(currentSession.dataset_id, { turn_id: turnId });
    },
    onSuccess: () => {
      message.success('已提交至「语义管理 → SQL 示例」待审核队列，人工确认后生效');
      if (currentSession?.dataset_id) {
        void queryClient.invalidateQueries({ queryKey: ['semantics-examples', currentSession.dataset_id] });
      }
    },
    onError: (err) => {
      message.error(err instanceof ApiError ? err.message : (err as Error).message);
    },
  });

  const exportMutation = useMutation({
    mutationFn: async () => {
      if (!exportTarget) throw new Error('无效结果');
      const sourceMode = currentDataset?.source_type === 'MYSQL' ? 'MYSQL_REQUERY' : 'EXCEL_VERSION';
      return exportQueryResult(exportTarget.result_id, {
        format: exportFormat,
        scope: exportScope,
        source_mode: sourceMode,
      });
    },
    onSuccess: async (job) => {
      void queryClient.invalidateQueries({ queryKey: ['export-jobs'] });
      void queryClient.invalidateQueries({ queryKey: ['tasks'] });
      if (job.requery_notice) {
        message.info(job.requery_notice);
      }
      if (job.download_url) {
        await downloadAuthenticatedFile(job.download_url, job.filename);
        message.success(`导出完成：${job.filename} (${job.row_count} 行)`);
      }
      setExportTarget(null);
    },
    onError: (err) => {
      message.error(err instanceof ApiError ? err.message : (err as Error).message);
    },
  });

  const saveAnalysisMutation = useMutation({
    mutationFn: async () => {
      if (!saveTarget?.result || !activeSessionId) {
        throw new Error('缺少查询结果或会话信息');
      }
      if (!saveName.trim()) {
        throw new Error('请填写分析名称');
      }
      let planJson = saveTarget.plan_summary;
      if (!planJson) {
        const versions = await getTurnPlanVersions(activeSessionId, saveTarget.id);
        planJson = versions.items.at(-1)?.plan ?? null;
      }
      if (!planJson) {
        throw new Error('未能获取该轮次的分析配置');
      }
      return createSavedAnalysis({
        name: saveName.trim(),
        description: saveDesc.trim(),
        plan_json: planJson,
        query_result_id: saveTarget.result.result_id,
      });
    },
    onSuccess: (created) => {
      if (created.duplicate_name_warning) {
        message.warning('已保存分析（提示：您已有同名分析，系统已按独立 ID 与快照隔离保存）');
      } else {
        message.success('已保存至「我的分析」');
      }
      setSaveTarget(null);
      setSaveName('');
      setSaveDesc('');
      void queryClient.invalidateQueries({ queryKey: ['analyses'] });
      void queryClient.invalidateQueries({ queryKey: ['workspace-summary'] });
    },
    onError: (err) => {
      message.error(err instanceof ApiError ? err.message : (err as Error).message);
    },
  });

  const feedbackMutation = useMutation({
    mutationFn: async () => {
      if (!fbTarget) throw new Error('缺少反馈上下文');
      let execId = fbTarget.executionId;
      if (!execId && fbTarget.resultId) {
        const sqlMeta = await getQueryResultSql(fbTarget.resultId);
        execId = sqlMeta.execution_id;
      }
      return submitQueryFeedback(fbTarget.turnId, {
        execution_id: execId,
        feedback_type: fbTarget.type,
        reason_type: fbTarget.type === 'inaccurate' ? fbReason : '结果准确',
        comment: fbComment.trim(),
      });
    },
    onSuccess: () => {
      message.success('感谢反馈！已提交至右上角「反馈追踪」');
      setFbTarget(null);
      setFbComment('');
      void queryClient.invalidateQueries({ queryKey: ['feedback'] });
      void queryClient.invalidateQueries({ queryKey: ['workspace-summary'] });
    },
    onError: (err) => {
      message.error(err instanceof ApiError ? err.message : (err as Error).message);
    },
  });

  return (
    <div className="dp-chat-shell">
      {/* Collapsible Session History Rail */}
      {historyOpen && (
        <aside className="dp-chat-history">
          <div
            style={{
              height: 52,
              padding: '0 14px',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              borderBottom: '1px solid var(--dp-border)',
              flexShrink: 0,
            }}
          >
            <Text strong style={{ fontSize: 13.5, color: '#111827' }}>
              历史对话
            </Text>
            <Button
              size="small"
              type="primary"
              ghost
              icon={<PlusOutlined />}
              onClick={() => {
                if (isStreaming) {
                  message.warning('请先停止当前正在进行的查询');
                  return;
                }
                setDatasetPickerOpen(true);
              }}
            >
              新建
            </Button>
          </div>

          {sessions.length > 5 && (
            <div style={{ padding: '10px 10px 4px', flexShrink: 0 }}>
              <Input
                size="small"
                allowClear
                prefix={<SearchOutlined style={{ color: 'var(--dp-text-muted)' }} />}
                placeholder="搜索历史对话..."
                value={historySearch}
                onChange={(e) => setHistorySearch(e.target.value)}
              />
            </div>
          )}

          <div style={{ flex: 1, overflowY: 'auto', padding: '10px' }}>
            {sessionsQuery.isLoading ? (
              <div style={{ textAlign: 'center', padding: 24 }}>
                <Spin size="small" />
              </div>
            ) : filteredSessions.length === 0 ? (
              <Empty
                image={Empty.PRESENTED_IMAGE_SIMPLE}
                description={historySearch.trim() ? '无匹配会话' : '暂无历史对话'}
              />
            ) : (
              filteredSessions.map((sess) => {
                const selected = sess.id === activeSessionId;
                return (
                  <div
                    key={sess.id}
                    className={`dp-chat-history-item ${selected ? 'is-active' : ''}`}
                    onClick={() => {
                      if (isStreaming) {
                        message.warning('请先停止当前正在进行的查询');
                        return;
                      }
                      setActiveSessionId(sess.id);
                      setLiveClarification(null);
                      setStreamError(null);
                    }}
                  >
                    <div style={{ minWidth: 0, flex: 1 }}>
                      <Text
                        strong={selected}
                        ellipsis
                        style={{ display: 'block', fontSize: 13, color: '#111827' }}
                      >
                        {sess.title}
                      </Text>
                      <Text
                        type="secondary"
                        ellipsis
                        style={{ display: 'block', fontSize: 11.5, marginTop: 2 }}
                      >
                        {sess.dataset_name || '数据集'}
                      </Text>
                    </div>
                    <Popconfirm
                      title="删除该会话及其专属结果？"
                      onConfirm={(e) => {
                        e?.stopPropagation();
                        deleteSessionMutation.mutate(sess.id);
                      }}
                    >
                      <Button
                        size="small"
                        type="text"
                        danger
                        icon={<DeleteOutlined />}
                        onClick={(e) => e.stopPropagation()}
                        aria-label="删除会话"
                      />
                    </Popconfirm>
                  </div>
                );
              })
            )}
          </div>
        </aside>
      )}

      {/* Main Conversation Canvas */}
      <div className="dp-chat-main">
        <div className={`dp-chat-toolbar ${activeSessionId ? 'has-border' : ''}`}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 6, minWidth: 0 }}>
            <Tooltip title={historyOpen ? '收起历史会话' : '展开历史会话'}>
              <button
                type="button"
                className="dp-chat-icon-btn"
                onClick={() => setHistoryOpen((prev) => !prev)}
                aria-label={historyOpen ? '收起历史会话' : '展开历史会话'}
              >
                <HistorySidebarIcon />
              </button>
            </Tooltip>

            <Tooltip title="开启新问数">
              <button
                type="button"
                className="dp-chat-icon-btn"
                onClick={handleNewChatToolbarClick}
                aria-label="开启新问数"
              >
                <PlusCircleOutlined style={{ fontSize: 17 }} />
              </button>
            </Tooltip>

            {activeSessionId && (
              <>
                <span
                  style={{
                    width: 1,
                    height: 16,
                    background: 'var(--dp-border)',
                    margin: '0 6px',
                    flexShrink: 0,
                  }}
                />
                <Text
                  strong
                  ellipsis
                  style={{ fontSize: 14, color: '#111827', maxWidth: 360 }}
                >
                  {currentSession?.title || '新对话'}
                </Text>
                <span className="dp-pill dp-pill-sky" style={{ flexShrink: 0 }}>
                  <DatabaseOutlined />
                  <span>{currentDatasetName}</span>
                </span>
              </>
            )}
          </div>
        </div>

        {!activeSessionId ? (
          <div className="dp-chat-welcome">
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', gap: 12 }}>
              <DataPilotAvatar size={32} />
              <span
                style={{
                  fontSize: 24,
                  fontWeight: 700,
                  letterSpacing: '-0.02em',
                  color: '#111827',
                }}
              >
                你好，我是 DataPilot，很高兴为你服务
              </span>
            </div>
            <div
              style={{
                marginTop: 12,
                fontSize: 14,
                color: '#6B7280',
                lineHeight: 1.6,
              }}
            >
              我可以查询数据、生成图表、分析数据、诊断波动等，请选择一个数据集，开启智能问数吧~
            </div>
            <button
              type="button"
              className="dp-chat-start-box"
              style={{ marginTop: 28 }}
              onClick={() => setDatasetPickerOpen(true)}
            >
              <PlusCircleOutlined style={{ fontSize: 16 }} />
              <span>开启问数</span>
            </button>
          </div>
        ) : (
          <>
            <div className="dp-chat-thread">
              <div className="dp-chat-thread-inner">
                {sessionDetailQuery.isLoading ? (
                  <div style={{ textAlign: 'center', padding: 48 }}>
                    <Spin tip="正在加载会话..." />
                  </div>
                ) : (!currentSession || currentSession.turns.length === 0) &&
                  !isStreaming &&
                  !liveClarification &&
                  !streamError ? (
                  <div
                    style={{
                      padding: '48px 16px 24px',
                      textAlign: 'center',
                      display: 'flex',
                      flexDirection: 'column',
                      alignItems: 'center',
                      gap: 12,
                    }}
                  >
                    <DataPilotAvatar size={36} />
                    <Text strong style={{ fontSize: 17, color: '#111827' }}>
                      已连接「{currentDatasetName}」
                    </Text>
                    <Text type="secondary" style={{ fontSize: 13.5 }}>
                      在下方输入业务问题，即可查询数据并生成图表
                    </Text>
                    <Space wrap size={[8, 8]} style={{ marginTop: 8, justifyContent: 'center' }}>
                      {STARTER_PROMPTS.map((prompt) => (
                        <span
                          key={prompt}
                          className="dp-prompt-chip"
                          onClick={() => void handleAsk(prompt)}
                        >
                          {prompt}
                        </span>
                      ))}
                    </Space>
                  </div>
                ) : (
                  currentSession?.turns.map((turn) => {
                    if (isStreaming && pendingQuestion && activeTurnId === turn.id && !turn.clarification) return null;
                    const res = turn.result;
                    const pageState = res ? pagedRowsMap[res.result_id] : undefined;
                    const rowsToRender = pageState?.rows ?? res?.preview_rows ?? [];
                    const recommended = res?.chart_recommendation?.chart_type;
                    const activeChartMode = res && chartKinds[res.result_id] ||
                      (recommended === 'line' || recommended === 'bar' || recommended === 'pie' ? recommended : 'table');
                    const statusMeta = TURN_STATUS_META[turn.status];
                    const evidence = turn.answer?.evidence;

                    return (
                      <div key={turn.id} style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
                        {/* User bubble */}
                        <div className="dp-chat-user-row">
                          <div className="dp-chat-user-bubble">{turn.question}</div>
                        </div>

                        {/* Assistant response */}
                        <div className="dp-chat-assistant-row">
                          <DataPilotAvatar size={28} />
                          <div className="dp-chat-assistant-card">
                            {completedSteps[turn.id] && turn.status === 'SUCCEEDED' && (
                              <ReplySteps steps={completedSteps[turn.id]} complete />
                            )}
                            {(statusMeta || turn.is_temporary_metric) && (
                              <Space wrap size={6} style={{ marginBottom: 12 }}>
                                {statusMeta && <Tag color={statusMeta.color}>{statusMeta.label}</Tag>}
                                {turn.is_temporary_metric && <Tag color="orange">临时口径</Tag>}
                              </Space>
                            )}

                            {turn.clarification &&
                              turn.clarification.status === 'PENDING' &&
                              !liveClarification && (
                                <Alert
                                  type="warning"
                                  showIcon
                                  style={{ marginBottom: 12 }}
                                  message={`待澄清：${turn.clarification.question_text}`}
                                  description={
                                    <Space wrap>
                                      {(turn.clarification.options || []).map((opt) => (
                                        <Button
                                          key={opt.value}
                                          size="small"
                                          onClick={() =>
                                            void handleAnswerClarification(
                                              {
                                                turn_id: turn.id,
                                                attempt_id: '',
                                                clarification_id: turn.clarification!.id,
                                                clarification_type: turn.clarification!.clarification_type,
                                                question: turn.clarification!.question_text,
                                                options: turn.clarification!.options,
                                                status: turn.clarification!.status,
                                              },
                                              opt
                                            )
                                          }
                                        >
                                          {opt.label}
                                        </Button>
                                      ))}
                                    </Space>
                                  }
                                />
                              )}

                            {turn.answer && !turn.diagnosis_tree && !turn.sandbox_summary && (
                              <div style={{ marginBottom: 12, lineHeight: 1.8, overflowWrap: 'anywhere' }}>
                                <div style={{ whiteSpace: 'pre-wrap', fontSize: 15, color: '#111827' }}>{turn.answer.text}</div>
                                {evidence && (
                                  <div style={{ marginTop: 8 }}>
                                    {(evidence.truncated || evidence.preview_only) && (
                                      <div style={{ color: '#92400E', fontSize: 13 }}>
                                        {evidence.truncated
                                          ? '已达到查询上限，可能还有其他结果。'
                                          : '表格仅展示部分结果，翻页可查看更多。'}
                                      </div>
                                    )}
                                    <details style={{ fontSize: 13, color: '#4B5563' }}>
                                      <summary style={{ cursor: 'pointer', width: 'fit-content', color: '#2563EB' }}>计算依据</summary>
                                      <dl style={{ display: 'grid', gridTemplateColumns: 'max-content minmax(0, 1fr)',
                                        gap: '5px 20px', padding: '10px 14px', background: '#F8FAFC',
                                        border: '1px solid #E2E8F0', borderRadius: 6, margin: '6px 0' }}>
                                        {evidence.facts.map((item, idx) => (
                                          <div key={idx} style={{ display: 'contents' }}>
                                            <dt style={{ color: '#64748B' }}>{item.label}</dt>
                                            <dd style={{ margin: 0 }}>{item.value}</dd>
                                          </div>
                                        ))}
                                      </dl>
                                    </details>
                                  </div>
                                )}
                                <Space wrap size={8} style={{ marginTop: 8 }}>
                                  {turn.answer.needs_tables && currentDataset && currentSession.turns.at(-1)?.id === turn.id && (
                                    <TableScope label={currentDataset.source_type === 'MYSQL' && currentDataset.table_count === 1 ? '查看可补充的表' : '调整问数范围'}
                                      terms={[turn.question, ...(turn.answer.missing_concepts ?? [])]}
                                      dataset={currentDataset} selected={tableIds}
                                      disabled={isStreaming} onChange={ids => {
                                        setTableIds(ids);
                                        setQuestionInput(old => old || turn.question);
                                      }} />
                                  )}
                                  {!isStreaming && currentSession.turns.at(-1)?.id === turn.id && turn.answer.suggestions?.map((q) => (
                                    <Button key={q} size="small" disabled={isStreaming}
                                      onClick={() => void handleAsk(q)}>{q}</Button>
                                  ))}
                                  {!res && turn.answer.kind !== 'stale' && <>
                                    <Button size="small" type="text" icon={<LikeOutlined />}
                                      onClick={() => setFbTarget({ turnId: turn.id, executionId: null, type: 'accurate' })}>准确</Button>
                                    <Button size="small" type="text" icon={<DislikeOutlined />}
                                      onClick={() => setFbTarget({ turnId: turn.id, executionId: null, type: 'inaccurate' })}>纠错</Button>
                                    <Button size="small" type="text" icon={<NodeIndexOutlined />}
                                      onClick={() => setTraceTurnId(turn.id)}>执行追踪</Button>
                                  </>}
                                </Space>
                              </div>
                            )}
                            {res ? (
                              <Space direction="vertical" size="middle" style={{ width: '100%' }}>
                                {turn.diagnosis_tree && <DiagnosisTreeCard tree={turn.diagnosis_tree} />}
                                {turn.sandbox_summary && (
                                  <div
                                    style={{
                                      background: '#F8FAFC',
                                      border: '1px solid #E5E7EB',
                                      borderRadius: 6,
                                      padding: '10px 12px',
                                      display: 'flex',
                                      justifyContent: 'space-between',
                                      alignItems: 'center',
                                      flexWrap: 'wrap',
                                      gap: 8,
                                    }}
                                  >
                                    <Text style={{ color: '#111827', fontSize: 13 }}>
                                      {turn.sandbox_summary.summary}
                                    </Text>
                                    <Text style={{ color: '#6B7280', fontSize: 12 }}>
                                      输入 {turn.sandbox_summary.input_rows} 行 · 输出{' '}
                                      {turn.sandbox_summary.output_rows} 行 ·{' '}
                                      {turn.sandbox_summary.duration_ms} ms
                                    </Text>
                                  </div>
                                )}

                                <div
                                  style={{
                                    display: 'flex',
                                    justifyContent: 'space-between',
                                    flexWrap: 'wrap',
                                    gap: 8,
                                  }}
                                >
                                  <Space wrap>
                                    <Text type="secondary" style={{ fontSize: 13 }}>
                                      {turn.answer?.kind === 'insight' ? '主查询' : '返回'} {res.row_count} 行
                                    </Text>
                                    {res.row_count > 1 && (
                                      <Select<ChartKind | 'table'>
                                        aria-label="展示方式"
                                        size="small"
                                        value={activeChartMode}
                                        style={{ width: 100 }}
                                        options={[
                                          { value: 'bar', label: '柱状图' },
                                          { value: 'line', label: '折线图' },
                                          { value: 'pie', label: '饼图' },
                                          { value: 'table', label: '仅表格' },
                                        ]}
                                        onChange={(value) => setChartKinds((prev) => ({ ...prev, [res.result_id]: value }))}
                                      />
                                    )}
                                  </Space>
                                  <Space wrap>
                                    <Button
                                      size="small"
                                      icon={<DownloadOutlined />}
                                      onClick={() => setExportTarget(res)}
                                    >
                                      导出
                                    </Button>
                                    <Button
                                      size="small"
                                      icon={<SaveOutlined />}
                                      onClick={() => {
                                        setSaveTarget(turn);
                                        setSaveName(turn.question.slice(0, 32));
                                        setSaveDesc('');
                                      }}
                                    >
                                      保存为分析
                                    </Button>
                                    <Button
                                      size="small"
                                      icon={<LikeOutlined />}
                                      onClick={() =>
                                        setFbTarget({
                                          turnId: turn.id,
                                          resultId: res.result_id,
                                          executionId: res.execution_id,
                                          type: 'accurate',
                                        })
                                      }
                                    >
                                      准确
                                    </Button>
                                    <Button
                                      size="small"
                                      danger
                                      icon={<DislikeOutlined />}
                                      onClick={() =>
                                        setFbTarget({
                                          turnId: turn.id,
                                          resultId: res.result_id,
                                          executionId: res.execution_id,
                                          type: 'inaccurate',
                                        })
                                      }
                                    >
                                      纠错
                                    </Button>
                                    <Dropdown trigger={['click']} menu={{ items: [
                                      { key: 'trace', icon: <NodeIndexOutlined />,
                                        label: typeof res.duration_ms === 'number' ? `执行追踪 · ${res.duration_ms} ms` : '执行追踪',
                                        onClick: () => setTraceTurnId(turn.id) },
                                      res.sql_redacted ? { key: 'example', icon: <BookOutlined />,
                                        label: '推荐为示例', disabled: stageExampleMutation.isPending,
                                        onClick: () => stageExampleMutation.mutate(turn.id) } : null,
                                    ] }}>
                                      <Button size="small" type="text">更多</Button>
                                    </Dropdown>
                                  </Space>
                                </div>

                                {res.row_count === 0 ? (
                                  <Empty description="查询成功，但当前筛选条件下命中 0 行数据" />
                                ) : (
                                  <>
                                    {activeChartMode !== 'table' && (
                                      <EChartView
                                        columns={normalizeChartColumns(res.schema)}
                                        rows={rowsToRender}
                                        chartKind={activeChartMode}
                                      />
                                    )}

                                    <details open={activeChartMode === 'table' && ((turn.answer?.kind !== 'insight' && !(turn.answer?.kind === 'calculation' && res.row_count === 1)) || chartKinds[res.result_id] === 'table')}>
                                      <summary style={{ cursor: 'pointer', marginBottom: 8 }}>{turn.answer?.kind === 'insight' ? '查看主查询数据' : turn.answer?.kind === 'calculation' ? '查看统计结果' : '数据明细'}</summary>
                                    <Table
                                      size="small"
                                      rowKey={(_, idx) => String(idx)}
                                      dataSource={rowsToRender}
                                      scroll={{ x: true }}
                                      pagination={{
                                        current: pageState?.page ?? 1,
                                        pageSize: pageState?.pageSize ?? 20,
                                        total: res.row_count,
                                        showSizeChanger: true,
                                        onChange: (p, ps) => void handleLoadPage(res.result_id, p, ps),
                                      }}
                                      columns={res.schema.map((col) => ({
                                        title: col.label || col.name,
                                        dataIndex: col.name,
                                        key: col.name,
                                      }))}
                                    />
                                    </details>
                                  </>
                                )}

                                {res.sql_redacted && (
                                  <Collapse
                                    size="small"
                                    items={[
                                      {
                                        key: 'sql',
                                        label: '查看执行 SQL',
                                        extra: (
                                          <Button
                                            size="small"
                                            type="text"
                                            icon={<CopyOutlined />}
                                            onClick={(e) => {
                                              e.stopPropagation();
                                              void navigator.clipboard.writeText(res.sql_redacted);
                                              message.success('已复制 SQL');
                                            }}
                                          >
                                            复制
                                          </Button>
                                        ),
                                        children: (
                                          <pre
                                            style={{
                                              margin: 0,
                                              padding: 10,
                                              background: '#F8FAFC',
                                              borderRadius: 6,
                                              fontSize: 12,
                                              overflowX: 'auto',
                                            }}
                                          >
                                            {res.sql_redacted}
                                          </pre>
                                        ),
                                      },
                                    ]}
                                  />
                                )}
                              </Space>
                            ) : (
                              !turn.answer && turn.status !== 'WAITING_CLARIFICATION' && (
                                <Space wrap style={{ justifyContent: 'space-between', width: '100%' }}>
                                  <Text type="secondary">
                                    该轮次暂无结果展示（{statusMeta?.label || '未完成'}）
                                  </Text>
                                  <Button
                                    size="small"
                                    icon={<NodeIndexOutlined />}
                                    onClick={() => setTraceTurnId(turn.id)}
                                  >
                                    执行追踪
                                  </Button>
                                </Space>
                              )
                            )}
                          </div>
                        </div>
                      </div>
                    );
                  })
                )}

                {isStreaming && pendingQuestion && (
                  <div className="dp-chat-user-row">
                    <div className="dp-chat-user-bubble">{pendingQuestion}</div>
                  </div>
                )}
                {(isStreaming || liveClarification || streamError) && (
                  <div className="dp-chat-assistant-row">
                    <DataPilotAvatar size={28} />
                    <div className="dp-chat-assistant-card">
                      {isStreaming && !streamError && !liveClarification && (
                        <>
                          <ReplySteps steps={steps} complete={!!liveText} />
                          {liveText && <div className="dp-live-answer">{liveText}</div>}
                        </>
                      )}

                      {streamError && (
                        <Alert
                          type="error"
                          showIcon
                          style={{ marginTop: isStreaming ? 10 : 0 }}
                          message={streamError}
                        />
                      )}

                      {liveClarification && (
                        <Alert
                          type="warning"
                          showIcon
                          style={{ marginTop: isStreaming || streamError ? 10 : 0 }}
                          message={`需要澄清：${liveClarification.question}`}
                          description={
                            <Space direction="vertical" style={{ width: '100%' }}>
                              <Space wrap>
                                {liveClarification.options.map((opt) => (
                                  <Button
                                    key={opt.value}
                                    size="small"
                                    type="primary"
                                    ghost
                                    loading={isStreaming}
                                    onClick={() => void handleAnswerClarification(liveClarification, opt)}
                                  >
                                    {opt.label}
                                  </Button>
                                ))}
                              </Space>
                              <Space.Compact style={{ width: '100%', maxWidth: 420 }}>
                                <Input
                                  size="small"
                                  placeholder="或输入自定义澄清说明..."
                                  value={clarifyCustomInput}
                                  onChange={(e) => setClarifyCustomInput(e.target.value)}
                                />
                                <Button
                                  size="small"
                                  type="primary"
                                  onClick={() => void handleAnswerClarification(liveClarification)}
                                >
                                  提交澄清
                                </Button>
                              </Space.Compact>
                            </Space>
                          }
                        />
                      )}
                    </div>
                  </div>
                )}

                <div ref={messagesEndRef} />
              </div>
            </div>

            {/* Bottom-docked Composer */}
            <div className="dp-chat-composer-wrap">
              <div className="dp-chat-composer">
                <Input.TextArea
                  variant="borderless"
                  autoSize={{ minRows: 1, maxRows: 4 }}
                  placeholder={{
                    auto: '输入你的分析问题，按 Enter 发送，Shift + Enter 换行...',
                    attribution: '输入两个周期和指标，例如 2025-03 相比 2025-02 销售额为何变化？',
                    pareto: '输入分组和指标，例如按地区统计销售额',
                    quantile: '输入分组和指标，例如按月统计订单数',
                  }[analysisMode]}
                  value={questionInput}
                  disabled={isStreaming}
                  onChange={(e) => setQuestionInput(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
                      e.preventDefault();
                      void handleAsk();
                    }
                  }}
                  style={{ padding: '2px 4px', fontSize: 14, resize: 'none' }}
                />
                <div
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'space-between',
                    marginTop: 8,
                    paddingTop: 4,
                  }}
                >
                  <Space wrap size={6} style={{ color: '#6B7280', fontSize: 12 }}>
                    <DatabaseOutlined />
                    <span style={{ display: 'inline-block', maxWidth: '28vw', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{currentDatasetName}</span>
                    {currentDataset && (currentDataset.table_count > 1 || currentDataset.source_type === 'MYSQL') && (
                      <TableScope key={activeSessionId} dataset={currentDataset} selected={tableIds}
                        onChange={setTableIds} disabled={isStreaming} />
                    )}
                    <Select
                      aria-label="本次分析方式"
                      size="small"
                      variant="borderless"
                      disabled={isStreaming}
                      value={analysisMode}
                      onChange={setAnalysisMode}
                      style={{ width: 110 }}
                      options={[
                        { value: 'auto', label: '自动识别' },
                        { value: 'attribution', label: '波动归因' },
                        { value: 'pareto', label: '集中度分析' },
                        { value: 'quantile', label: '分位数分析' },
                      ]}
                    />
                  </Space>

                  {isStreaming ? (
                    <Button
                      size="small"
                      danger
                      icon={<StopOutlined />}
                      onClick={() => void handleCancelStream()}
                    >
                      停止
                    </Button>
                  ) : (
                    <Button
                      size="small"
                      type="primary"
                      icon={<SendOutlined />}
                      onClick={() => void handleAsk()}
                    >
                      发送
                    </Button>
                  )}
                </div>
              </div>
            </div>
          </>
        )}
      </div>

      {/* Dataset Picker Modal */}
      <Modal
        title="选择数据集"
        open={datasetPickerOpen}
        footer={null}
        onCancel={() => {
          setDatasetPickerOpen(false);
          setDatasetSearch('');
        }}
        width={520}
      >
        {datasetsQuery.isLoading ? (
          <div style={{ textAlign: 'center', padding: 32 }}>
            <Spin />
          </div>
        ) : availableDatasets.length === 0 ? (
          <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            description="暂无可用数据集，请先导入 Excel 或连接数据库"
          >
            <Button
              type="primary"
              icon={<PlusOutlined />}
              onClick={() => {
                setDatasetPickerOpen(false);
                navigate('/datasets/new');
              }}
            >
              接入数据集
            </Button>
          </Empty>
        ) : (
          <Space direction="vertical" size={12} style={{ width: '100%', marginTop: 4 }}>
            <Input
              allowClear
              prefix={<SearchOutlined style={{ color: 'var(--dp-text-muted)' }} />}
              placeholder="搜索数据集名称..."
              value={datasetSearch}
              onChange={(e) => setDatasetSearch(e.target.value)}
            />
            <div
              style={{
                display: 'flex',
                flexDirection: 'column',
                gap: 8,
                maxHeight: 360,
                overflowY: 'auto',
              }}
            >
              {filteredDatasets.length === 0 ? (
                <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="未找到匹配的数据集" />
              ) : (
                filteredDatasets.map((d) => (
                  <div
                    key={d.id}
                    className="dp-dataset-picker-item"
                    onClick={() => {
                      if (!createSessionMutation.isPending) {
                        createSessionMutation.mutate(d.id);
                      }
                    }}
                  >
                    <Space size={10}>
                      <span
                        className="dp-icon-badge"
                        style={{
                          width: 32,
                          height: 32,
                          borderRadius: 8,
                          background: d.source_type === 'MYSQL' ? 'var(--dp-slate-bg)' : 'var(--dp-sky-bg)',
                          color: d.source_type === 'MYSQL' ? 'var(--dp-slate-fg)' : 'var(--dp-sky-fg)',
                        }}
                      >
                        <DatabaseOutlined />
                      </span>
                      <div>
                        <Text strong style={{ display: 'block', fontSize: 13.5, color: '#111827' }}>
                          {d.name}
                        </Text>
                        <Text type="secondary" style={{ fontSize: 12 }}>
                          {d.source_type === 'MYSQL' ? 'MySQL' : 'Excel'}
                        </Text>
                      </div>
                    </Space>
                    <RightOutlined style={{ fontSize: 12, color: 'var(--dp-text-muted)' }} />
                  </div>
                ))
              )}
            </div>
          </Space>
        )}
      </Modal>

      {/* Export Modal */}
      <Modal
        title="导出数据结果"
        open={Boolean(exportTarget)}
        confirmLoading={exportMutation.isPending}
        onOk={() => exportMutation.mutate()}
        onCancel={() => setExportTarget(null)}
        okText="生成并下载"
        cancelText="取消"
      >
        <Space direction="vertical" style={{ width: '100%' }} size="middle">
          <div>
            <Text strong>导出格式：</Text>
            <Radio.Group value={exportFormat} onChange={(e) => setExportFormat(e.target.value)}>
              <Radio value="XLSX">Excel (.xlsx)</Radio>
              <Radio value="CSV">CSV (UTF-8 BOM)</Radio>
            </Radio.Group>
          </div>
          <div>
            <Text strong>导出范围：</Text>
            <Radio.Group value={exportScope} onChange={(e) => setExportScope(e.target.value)}>
              <Radio value="FULL_RESULT">完整结果（不受前端分页截断）</Radio>
              <Radio value="CURRENT_VIEW">当前展示预览页</Radio>
            </Radio.Group>
          </div>
          <Alert
            type="info"
            showIcon
            message={`导出方式：${
              currentDataset?.source_type === 'MYSQL'
                ? '只读重查当前授权表并记录执行时间戳'
                : '绑定当前数据集物理版本快照'
            }`}
          />
        </Space>
      </Modal>

      {/* Save as Analysis Modal */}
      <Modal
        title="保存为「我的分析」"
        open={Boolean(saveTarget)}
        confirmLoading={saveAnalysisMutation.isPending}
        onOk={() => saveAnalysisMutation.mutate()}
        onCancel={() => setSaveTarget(null)}
        okText="确认保存"
        cancelText="取消"
      >
        <Space direction="vertical" style={{ width: '100%' }} size="middle">
          <Input
            addonBefore="分析名称"
            placeholder="允许同名分析（系统将独立分配 ID 与快照并提醒）"
            value={saveName}
            onChange={(e) => setSaveName(e.target.value)}
          />
          <Input.TextArea
            rows={2}
            placeholder="可选分析说明..."
            value={saveDesc}
            onChange={(e) => setSaveDesc(e.target.value)}
          />
        </Space>
      </Modal>

      {/* Feedback Modal */}
      <Modal
        title={fbTarget?.type === 'accurate' ? '标记结果准确' : '提交查询纠错反馈'}
        open={Boolean(fbTarget)}
        confirmLoading={feedbackMutation.isPending}
        onOk={() => feedbackMutation.mutate()}
        onCancel={() => setFbTarget(null)}
        okText="提交反馈"
        okButtonProps={{ icon: <CheckOutlined /> }}
        cancelText="取消"
      >
        <Space direction="vertical" style={{ width: '100%' }} size="middle">
          {fbTarget?.type === 'inaccurate' && (
            <Select
              style={{ width: '100%' }}
              value={fbReason}
              onChange={setFbReason}
              options={[
                { label: '指标口径偏差', value: '指标口径偏差' },
                { label: '筛选条件 / 时间范围理解错误', value: '筛选条件偏差' },
                { label: '关联表或字段选择错误', value: '字段/关系错误' },
                { label: '其他问题', value: '其他' },
              ]}
            />
          )}
          <Input.TextArea
            rows={3}
            placeholder="补充说明（例如：实际口径应剔除退款订单）"
            value={fbComment}
            onChange={(e) => setFbComment(e.target.value)}
          />
        </Space>
      </Modal>

      <QueryTraceDrawer
        open={Boolean(traceTurnId)}
        turnId={traceTurnId}
        cachedTrace={traceTurnId ? traceMap[traceTurnId] : null}
        onClose={() => setTraceTurnId(null)}
      />
    </div>
  );
}
