import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useMutation, useQuery } from '@tanstack/react-query';
import {
  Button,
  Card,
  Col,
  Input,
  List,
  Row,
  Segmented,
  Select,
  Space,
  Spin,
  Typography,
  message,
} from 'antd';
import {
  ArrowRightOutlined,
  BarChartOutlined,
  CheckCircleOutlined,
  ClockCircleOutlined,
  DatabaseOutlined,
  ExclamationCircleOutlined,
  MessageOutlined,
  PlusOutlined,
  SendOutlined,
} from '@ant-design/icons';
import { getWorkspaceSummary } from '../../api/workspace';
import { listDatasets } from '../../api/datasets';
import { listSavedAnalyses } from '../../api/analyses';
import { createQuerySession, listQuerySessions } from '../../api/query';
import { ApiError } from '../../api/client';
import { DatasetStatusTag } from '../../components/StatusTag';

const { Title, Text } = Typography;

const SAMPLE_PROMPTS = [
  '最近 30 天各渠道订单量与实付总额',
  '按地区对比最近 30 天支付总额',
  '各品类订单数量与平均客单价',
];

function CompactEmpty({ text, action }: { text: string; action?: React.ReactNode }) {
  return (
    <div
      style={{
        padding: '28px 12px',
        textAlign: 'center',
        color: 'var(--dp-text-muted)',
        fontSize: 13,
      }}
    >
      <div>{text}</div>
      {action && <div style={{ marginTop: 10 }}>{action}</div>}
    </div>
  );
}

