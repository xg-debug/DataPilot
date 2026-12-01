import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useLocation } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Alert,
  Badge,
  Button,
  Card,
  Collapse,
  Empty,
  Input,
  List,
  Modal,
  Popconfirm,
  Progress,
  Radio,
  Select,
  Space,
  Spin,
  Table,
  Tag,
  Typography,
  message,
} from 'antd';
import {
  CheckOutlined,
  CopyOutlined,
  DeleteOutlined,
  DislikeOutlined,
  DownloadOutlined,
  LikeOutlined,
  MessageOutlined,
  PlusOutlined,
  SaveOutlined,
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
} from '../../api/query';
import { createSavedAnalysis } from '../../api/analyses';
import { submitQueryFeedback } from '../../api/feedback';
import { ApiError, downloadAuthenticatedFile } from '../../api/client';
import { EChartView, normalizeChartColumns, type ChartKind } from '../../components/EChartView';

const { Text } = Typography;

interface LocationAskState {
  sessionId?: string;
  datasetId?: string;
  initialQuestion?: string;
}

function makeUuid(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  return `req_${Date.now()}_${Math.random().toString(16).slice(2)}`;
}

export function QueryPage() {
  const location = useLocation();
  const queryClient = useQueryClient();
  const navState = (location.state as LocationAskState | null) || null;

  const [activeSessionId, setActiveSessionId] = useState<string | undefined>(navState?.sessionId);
  const [newDatasetId, setNewDatasetId] = useState<string | undefined>(navState?.datasetId);
  const [questionInput, setQuestionInput] = useState('');

  // Streaming state
  const [isStreaming, setIsStreaming] = useState(false);
  const [streamStage, setStreamStage] = useState<string>('');
  const [streamProgress, setStreamProgress] = useState<number>(0);
  const [activeTurnId, setActiveTurnId] = useState<string | null>(null);
  const [liveClarification, setLiveClarification] = useState<QueryClarificationPayload | null>(null);
  const [clarifyCustomInput, setClarifyCustomInput] = useState('');
  const [streamError, setStreamError] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const autoSentKeyRef = useRef<string | null>(null);

  // Per-result view & server pagination state
  const [chartKinds, setChartKinds] = useState<Record<string, ChartKind | 'table'>>({});
  const [pagedRowsMap, setPagedRowsMap] = useState<
    Record<string, { page: number; pageSize: number; rows: Array<Record<string, unknown>> }>
  >({});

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
    resultId: string;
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

  const sessions = sessionsQuery.data?.items || [];

  useEffect(() => {
    if (!newDatasetId && availableDatasets.length > 0) {
      setNewDatasetId(availableDatasets[0].id);
    }
  }, [availableDatasets, newDatasetId]);

  useEffect(() => {
    if (navState?.sessionId) {
      setActiveSessionId(navState.sessionId);
    } else if (!activeSessionId && sessions.length > 0) {
      setActiveSessionId(sessions[0].id);
    }
  }, [navState?.sessionId, activeSessionId, sessions]);

  const sessionDetailQuery = useQuery({
    queryKey: ['session', activeSessionId],
    queryFn: () => getQuerySessionDetail(activeSessionId!),
    enabled: Boolean(activeSessionId),
  });

  const currentSession = sessionDetailQuery.data;
  const currentDataset = (datasetsQuery.data?.items || []).find(
    (d) => d.id === currentSession?.dataset_id
  );

  const createSessionMutation = useMutation({
    mutationFn: (dsId: string) => createQuerySession(dsId),
    onSuccess: (sess) => {
      setActiveSessionId(sess.id);
      setLiveClarification(null);
      setStreamError(null);
      void queryClient.invalidateQueries({ queryKey: ['sessions'] });
      message.success('已创建新分析会话');
    },
    onError: (err) => {
      message.error(err instanceof ApiError ? err.message : '创建会话失败');
    },
  });

  const deleteSessionMutation = useMutation({
    mutationFn: (sid: string) => deleteQuerySession(sid),
    onSuccess: (_res, sid) => {
      message.success('会话已删除，专属结果与执行明细已清理');
      if (activeSessionId === sid) {
        setActiveSessionId(undefined);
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
      const q = (explicitQuestion ?? questionInput).trim();
      if (!q) {
        message.warning('请输入自然语言分析问题');
        return;
      }
      let targetSessionId = activeSessionId;
      let targetDatasetId = currentSession?.dataset_id || newDatasetId;

      if (!targetSessionId) {
        if (!targetDatasetId) {
          message.warning('请先创建并选择一个可用数据集');
          return;
        }
        try {
          const created = await createQuerySession(targetDatasetId, q.slice(0, 32));
          targetSessionId = created.id;
          targetDatasetId = created.dataset_id;
          setActiveSessionId(created.id);
          void queryClient.invalidateQueries({ queryKey: ['sessions'] });
        } catch (err) {
          message.error(err instanceof ApiError ? err.message : '无法初始化会话');
          return;
        }
      }

      if (!targetDatasetId) {
        message.warning('当前会话未绑定有效数据集');
        return;
      }

      if (!explicitQuestion) {
        setQuestionInput('');
      }
      setStreamError(null);
      setLiveClarification(null);
      setIsStreaming(true);
      setStreamStage('正在规划并校验语义范围...');
      setStreamProgress(15);

      const ctrl = new AbortController();
      abortRef.current = ctrl;

      const latestPlanVersion =
        currentSession?.turns
          ?.map((t) => t.plan_version)
          .filter((v): v is number => typeof v === 'number')
          .at(-1) ?? null;

      try {
        await streamQuery(
          {
            session_id: targetSessionId,
            dataset_id: targetDatasetId,
            question: q,
            base_plan_version: latestPlanVersion,
            client_request_id: makeUuid(),
          },
          {
            onStage: (ev) => {
              setActiveTurnId(ev.turn_id);
              setStreamStage(ev.stage);
              setStreamProgress(ev.progress);
            },
            onClarification: (clar) => {
              setActiveTurnId(clar.turn_id);
              setLiveClarification(clar);
              setStreamStage('等待用户澄清');
              setStreamProgress(45);
            },
            onResult: (res: QueryResultPayload) => {
              setActiveTurnId(res.turn_id);
              setLiveClarification(null);
              setStreamStage('查询完成');
              setStreamProgress(100);
            },
            onCancelled: () => {
              setStreamStage('已取消执行');
            },
            onError: (err) => {
              setStreamError(`[${err.error_code}] ${err.message}`);
            },
          },
          ctrl.signal
        );
      } catch (err) {
        if ((err as Error).name !== 'AbortError') {
          setStreamError(err instanceof ApiError ? `[${err.code}] ${err.message}` : (err as Error).message);
        }
      } finally {
        setIsStreaming(false);
        abortRef.current = null;
        void queryClient.invalidateQueries({ queryKey: ['session', targetSessionId] });
        void queryClient.invalidateQueries({ queryKey: ['sessions'] });
      }
    },
    [questionInput, activeSessionId, currentSession, newDatasetId, queryClient]
  );

  // Trigger initial question from Workbench once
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
    setStreamStage('正在根据澄清条件继续生成并执行...');
    setStreamProgress(60);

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
            setStreamStage(ev.stage);
            setStreamProgress(ev.progress);
          },
          onClarification: (nextClar) => {
            setLiveClarification(nextClar);
          },
          onResult: () => {
            setLiveClarification(null);
            setClarifyCustomInput('');
            setStreamProgress(100);
          },
          onError: (err) => {
            setStreamError(`[${err.error_code}] ${err.message}`);
          },
        },
        ctrl.signal
      );
    } catch (err) {
      if ((err as Error).name !== 'AbortError') {
        setStreamError(err instanceof ApiError ? err.message : (err as Error).message);
      }
    } finally {
      setIsStreaming(false);
      abortRef.current = null;
      if (activeSessionId) {
        void queryClient.invalidateQueries({ queryKey: ['session', activeSessionId] });
      }
    }
  };

  const handleCancelStream = async () => {
    abortRef.current?.abort();
    if (activeTurnId) {
      try {
        await cancelQueryTurn(activeTurnId);
      } catch {
        // ignore if already terminal
      }
    }
    setIsStreaming(false);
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
        throw new Error('未能获取该轮次的 QueryPlan 结构');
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
      if (!execId) {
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
      message.success('感谢反馈！已提交至右上角「反馈与错题」闭环队列（不会自动修改正式知识库）');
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
    <div style={{ display: 'flex', gap: 16, alignItems: 'flex-start', flexWrap: 'wrap' }}>
      {/* Left session sidebar */}
      <Card
        style={{ width: 280, flexShrink: 0 }}
        title="分析会话"
        extra={
          <Button
            size="small"
            type="primary"
            icon={<PlusOutlined />}
            disabled={!newDatasetId}
            loading={createSessionMutation.isPending}
            onClick={() => newDatasetId && createSessionMutation.mutate(newDatasetId)}
          >
            新建
          </Button>
        }
      >
        <Space direction="vertical" style={{ width: '100%' }} size="small">
          <Select
            style={{ width: '100%' }}
            size="small"
            placeholder="新建会话默认数据集"
            value={newDatasetId}
            onChange={setNewDatasetId}
            options={availableDatasets.map((d) => ({
              label: `${d.name} (${d.source_type})`,
              value: d.id,
            }))}
          />
          <List
            loading={sessionsQuery.isLoading}
            dataSource={sessions}
            locale={{ emptyText: '暂无历史会话' }}
            renderItem={(sess) => {
              const selected = sess.id === activeSessionId;
              return (
                <List.Item
                  style={{
                    padding: '8px 10px',
                    borderRadius: 8,
                    cursor: 'pointer',
                    background: selected ? '#EFF6FF' : 'transparent',
                    border: selected ? '1px solid #BFDBFE' : '1px solid transparent',
                    marginBottom: 4,
                  }}
                  onClick={() => {
                    setActiveSessionId(sess.id);
                    setLiveClarification(null);
                    setStreamError(null);
                  }}
                  actions={[
                    <Popconfirm
                      key="del"
                      title="删除该会话并清理专属导出/结果？"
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
                      />
                    </Popconfirm>,
                  ]}
                >
                  <List.Item.Meta
                    title={
                      <Text strong ellipsis style={{ maxWidth: 160, display: 'block', fontSize: 13 }}>
                        {sess.title}
                      </Text>
                    }
                    description={
                      <Text type="secondary" style={{ fontSize: 11 }}>
                        {sess.dataset_name || '数据集'}
                      </Text>
                    }
                  />
                </List.Item>
              );
            }}
          />
        </Space>
      </Card>

      {/* Main Q&A stream panel */}
      <div style={{ flex: 1, minWidth: 340 }}>
        <Card
          title={
            <Space>
              <MessageOutlined />
              <span>{currentSession?.title || 'AI 智能问数工作区'}</span>
              {currentDataset && <Tag color="blue">{currentDataset.name}</Tag>}
            </Space>
          }
          style={{ marginBottom: 16 }}
        >
          <Space.Compact style={{ width: '100%' }}>
            <Input
              size="large"
              placeholder="输入业务分析问题（支持趋势、聚合、对比、追问筛选）"
              value={questionInput}
              disabled={isStreaming}
              onChange={(e) => setQuestionInput(e.target.value)}
              onPressEnter={() => void handleAsk()}
            />
            {isStreaming ? (
              <Button size="large" danger icon={<StopOutlined />} onClick={() => void handleCancelStream()}>
                停止
              </Button>
            ) : (
              <Button
                size="large"
                type="primary"
                icon={<SendOutlined />}
                onClick={() => void handleAsk()}
              >
                提问
              </Button>
            )}
          </Space.Compact>

          {isStreaming && (
            <div style={{ marginTop: 12 }}>
              <Progress percent={streamProgress} status="active" size="small" />
              <Text type="secondary" style={{ fontSize: 12 }}>
                {streamStage}
              </Text>
            </div>
          )}

          {streamError && (
            <Alert type="error" showIcon style={{ marginTop: 12 }} message={streamError} />
          )}

          {liveClarification && (
            <Alert
              type="warning"
              showIcon
              style={{ marginTop: 12 }}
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
        </Card>

        {sessionDetailQuery.isLoading ? (
          <div style={{ textAlign: 'center', padding: 40 }}>
            <Spin tip="正在加载会话历史..." />
          </div>
        ) : !currentSession || currentSession.turns.length === 0 ? (
          <Card>
            <Empty description="在上方输入分析问题即可开始对话式查数与归因分析" />
          </Card>
        ) : (
          <Space direction="vertical" size="middle" style={{ width: '100%' }}>
            {currentSession.turns.map((turn) => {
              const res = turn.result;
              const pageState = res ? pagedRowsMap[res.result_id] : undefined;
              const rowsToRender = pageState?.rows ?? res?.preview_rows ?? [];
              const activeChartMode = res
                ? chartKinds[res.result_id] ||
                  ((res.chart_recommendation?.chart_type as ChartKind) || 'bar')
                : 'bar';

              return (
                <Card
                  key={turn.id}
                  title={
                    <Space wrap>
                      <Badge status={turn.status === 'SUCCEEDED' ? 'success' : 'processing'} />
                      <Text strong>{turn.question}</Text>
                      {turn.plan_version && <Tag color="blue">Plan v{turn.plan_version}</Tag>}
                      {turn.is_temporary_metric && <Tag color="orange">临时口径</Tag>}
                      <Tag>{turn.status}</Tag>
                    </Space>
                  }
                >
                  {turn.clarification && turn.clarification.status === 'PENDING' && !liveClarification && (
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

                  {res ? (
                    <Space direction="vertical" size="middle" style={{ width: '100%' }}>
                      <div style={{ display: 'flex', justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                        <Space wrap>
                          <Tag color="green">共 {res.row_count} 行</Tag>
                          {typeof res.duration_ms === 'number' && (
                            <Tag>{res.duration_ms} ms</Tag>
                          )}
                          <Radio.Group
                            size="small"
                            value={activeChartMode}
                            onChange={(e) =>
                              setChartKinds((prev) => ({
                                ...prev,
                                [res.result_id]: e.target.value,
                              }))
                            }
                          >
                            <Radio.Button value="bar">柱状图</Radio.Button>
                            <Radio.Button value="line">折线图</Radio.Button>
                            <Radio.Button value="pie">饼图</Radio.Button>
                            <Radio.Button value="table">仅表格</Radio.Button>
                          </Radio.Group>
                        </Space>

                        <Space wrap>
                          <Button
                            size="small"
                            icon={<DownloadOutlined />}
                            onClick={() => setExportTarget(res)}
                          >
                            导出 CSV / XLSX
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
                        </>
                      )}

                      {res.sql_redacted && (
                        <Collapse
                          size="small"
                          items={[
                            {
                              key: 'sql',
                              label: '查看只读执行 SQL（已脱敏，不支持编辑直连执行）',
                              extra: (
                                <Button
                                  size="small"
                                  type="text"
                                  icon={<CopyOutlined />}
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    void navigator.clipboard.writeText(res.sql_redacted);
                                    message.success('已复制脱敏 SQL');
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
                    turn.status !== 'WAITING_CLARIFICATION' && (
                      <Text type="secondary">该轮次暂无结果展示（状态：{turn.status}）</Text>
                    )
                  )}
                </Card>
              );
            })}
          </Space>
        )}
      </div>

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
    </div>
  );
}
