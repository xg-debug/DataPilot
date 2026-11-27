import { useEffect, useState } from 'react';
import { useLocation } from 'react-router-dom';
import {
  Alert,
  Button,
  Card,
  Col,
  Descriptions,
  Divider,
  Input,
  List,
  Modal,
  Popconfirm,
  Row,
  Select,
  Space,
  Switch,
  Table,
  Tag,
  Typography,
  message,
} from 'antd';
import {
  DeleteOutlined,
  ExperimentOutlined,
  PlayCircleOutlined,
  SaveOutlined,
  SearchOutlined,
} from '@ant-design/icons';
import { usePrototypeStore } from '../../store/usePrototypeStore';
import { EChartView } from '../../components/EChartView';
import type { SavedAnalysis } from '../../types/domain';

const { Title, Text } = Typography;

function statusTag(status: SavedAnalysis['status']) {
  switch (status) {
    case 'NORMAL':
      return <Tag color="success">正常</Tag>;
    case 'NEEDS_REPAIR':
      return <Tag color="warning">需修复</Tag>;
    case 'LAST_RUN_FAILED':
      return <Tag color="error">最近运行失败（保留旧快照）</Tag>;
    case 'DATASOURCE_DELETED':
      return <Tag color="default">数据源已删除</Tag>;
  }
}

