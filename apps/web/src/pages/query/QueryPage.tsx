import { useEffect, useRef, useState } from 'react';
import { useLocation } from 'react-router-dom';
import {
  Alert,
  Button,
  Card,
  Checkbox,
  Collapse,
  Descriptions,
  Divider,
  Drawer,
  Empty,
  Input,
  List,
  Modal,
  Popconfirm,
  Radio,
  Segmented,
  Select,
  Space,
  Steps,
  Table,
  Tag,
  Typography,
  message,
} from 'antd';
import {
  BarChartOutlined,
  CheckCircleOutlined,
  CloseCircleOutlined,
  CopyOutlined,
  DeleteOutlined,
  DownloadOutlined,
  InfoCircleOutlined,
  LineChartOutlined,
  MessageOutlined,
  PieChartOutlined,
  PlusOutlined,
  SaveOutlined,
  SearchOutlined,
  SendOutlined,
  StopOutlined,
  SwapOutlined,
  TableOutlined,
} from '@ant-design/icons';
import { usePrototypeStore } from '../../store/usePrototypeStore';
import { EChartView } from '../../components/EChartView';
import type { ChartKind, QueryResultSnapshot, QueryTurn } from '../../types/domain';

const { Text, Title } = Typography;

const SSE_STAGE_LABELS = [
  '已收到问题',
  '正在理解你的问题',
  '正在确认相关数据',
  '正在准备查询',
  '正在检查查询范围',
  '正在查询数据',
  '正在整理结果',
];

function buildMockResult(question: string, datasetSource: 'EXCEL' | 'CSV' | 'MYSQL', versionLabel?: string): QueryResultSnapshot {
  const isEast = question.includes('华东');
  const isClarifiedHighValue = question.includes('高价值') || question.includes('1000');
  const now = new Date().toISOString().slice(0, 19).replace('T', ' ');

  if (isClarifiedHighValue) {
    return {
      id: `res_${Date.now()}`,
      rowCount: 386,
      previewLimit: 200,
      hasFullSnapshot: datasetSource !== 'MYSQL',
      executedAt: now,
      sourceMode: datasetSource === 'MYSQL' ? 'MYSQL_REQUERY' : 'EXCEL_VERSION',
      datasetVersionLabel: versionLabel,
      recommendedChart: 'bar',
      columns: [
        { key: 'region', title: '所属大区', type: 'text' },
        { key: 'hv_users', title: '高价值客户数（临时口径）', type: 'number' },
      ],
      rows: [
        { region: '华东', hv_users: 158 },
        { region: '华南', hv_users: 104 },
        { region: '华北', hv_users: 76 },
        { region: '西南', hv_users: 48 },
      ],
      sqlRedacted: `SELECT\n  region AS "所属大区",\n  COUNT(DISTINCT buyer_key) AS "高价值客户数"\nFROM (\n  SELECT region, order_id AS buyer_key, SUM(pay_amount) AS total_amt\n  FROM imported.ds_ops_v2_orders\n  WHERE order_status = :p_status\n    AND paid_at >= :p_start_at\n  GROUP BY region, order_id\n  HAVING SUM(pay_amount) >= :p_threshold\n) t\nGROUP BY region\nORDER BY "高价值客户数" DESC;`,
      basis: {
        metrics: ['高价值客户数（临时确认口径：近 30 天累计成功支付 >= 1000 元）'],
        dimensions: ['所属大区 (region)'],
        filters: ["order_status = 'PAID'", '累计支付金额 >= 1000'],
        timeRange: '最近 30 天 (Asia/Shanghai)',
        tables: ['订单明细 (Orders)'],
        relations: ['单表查询'],
        isTemporaryMetric: true,
      },
    };
  }

  return {
    id: `res_${Date.now()}`,
    rowCount: isEast ? 312 : 940,
    previewLimit: 200,
    hasFullSnapshot: datasetSource !== 'MYSQL',
    executedAt: now,
    sourceMode: datasetSource === 'MYSQL' ? 'MYSQL_REQUERY' : 'EXCEL_VERSION',
    datasetVersionLabel: versionLabel,
    recommendedChart: 'bar',
    columns: [
      { key: 'channel', title: '获客渠道', type: 'text' },
      { key: 'orders', title: '成功订单量', type: 'number' },
      { key: 'gmv', title: '实付总额（元）', type: 'number' },
    ],
    rows: [
      { channel: '抖音短视频', orders: isEast ? 1820 : 4910, gmv: isEast ? 462000 : 1190000 },
      { channel: '微信搜一搜', orders: isEast ? 1340 : 3420, gmv: isEast ? 351000 : 882000 },
      { channel: '小红书种草', orders: isEast ? 920 : 2310, gmv: isEast ? 264000 : 651000 },
    ],
    sqlRedacted: `SELECT\n  channel AS "获客渠道",\n  COUNT(order_id) AS "成功订单量",\n  SUM(pay_amount) AS "实付总额"\nFROM ${datasetSource === 'MYSQL' ? 'dwd_trade_order' : 'imported.ds_ops_v2_orders'}\nWHERE order_status = :p_status${isEast ? "\n  AND region = :p_region" : ''}\nGROUP BY channel\nORDER BY "实付总额" DESC\nLIMIT 200;`,
    basis: {
      metrics: ['成功订单量', '成功支付总额'],
      dimensions: ['获客渠道'],
      filters: isEast ? ["order_status = 'PAID'", "region = '华东'"] : ["order_status = 'PAID'"],
      timeRange: '最近 30 天 (Asia/Shanghai)',
      tables: [datasetSource === 'MYSQL' ? 'dwd_trade_order' : '订单明细 (Orders)'],
      relations: ['单表查询'],
    },
  };
}

