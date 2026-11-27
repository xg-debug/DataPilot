import { useState } from 'react';
import { useLocation } from 'react-router-dom';
import {
  Alert,
  Button,
  Card,
  Col,
  Drawer,
  Form,
  Input,
  Radio,
  Row,
  Select,
  Space,
  Statistic,
  Switch,
  Table,
  Tabs,
  Tag,
  Typography,
  message,
} from 'antd';
import { CheckOutlined, PlusOutlined, SafetyCertificateOutlined } from '@ant-design/icons';
import { usePrototypeStore } from '../../store/usePrototypeStore';
import { SemanticStatusTag } from '../../components/StatusTag';
import type {
  DatasetField,
  SemanticMetric,
  SemanticTerm,
  SqlExample,
  TableRelation,
} from '../../types/domain';

const { Text } = Typography;

export function SemanticsPage() {
  const location = useLocation();
  const initialDs = (location.state as { datasetId?: string } | null)?.datasetId;

  const {
    datasets,
    terms,
    metrics,
    relations,
    sqlExamples,
    updateFieldPermission,
    batchConfirmLowRiskFields,
    addTerm,
    setTermStatus,
    addMetric,
    setMetricStatus,
    setRelationStatus,
    confirmSqlExample,
  } = usePrototypeStore();

  const [datasetId, setDatasetId] = useState<string>(initialDs || datasets[0]?.id || '');
  const [activeTab, setActiveTab] = useState('overview');
  const [selectedFieldKeys, setSelectedFieldKeys] = useState<React.Key[]>([]);

  // Metric drawer (NL vs Structured toggle per PRD §4.4.5)
  const [metricDrawerOpen, setMetricDrawerOpen] = useState(false);
  const [metricMode, setMetricMode] = useState<'NL' | 'STRUCTURED'>('STRUCTURED');
  const [metricForm] = Form.useForm();

  // Term drawer
  const [termDrawerOpen, setTermDrawerOpen] = useState(false);
  const [termForm] = Form.useForm();

  const currentDataset = datasets.find((d) => d.id === datasetId) || datasets[0];
  const dsTerms = terms.filter((t) => t.datasetId === currentDataset?.id);
  const dsMetrics = metrics.filter((m) => m.datasetId === currentDataset?.id);
  const dsRelations = relations.filter((r) => r.datasetId === currentDataset?.id);
  const dsExamples = sqlExamples.filter((e) => e.datasetId === currentDataset?.id);
  const allFields: (DatasetField & { tableName: string })[] =
    currentDataset?.tables.flatMap((t) =>
      t.fields.map((f) => ({ ...f, tableName: t.displayName }))
    ) || [];

  const handleSaveMetric = () => {
    const vals = metricForm.getFieldsValue();
    if (!vals.name) {
      message.warning('请输入指标名称');
      return;
    }
    addMetric({
      datasetId: currentDataset.id,
      name: vals.name,
      description: vals.description || vals.nlText || '结构化指标定义',
      tableName: vals.tableName || currentDataset.tables[0]?.displayName || '主表',
      aggregation: vals.aggregation || 'SUM',
      fieldName: vals.fieldName || 'pay_amount',
      filtersSummary: vals.filtersSummary || '无附加过滤',
      defaultTimeField: vals.defaultTimeField,
      status: 'DRAFT',
    });
    message.success('指标草稿已保存（需人工确认启用后才会参与正式问数）');
    setMetricDrawerOpen(false);
    metricForm.resetFields();
  };

  return (
    <Space direction="vertical" size="middle" style={{ width: '100%' }}>
      <Card size="small">
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 12 }}>
          <Space>
            <Text strong>当前管理数据集：</Text>
            <Select
              style={{ width: 320 }}
              value={currentDataset?.id}
              onChange={(v) => {
                setDatasetId(v);
                setSelectedFieldKeys([]);
              }}
              options={datasets.map((d) => ({
                value: d.id,
                label: `${d.name} (${d.sourceType})`,
              }))}
            />
            <Tag color="blue">语义修订 sem.{currentDataset?.semanticRevision}</Tag>
          </Space>
          <Text type="secondary" style={{ fontSize: 12 }}>
            渐进式语义原则：所有 AI 推荐均为草稿，确认后生效；禁止问数字段绝不进入 SQL。
          </Text>
        </div>
      </Card>

      <Card>
        <Tabs
          activeKey={activeTab}
          onChange={setActiveTab}
          items={[
            {
              key: 'overview',
              label: '语义概览',
              children: (
                <Space direction="vertical" size="middle" style={{ width: '100%' }}>
                  <Row gutter={[16, 16]}>
                    <Col xs={12} md={6}>
                      <Card hoverable onClick={() => setActiveTab('metrics')}>
                        <Statistic
                          title="业务指标 (已启用 / 全部)"
                          value={dsMetrics.filter((m) => m.status === 'ACTIVE').length}
                          suffix={`/ ${dsMetrics.length}`}
                        />
                      </Card>
                    </Col>
                    <Col xs={12} md={6}>
                      <Card hoverable onClick={() => setActiveTab('terms')}>
                        <Statistic
                          title="业务术语与别名"
                          value={dsTerms.filter((t) => t.status === 'ACTIVE').length}
                          suffix={`/ ${dsTerms.length}`}
                        />
                      </Card>
                    </Col>
                    <Col xs={12} md={6}>
                      <Card hoverable onClick={() => setActiveTab('fields')}>
                        <Statistic
                          title="字段权限 (允许 / 禁止)"
                          value={allFields.filter((f) => f.isQueryAllowed).length}
                          suffix={`/ 禁 ${allFields.filter((f) => !f.isQueryAllowed).length}`}
                        />
                      </Card>
                    </Col>
                    <Col xs={12} md={6}>
                      <Card hoverable onClick={() => setActiveTab('relations')}>
                        <Statistic
                          title="表关联 (已确认 / 待审)"
                          value={dsRelations.filter((r) => r.status === 'ACTIVE').length}
                          suffix={`/ 审 ${dsRelations.filter((r) => r.status !== 'ACTIVE').length}`}
                        />
                      </Card>
                    </Col>
                  </Row>

                  {dsMetrics.some((m) => m.status === 'NEEDS_REVALIDATION') && (
                    <Alert
                      type="warning"
                      showIcon
                      message="存在因 Schema 变化而标记“需修复”的指标"
                      description="未受影响的指标与术语仍可正常使用；请进入“业务指标”页核对并重新启用受影响项。"
                      action={
                        <Button size="small" onClick={() => setActiveTab('metrics')}>
                          去修复
                        </Button>
                      }
                    />
                  )}
                </Space>
              ),
            },
            {
              key: 'terms',
              label: `业务术语 (${dsTerms.length})`,
              children: (
                <Space direction="vertical" style={{ width: '100%' }}>
                  <Button type="primary" icon={<PlusOutlined />} onClick={() => setTermDrawerOpen(true)}>
                    新增业务术语
                  </Button>
                  <Table<SemanticTerm>
                    rowKey="id"
                    pagination={false}
                    dataSource={dsTerms}
                    columns={[
                      { title: '标准术语', dataIndex: 'name', render: (v) => <Text strong>{v}</Text> },
                      {
                        title: '别名',
                        dataIndex: 'aliases',
                        render: (arr: string[]) => arr.map((a) => <Tag key={a}>{a}</Tag>),
                      },
                      { title: '业务说明', dataIndex: 'description' },
                      { title: '绑定对象', dataIndex: 'targetName', render: (v) => v || '纯文本参考' },
                      {
                        title: '状态',
                        dataIndex: 'status',
                        render: (s) => <SemanticStatusTag status={s} />,
                      },
                      {
                        title: '审核',
                        render: (_, rec) =>
                          rec.status !== 'ACTIVE' ? (
                            <Button
                              size="small"
                              type="primary"
                              ghost
                              onClick={() => {
                                setTermStatus(rec.id, 'ACTIVE');
                                message.success('术语已启用');
                              }}
                            >
                              确认启用
                            </Button>
                          ) : (
                            <Button size="small" onClick={() => setTermStatus(rec.id, 'DISABLED')}>
                              停用
                            </Button>
                          ),
                      },
                    ]}
                  />
                </Space>
              ),
            },
            {
              key: 'metrics',
              label: `业务指标 (${dsMetrics.length})`,
              children: (
                <Space direction="vertical" style={{ width: '100%' }}>
                  <Button
                    type="primary"
                    icon={<PlusOutlined />}
                    onClick={() => setMetricDrawerOpen(true)}
                  >
                    新建业务指标（自然语言 / 结构化配置器）
                  </Button>
                  <Table<SemanticMetric>
                    rowKey="id"
                    pagination={false}
                    dataSource={dsMetrics}
                    columns={[
                      { title: '指标名称', dataIndex: 'name', render: (v) => <Text strong>{v}</Text> },
                      { title: '来源表', dataIndex: 'tableName' },
                      {
                        title: '聚合口径',
                        render: (_, r) => (
                          <code>
                            {r.aggregation}({r.fieldName || '*'})
                          </code>
                        ),
                      },
                      { title: '结构化过滤', dataIndex: 'filtersSummary' },
                      {
                        title: '状态',
                        dataIndex: 'status',
                        render: (s, r) => (
                          <Space direction="vertical" size={2}>
                            <SemanticStatusTag status={s} />
                            {r.affectedReason && (
                              <Text type="warning" style={{ fontSize: 11 }}>
                                {r.affectedReason}
                              </Text>
                            )}
                          </Space>
                        ),
                      },
                      {
                        title: '逐项审核',
                        render: (_, r) =>
                          r.status !== 'ACTIVE' ? (
                            <Button
                              size="small"
                              type="primary"
                              ghost
                              onClick={() => {
                                setMetricStatus(r.id, 'ACTIVE');
                                message.success(`指标「${r.name}」已审核启用`);
                              }}
                            >
                              确认启用
                            </Button>
                          ) : (
                            <Button size="small" onClick={() => setMetricStatus(r.id, 'DISABLED')}>
                              停用
                            </Button>
                          ),
                      },
                    ]}
                  />
                </Space>
              ),
            },
            {
              key: 'fields',
              label: `字段与权限 (${allFields.length})`,
              children: (
                <Space direction="vertical" style={{ width: '100%' }}>
                  <Space>
                    <Button
                      type="primary"
                      icon={<CheckOutlined />}
                      disabled={selectedFieldKeys.length === 0}
                      onClick={() => {
                        const cnt = batchConfirmLowRiskFields(
                          currentDataset.id,
                          selectedFieldKeys.map(String)
                        );
                        message.success(`已批量确认 ${cnt} 个低风险字段（敏感字段须逐项审核）`);
                        setSelectedFieldKeys([]);
                      }}
                    >
                      批量确认所选低风险字段 (AC-12)
                    </Button>
                    <Text type="secondary" style={{ fontSize: 12 }}>
                      禁止问数的字段将被服务端拦截，绝不进入模型上下文与 SQL。
                    </Text>
                  </Space>

                  <Table<DatasetField & { tableName: string }>
                    rowKey="id"
                    pagination={false}
                    rowSelection={{
                      selectedRowKeys: selectedFieldKeys,
                      onChange: setSelectedFieldKeys,
                    }}
                    dataSource={allFields}
                    columns={[
                      { title: '所属表', dataIndex: 'tableName' },
                      { title: '物理字段', dataIndex: 'physicalName', render: (v) => <code>{v}</code> },
                      { title: '业务名称', dataIndex: 'displayName' },
                      {
                        title: '敏感提示',
                        dataIndex: 'sensitiveRiskReason',
                        render: (v) => (v ? <Tag color="red">{v}</Tag> : <Tag>低风险</Tag>),
                      },
                      {
                        title: '问数权限（允许 / 禁止）',
                        render: (_, rec) => (
                          <Switch
                            checked={rec.isQueryAllowed}
                            checkedChildren="允许问数"
                            unCheckedChildren="禁止问数"
                            onChange={(checked) => {
                              updateFieldPermission(currentDataset.id, rec.id, checked);
                              message.info(
                                checked
                                  ? `字段 ${rec.physicalName} 已允许问数`
                                  : `字段 ${rec.physicalName} 已禁止问数（AC-16）`
                              );
                            }}
                          />
                        ),
                      },
                      {
                        title: '语义状态',
                        dataIndex: 'status',
                        render: (s) => <SemanticStatusTag status={s} />,
                      },
                    ]}
                  />
                </Space>
              ),
            },
            {
              key: 'relations',
              label: `表关联 (${dsRelations.length})`,
              children: (
                <Table<TableRelation>
                  rowKey="id"
                  pagination={false}
                  dataSource={dsRelations}
                  columns={[
                    {
                      title: '关联表达式',
                      render: (_, r) => (
                        <code>
                          {r.leftTable}.{r.leftField} = {r.rightTable}.{r.rightField}
                        </code>
                      ),
                    },
                    { title: '基数', dataIndex: 'cardinality', render: (v) => <Tag>{v}</Tag> },
                    { title: '来源', dataIndex: 'source' },
                    {
                      title: '粒度风险提示',
                      dataIndex: 'riskWarning',
                      render: (v) => (v ? <Text type="warning">{v}</Text> : '低风险'),
                    },
                    {
                      title: '状态',
                      dataIndex: 'status',
                      render: (s) => <SemanticStatusTag status={s} />,
                    },
                    {
                      title: '操作',
                      render: (_, r) =>
                        r.status !== 'ACTIVE' ? (
                          <Button
                            size="small"
                            type="primary"
                            ghost
                            onClick={() => {
                              setRelationStatus(r.id, 'ACTIVE');
                              message.success('表关联已人工确认，可作为可信 JOIN 依据');
                            }}
                          >
                            人工审核通过
                          </Button>
                        ) : (
                          <Button size="small" onClick={() => setRelationStatus(r.id, 'DISABLED')}>
                            停用
                          </Button>
                        ),
                    },
                  ]}
                />
              ),
            },
            {
              key: 'examples',
              label: `精选 SQL 示例 (${dsExamples.length})`,
              children: (
                <Space direction="vertical" style={{ width: '100%' }}>
                  <Alert
                    type="info"
                    showIcon
                    icon={<SafetyCertificateOutlined />}
                    message="P-06 / AC-55 精选 SQL 人工门控规则"
                    description="仅经创建者人工确认业务口径与只读安全的示例（已启用）可参与 Few-shot 检索；未确认或历史错误 SQL 绝不自动召回。"
                  />
                  <Table<SqlExample>
                    rowKey="id"
                    pagination={false}
                    dataSource={dsExamples}
                    columns={[
                      { title: '示例问题', dataIndex: 'question', width: 220 },
                      {
                        title: 'SQL 片段（只读参考）',
                        dataIndex: 'sqlText',
                        render: (v) => (
                          <pre className="dp-sql-box" style={{ maxWidth: 420 }}>
                            {v}
                          </pre>
                        ),
                      },
                      { title: '业务说明', dataIndex: 'businessNote' },
                      {
                        title: '状态',
                        render: (_, r) => (
                          <Space direction="vertical" size={4}>
                            <SemanticStatusTag status={r.status} />
                            {r.humanConfirmed ? (
                              <Tag color="green">已人工确认可检索</Tag>
                            ) : (
                              <Tag color="orange">未人工确认（禁止检索）</Tag>
                            )}
                          </Space>
                        ),
                      },
                      {
                        title: '门控操作',
                        render: (_, r) =>
                          !r.humanConfirmed ? (
                            <Button
                              size="small"
                              type="primary"
                              onClick={() => {
                                confirmSqlExample(r.id);
                                message.success('已人工确认，该 SQL 示例现可参与 Few-shot 检索');
                              }}
                            >
                              人工确认并启用
                            </Button>
                          ) : (
                            <Text type="secondary">已生效</Text>
                          ),
                      },
                    ]}
                  />
                </Space>
              ),
            },
          ]}
        />
      </Card>

      {/* 新建指标抽屉 */}
      <Drawer
        title="新建业务指标（自然语言 ↔ 结构化配置器）"
        width={480}
        open={metricDrawerOpen}
        onClose={() => setMetricDrawerOpen(false)}
        extra={
          <Button type="primary" onClick={handleSaveMetric}>
            保存为草稿
          </Button>
        }
      >
        <Space direction="vertical" size="middle" style={{ width: '100%' }}>
          <Radio.Group
            value={metricMode}
            onChange={(e) => setMetricMode(e.target.value)}
            optionType="button"
            buttonStyle="solid"
          >
            <Radio.Button value="STRUCTURED">结构化配置器</Radio.Button>
            <Radio.Button value="NL">自然语言描述转结构化</Radio.Button>
          </Radio.Group>

          <Form form={metricForm} layout="vertical">
            <Form.Item label="指标名称" name="name" rules={[{ required: true }]}>
              <Input placeholder="例如：高价值客户数" />
            </Form.Item>
            {metricMode === 'NL' ? (
              <Form.Item label="自然语言口径描述" name="nlText">
                <Input.TextArea
                  rows={3}
                  placeholder="例如：统计最近30天订单状态为 PAID 的实付总金额（排除测试渠道）"
                />
              </Form.Item>
            ) : (
              <>
                <Form.Item label="聚合函数（V1 受控枚举）" name="aggregation" initialValue="SUM">
                  <Select
                    options={['SUM', 'COUNT', 'COUNT_DISTINCT', 'AVG', 'MAX', 'MIN'].map((v) => ({
                      label: v,
                      value: v,
                    }))}
                  />
                </Form.Item>
                <Form.Item label="聚合字段" name="fieldName" initialValue="pay_amount">
                  <Input />
                </Form.Item>
                <Form.Item label="结构化过滤条件" name="filtersSummary" initialValue="order_status = 'PAID'">
                  <Input />
                </Form.Item>
              </>
            )}
            <Form.Item label="业务说明" name="description">
              <Input.TextArea rows={2} />
            </Form.Item>
          </Form>
        </Space>
      </Drawer>

      {/* 新增术语抽屉 */}
      <Drawer
        title="新增业务术语"
        width={420}
        open={termDrawerOpen}
        onClose={() => setTermDrawerOpen(false)}
        extra={
          <Button
            type="primary"
            onClick={() => {
              const vals = termForm.getFieldsValue();
              if (!vals.name) return;
              addTerm({
                datasetId: currentDataset.id,
                name: vals.name,
                aliases: String(vals.aliases || '')
                  .split(/[,，]/)
                  .map((x) => x.trim())
                  .filter(Boolean),
                description: vals.description || '',
                targetType: 'NONE',
                status: 'DRAFT',
              });
              message.success('术语草稿已创建');
              setTermDrawerOpen(false);
              termForm.resetFields();
            }}
          >
            保存草稿
          </Button>
        }
      >
        <Form form={termForm} layout="vertical">
          <Form.Item label="标准术语名称" name="name" rules={[{ required: true }]}>
            <Input placeholder="例如：复购订单" />
          </Form.Item>
          <Form.Item label="同义别名（逗号分隔）" name="aliases">
            <Input placeholder="老客订单, 回头客订单" />
          </Form.Item>
          <Form.Item label="业务含义说明" name="description">
            <Input.TextArea rows={3} />
          </Form.Item>
        </Form>
      </Drawer>
    </Space>
  );
}