export function AnalysesPage() {
  const location = useLocation();
  const { analyses, rerunAnalysisOfficial, saveAsAnalysis, deleteAnalysis } = usePrototypeStore();

  const [keyword, setKeyword] = useState('');
  const [statusFilter, setStatusFilter] = useState<string>('ALL');
  const [selectedId, setSelectedId] = useState<string>(analyses[0]?.id || '');
  const [simulateRerunFail, setSimulateRerunFail] = useState(false);

  // Temporary override mode (D-08: never overwrites original definition/snapshot)
  const [tempTimeRange, setTempTimeRange] = useState('最近 90 天');
  const [tempFilter, setTempFilter] = useState("region = '华南'");
  const [tempExecuted, setTempExecuted] = useState(false);
  const [saveAsOpen, setSaveAsOpen] = useState(false);
  const [saveAsTitle, setSaveAsTitle] = useState('');

  useEffect(() => {
    const st = location.state as { selectedId?: string } | null;
    if (st?.selectedId) setSelectedId(st.selectedId);
  }, [location.state]);

  const filtered = analyses.filter((a) => {
    const matchKw =
      !keyword.trim() ||
      a.title.toLowerCase().includes(keyword.trim().toLowerCase()) ||
      a.datasetName.toLowerCase().includes(keyword.trim().toLowerCase());
    const matchStatus = statusFilter === 'ALL' || a.status === statusFilter;
    return matchKw && matchStatus;
  });

  const active = analyses.find((a) => a.id === selectedId) || filtered[0] || analyses[0];

  return (
    <Row gutter={[16, 16]}>
      {/* 左侧分析列表 */}
      <Col xs={24} lg={9}>
        <Card
          title={`我的分析列表 (${analyses.length})`}
          extra={<Tag color="blue">P-07 允许同名 · 独立 UUID</Tag>}
        >
          <Space direction="vertical" style={{ width: '100%' }} size="small">
            <Space style={{ width: '100%' }}>
              <Input
                allowClear
                prefix={<SearchOutlined />}
                placeholder="搜索分析名称或数据集"
                value={keyword}
                onChange={(e) => setKeyword(e.target.value)}
              />
              <Select
                style={{ width: 130 }}
                value={statusFilter}
                onChange={setStatusFilter}
                options={[
                  { label: '全部状态', value: 'ALL' },
                  { label: '正常', value: 'NORMAL' },
                  { label: '需修复', value: 'NEEDS_REPAIR' },
                  { label: '最近失败', value: 'LAST_RUN_FAILED' },
                  { label: '数据源已删', value: 'DATASOURCE_DELETED' },
                ]}
              />
            </Space>

            <List
              dataSource={filtered}
              renderItem={(item) => (
                <List.Item
                  key={item.id}
                  onClick={() => {
                    setSelectedId(item.id);
                    setTempExecuted(false);
                  }}
                  style={{
                    cursor: 'pointer',
                    padding: 12,
                    borderRadius: 10,
                    marginBottom: 8,
                    border:
                      active?.id === item.id
                        ? '1px solid #2563EB'
                        : '1px solid var(--dp-border)',
                    background: active?.id === item.id ? 'var(--dp-primary-soft)' : '#fff',
                    display: 'block',
                  }}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                    <Text strong>{item.title}</Text>
                    {statusTag(item.status)}
                  </div>
                  <div style={{ marginTop: 4, fontSize: 12, color: 'var(--dp-text-secondary)' }}>
                    数据集：{item.datasetName}
                  </div>
                  <div style={{ marginTop: 2, fontSize: 11, color: 'var(--dp-text-muted)' }}>
                    ID: {item.id} · 最近成功：{item.lastSuccessAt}
                  </div>
                </List.Item>
              )}
            />
          </Space>
        </Card>
      </Col>

      {/* 右侧分析详情、正式重跑与临时试算 */}
      <Col xs={24} lg={15}>
        {active && (
          <Card
            title={
              <Space>
                <Title level={4} style={{ margin: 0 }}>
                  {active.title}
                </Title>
                {statusTag(active.status)}
              </Space>
            }
            extra={
              <Space>
                <Switch
                  size="small"
                  checked={simulateRerunFail}
                  onChange={setSimulateRerunFail}
                  checkedChildren="模拟重跑失败"
                  unCheckedChildren="重跑成功"
                />
                <Button
                  type="primary"
                  icon={<PlayCircleOutlined />}
                  disabled={
                    active.status === 'DATASOURCE_DELETED' || active.status === 'NEEDS_REPAIR'
                  }
                  onClick={() => {
                    const res = rerunAnalysisOfficial(active.id, simulateRerunFail);
                    if (res.ok) message.success(res.message);
                    else message.warning(res.message);
                  }}
                >
                  按原定义重新运行
                </Button>
                <Popconfirm
                  title="删除该保存分析？"
                  onConfirm={() => {
                    deleteAnalysis(active.id);
                    message.success('分析资产已删除');
                  }}
                >
                  <Button danger icon={<DeleteOutlined />} />
                </Popconfirm>
              </Space>
            }
          >
            <Space direction="vertical" size="middle" style={{ width: '100%' }}>
              {active.status === 'DATASOURCE_DELETED' && (
                <Alert
                  type="error"
                  showIcon
                  message="数据源已删除（AC-32）"
                  description="关联数据集已被删除：系统已保留非敏感结构化定义摘要，清理历史结果快照与敏感 SQL 参数；本分析不可重新运行。"
                />
              )}

              {active.status === 'LAST_RUN_FAILED' && active.lastRunError && (
                <Alert
                  type="warning"
                  showIcon
                  message="最近一次正式重跑失败（D-08 / AC-31）"
                  description={`${active.lastRunError}。下方展示的仍是上一次成功快照（生成于 ${active.lastSuccessAt}），未被失败覆盖。`}
                />
              )}

              <Descriptions title="正式分析定义（稳定不变）" bordered size="small" column={2}>
                <Descriptions.Item label="分析 ID">{active.id}</Descriptions.Item>
                <Descriptions.Item label="所属数据集">{active.datasetName}</Descriptions.Item>
                <Descriptions.Item label="指标">
                  {active.definition.metrics.join('、')}
                </Descriptions.Item>
                <Descriptions.Item label="维度">
                  {active.definition.dimensions.join('、')}
                </Descriptions.Item>
                <Descriptions.Item label="过滤条件">
                  {active.definition.filters.join(' 且 ') || '无'}
                </Descriptions.Item>
                <Descriptions.Item label="时间口径">{active.definition.timeRange}</Descriptions.Item>
                <Descriptions.Item label="最近成功时间">{active.lastSuccessAt}</Descriptions.Item>
                <Descriptions.Item label="数据版本/时间">{active.dataUpdatedAt}</Descriptions.Item>
              </Descriptions>

              {active.snapshot && (
                <Card
                  size="small"
                  title={`最近一次成功结果快照（生成于 ${active.snapshot.executedAt}）`}
                >
                  <EChartView result={active.snapshot} chartKind="bar" height={220} />
                  <Table
                    size="small"
                    style={{ marginTop: 10 }}
                    pagination={false}
                    rowKey={(_, idx) => String(idx)}
                    dataSource={active.snapshot.rows}
                    columns={active.snapshot.columns.map((c) => ({
                      title: c.title,
                      dataIndex: c.key,
                      render: (v) => (typeof v === 'number' ? v.toLocaleString() : v),
                    }))}
                  />
                </Card>
              )}

              {active.status !== 'DATASOURCE_DELETED' && (
                <>
                  <Divider style={{ margin: '6px 0' }} />
                  <Card
                    size="small"
                    style={{ background: '#F8FAFC' }}
                    title={
                      <Space>
                        <ExperimentOutlined style={{ color: '#2563EB' }} />
                        <span>临时调整试算（不覆盖原分析定义与快照 · AC-29）</span>
                      </Space>
                    }
                  >
                    <Space direction="vertical" style={{ width: '100%' }}>
                      <Space wrap>
                        <Select
                          style={{ width: 160 }}
                          value={tempTimeRange}
                          onChange={setTempTimeRange}
                          options={[
                            { label: '最近 7 天', value: '最近 7 天' },
                            { label: '最近 30 天', value: '最近 30 天' },
                            { label: '最近 90 天', value: '最近 90 天' },
                          ]}
                        />
                        <Input
                          style={{ width: 220 }}
                          value={tempFilter}
                          onChange={(e) => setTempFilter(e.target.value)}
                          placeholder="临时附加过滤条件"
                        />
                        <Button
                          onClick={() => {
                            setTempExecuted(true);
                            message.info('临时试算已运行！原分析定义和原快照保持不变。');
                          }}
                        >
                          运行临时试算
                        </Button>
                        {tempExecuted && (
                          <Button
                            type="primary"
                            ghost
                            icon={<SaveOutlined />}
                            onClick={() => {
                              setSaveAsTitle(`${active.title}（${tempTimeRange}）`);
                              setSaveAsOpen(true);
                            }}
                          >
                            另存为新分析
                          </Button>
                        )}
                      </Space>

                      {tempExecuted && (
                        <Alert
                          type="success"
                          showIcon
                          message={`临时试算结果预览（条件：${tempTimeRange} · ${tempFilter}）`}
                          description="本次仅作为临时执行结果展示，原分析的正式定义与快照时间均未改变；如需长期复用请点击“另存为新分析”。"
                        />
                      )}
                    </Space>
                  </Card>
                </>
              )}
            </Space>
          </Card>
        )}
      </Col>

      <Modal
        title="另存为新分析（生成独立 ID）"
        open={saveAsOpen}
        onOk={() => {
          if (!active || !saveAsTitle.trim()) return;
          const created = saveAsAnalysis(active.id, saveAsTitle, tempTimeRange, tempFilter);
          if (created) {
            message.success(`已另存为独立新分析：${created.title} (${created.id})`);
            setSelectedId(created.id);
            setSaveAsOpen(false);
            setTempExecuted(false);
          }
        }}
        onCancel={() => setSaveAsOpen(false)}
        okText="确认另存为"
      >
        <Input value={saveAsTitle} onChange={(e) => setSaveAsTitle(e.target.value)} />
      </Modal>
    </Row>
  );
}