export function QueryPage() {
  const location = useLocation();
  const {
    datasets,
    sessions,
    activeSessionId,
    analyses,
    setActiveSession,
    createSession,
    deleteSession,
    startTurn,
    answerClarification,
    updateTurnProgress,
    cancelTurn,
    createExportTask,
    saveAnalysis,
    submitFeedback,
  } = usePrototypeStore();

  const availableDatasets = datasets.filter((d) => d.status === 'AVAILABLE');
  const activeSession = sessions.find((s) => s.id === activeSessionId) || sessions[0];
  const boundDataset = datasets.find((d) => d.id === activeSession?.datasetId);

  const [sessionSearch, setSessionSearch] = useState('');
  const [questionInput, setQuestionInput] = useState('');
  const [newSessionOpen, setNewSessionOpen] = useState(false);
  const [newSessionDatasetId, setNewSessionDatasetId] = useState<string>(availableDatasets[0]?.id || '');

  // Right basis drawer/panel state (collapsed by default per PRD §4.5.1)
  const [basisTurn, setBasisTurn] = useState<QueryTurn | null>(null);

  // Per-turn chart/table mode map
  const [viewModeMap, setViewModeMap] = useState<Record<string, ChartKind>>({});

  // Modals: Save Analysis, Export, Feedback, Compare
  const [saveModalTurn, setSaveModalTurn] = useState<QueryTurn | null>(null);
  const [saveTitle, setSaveTitle] = useState('');
  const [saveDesc, setSaveDesc] = useState('');

  const [exportModalTurn, setExportModalTurn] = useState<QueryTurn | null>(null);
  const [exportFormat, setExportFormat] = useState<'CSV' | 'XLSX'>('CSV');
  const [exportScope, setExportScope] = useState<'FULL_RESULT' | 'CURRENT_VIEW'>('FULL_RESULT');

  const [feedbackModalTurn, setFeedbackModalTurn] = useState<QueryTurn | null>(null);
  const [fbReason, setFbReason] = useState('指标口径错误');
  const [fbComment, setFbComment] = useState('');

  const [compareIds, setCompareIds] = useState<string[]>([]);
  const [compareOpen, setCompareOpen] = useState(false);

  // Active SSE timer tracking
  const timersRef = useRef<Record<string, number>>({});

  const runSimulatedSse = (sessionId: string, turnId: string, question: string) => {
    const sess = usePrototypeStore.getState().sessions.find((s) => s.id === sessionId);
    const ds = usePrototypeStore.getState().datasets.find((d) => d.id === sess?.datasetId);
    let step = 0;

    const tick = () => {
      const latestSess = usePrototypeStore.getState().sessions.find((s) => s.id === sessionId);
      const latestTurn = latestSess?.turns.find((t) => t.id === turnId);
      if (!latestTurn || latestTurn.status === 'CANCELLED') {
        delete timersRef.current[turnId];
        return;
      }

      if (step < SSE_STAGE_LABELS.length) {
        updateTurnProgress(sessionId, turnId, {
          currentStageLabel: SSE_STAGE_LABELS[step],
        });
        step += 1;
        timersRef.current[turnId] = window.setTimeout(tick, 320);
      } else {
        delete timersRef.current[turnId];
        const result = buildMockResult(
          question,
          ds?.sourceType || 'EXCEL',
          ds?.activeVersionLabel
        );
        updateTurnProgress(sessionId, turnId, {
          status: 'SUCCEEDED',
          currentStageLabel: '查询完成',
          result,
        });
      }
    };

    timersRef.current[turnId] = window.setTimeout(tick, 220);
  };

  // Auto-run if navigated from Workbench quick ask
  useEffect(() => {
    const st = location.state as { autoSimulateQuestion?: string; sessionId?: string } | null;
    if (st?.sessionId && st?.autoSimulateQuestion) {
      const s = usePrototypeStore.getState().sessions.find((x) => x.id === st.sessionId);
      const runningTurn = s?.turns.find((t) => t.status === 'RUNNING');
      if (runningTurn && !timersRef.current[runningTurn.id]) {
        runSimulatedSse(s!.id, runningTurn.id, st.autoSimulateQuestion);
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [location.state]);

  useEffect(() => {
    return () => {
      Object.values(timersRef.current).forEach((id) => window.clearTimeout(id));
    };
  }, []);

  const handleSubmitQuestion = () => {
    if (!activeSession || !boundDataset) {
      message.warning('请先新建并选择一个可用数据集的会话');
      return;
    }
    if (boundDataset.status !== 'AVAILABLE') {
      message.error('当前绑定数据集状态异常或已删除，无法发送查询');
      return;
    }
    const q = questionInput.trim();
    if (!q) {
      message.warning('请输入要查询的问题');
      return;
    }

    const res = startTurn(activeSession.id, q);
    if (!res.ok || !res.turn) {
      // P-03: 保留未发送草稿文本，展示并发拦截提示
      message.error(res.error || '当前会话有查询正在进行');
      return;
    }

    setQuestionInput('');
    runSimulatedSse(activeSession.id, res.turn.id, q);
  };

  const handleAnswerClarification = (turn: QueryTurn, answerText: string) => {
    if (!activeSession) return;
    const resumed = answerClarification(activeSession.id, turn.id, answerText);
    if (resumed) {
      message.info('已基于原轮次续答澄清口径（不计为并发新请求）');
      runSimulatedSse(activeSession.id, turn.id, `${turn.question} (${answerText})`);
    }
  };

  const filteredSessions = sessions.filter(
    (s) =>
      !sessionSearch.trim() ||
      s.title.toLowerCase().includes(sessionSearch.trim().toLowerCase()) ||
      s.datasetName.toLowerCase().includes(sessionSearch.trim().toLowerCase())
  );

  const succeededTurns = activeSession?.turns.filter((t) => t.status === 'SUCCEEDED' && t.result) || [];
  const hasRunningTurn = activeSession?.turns.some((t) => t.status === 'RUNNING') || false;

  const duplicateNameWarning =
    saveTitle.trim().length > 0 && analyses.some((a) => a.title === saveTitle.trim());

  const comparedTurns = succeededTurns.filter((t) => compareIds.includes(t.id));

  return (
    <div style={{ display: 'flex', gap: 16, height: 'calc(100vh - 104px)', minHeight: 620 }}>
      {/* 左栏：会话列表 */}
      <Card
        size="small"
        style={{ width: 270, flexShrink: 0, display: 'flex', flexDirection: 'column' }}
        styles={{ body: { padding: 12, display: 'flex', flexDirection: 'column', height: '100%' } }}
      >
        <Button
          type="primary"
          block
          icon={<PlusOutlined />}
          onClick={() => setNewSessionOpen(true)}
          style={{ marginBottom: 10 }}
        >
          新建问数会话
        </Button>

        <Input
          allowClear
          size="small"
          prefix={<SearchOutlined />}
          placeholder="搜索会话或数据集"
          value={sessionSearch}
          onChange={(e) => setSessionSearch(e.target.value)}
          style={{ marginBottom: 10 }}
        />

        <div style={{ flex: 1, overflowY: 'auto' }}>
          <List
            dataSource={filteredSessions}
            renderItem={(sess) => {
              const isSelected = sess.id === activeSession?.id;
              return (
                <div
                  key={sess.id}
                  onClick={() => {
                    setActiveSession(sess.id);
                    setBasisTurn(null);
                    setCompareIds([]);
                  }}
                  style={{
                    padding: '10px 10px',
                    borderRadius: 8,
                    marginBottom: 8,
                    cursor: 'pointer',
                    background: isSelected ? 'var(--dp-primary-soft)' : '#fff',
                    border: isSelected ? '1px solid #93C5FD' : '1px solid var(--dp-border)',
                  }}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'start' }}>
                    <Text strong style={{ fontSize: 13 }} ellipsis={{ tooltip: sess.title }}>
                      {sess.title}
                    </Text>
                    <Popconfirm
                      title="删除该会话？"
                      description="将删除本会话的对话与专属结果，但不会删除已保存到“我的分析”的定义（AC-34）。"
                      onConfirm={(e) => {
                        e?.stopPropagation();
                        deleteSession(sess.id);
                        message.success('会话已删除');
                      }}
                    >
                      <Button
                        type="text"
                        size="small"
                        danger
                        icon={<DeleteOutlined />}
                        onClick={(e) => e.stopPropagation()}
                      />
                    </Popconfirm>
                  </div>
                  <Space size={4} style={{ marginTop: 4 }}>
                    <Tag style={{ fontSize: 11, marginRight: 0 }}>{sess.datasetSourceType}</Tag>
                    <Text type="secondary" style={{ fontSize: 11 }} ellipsis>
                      {sess.datasetName}
                    </Text>
                  </Space>
                </div>
              );
            }}
          />
        </div>
      </Card>

      {/* 中栏：对话区与结果卡片 */}
      <Card
        style={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column' }}
        styles={{ body: { padding: 0, display: 'flex', flexDirection: 'column', height: '100%' } }}
      >
        {!activeSession ? (
          <div style={{ margin: 'auto' }}>
            <Empty description="暂无问数会话，请在左侧新建会话" />
          </div>
        ) : (
          <>
            {/* 顶部固定上下文条 */}
            <div
              style={{
                padding: '12px 18px',
                borderBottom: '1px solid var(--dp-border)',
                display: 'flex',
                justifyContent: 'space-between',
                alignItems: 'center',
                flexWrap: 'wrap',
                gap: 8,
              }}
            >
              <Space wrap>
                <MessageOutlined style={{ color: 'var(--dp-primary)' }} />
                <Text strong>{activeSession.title}</Text>
                <Tag color="blue">
                  固定绑定数据集：{activeSession.datasetName}
                  {boundDataset?.activeVersionLabel ? ` (${boundDataset.activeVersionLabel})` : ''}
                </Tag>
                <Text type="secondary" style={{ fontSize: 12 }}>
                  切换数据集须新建会话 (AC-17)
                </Text>
              </Space>

              <Space>
                <Button
                  size="small"
                  icon={<SwapOutlined />}
                  disabled={compareIds.length !== 2}
                  onClick={() => setCompareOpen(true)}
                >
                  对比选中轮次 ({compareIds.length}/2)
                </Button>
              </Space>
            </div>

            {/* 对话消息与每轮独立结果卡片滚动区 */}
            <div style={{ flex: 1, overflowY: 'auto', padding: 18, background: '#F8FAFC' }}>
              {activeSession.turns.length === 0 ? (
                <Card>
                  <Title level={5} style={{ marginTop: 0 }}>
                    开始向「{activeSession.datasetName}」提问
                  </Title>
                  <Text type="secondary">
                    点击下方示例问题快速发起自然语言查询，或在底部输入业务问题：
                  </Text>
                  <div style={{ marginTop: 12, display: 'flex', flexWrap: 'wrap', gap: 8 }}>
                    {[
                      '最近 30 天各渠道的成功订单量和实付总额是多少？',
                      '只看华东地区',
                      '最近 30 天高价值客户有多少人？',
                    ].map((sample) => (
                      <Tag
                        key={sample}
                        color="blue"
                        style={{ cursor: 'pointer', padding: '4px 10px' }}
                        onClick={() => setQuestionInput(sample)}
                      >
                        {sample}
                      </Tag>
                    ))}
                  </div>
                </Card>
              ) : (
                <Space direction="vertical" size="large" style={{ width: '100%' }}>
                  {activeSession.turns.map((turn) => {
                    const currentChart =
                      viewModeMap[turn.id] || turn.result?.recommendedChart || 'table';
                    const isCheckedCompare = compareIds.includes(turn.id);

                    return (
                      <div key={turn.id}>
                        {/* 用户提问气泡 */}
                        <div style={{ display: 'flex', justifyContent: 'flex-end', marginBottom: 10 }}>
                          <div
                            style={{
                              background: '#2563EB',
                              color: '#fff',
                              padding: '10px 14px',
                              borderRadius: '12px 12px 2px 12px',
                              maxWidth: '75%',
                            }}
                          >
                            <div style={{ fontSize: 14 }}>{turn.question}</div>
                            <div style={{ fontSize: 11, opacity: 0.85, marginTop: 4 }}>
                              第 {turn.turnIndex} 轮 · Plan v{turn.planVersion}
                              {turn.patchBadge ? ` · ${turn.patchBadge}` : ''}
                            </div>
                          </div>
                        </div>

                        {/* 系统执行状态 / 澄清 / 结果卡片 */}
                        {turn.status === 'RUNNING' && (
                          <Card size="small" style={{ borderColor: '#BFDBFE', background: '#EFF6FF' }}>
                            <Space direction="vertical" style={{ width: '100%' }}>
                              <div
                                style={{
                                  display: 'flex',
                                  justifyContent: 'space-between',
                                  alignItems: 'center',
                                }}
                              >
                                <Text strong style={{ color: '#1D4ED8' }}>
                                  实时进度 (SSE)：{turn.currentStageLabel}
                                </Text>
                                <Button
                                  size="small"
                                  danger
                                  icon={<StopOutlined />}
                                  onClick={() => {
                                    if (timersRef.current[turn.id]) {
                                      window.clearTimeout(timersRef.current[turn.id]);
                                      delete timersRef.current[turn.id];
                                    }
                                    cancelTurn(activeSession.id, turn.id);
                                    message.info('已取消本轮查询（AC-21：不显示部分结果为成功）');
                                  }}
                                >
                                  取消查询
                                </Button>
                              </div>
                              <Steps
                                size="small"
                                current={Math.max(
                                  0,
                                  SSE_STAGE_LABELS.indexOf(turn.currentStageLabel || '')
                                )}
                                items={SSE_STAGE_LABELS.map((lbl) => ({ title: lbl }))}
                              />
                            </Space>
                          </Card>
                        )}

                        {turn.status === 'CANCELLED' && (
                          <Alert
                            type="warning"
                            showIcon
                            icon={<CloseCircleOutlined />}
                            message="本轮查询已取消"
                            description="已释放同会话执行锁，您可以修改问题后重新发送。"
                          />
                        )}

                        {turn.status === 'WAITING_CLARIFICATION' && turn.clarification && (
                          <Card
                            size="small"
                            style={{ borderColor: '#FCD34D', background: '#FFFBEB' }}
                            title="需要确认业务口径后继续查询"
                          >
                            <Space direction="vertical" style={{ width: '100%' }} size="small">
                              <Text>{turn.clarification.questionText}</Text>
                              <Space wrap>
                                {turn.clarification.options.map((opt) => (
                                  <Button
                                    key={opt}
                                    type="primary"
                                    ghost
                                    size="small"
                                    onClick={() => handleAnswerClarification(turn, opt)}
                                  >
                                    按此口径继续：{opt}
                                  </Button>
                                ))}
                              </Space>
                            </Space>
                          </Card>
                        )}

                        {turn.status === 'SUCCEEDED' && turn.result && (
                          <Card
                            size="small"
                            style={{ borderRadius: 12 }}
                            title={
                              <Space wrap>
                                <CheckCircleOutlined style={{ color: '#10B981' }} />
                                <Text strong>查询完成</Text>
                                <Tag color="blue">
                                  共 {turn.result.rowCount.toLocaleString()} 行 · 首屏展示最多{' '}
                                  {turn.result.previewLimit} 行
                                </Tag>
                                <Tag>
                                  {turn.result.sourceMode === 'MYSQL_REQUERY'
                                    ? `MySQL 实时查询 @ ${turn.result.executedAt}`
                                    : `Excel 版本 ${turn.result.datasetVersionLabel || 'v1'} @ ${
                                        turn.result.executedAt
                                      }`}
                                </Tag>
                                {turn.result.basis.isTemporaryMetric && (
                                  <Tag color="gold">含本次临时确认口径</Tag>
                                )}
                              </Space>
                            }
                            extra={
                              <Space>
                                <Checkbox
                                  checked={isCheckedCompare}
                                  onChange={(e) => {
                                    if (e.target.checked) {
                                      if (compareIds.length >= 2) {
                                        message.warning('最多选择 2 轮结果进行对比');
                                        return;
                                      }
                                      setCompareIds([...compareIds, turn.id]);
                                    } else {
                                      setCompareIds(compareIds.filter((x) => x !== turn.id));
                                    }
                                  }}
                                >
                                  对比
                                </Checkbox>
                                <Segmented
                                  size="small"
                                  value={currentChart}
                                  onChange={(v) =>
                                    setViewModeMap((prev) => ({
                                      ...prev,
                                      [turn.id]: v as ChartKind,
                                    }))
                                  }
                                  options={[
                                    { value: 'bar', icon: <BarChartOutlined />, label: '柱状' },
                                    { value: 'line', icon: <LineChartOutlined />, label: '折线' },
                                    { value: 'pie', icon: <PieChartOutlined />, label: '饼图' },
                                    { value: 'table', icon: <TableOutlined />, label: '表格' },
                                  ]}
                                />
                              </Space>
                            }
                          >
                            {currentChart === 'table' ? (
                              <Table
                                size="small"
                                rowKey={(_, idx) => String(idx)}
                                dataSource={turn.result.rows}
                                pagination={false}
                                columns={turn.result.columns.map((c) => ({
                                  title: c.title,
                                  dataIndex: c.key,
                                  render: (val) =>
                                    typeof val === 'number' ? val.toLocaleString() : val,
                                }))}
                              />
                            ) : (
                              <EChartView result={turn.result} chartKind={currentChart} height={260} />
                            )}

                            {/* P-04: 默认折叠只读 SQL，绝不提供编辑或直接执行 */}
                            <Collapse
                              size="small"
                              style={{ marginTop: 12 }}
                              items={[
                                {
                                  key: 'sql',
                                  label: '查看生成 SQL（只读 · V1 仅支持查看与复制）',
                                  extra: (
                                    <Button
                                      size="small"
                                      type="link"
                                      icon={<CopyOutlined />}
                                      onClick={(e) => {
                                        e.stopPropagation();
                                        navigator.clipboard?.writeText(turn.result!.sqlRedacted);
                                        message.success('只读 SQL 已复制');
                                      }}
                                    >
                                      复制 SQL
                                    </Button>
                                  ),
                                  children: (
                                    <pre className="dp-sql-box">{turn.result.sqlRedacted}</pre>
                                  ),
                                },
                              ]}
                            />

                            {/* 结果操作区 */}
                            <div
                              style={{
                                marginTop: 12,
                                display: 'flex',
                                justifyContent: 'space-between',
                                flexWrap: 'wrap',
                                gap: 8,
                              }}
                            >
                              <Space>
                                <Button
                                  size="small"
                                  icon={<InfoCircleOutlined />}
                                  onClick={() => setBasisTurn(turn)}
                                >
                                  分析依据
                                </Button>
                                <Button
                                  size="small"
                                  icon={<SaveOutlined />}
                                  onClick={() => {
                                    setSaveModalTurn(turn);
                                    setSaveTitle(turn.question.slice(0, 24));
                                    setSaveDesc('');
                                  }}
                                >
                                  保存分析
                                </Button>
                                <Button
                                  size="small"
                                  icon={<DownloadOutlined />}
                                  onClick={() => {
                                    setExportModalTurn(turn);
                                    setExportFormat('CSV');
                                    setExportScope('FULL_RESULT');
                                  }}
                                >
                                  导出数据
                                </Button>
                              </Space>

                              <Space>
                                <Button
                                  size="small"
                                  onClick={() => {
                                    if (!boundDataset) return;
                                    submitFeedback({
                                      datasetId: boundDataset.id,
                                      datasetName: boundDataset.name,
                                      sessionId: activeSession.id,
                                      turnId: turn.id,
                                      planVersion: turn.planVersion,
                                      question: turn.question,
                                      feedbackType: 'accurate',
                                      reasonType: '结果准确',
                                      comment: '用户点赞反馈（注意：点赞不自动晋升为精选 SQL）',
                                    });
                                    message.success('感谢反馈！已记录评价（不自动晋升为精选示例）');
                                  }}
                                >
                                  结果准确
                                </Button>
                                <Button
                                  size="small"
                                  onClick={() => {
                                    setFeedbackModalTurn(turn);
                                    setFbReason('指标口径错误');
                                    setFbComment('');
                                  }}
                                >
                                  不准确 / 纠错
                                </Button>
                              </Space>
                            </div>
                          </Card>
                        )}
                      </div>
                    );
                  })}
                </Space>
              )}
            </div>

            {/* 底部问数输入区 */}
            <div style={{ padding: 14, borderTop: '1px solid var(--dp-border)', background: '#fff' }}>
              {hasRunningTurn && (
                <Alert
                  type="info"
                  showIcon
                  style={{ marginBottom: 8 }}
                  message="当前会话已有查询正在运行（P-03 同会话执行互斥）：若再次提交新问数将被服务端拒绝并保留您的输入草稿。"
                />
              )}
              <Space.Compact style={{ width: '100%' }}>
                <Input
                  value={questionInput}
                  onChange={(e) => setQuestionInput(e.target.value)}
                  onPressEnter={handleSubmitQuestion}
                  placeholder={`针对「${activeSession.datasetName}」继续提问或追问（如：只看华东 / 改成按周统计）`}
                />
                <Button type="primary" icon={<SendOutlined />} onClick={handleSubmitQuestion}>
                  发送
                </Button>
              </Space.Compact>
            </div>
          </>
        )}
      </Card>

      {/* 右栏：分析依据侧栏（默认收起，按需展开 per PRD §4.5.1） */}
      {basisTurn && basisTurn.result && (
        <Card
          size="small"
          style={{ width: 320, flexShrink: 0, overflowY: 'auto' }}
          title="分析依据"
          extra={
            <Button type="text" size="small" onClick={() => setBasisTurn(null)}>
              收起
            </Button>
          }
        >
          <Space direction="vertical" size="small" style={{ width: '100%' }}>
            <Descriptions column={1} size="small" bordered>
              <Descriptions.Item label="数据集">
                {activeSession?.datasetName} ({activeSession?.datasetSourceType})
              </Descriptions.Item>
              <Descriptions.Item label="统计时间范围">
                {basisTurn.result.basis.timeRange}
              </Descriptions.Item>
              <Descriptions.Item label="使用指标">
                {basisTurn.result.basis.metrics.join('、')}
              </Descriptions.Item>
              <Descriptions.Item label="分析维度">
                {basisTurn.result.basis.dimensions.join('、') || '无'}
              </Descriptions.Item>
              <Descriptions.Item label="过滤条件">
                {basisTurn.result.basis.filters.join(' 且 ') || '无'}
              </Descriptions.Item>
              <Descriptions.Item label="使用表/关系">
                {basisTurn.result.basis.tables.join('、')}（
                {basisTurn.result.basis.relations.join('；')}）
              </Descriptions.Item>
              <Descriptions.Item label="数据版本与时间">
                {basisTurn.result.sourceMode === 'MYSQL_REQUERY'
                  ? `MySQL 只读查询 @ ${basisTurn.result.executedAt}`
                  : `Excel 物理版本 ${basisTurn.result.datasetVersionLabel || 'v1'} @ ${
                      basisTurn.result.executedAt
                    }`}
              </Descriptions.Item>
            </Descriptions>

            <Divider style={{ margin: '8px 0' }} />
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <Text strong style={{ fontSize: 12 }}>
                生成 SQL（只读）
              </Text>
              <Button
                size="small"
                type="link"
                icon={<CopyOutlined />}
                onClick={() => {
                  navigator.clipboard?.writeText(basisTurn.result!.sqlRedacted);
                  message.success('SQL 已复制');
                }}
              >
                复制
              </Button>
            </div>
            <pre className="dp-sql-box">{basisTurn.result.sqlRedacted}</pre>
          </Space>
        </Card>
      )}

      {/* 新建会话弹窗 */}
      <Modal
        title="新建问数会话（固定绑定单数据集）"
        open={newSessionOpen}
        onOk={() => {
          const created = createSession(newSessionDatasetId);
          if (created) {
            message.success(`已创建会话并绑定「${created.datasetName}」`);
            setNewSessionOpen(false);
          }
        }}
        onCancel={() => setNewSessionOpen(false)}
        okText="创建并进入会话"
      >
        <Space direction="vertical" style={{ width: '100%' }}>
          <Text type="secondary">
            依据 PRD §4.5.2，一个会话固定绑定一个数据集；切换数据集须新建会话，防止跨数据集字段误继承。
          </Text>
          <Select
            style={{ width: '100%' }}
            value={newSessionDatasetId}
            onChange={setNewSessionDatasetId}
            options={availableDatasets.map((d) => ({
              value: d.id,
              label: `${d.name} (${d.sourceType})`,
            }))}
          />
        </Space>
      </Modal>

      {/* 保存分析弹窗 (P-07 同名提醒不覆盖) */}
      <Modal
        title="保存为我的分析（P-07 独立 ID 保存）"
        open={Boolean(saveModalTurn)}
        onOk={() => {
          if (!saveModalTurn || !boundDataset) return;
          if (!saveTitle.trim()) {
            message.warning('请输入分析名称');
            return;
          }
          const { hadDuplicateName } = saveAnalysis({
            title: saveTitle,
            description: saveDesc,
            dataset: boundDataset,
            turn: saveModalTurn,
          });
          message.success(
            hadDuplicateName
              ? '已创建独立新分析（同名记录未覆盖旧分析）'
              : '分析定义与最近成功快照已保存'
          );
          setSaveModalTurn(null);
        }}
        onCancel={() => setSaveModalTurn(null)}
        okText="保存分析"
      >
        <Space direction="vertical" style={{ width: '100%' }}>
          {duplicateNameWarning && (
            <Alert
              type="warning"
              showIcon
              message="已有同名分析（AC-53）"
              description="当前已存在相同名称的分析，继续保存将生成独立 ID 与快照，不会覆盖旧分析。"
            />
          )}
          <div>
            <div style={{ marginBottom: 4 }}>分析名称</div>
            <Input value={saveTitle} onChange={(e) => setSaveTitle(e.target.value)} />
          </div>
          <div>
            <div style={{ marginBottom: 4 }}>业务说明（可选）</div>
            <Input.TextArea
              rows={2}
              value={saveDesc}
              onChange={(e) => setSaveDesc(e.target.value)}
            />
          </div>
        </Space>
      </Modal>

      {/* 导出数据弹窗 (P-05 完整溯源) */}
      <Modal
        title="导出查询结果（P-05 完整溯源）"
        open={Boolean(exportModalTurn)}
        onOk={() => {
          if (!exportModalTurn?.result || !boundDataset) return;
          const r = exportModalTurn.result;
          const rowCnt = exportScope === 'FULL_RESULT' ? r.rowCount : r.rows.length;
          const sourceLabel =
            r.sourceMode === 'MYSQL_REQUERY'
              ? `MySQL 重新查询导出 @ ${r.executedAt}（可能与先前预览存在差异）`
              : `Excel 物理版本 ${r.datasetVersionLabel || 'v1'}`;
          createExportTask({
            datasetName: boundDataset.name,
            format: exportFormat,
            scope: exportScope,
            sourceLabel,
            rowCount: rowCnt,
          });
          message.success('导出后台任务已提交，请在右上角“后台任务”中心查看并下载');
          setExportModalTurn(null);
        }}
        onCancel={() => setExportModalTurn(null)}
        okText="创建导出任务"
      >
        {exportModalTurn?.result && (
          <Space direction="vertical" size="middle" style={{ width: '100%' }}>
            <div>
              <div style={{ marginBottom: 6, fontWeight: 600 }}>1. 导出格式</div>
              <Radio.Group value={exportFormat} onChange={(e) => setExportFormat(e.target.value)}>
                <Radio value="CSV">CSV（含 UTF-8 BOM 与公式注入防护）</Radio>
                <Radio value="XLSX">XLSX（标准 Excel 工作簿）</Radio>
              </Radio.Group>
            </div>
            <div>
              <div style={{ marginBottom: 6, fontWeight: 600 }}>2. 导出数据范围</div>
              <Radio.Group value={exportScope} onChange={(e) => setExportScope(e.target.value)}>
                <Radio value="FULL_RESULT">
                  完整查询结果（默认 · 共 {exportModalTurn.result.rowCount.toLocaleString()} 行，不受首屏 200 行分页截断）
                </Radio>
                <Radio value="CURRENT_VIEW">
                  仅当前展示数据（仅含当前页 {exportModalTurn.result.rows.length} 行）
                </Radio>
              </Radio.Group>
            </div>
            <Alert
              type="info"
              showIcon
              message="数据来源与时间溯源（P-05）"
              description={
                exportModalTurn.result.sourceMode === 'MYSQL_REQUERY'
                  ? '当前为 MySQL 源库且未保存全量历史快照：完整导出将在权限范围内【重新查询导出】并标注实际执行时间，不冒充旧预览一致。'
                  : `当前绑定 Excel 物理版本 ${
                      exportModalTurn.result.datasetVersionLabel || 'v1'
                    }，导出将严格基于启动查询时的对应版本。`
              }
            />
          </Space>
        )}
      </Modal>

      {/* 提交反馈弹窗 (P-06) */}
      <Modal
        title="提交查询结果反馈（关联当前轮次与 QueryPlan）"
        open={Boolean(feedbackModalTurn)}
        onOk={() => {
          if (!feedbackModalTurn || !boundDataset) return;
          submitFeedback({
            datasetId: boundDataset.id,
            datasetName: boundDataset.name,
            sessionId: activeSession!.id,
            turnId: feedbackModalTurn.id,
            planVersion: feedbackModalTurn.planVersion,
            question: feedbackModalTurn.question,
            feedbackType: 'inaccurate',
            reasonType: fbReason,
            comment: fbComment,
          });
          message.success('反馈已提交（状态：待处理），可在顶部“反馈与错题”中心追踪');
          setFeedbackModalTurn(null);
        }}
        onCancel={() => setFeedbackModalTurn(null)}
        okText="提交反馈"
      >
        <Space direction="vertical" style={{ width: '100%' }}>
          <Text type="secondary">
            关联轮次：第 {feedbackModalTurn?.turnIndex} 轮 · QueryPlan v{feedbackModalTurn?.planVersion}
          </Text>
          <Select
            style={{ width: '100%' }}
            value={fbReason}
            onChange={setFbReason}
            options={[
              { label: '指标口径错误', value: '指标口径错误' },
              { label: '时间范围错误', value: '时间范围错误' },
              { label: '过滤条件错误', value: '过滤条件错误' },
              { label: '维度/排序错误', value: '维度/排序错误' },
              { label: '表关联错误', value: '表关联错误' },
              { label: '结果与预期不符', value: '结果与预期不符' },
            ]}
          />
          <Input.TextArea
            rows={3}
            value={fbComment}
            onChange={(e) => setFbComment(e.target.value)}
            placeholder="请描述哪里与业务预期不符，帮助后续核查与修正"
          />
        </Space>
      </Modal>

      {/* 多轮结果比较抽屉 (PRD §4.7.5) */}
      <Drawer
        title="多轮结果口径与数据并列比较"
        width={760}
        open={compareOpen}
        onClose={() => setCompareOpen(false)}
      >
        {comparedTurns.length === 2 && (
          <Space direction="vertical" size="middle" style={{ width: '100%' }}>
            <Alert
              type="info"
              showIcon
              message="口径对比检查"
              description="请核对两轮查询的指标、过滤条件与时间范围差异；仅同数据集轮次支持并列对比。"
            />
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 14 }}>
              {comparedTurns.map((t) => (
                <Card key={t.id} size="small" title={`第 ${t.turnIndex} 轮 · Plan v${t.planVersion}`}>
                  <Descriptions column={1} size="small" bordered>
                    <Descriptions.Item label="原问题">{t.question}</Descriptions.Item>
                    <Descriptions.Item label="指标">
                      {t.result?.basis.metrics.join('、')}
                    </Descriptions.Item>
                    <Descriptions.Item label="维度">
                      {t.result?.basis.dimensions.join('、')}
                    </Descriptions.Item>
                    <Descriptions.Item label="过滤">
                      {t.result?.basis.filters.join(' 且 ') || '无'}
                    </Descriptions.Item>
                    <Descriptions.Item label="时间范围">
                      {t.result?.basis.timeRange}
                    </Descriptions.Item>
                    <Descriptions.Item label="总行数">
                      {t.result?.rowCount.toLocaleString()} 行
                    </Descriptions.Item>
                  </Descriptions>
                </Card>
              ))}
            </div>
          </Space>
        )}
      </Drawer>
    </div>
  );
}