export function WorkbenchPage() {
  const navigate = useNavigate();
  const [selectedDatasetId, setSelectedDatasetId] = useState<string | undefined>(undefined);
  const [question, setQuestion] = useState('');
  const [rightTab, setRightTab] = useState<'pending' | 'sessions'>('pending');

  const summaryQuery = useQuery({
    queryKey: ['workspace-summary'],
    queryFn: () => getWorkspaceSummary(),
  });

  const datasetsQuery = useQuery({
    queryKey: ['datasets'],
    queryFn: () => listDatasets(),
  });

  const analysesQuery = useQuery({
    queryKey: ['analyses'],
    queryFn: () => listSavedAnalyses(),
  });

  const sessionsQuery = useQuery({
    queryKey: ['sessions'],
    queryFn: () => listQuerySessions(),
  });

  const allDatasets = datasetsQuery.data?.items || [];
  const availableDatasets = allDatasets.filter((d) => d.status === 'AVAILABLE');
  const allAnalyses = analysesQuery.data?.items || [];
  const sessions = sessionsQuery.data?.items || [];

  useEffect(() => {
    if (!selectedDatasetId && availableDatasets.length > 0) {
      setSelectedDatasetId(availableDatasets[0].id);
    }
  }, [availableDatasets, selectedDatasetId]);

  const startAskMutation = useMutation({
    mutationFn: async () => {
      if (!selectedDatasetId) {
        throw new Error('请先选择一个可用数据集');
      }
      if (!question.trim()) {
        throw new Error('请输入分析问题');
      }
      const sess = await createQuerySession(selectedDatasetId, question.trim().slice(0, 32));
      return { sess, q: question.trim() };
    },
    onSuccess: ({ sess, q }) => {
      navigate('/query', {
        state: {
          sessionId: sess.id,
          datasetId: sess.dataset_id,
          initialQuestion: q,
        },
      });
    },
    onError: (err) => {
      message.error(err instanceof ApiError ? err.message : (err as Error).message);
    },
  });

  const handleQuickAsk = () => {
    if (!selectedDatasetId) {
      message.warning('请先接入一个可用数据集');
      return;
    }
    if (!question.trim()) {
      message.warning('请输入分析问题');
      return;
    }
    startAskMutation.mutate();
  };

  const summary = summaryQuery.data;
  const recentDatasets = summary?.recent_datasets || [];
  const recentAnalyses = summary?.recent_analyses || [];
  const pendingItems = summary?.pending_items || [];
  const activeAnalysesCount = allAnalyses.filter((a) => a.status === 'ACTIVE').length;

  const handlePendingClick = (item: { kind: string; id: string }) => {
    if (item.kind === 'DATASET_NEEDS_REPAIR') {
      navigate(`/datasets/${item.id}`);
    } else if (item.kind.startsWith('ANALYSIS_')) {
      navigate('/analyses');
    } else {
      navigate('/datasets');
    }
  };

  return (
    <div style={{ maxWidth: 1180, margin: '0 auto' }}>
      <Space direction="vertical" size={16} style={{ width: '100%' }}>
        {/* Header bar */}
        <div
          style={{
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            flexWrap: 'wrap',
            gap: 12,
          }}
        >
          <Title level={4} style={{ margin: 0, letterSpacing: '-0.02em' }}>
            工作台
          </Title>
          <Space size={8}>
            <Button icon={<PlusOutlined />} onClick={() => navigate('/datasets/new')}>
              导入数据
            </Button>
            <Button type="primary" icon={<MessageOutlined />} onClick={() => navigate('/query')}>
              新建问数
            </Button>
          </Space>
        </div>

        {/* Clean flat B2B query card */}
        <Card styles={{ body: { padding: 18 } }}>
          <Space direction="vertical" size={12} style={{ width: '100%' }}>
            <div className="dp-query-surface">
              <div
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  marginBottom: 10,
                }}
              >
                <Text strong style={{ fontSize: 13.5 }}>
                  快速问数
                </Text>
                {availableDatasets.length === 0 && !datasetsQuery.isLoading && (
                  <Button
                    type="link"
                    size="small"
                    icon={<PlusOutlined />}
                    onClick={() => navigate('/datasets/new')}
                    style={{ padding: 0 }}
                  >
                    接入首个数据集
                  </Button>
                )}
              </div>

              <Row gutter={[10, 10]} align="middle">
                <Col xs={24} md={7}>
                  <Select
                    style={{ width: '100%' }}
                    size="large"
                    placeholder="选择数据集"
                    loading={datasetsQuery.isLoading}
                    value={selectedDatasetId}
                    onChange={setSelectedDatasetId}
                    options={availableDatasets.map((d) => ({
                      label: d.name,
                      value: d.id,
                    }))}
                  />
                </Col>
                <Col xs={24} md={13}>
                  <Input
                    size="large"
                    placeholder="输入业务问题，生成查询结果与图表..."
                    value={question}
                    onChange={(e) => setQuestion(e.target.value)}
                    onPressEnter={handleQuickAsk}
                  />
                </Col>
                <Col xs={24} md={4}>
                  <Button
                    type="primary"
                    size="large"
                    block
                    icon={<SendOutlined />}
                    loading={startAskMutation.isPending}
                    onClick={handleQuickAsk}
                  >
                    立即分析
                  </Button>
                </Col>
              </Row>
            </div>

            <Space wrap size={[8, 8]}>
              {SAMPLE_PROMPTS.map((prompt) => (
                <span
                  key={prompt}
                  className="dp-prompt-chip"
                  onClick={() => setQuestion(prompt)}
                >
                  {prompt}
                </span>
              ))}
            </Space>
          </Space>
        </Card>

        {/* 4-column flat B2B KPI Strip */}
        <Card styles={{ body: { padding: 0 } }}>
          <Row>
            <Col
              xs={12}
              lg={6}
              style={{ padding: '16px 20px', borderRight: '1px solid var(--dp-border)' }}
            >
              <Space size={8} style={{ marginBottom: 8 }}>
                <span
                  className="dp-icon-badge"
                  style={{ background: 'var(--dp-sky-bg)', color: 'var(--dp-sky-fg)' }}
                >
                  <DatabaseOutlined />
                </span>
                <Text type="secondary" style={{ fontSize: 13 }}>
                  可用数据集
                </Text>
              </Space>
              <div style={{ display: 'flex', alignItems: 'baseline', justifyContent: 'space-between', gap: 8 }}>
                <span className="dp-kpi-num">{availableDatasets.length}</span>
                <span className="dp-pill dp-pill-sky">共 {allDatasets.length} 个</span>
              </div>
            </Col>

            <Col
              xs={12}
              lg={6}
              style={{ padding: '16px 20px', borderRight: '1px solid var(--dp-border)' }}
            >
              <Space size={8} style={{ marginBottom: 8 }}>
                <span
                  className="dp-icon-badge"
                  style={{ background: 'var(--dp-slate-bg)', color: 'var(--dp-slate-fg)' }}
                >
                  <BarChartOutlined />
                </span>
                <Text type="secondary" style={{ fontSize: 13 }}>
                  我的分析
                </Text>
              </Space>
              <div style={{ display: 'flex', alignItems: 'baseline', justifyContent: 'space-between', gap: 8 }}>
                <span className="dp-kpi-num">{allAnalyses.length}</span>
                <span className="dp-pill dp-pill-slate">{activeAnalysesCount} 个正常</span>
              </div>
            </Col>

            <Col
              xs={12}
              lg={6}
              style={{ padding: '16px 20px', borderRight: '1px solid var(--dp-border)' }}
            >
              <Space size={8} style={{ marginBottom: 8 }}>
                <span
                  className="dp-icon-badge"
                  style={{ background: 'var(--dp-mint-bg)', color: 'var(--dp-mint-fg)' }}
                >
                  <MessageOutlined />
                </span>
                <Text type="secondary" style={{ fontSize: 13 }}>
                  分析会话
                </Text>
              </Space>
              <div style={{ display: 'flex', alignItems: 'baseline', justifyContent: 'space-between', gap: 8 }}>
                <span className="dp-kpi-num">{sessions.length}</span>
                <span
                  className="dp-pill dp-pill-mint"
                  style={{ cursor: 'pointer' }}
                  onClick={() => navigate('/query')}
                >
                  进入
                </span>
              </div>
            </Col>

            <Col xs={12} lg={6} style={{ padding: '16px 20px' }}>
              <Space size={8} style={{ marginBottom: 8 }}>
                <span
                  className="dp-icon-badge"
                  style={{
                    background: pendingItems.length > 0 ? 'var(--dp-amber-bg)' : 'var(--dp-mint-bg)',
                    color: pendingItems.length > 0 ? 'var(--dp-amber-fg)' : 'var(--dp-mint-fg)',
                  }}
                >
                  {pendingItems.length > 0 ? <ExclamationCircleOutlined /> : <CheckCircleOutlined />}
                </span>
                <Text type="secondary" style={{ fontSize: 13 }}>
                  待处理事项
                </Text>
              </Space>
              <div style={{ display: 'flex', alignItems: 'baseline', justifyContent: 'space-between', gap: 8 }}>
                <span className="dp-kpi-num">{pendingItems.length}</span>
                <span
                  className={`dp-pill ${
                    pendingItems.length > 0 ? 'dp-pill-amber' : 'dp-pill-mint'
                  }`}
                >
                  {pendingItems.length > 0 ? '需跟进' : '已清零'}
                </span>
              </div>
            </Col>
          </Row>
        </Card>

        {summaryQuery.isLoading ? (
          <div style={{ textAlign: 'center', padding: 40 }}>
            <Spin />
          </div>
        ) : (
          <Row gutter={[16, 16]} align="top">
            <Col xs={24} lg={15}>
              <Space direction="vertical" size={16} style={{ width: '100%' }}>
                <Card
                  title="最近数据集"
                  extra={
                    <Button size="small" onClick={() => navigate('/datasets')}>
                      查看全部
                    </Button>
                  }
                >
                  {recentDatasets.length === 0 ? (
                    <CompactEmpty
                      text="暂无数据集"
                      action={
                        <Button
                          size="small"
                          type="primary"
                          ghost
                          icon={<PlusOutlined />}
                          onClick={() => navigate('/datasets/new')}
                        >
                          上传 Excel / 连接 MySQL
                        </Button>
                      }
                    />
                  ) : (
                    <List
                      dataSource={recentDatasets}
                      renderItem={(ds) => (
                        <List.Item
                          style={{ padding: '10px 0' }}
                          actions={[
                            <Button
                              key="open"
                              size="small"
                              onClick={() => navigate(`/datasets/${ds.id}`)}
                            >
                              详情
                            </Button>,
                          ]}
                        >
                          <List.Item.Meta
                            avatar={
                              <span
                                className="dp-icon-badge"
                                style={{
                                  width: 34,
                                  height: 34,
                                  borderRadius: 8,
                                  background:
                                    ds.source_type === 'MYSQL'
                                      ? 'var(--dp-slate-bg)'
                                      : 'var(--dp-sky-bg)',
                                  color:
                                    ds.source_type === 'MYSQL'
                                      ? 'var(--dp-slate-fg)'
                                      : 'var(--dp-sky-fg)',
                                }}
                              >
                                <DatabaseOutlined />
                              </span>
                            }
                            title={
                              <Space size={8}>
                                <Text strong>{ds.name}</Text>
                                <DatasetStatusTag status={ds.status} />
                              </Space>
                            }
                            description={
                              <Text type="secondary" style={{ fontSize: 12 }}>
                                {ds.source_type} · {new Date(ds.updated_at).toLocaleDateString()}
                              </Text>
                            }
                          />
                        </List.Item>
                      )}
                    />
                  )}
                </Card>

                <Card
                  title="最近分析资产"
                  extra={
                    <Button size="small" onClick={() => navigate('/analyses')}>
                      查看全部
                    </Button>
                  }
                >
                  {recentAnalyses.length === 0 ? (
                    <CompactEmpty text="暂无保存的分析资产" />
                  ) : (
                    <Row gutter={[12, 12]}>
                      {recentAnalyses.slice(0, 4).map((item) => (
                        <Col xs={24} sm={12} key={item.id}>
                          <div
                            className="dp-mini-card"
                            onClick={() => navigate('/analyses')}
                          >
                            <div
                              style={{
                                display: 'flex',
                                justifyContent: 'space-between',
                                alignItems: 'center',
                                marginBottom: 8,
                              }}
                            >
                              <Text strong ellipsis style={{ maxWidth: 160 }}>
                                {item.name}
                              </Text>
                              <DatasetStatusTag status={item.status} />
                            </div>
                            <div
                              style={{
                                display: 'flex',
                                justifyContent: 'space-between',
                                alignItems: 'center',
                              }}
                            >
                              <span
                                className={`dp-pill ${
                                  item.last_run_status === 'SUCCEEDED'
                                    ? 'dp-pill-mint'
                                    : 'dp-pill-amber'
                                }`}
                              >
                                {item.last_run_status === 'SUCCEEDED' ? '运行正常' : '需检查'}
                              </span>
                              <ArrowRightOutlined
                                style={{ fontSize: 12, color: 'var(--dp-text-muted)' }}
                              />
                            </div>
                          </div>
                        </Col>
                      ))}
                    </Row>
                  )}
                </Card>
              </Space>
            </Col>

            <Col xs={24} lg={9}>
              <Card
                title="工作动态"
                extra={
                  <Button size="small" onClick={() => navigate('/query')}>
                    打开会话
                  </Button>
                }
              >
                <Segmented
                  block
                  style={{ marginBottom: 14 }}
                  value={rightTab}
                  onChange={(v) => setRightTab(v as 'pending' | 'sessions')}
                  options={[
                    { label: `待处理 (${pendingItems.length})`, value: 'pending' },
                    { label: `最近会话 (${sessions.length})`, value: 'sessions' },
                  ]}
                />

                {rightTab === 'pending' ? (
                  pendingItems.length === 0 ? (
                    <CompactEmpty text="当前无待处理事项" />
                  ) : (
                    <Space direction="vertical" size={10} style={{ width: '100%' }}>
                      {pendingItems.map((item) => (
                        <div
                          key={item.id}
                          className="dp-mini-card"
                          onClick={() => handlePendingClick(item)}
                        >
                          <div style={{ fontWeight: 500, fontSize: 13.5, marginBottom: 6 }}>
                            {item.title}
                          </div>
                          <span className="dp-pill dp-pill-amber">点击前往处理</span>
                        </div>
                      ))}
                    </Space>
                  )
                ) : sessions.length === 0 ? (
                  <CompactEmpty text="暂无问数会话" />
                ) : (
                  <Space direction="vertical" size={10} style={{ width: '100%' }}>
                    {sessions.slice(0, 6).map((sess) => (
                      <div
                        key={sess.id}
                        className="dp-mini-card"
                        onClick={() =>
                          navigate('/query', {
                            state: { sessionId: sess.id, datasetId: sess.dataset_id },
                          })
                        }
                      >
                        <div
                          style={{
                            display: 'flex',
                            justifyContent: 'space-between',
                            alignItems: 'center',
                            marginBottom: 4,
                          }}
                        >
                          <Text strong ellipsis style={{ maxWidth: 190 }}>
                            {sess.title}
                          </Text>
                          <ArrowRightOutlined
                            style={{ fontSize: 12, color: 'var(--dp-text-muted)' }}
                          />
                        </div>
                        <Space size={6} style={{ fontSize: 12, color: 'var(--dp-text-muted)' }}>
                          <ClockCircleOutlined />
                          <span>{sess.dataset_name || '数据集'}</span>
                        </Space>
                      </div>
                    ))}
                  </Space>
                )}
              </Card>
            </Col>
          </Row>
        )}
      </Space>
    </div>
  );
}
