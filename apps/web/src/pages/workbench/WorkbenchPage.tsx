import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  Alert,
  Button,
  Card,
  Col,
  Empty,
  Input,
  List,
  Row,
  Select,
  Space,
  Tag,
  Typography,
  message,
} from 'antd';
import {
  ArrowRightOutlined,
  BarChartOutlined,
  DatabaseOutlined,
  ExclamationCircleOutlined,
  PlusOutlined,
  SendOutlined,
} from '@ant-design/icons';
import { usePrototypeStore } from '../../store/usePrototypeStore';
import { DatasetStatusTag } from '../../components/StatusTag';

const { Title, Text } = Typography;

const SAMPLE_PROMPTS = [
  '最近 30 天各渠道的成功订单量和实付总额是多少？',
  '按大区对比最近 30 天成功支付总额',
  '最近 7 天哪些渠道投放 ROI 表现最好？',
];

export function WorkbenchPage() {
  const navigate = useNavigate();
  const { datasets, analyses, feedbacks, relations, tasks, createSession, startTurn } =
    usePrototypeStore();

  const availableDatasets = datasets.filter((d) => d.status === 'AVAILABLE');
  const [selectedDatasetId, setSelectedDatasetId] = useState<string | undefined>(
    availableDatasets[0]?.id
  );
  const [question, setQuestion] = useState('');

  const pendingItems = [
    ...datasets
      .filter((d) => d.status === 'NEEDS_REPAIR' || d.status === 'CONNECTION_ERROR')
      .map((d) => ({
        id: d.id,
        severity: d.status === 'CONNECTION_ERROR' ? ('error' as const) : ('warning' as const),
        title: `${d.name}（${d.status === 'CONNECTION_ERROR' ? '连接异常' : 'Schema 变更需修复'}）`,
        desc: d.schemaDiffNote || '请检查数据源结构与依赖语义',
        path: `/datasets/${d.id}`,
      })),
    ...relations
      .filter((r) => r.status === 'DRAFT')
      .map((r) => ({
        id: r.id,
        severity: 'warning' as const,
        title: `待审核 AI 推荐表关联：${r.leftTable} ↔ ${r.rightTable}`,
        desc: r.riskWarning || '未人工确认的关联不得用于正式 JOIN',
        path: '/semantics',
      })),
    ...feedbacks
      .filter((f) => f.status === 'PENDING')
      .map((f) => ({
        id: f.id,
        severity: 'info' as const,
        title: `待处理查询反馈：${f.reasonType}`,
        desc: f.question,
        path: '/query',
      })),
    ...tasks
      .filter((t) => t.status === 'FAILED')
      .map((t) => ({
        id: t.id,
        severity: 'error' as const,
        title: `后台任务失败：${t.title}`,
        desc: t.errorMessage || t.stageMessage,
        path: '/datasets',
      })),
  ];

  const handleQuickAsk = (customQuestion?: string) => {
    const q = (customQuestion ?? question).trim();
    if (!selectedDatasetId) {
      message.warning('请先选择一个可用数据集（快捷问数必须明确绑定单数据集）');
      return;
    }
    if (!q) {
      message.warning('请输入业务问题');
      return;
    }
    const session = createSession(selectedDatasetId, q.slice(0, 20));
    if (!session) {
      message.error('当前所选数据集不可用');
      return;
    }
    startTurn(session.id, q);
    navigate('/query', { state: { autoSimulateQuestion: q, sessionId: session.id } });
  };

  return (
    <Space direction="vertical" size="large" style={{ width: '100%' }}>
      {/* 快捷问数区 */}
      <Card
        style={{
          borderRadius: 14,
          background: 'linear-gradient(120deg, #FFFFFF 0%, #F0F7FF 100%)',
          border: '1px solid #DBEAFE',
        }}
      >
        <Row gutter={[20, 16]} align="middle">
          <Col xs={24} lg={16}>
            <Title level={4} style={{ marginTop: 0, marginBottom: 6 }}>
              快捷自然语言问数
            </Title>
            <Text type="secondary">
              选择一个已授权的数据集，直接提问。系统将自动创建绑定该数据集的独立问数会话（不跨越多个数据源）。
            </Text>

            <Space.Compact style={{ width: '100%', marginTop: 14 }}>
              <Select
                style={{ width: 260 }}
                placeholder="必选：选择可用数据集"
                value={selectedDatasetId}
                onChange={setSelectedDatasetId}
                options={availableDatasets.map((d) => ({
                  value: d.id,
                  label: `${d.name} (${d.sourceType})`,
                }))}
              />
              <Input
                value={question}
                onChange={(e) => setQuestion(e.target.value)}
                onPressEnter={() => handleQuickAsk()}
                placeholder="例如：最近 30 天各渠道的成功订单量和实付总额是多少？"
              />
              <Button type="primary" icon={<SendOutlined />} onClick={() => handleQuickAsk()}>
                发起问数
              </Button>
            </Space.Compact>

            <div style={{ marginTop: 12, display: 'flex', flexWrap: 'wrap', gap: 8 }}>
              <Text type="secondary" style={{ fontSize: 12, lineHeight: '24px' }}>
                推荐问法：
              </Text>
              {SAMPLE_PROMPTS.map((p) => (
                <Tag
                  key={p}
                  color="blue"
                  style={{ cursor: 'pointer', padding: '2px 10px' }}
                  onClick={() => setQuestion(p)}
                >
                  {p}
                </Tag>
              ))}
            </div>
          </Col>

          <Col xs={24} lg={8}>
            <Card size="small" style={{ background: '#FFFFFF' }}>
              <Space direction="vertical" size={6} style={{ width: '100%' }}>
                <Text strong>快速接入数据</Text>
                <Text type="secondary" style={{ fontSize: 12 }}>
                  支持严格校验的 Excel (.xlsx) / CSV 导入，或复用只读 MySQL 连接并勾选授权表。
                </Text>
                <Button
                  type="primary"
                  ghost
                  icon={<PlusOutlined />}
                  onClick={() => navigate('/datasets/new')}
                >
                  新建数据集
                </Button>
              </Space>
            </Card>
          </Col>
        </Row>
      </Card>

      <Row gutter={[16, 16]}>
        {/* 最近数据集 */}
        <Col xs={24} lg={12}>
          <Card
            title={
              <Space>
                <DatabaseOutlined />
                <span>最近数据集</span>
              </Space>
            }
            extra={
              <Button type="link" onClick={() => navigate('/datasets')}>
                全部数据集 <ArrowRightOutlined />
              </Button>
            }
          >
            <List
              dataSource={datasets.slice(0, 4)}
              renderItem={(ds) => (
                <List.Item
                  actions={[
                    <Button
                      key="detail"
                      size="small"
                      onClick={() => navigate(`/datasets/${ds.id}`)}
                    >
                      详情
                    </Button>,
                    <Button
                      key="ask"
                      size="small"
                      type="primary"
                      ghost
                      disabled={ds.status !== 'AVAILABLE'}
                      onClick={() => {
                        const s = createSession(ds.id);
                        if (s) navigate('/query');
                      }}
                    >
                      问数
                    </Button>,
                  ]}
                >
                  <List.Item.Meta
                    title={
                      <Space>
                        <Text strong>{ds.name}</Text>
                        <Tag>{ds.sourceType}</Tag>
                        <DatasetStatusTag status={ds.status} />
                      </Space>
                    }
                    description={`授权对象 ${ds.tableCount} 个 · 更新于 ${ds.updatedAt}`}
                  />
                </List.Item>
              )}
            />
          </Card>
        </Col>

        {/* 最近分析 */}
        <Col xs={24} lg={12}>
          <Card
            title={
              <Space>
                <BarChartOutlined />
                <span>最近保存的分析</span>
              </Space>
            }
            extra={
              <Button type="link" onClick={() => navigate('/analyses')}>
                我的分析 <ArrowRightOutlined />
              </Button>
            }
          >
            <List
              dataSource={analyses.slice(0, 4)}
              renderItem={(ana) => (
                <List.Item
                  actions={[
                    <Button
                      key="open"
                      size="small"
                      onClick={() => navigate('/analyses', { state: { selectedId: ana.id } })}
                    >
                      {ana.status === 'DATASOURCE_DELETED' ? '查看定义' : '查看/重跑'}
                    </Button>,
                  ]}
                >
                  <List.Item.Meta
                    title={
                      <Space>
                        <Text strong>{ana.title}</Text>
                        {ana.status === 'NORMAL' && <Tag color="success">正常</Tag>}
                        {ana.status === 'NEEDS_REPAIR' && <Tag color="warning">需修复</Tag>}
                        {ana.status === 'LAST_RUN_FAILED' && <Tag color="error">最近失败</Tag>}
                        {ana.status === 'DATASOURCE_DELETED' && (
                          <Tag color="default">数据源已删除</Tag>
                        )}
                      </Space>
                    }
                    description={`数据集：${ana.datasetName} · 最近成功：${ana.lastSuccessAt}`}
                  />
                </List.Item>
              )}
            />
          </Card>
        </Col>
      </Row>

      {/* 待处理事项 */}
      <Card
        title={
          <Space>
            <ExclamationCircleOutlined style={{ color: '#F59E0B' }} />
            <span>待处理事项（{pendingItems.length}）</span>
          </Space>
        }
      >
        {pendingItems.length === 0 ? (
          <Empty description="当前暂无待处理事项" />
        ) : (
          <Space direction="vertical" style={{ width: '100%' }}>
            {pendingItems.map((item) => (
              <Alert
                key={item.id}
                type={item.severity}
                showIcon
                message={item.title}
                description={item.desc}
                action={
                  <Button size="small" onClick={() => navigate(item.path)}>
                    前往处理
                  </Button>
                }
              />
            ))}
          </Space>
        )}
      </Card>
    </Space>
  );
}
