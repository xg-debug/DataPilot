import { useEffect, useMemo, useState } from 'react';
import { useLocation, useSearchParams } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Alert,
  Button,
  Card,
  Col,
  Drawer,
  Empty,
  Form,
  Input,
  Modal,
  Popconfirm,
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
import {
  CheckOutlined,
  DeleteOutlined,
  EditOutlined,
  PlusOutlined,
  SafetyCertificateOutlined,
} from '@ant-design/icons';
import {
  getDatasetDetail,
  listDatasets,
  type DatasetFieldDto,
  type DatasetTableDto,
} from '../../api/datasets';
import {
  batchConfirmFields,
  createMetric,
  createRelation,
  createSqlExample,
  createTerm,
  deleteMetric,
  deleteRelation,
  deleteSqlExample,
  deleteTerm,
  getSemanticsOverview,
  listMetrics,
  listRelations,
  listSqlExamples,
  listTerms,
  updateDatasetField,
  updateMetric,
  updateRelation,
  updateSqlExample,
  updateTerm,
  type SemanticMetricDto,
  type SemanticStatusDto,
  type SemanticTermDto,
  type SqlExampleDto,
  type TableRelationDto,
} from '../../api/semantics';
import { ApiError } from '../../api/client';
import { SemanticStatusTag } from '../../components/StatusTag';

const { Text } = Typography;

type FieldRow = DatasetFieldDto & { tableName: string; tableId: string };

export function SemanticsPage() {
  const location = useLocation();
  const [searchParams, setSearchParams] = useSearchParams();
  const queryClient = useQueryClient();

  const initialDs =
    searchParams.get('datasetId') ||
    (location.state as { datasetId?: string } | null)?.datasetId ||
    '';

  const [datasetId, setDatasetId] = useState<string>(initialDs);
  const [activeTab, setActiveTab] = useState('overview');
  const [selectedFieldKeys, setSelectedFieldKeys] = useState<React.Key[]>([]);

  // Field edit modal
  const [editingField, setEditingField] = useState<FieldRow | null>(null);
  const [fieldForm] = Form.useForm();

  // Term drawer
  const [termDrawerOpen, setTermDrawerOpen] = useState(false);
  const [termForm] = Form.useForm();

  // Metric drawer
  const [metricDrawerOpen, setMetricDrawerOpen] = useState(false);
  const [metricForm] = Form.useForm();
  const metricTableId = Form.useWatch('table_id', metricForm) as string | undefined;

  // Relation drawer
  const [relationDrawerOpen, setRelationDrawerOpen] = useState(false);
  const [relationForm] = Form.useForm();
  const leftTableId = Form.useWatch('left_table_id', relationForm) as string | undefined;
  const rightTableId = Form.useWatch('right_table_id', relationForm) as string | undefined;

  // SQL example drawer
  const [exampleDrawerOpen, setExampleDrawerOpen] = useState(false);
  const [exampleForm] = Form.useForm();

  const datasetsQuery = useQuery({
    queryKey: ['datasets'],
    queryFn: () => listDatasets(),
  });

  const datasets = datasetsQuery.data?.items || [];

  useEffect(() => {
    if (!datasetId && datasets.length > 0) {
      setDatasetId(datasets[0].id);
    }
  }, [datasets, datasetId]);

  const activeDsId = datasetId || datasets[0]?.id || '';

  const detailQuery = useQuery({
    queryKey: ['dataset', activeDsId],
    queryFn: () => getDatasetDetail(activeDsId),
    enabled: Boolean(activeDsId),
  });

  const overviewQuery = useQuery({
    queryKey: ['semantics-overview', activeDsId],
    queryFn: () => getSemanticsOverview(activeDsId),
    enabled: Boolean(activeDsId),
  });

  const termsQuery = useQuery({
    queryKey: ['semantics-terms', activeDsId],
    queryFn: () => listTerms(activeDsId),
    enabled: Boolean(activeDsId),
  });

  const metricsQuery = useQuery({
    queryKey: ['semantics-metrics', activeDsId],
    queryFn: () => listMetrics(activeDsId),
    enabled: Boolean(activeDsId),
  });

  const relationsQuery = useQuery({
    queryKey: ['semantics-relations', activeDsId],
    queryFn: () => listRelations(activeDsId),
    enabled: Boolean(activeDsId),
  });

  const examplesQuery = useQuery({
    queryKey: ['semantics-examples', activeDsId],
    queryFn: () => listSqlExamples(activeDsId),
    enabled: Boolean(activeDsId),
  });

  const invalidateAllSemantics = () => {
    if (!activeDsId) return;
    void queryClient.invalidateQueries({ queryKey: ['dataset', activeDsId] });
    void queryClient.invalidateQueries({ queryKey: ['semantics-overview', activeDsId] });
    void queryClient.invalidateQueries({ queryKey: ['semantics-terms', activeDsId] });
    void queryClient.invalidateQueries({ queryKey: ['semantics-metrics', activeDsId] });
    void queryClient.invalidateQueries({ queryKey: ['semantics-relations', activeDsId] });
    void queryClient.invalidateQueries({ queryKey: ['semantics-examples', activeDsId] });
    void queryClient.invalidateQueries({ queryKey: ['datasets'] });
  };

  const currentDataset = detailQuery.data;
  const tables: DatasetTableDto[] = currentDataset?.tables || [];
  const tableMap = useMemo(() => {
    const map = new Map<string, DatasetTableDto>();
    tables.forEach((t) => map.set(t.id, t));
    return map;
  }, [tables]);

  const allFields: FieldRow[] = useMemo(
    () =>
      tables.flatMap((t) =>
        t.fields.map((f) => ({
          ...f,
          tableName: t.display_name || t.logical_name,
          tableId: t.id,
        }))
      ),
    [tables]
  );

  const fieldMap = useMemo(() => {
    const map = new Map<string, FieldRow>();
    allFields.forEach((f) => map.set(f.id, f));
    return map;
  }, [allFields]);

  // Mutations
  const fieldPatchMutation = useMutation({
    mutationFn: ({
      fieldId,
      payload,
    }: {
      fieldId: string;
      payload: Partial<{
        display_name: string;
        business_description: string;
        is_query_allowed: boolean;
        status: SemanticStatusDto;
      }>;
    }) => updateDatasetField(activeDsId, fieldId, payload),
    onSuccess: () => {
      message.success('字段语义/权限已更新');
      setEditingField(null);
      invalidateAllSemantics();
    },
    onError: (err) => message.error(err instanceof ApiError ? err.message : '更新字段失败'),
  });

  const batchConfirmMutation = useMutation({
    mutationFn: (fieldIds: string[]) => batchConfirmFields(activeDsId, fieldIds),
    onSuccess: (res) => {
      message.success(
        `已批量确认 ${res.confirmed_count} 个低风险字段` +
          (res.skipped_sensitive_ids.length > 0
            ? `（已自动跳过 ${res.skipped_sensitive_ids.length} 个敏感字段）`
            : '')
      );
      setSelectedFieldKeys([]);
      invalidateAllSemantics();
    },
    onError: (err) => message.error(err instanceof ApiError ? err.message : '批量确认失败'),
  });

  const termMutation = useMutation({
    mutationFn: async (action:
      | { type: 'create'; payload: { name: string; aliases: string[]; description: string; status: SemanticStatusDto } }
      | { type: 'patch'; id: string; status: SemanticStatusDto }
      | { type: 'delete'; id: string }) => {
      if (action.type === 'create') return createTerm(activeDsId, action.payload);
      if (action.type === 'patch') return updateTerm(activeDsId, action.id, { status: action.status });
      return deleteTerm(activeDsId, action.id);
    },
    onSuccess: (_data, vars) => {
      if (vars.type === 'create') {
        setTermDrawerOpen(false);
        termForm.resetFields();
        message.success('业务术语已保存');
      } else {
        message.success('术语状态已更新');
      }
      invalidateAllSemantics();
    },
    onError: (err) => message.error(err instanceof ApiError ? err.message : '术语操作失败'),
  });

  const metricMutation = useMutation({
    mutationFn: async (action:
      | { type: 'create'; payload: Record<string, unknown> }
      | { type: 'patch'; id: string; status: SemanticStatusDto }
      | { type: 'delete'; id: string }) => {
      if (action.type === 'create') return createMetric(activeDsId, action.payload);
      if (action.type === 'patch') return updateMetric(activeDsId, action.id, { status: action.status });
      return deleteMetric(activeDsId, action.id);
    },
    onSuccess: (_data, vars) => {
      if (vars.type === 'create') {
        setMetricDrawerOpen(false);
        metricForm.resetFields();
        message.success('指标草稿已保存（启用后才参与正式问数）');
      } else {
        message.success('指标状态已更新');
      }
      invalidateAllSemantics();
    },
    onError: (err) => message.error(err instanceof ApiError ? err.message : '指标操作失败'),
  });

  const relationMutation = useMutation({
    mutationFn: async (action:
      | { type: 'create'; payload: Record<string, unknown> }
      | { type: 'patch'; id: string; status: SemanticStatusDto }
      | { type: 'delete'; id: string }) => {
      if (action.type === 'create') return createRelation(activeDsId, action.payload);
      if (action.type === 'patch') return updateRelation(activeDsId, action.id, { status: action.status });
      return deleteRelation(activeDsId, action.id);
    },
    onSuccess: (_data, vars) => {
      if (vars.type === 'create') {
        setRelationDrawerOpen(false);
        relationForm.resetFields();
        message.success('表关系草稿已创建（确认启用后才允许 JOIN）');
      } else {
        message.success('表关系已更新');
      }
      invalidateAllSemantics();
    },
    onError: (err) => message.error(err instanceof ApiError ? err.message : '关系操作失败'),
  });

  const exampleMutation = useMutation({
    mutationFn: async (action:
      | { type: 'create'; payload: Record<string, unknown> }
      | { type: 'patch'; id: string; payload: Record<string, unknown> }
      | { type: 'delete'; id: string }) => {
      if (action.type === 'create') return createSqlExample(activeDsId, action.payload);
      if (action.type === 'patch') return updateSqlExample(activeDsId, action.id, action.payload);
      return deleteSqlExample(activeDsId, action.id);
    },
    onSuccess: (_data, vars) => {
      if (vars.type === 'create') {
        setExampleDrawerOpen(false);
        exampleForm.resetFields();
        message.success('SQL 示例已创建（默认草稿状态，人工确认后才会入库检索）');
      } else {
        message.success('SQL 示例已更新');
      }
      invalidateAllSemantics();
    },
    onError: (err) => message.error(err instanceof ApiError ? err.message : 'SQL 示例操作失败'),
  });

  const dsTerms = termsQuery.data?.items || [];
  const dsMetrics = metricsQuery.data?.items || [];
  const dsRelations = relationsQuery.data?.items || [];
  const dsExamples = examplesQuery.data?.items || [];

  const metricTableFields = (metricTableId ? tableMap.get(metricTableId)?.fields : undefined) || [];
  const leftTableFields = (leftTableId ? tableMap.get(leftTableId)?.fields : undefined) || [];
  const rightTableFields = (rightTableId ? tableMap.get(rightTableId)?.fields : undefined) || [];

  if (!datasetsQuery.isLoading && datasets.length === 0) {
    return (
      <Card>
        <Empty description="暂无数据集，请先接入数据集后再管理语义层" />
      </Card>
    );
  }

  return (
    <Space direction="vertical" size="middle" style={{ width: '100%' }}>
      <Card size="small">
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 12 }}>
          <Space wrap>
            <Text strong>当前管理数据集：</Text>
            <Select
              style={{ width: 320 }}
              loading={datasetsQuery.isLoading}
              value={activeDsId || undefined}
              onChange={(v) => {
                setDatasetId(v);
                setSelectedFieldKeys([]);
                setSearchParams({ datasetId: v });
              }}
              options={datasets.map((d) => ({
                value: d.id,
                label: `${d.name} (${d.source_type})`,
              }))}
            />
            {currentDataset && (
              <>
                <Tag color="blue">Schema rev.{currentDataset.schema_revision}</Tag>
                <Tag color="geekblue">语义 sem.{currentDataset.semantic_revision}</Tag>
              </>
            )}
          </Space>
          <Text type="secondary" style={{ fontSize: 12 }}>
            渐进式语义原则：所有 AI 推荐与草稿必须经人工审核启用后方可用于问数；禁止问数字段绝不进入 SQL。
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
                      <Card hoverable onClick={() => setActiveTab('fields')}>
                        <Statistic
                          title="已启用字段 / 总字段"
                          value={allFields.filter((f) => f.status === 'ACTIVE').length}
                          suffix={`/ ${allFields.length}`}
                        />
                      </Card>
                    </Col>
                    <Col xs={12} md={6}>
                      <Card hoverable onClick={() => setActiveTab('metrics')}>
                        <Statistic
                          title="已启用指标 / 全部"
                          value={dsMetrics.filter((m) => m.status === 'ACTIVE').length}
                          suffix={`/ ${dsMetrics.length}`}
                        />
                      </Card>
                    </Col>
                    <Col xs={12} md={6}>
                      <Card hoverable onClick={() => setActiveTab('relations')}>
                        <Statistic
                          title="已确认表关系"
                          value={dsRelations.filter((r) => r.status === 'ACTIVE').length}
                          suffix={`/ ${dsRelations.length}`}
                        />
                      </Card>
                    </Col>
                    <Col xs={12} md={6}>
                      <Card hoverable onClick={() => setActiveTab('examples')}>
                        <Statistic
                          title="人工确认 SQL 示例"
                          value={
                            dsExamples.filter((e) => e.human_confirmed && e.status === 'ACTIVE').length
                          }
                          suffix={`/ ${dsExamples.length}`}
                        />
                      </Card>
                    </Col>
                  </Row>

                  <Alert
                    type="info"
                    showIcon
                    icon={<SafetyCertificateOutlined />}
                    message="语义治理与安全门禁"
                    description={
                      overviewQuery.data
                        ? `当前结构版本 rev.${overviewQuery.data.schema_revision ?? currentDataset?.schema_revision ?? 1} · 已禁止问数字段数：${allFields.filter((f) => !f.is_query_allowed).length} · 未启用的草稿指标、表关系及未人工确认的 SQL 示例不会参与检索和 SQL 生成。`
                        : '正在统计语义概览...'
                    }
                  />
                </Space>
              ),
            },
            {
              key: 'fields',
              label: `字段与隐私权限 (${allFields.length})`,
              children: (
                <Space direction="vertical" size="middle" style={{ width: '100%' }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', flexWrap: 'wrap', gap: 10 }}>
                    <Button
                      type="primary"
                      icon={<CheckOutlined />}
                      disabled={selectedFieldKeys.length === 0}
                      loading={batchConfirmMutation.isPending}
                      onClick={() => batchConfirmMutation.mutate(selectedFieldKeys.map(String))}
                    >
                      批量确认低风险字段 ({selectedFieldKeys.length})
                    </Button>
                    <Text type="secondary" style={{ fontSize: 12 }}>
                      带有风险标记的敏感字段将自动跳过，需逐个手动审批开启。
                    </Text>
                  </div>

                  <Table<FieldRow>
                    rowKey="id"
                    size="small"
                    pagination={false}
                    loading={detailQuery.isLoading}
                    rowSelection={{
                      selectedRowKeys: selectedFieldKeys,
                      onChange: setSelectedFieldKeys,
                    }}
                    dataSource={allFields}
                    columns={[
                      { title: '所属表', dataIndex: 'tableName', width: 130 },
                      {
                        title: '物理列名',
                        dataIndex: 'physical_name',
                        render: (v: string) => <Text code>{v}</Text>,
                      },
                      { title: '展示名', dataIndex: 'display_name' },
                      {
                        title: '业务口径',
                        dataIndex: 'business_description',
                        render: (v: string) => v || '—',
                      },
                      {
                        title: '类型',
                        dataIndex: 'data_type',
                        render: (v: string) => <Tag>{v}</Tag>,
                      },
                      {
                        title: '允许问数',
                        dataIndex: 'is_query_allowed',
                        width: 150,
                        render: (allowed: boolean, rec) => (
                          <Space>
                            <Switch
                              size="small"
                              checked={allowed}
                              onChange={(checked) =>
                                fieldPatchMutation.mutate({
                                  fieldId: rec.id,
                                  payload: { is_query_allowed: checked },
                                })
                              }
                            />
                            {!allowed && (
                              <Tag color="error">
                                {rec.sensitive_risk_reason || '已禁止'}
                              </Tag>
                            )}
                          </Space>
                        ),
                      },
                      {
                        title: '状态',
                        dataIndex: 'status',
                        width: 110,
                        render: (s: string) => <SemanticStatusTag status={s} />,
                      },
                      {
                        title: '操作',
                        width: 150,
                        render: (_, rec) => (
                          <Space>
                            <Button
                              size="small"
                              icon={<EditOutlined />}
                              onClick={() => {
                                setEditingField(rec);
                                fieldForm.setFieldsValue({
                                  display_name: rec.display_name,
                                  business_description: rec.business_description,
                                  status: rec.status,
                                });
                              }}
                            >
                              编辑
                            </Button>
                            {rec.status !== 'ACTIVE' && (
                              <Button
                                size="small"
                                type="link"
                                onClick={() =>
                                  fieldPatchMutation.mutate({
                                    fieldId: rec.id,
                                    payload: { status: 'ACTIVE' },
                                  })
                                }
                              >
                                确认
                              </Button>
                            )}
                          </Space>
                        ),
                      },
                    ]}
                  />
                </Space>
              ),
            },
            {
              key: 'terms',
              label: `业务术语 (${dsTerms.length})`,
              children: (
                <Space direction="vertical" size="middle" style={{ width: '100%' }}>
                  <Button type="primary" icon={<PlusOutlined />} onClick={() => setTermDrawerOpen(true)}>
                    新建业务术语
                  </Button>
                  <Table<SemanticTermDto>
                    rowKey="id"
                    size="small"
                    pagination={false}
                    loading={termsQuery.isLoading}
                    dataSource={dsTerms}
                    columns={[
                      { title: '术语名称', dataIndex: 'name', render: (v: string) => <Text strong>{v}</Text> },
                      {
                        title: '同义词',
                        dataIndex: 'aliases',
                        render: (arr: string[]) => (arr || []).map((a) => <Tag key={a}>{a}</Tag>),
                      },
                      { title: '解释说明', dataIndex: 'description' },
                      { title: '状态', dataIndex: 'status', render: (s: string) => <SemanticStatusTag status={s} /> },
                      {
                        title: '审核操作',
                        width: 190,
                        render: (_, rec) => (
                          <Space>
                            {rec.status !== 'ACTIVE' ? (
                              <Button
                                size="small"
                                type="primary"
                                ghost
                                onClick={() => termMutation.mutate({ type: 'patch', id: rec.id, status: 'ACTIVE' })}
                              >
                                确认启用
                              </Button>
                            ) : (
                              <Button
                                size="small"
                                onClick={() => termMutation.mutate({ type: 'patch', id: rec.id, status: 'DISABLED' })}
                              >
                                停用
                              </Button>
                            )}
                            <Popconfirm
                              title="删除该术语？"
                              onConfirm={() => termMutation.mutate({ type: 'delete', id: rec.id })}
                            >
                              <Button size="small" danger icon={<DeleteOutlined />} />
                            </Popconfirm>
                          </Space>
                        ),
                      },
                    ]}
                  />
                </Space>
              ),
            },
            {
              key: 'metrics',
              label: `标准指标 (${dsMetrics.length})`,
              children: (
                <Space direction="vertical" size="middle" style={{ width: '100%' }}>
                  <Button
                    type="primary"
                    icon={<PlusOutlined />}
                    onClick={() => {
                      if (tables[0]) {
                        metricForm.setFieldsValue({ table_id: tables[0].id, aggregation: 'SUM' });
                      }
                      setMetricDrawerOpen(true);
                    }}
                  >
                    新建指标（结构化定义）
                  </Button>
                  <Table<SemanticMetricDto>
                    rowKey="id"
                    size="small"
                    pagination={false}
                    loading={metricsQuery.isLoading}
                    dataSource={dsMetrics}
                    columns={[
                      { title: '指标名称', dataIndex: 'name', render: (v: string) => <Text strong>{v}</Text> },
                      {
                        title: '聚合定义',
                        render: (_, r) => {
                          const tName = tableMap.get(r.table_id)?.display_name || r.table_id;
                          const fName = r.field_id ? fieldMap.get(r.field_id)?.physical_name || r.field_id : '*';
                          return <Text code>{`${r.aggregation}(${tName}.${fName})`}</Text>;
                        },
                      },
                      {
                        title: '默认时间字段',
                        dataIndex: 'default_time_field_id',
                        render: (fid: string | null) =>
                          fid ? fieldMap.get(fid)?.display_name || fid : '—',
                      },
                      {
                        title: '口径说明',
                        dataIndex: 'description',
                        render: (v: string, rec) => (
                          <div>
                            <div>{v || '—'}</div>
                            {rec.affected_reason && (
                              <Text type="warning" style={{ fontSize: 12 }}>
                                变更提示：{rec.affected_reason}
                              </Text>
                            )}
                          </div>
                        ),
                      },
                      { title: '状态', dataIndex: 'status', render: (s: string) => <SemanticStatusTag status={s} /> },
                      {
                        title: '审核操作',
                        width: 190,
                        render: (_, rec) => (
                          <Space>
                            {rec.status !== 'ACTIVE' ? (
                              <Button
                                size="small"
                                type="primary"
                                ghost
                                onClick={() => metricMutation.mutate({ type: 'patch', id: rec.id, status: 'ACTIVE' })}
                              >
                                确认启用
                              </Button>
                            ) : (
                              <Button
                                size="small"
                                onClick={() => metricMutation.mutate({ type: 'patch', id: rec.id, status: 'DISABLED' })}
                              >
                                停用
                              </Button>
                            )}
                            <Popconfirm
                              title="删除该指标？"
                              onConfirm={() => metricMutation.mutate({ type: 'delete', id: rec.id })}
                            >
                              <Button size="small" danger icon={<DeleteOutlined />} />
                            </Popconfirm>
                          </Space>
                        ),
                      },
                    ]}
                  />
                </Space>
              ),
            },
            {
              key: 'relations',
              label: `表关系 (${dsRelations.length})`,
              children: (
                <Space direction="vertical" size="middle" style={{ width: '100%' }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', flexWrap: 'wrap', gap: 10 }}>
                    <Button
                      type="primary"
                      icon={<PlusOutlined />}
                      disabled={tables.length < 2}
                      onClick={() => {
                        if (tables.length >= 2) {
                          relationForm.setFieldsValue({
                            left_table_id: tables[0].id,
                            right_table_id: tables[1].id,
                            cardinality: 'N:1',
                          });
                        }
                        setRelationDrawerOpen(true);
                      }}
                    >
                      新建表关联关系
                    </Button>
                    {tables.length < 2 && (
                      <Text type="secondary" style={{ fontSize: 12 }}>
                        当前数据集仅包含 1 张表，多表数据集支持定义跨表 JOIN 关系。
                      </Text>
                    )}
                  </div>

                  <Table<TableRelationDto>
                    rowKey="id"
                    size="small"
                    pagination={false}
                    loading={relationsQuery.isLoading}
                    dataSource={dsRelations}
                    columns={[
                      {
                        title: '左表 → 右表',
                        render: (_, r) => (
                          <Text strong>
                            {`${tableMap.get(r.left_table_id)?.display_name || r.left_table_id} → ${
                              tableMap.get(r.right_table_id)?.display_name || r.right_table_id
                            }`}
                          </Text>
                        ),
                      },
                      {
                        title: '关联键',
                        render: (_, r) =>
                          (r.join_keys || []).map((k, idx) => (
                            <Tag key={idx} color="blue">
                              {`${fieldMap.get(k.left_field_id)?.physical_name || k.left_field_id} = ${
                                fieldMap.get(k.right_field_id)?.physical_name || k.right_field_id
                              }`}
                            </Tag>
                          )),
                      },
                      { title: '基数', dataIndex: 'cardinality', render: (c: string) => <Tag>{c}</Tag> },
                      {
                        title: '风险提示',
                        dataIndex: 'risk_warning',
                        render: (w: string | null) => (w ? <Tag color="orange">{w}</Tag> : '—'),
                      },
                      { title: '状态', dataIndex: 'status', render: (s: string) => <SemanticStatusTag status={s} /> },
                      {
                        title: '操作',
                        width: 190,
                        render: (_, rec) => (
                          <Space>
                            {rec.status !== 'ACTIVE' ? (
                              <Button
                                size="small"
                                type="primary"
                                ghost
                                onClick={() => relationMutation.mutate({ type: 'patch', id: rec.id, status: 'ACTIVE' })}
                              >
                                确认允许 JOIN
                              </Button>
                            ) : (
                              <Button
                                size="small"
                                onClick={() => relationMutation.mutate({ type: 'patch', id: rec.id, status: 'DISABLED' })}
                              >
                                停用
                              </Button>
                            )}
                            <Popconfirm
                              title="删除该表关系？"
                              onConfirm={() => relationMutation.mutate({ type: 'delete', id: rec.id })}
                            >
                              <Button size="small" danger icon={<DeleteOutlined />} />
                            </Popconfirm>
                          </Space>
                        ),
                      },
                    ]}
                  />
                </Space>
              ),
            },
            {
              key: 'examples',
              label: `SQL 示例 (${dsExamples.length})`,
              children: (
                <Space direction="vertical" size="middle" style={{ width: '100%' }}>
                  <Alert
                    type="info"
                    showIcon
                    message="精选 SQL 示例人工审核门控"
                    description="仅当经人工确认入库且状态为“已启用”时，SQL 示例才会被查询阶段检索参考。任何新创建或来自纠错反馈的案例必须人工点击“确认入库”。"
                  />
                  <Button
                    type="primary"
                    icon={<PlusOutlined />}
                    onClick={() => {
                      exampleForm.setFieldsValue({
                        dialect: currentDataset?.source_type === 'MYSQL' ? 'mysql' : 'postgresql',
                      });
                      setExampleDrawerOpen(true);
                    }}
                  >
                    新建 SQL 示例草稿
                  </Button>
                  <Table<SqlExampleDto>
                    rowKey="id"
                    size="small"
                    pagination={false}
                    loading={examplesQuery.isLoading}
                    dataSource={dsExamples}
                    columns={[
                      { title: '自然语言问题', dataIndex: 'question' },
                      {
                        title: '标准 SQL',
                        dataIndex: 'sql_text',
                        render: (v: string) => (
                          <Text code style={{ fontSize: 12 }}>
                            {v}
                          </Text>
                        ),
                      },
                      { title: '方言', dataIndex: 'dialect', width: 100 },
                      {
                        title: '人工确认门控',
                        dataIndex: 'human_confirmed',
                        width: 140,
                        render: (v: boolean, rec) =>
                          v && rec.status === 'ACTIVE' ? (
                            <Tag color="success">已确认（可检索）</Tag>
                          ) : (
                            <Tag color="gold">未确认（不参与检索）</Tag>
                          ),
                      },
                      {
                        title: '操作',
                        width: 210,
                        render: (_, rec) => (
                          <Space>
                            {!rec.human_confirmed || rec.status !== 'ACTIVE' ? (
                              <Button
                                size="small"
                                type="primary"
                                ghost
                                onClick={() =>
                                  exampleMutation.mutate({
                                    type: 'patch',
                                    id: rec.id,
                                    payload: { human_confirmed: true, status: 'ACTIVE' },
                                  })
                                }
                              >
                                人工确认入库
                              </Button>
                            ) : (
                              <Button
                                size="small"
                                onClick={() =>
                                  exampleMutation.mutate({
                                    type: 'patch',
                                    id: rec.id,
                                    payload: { status: 'DISABLED' },
                                  })
                                }
                              >
                                停用
                              </Button>
                            )}
                            <Popconfirm
                              title="删除该 SQL 示例？"
                              onConfirm={() => exampleMutation.mutate({ type: 'delete', id: rec.id })}
                            >
                              <Button size="small" danger icon={<DeleteOutlined />} />
                            </Popconfirm>
                          </Space>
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

      {/* Edit Field Modal */}
      <Modal
        title={`编辑字段：${editingField?.physical_name || ''}`}
        open={Boolean(editingField)}
        confirmLoading={fieldPatchMutation.isPending}
        onOk={async () => {
          if (!editingField) return;
          const vals = await fieldForm.validateFields();
          fieldPatchMutation.mutate({ fieldId: editingField.id, payload: vals });
        }}
        onCancel={() => setEditingField(null)}
        okText="保存"
        cancelText="取消"
      >
        <Form form={fieldForm} layout="vertical">
          <Form.Item name="display_name" label="展示名称" rules={[{ required: true }]}>
            <Input />
          </Form.Item>
          <Form.Item name="business_description" label="业务口径说明">
            <Input.TextArea rows={3} />
          </Form.Item>
          <Form.Item name="status" label="审核状态">
            <Select
              options={[
                { label: '草稿待审核', value: 'DRAFT' },
                { label: '已启用', value: 'ACTIVE' },
                { label: '需修复', value: 'NEEDS_REVALIDATION' },
                { label: '已停用', value: 'DISABLED' },
              ]}
            />
          </Form.Item>
        </Form>
      </Modal>

      {/* Term Drawer */}
      <Drawer
        title="新建业务术语"
        width={440}
        open={termDrawerOpen}
        onClose={() => setTermDrawerOpen(false)}
      >
        <Form form={termForm} layout="vertical">
          <Form.Item name="name" label="术语名称" rules={[{ required: true }]}>
            <Input placeholder="例如：高价值用户 / 有效订单" />
          </Form.Item>
          <Form.Item name="aliases" label="同义词（逗号分隔）">
            <Input placeholder="例如：优质客群, 核心客户" />
          </Form.Item>
          <Form.Item name="description" label="口径解释">
            <Input.TextArea rows={3} />
          </Form.Item>
          <Button
            type="primary"
            block
            loading={termMutation.isPending}
            onClick={async () => {
              const vals = await termForm.validateFields();
              const aliases = String(vals.aliases || '')
                .split(/[,，]/)
                .map((s) => s.trim())
                .filter(Boolean);
              termMutation.mutate({
                type: 'create',
                payload: {
                  name: vals.name.trim(),
                  aliases,
                  description: vals.description || '',
                  status: 'DRAFT',
                },
              });
            }}
          >
            保存术语草稿
          </Button>
        </Form>
      </Drawer>

      {/* Metric Drawer */}
      <Drawer
        title="新建指标（结构化定义）"
        width={520}
        open={metricDrawerOpen}
        onClose={() => setMetricDrawerOpen(false)}
      >
        <Form form={metricForm} layout="vertical">
          <Form.Item name="name" label="指标名称" rules={[{ required: true }]}>
            <Input placeholder="例如：总充值金额 / 活跃订单数" />
          </Form.Item>
          <Form.Item name="description" label="口径说明">
            <Input.TextArea rows={2} />
          </Form.Item>
          <Form.Item name="table_id" label="所属数据表" rules={[{ required: true }]}>
            <Select
              options={tables.map((t) => ({
                label: t.display_name || t.logical_name,
                value: t.id,
              }))}
            />
          </Form.Item>
          <Form.Item name="aggregation" label="聚合方式" rules={[{ required: true }]}>
            <Select
              options={[
                { label: 'SUM（求和）', value: 'SUM' },
                { label: 'COUNT（计数）', value: 'COUNT' },
                { label: 'COUNT_DISTINCT（去重计数）', value: 'COUNT_DISTINCT' },
                { label: 'AVG（平均值）', value: 'AVG' },
                { label: 'MAX（最大值）', value: 'MAX' },
                { label: 'MIN（最小值）', value: 'MIN' },
              ]}
            />
          </Form.Item>
          <Form.Item name="field_id" label="目标度量字段">
            <Select
              allowClear
              placeholder="COUNT(*) 时可留空"
              options={metricTableFields.map((f) => ({
                label: `${f.display_name || f.physical_name} (${f.physical_name})`,
                value: f.id,
              }))}
            />
          </Form.Item>
          <Form.Item name="default_time_field_id" label="默认时间字段">
            <Select
              allowClear
              placeholder="可选"
              options={metricTableFields.map((f) => ({
                label: `${f.display_name || f.physical_name} (${f.physical_name})`,
                value: f.id,
              }))}
            />
          </Form.Item>
          <Button
            type="primary"
            block
            loading={metricMutation.isPending}
            onClick={async () => {
              const vals = await metricForm.validateFields();
              metricMutation.mutate({
                type: 'create',
                payload: {
                  name: vals.name.trim(),
                  description: vals.description || '',
                  table_id: vals.table_id,
                  aggregation: vals.aggregation,
                  field_id: vals.field_id || null,
                  default_time_field_id: vals.default_time_field_id || null,
                  filters: [],
                  status: 'DRAFT',
                },
              });
            }}
          >
            保存为指标草稿
          </Button>
        </Form>
      </Drawer>

      {/* Relation Drawer */}
      <Drawer
        title="新建表关联关系"
        width={520}
        open={relationDrawerOpen}
        onClose={() => setRelationDrawerOpen(false)}
      >
        <Form form={relationForm} layout="vertical">
          <Form.Item name="left_table_id" label="左表" rules={[{ required: true }]}>
            <Select
              options={tables.map((t) => ({ label: t.display_name || t.logical_name, value: t.id }))}
            />
          </Form.Item>
          <Form.Item name="left_field_id" label="左表关联字段" rules={[{ required: true }]}>
            <Select
              options={leftTableFields.map((f) => ({ label: `${f.display_name} (${f.physical_name})`, value: f.id }))}
            />
          </Form.Item>
          <Form.Item name="right_table_id" label="右表" rules={[{ required: true }]}>
            <Select
              options={tables.map((t) => ({ label: t.display_name || t.logical_name, value: t.id }))}
            />
          </Form.Item>
          <Form.Item name="right_field_id" label="右表关联字段" rules={[{ required: true }]}>
            <Select
              options={rightTableFields.map((f) => ({ label: `${f.display_name} (${f.physical_name})`, value: f.id }))}
            />
          </Form.Item>
          <Form.Item name="cardinality" label="基数" rules={[{ required: true }]}>
            <Select
              options={[
                { label: '1:1', value: '1:1' },
                { label: '1:N', value: '1:N' },
                { label: 'N:1', value: 'N:1' },
                { label: 'N:M (注意发散风险)', value: 'N:M' },
              ]}
            />
          </Form.Item>
          <Form.Item name="risk_warning" label="风险说明（可选）">
            <Input placeholder="例如：多对多聚合需注意避免金额重复累计" />
          </Form.Item>
          <Button
            type="primary"
            block
            loading={relationMutation.isPending}
            onClick={async () => {
              const vals = await relationForm.validateFields();
              relationMutation.mutate({
                type: 'create',
                payload: {
                  left_table_id: vals.left_table_id,
                  right_table_id: vals.right_table_id,
                  join_keys: [
                    { left_field_id: vals.left_field_id, right_field_id: vals.right_field_id },
                  ],
                  cardinality: vals.cardinality,
                  source: 'MANUAL',
                  risk_warning: vals.risk_warning || null,
                  status: 'DRAFT',
                },
              });
            }}
          >
            保存表关系草稿
          </Button>
        </Form>
      </Drawer>

      {/* SQL Example Drawer */}
      <Drawer
        title="新建精选 SQL 示例草稿"
        width={520}
        open={exampleDrawerOpen}
        onClose={() => setExampleDrawerOpen(false)}
      >
        <Form form={exampleForm} layout="vertical">
          <Form.Item name="question" label="自然语言问法" rules={[{ required: true }]}>
            <Input placeholder="例如：按渠道统计最近30天充值金额" />
          </Form.Item>
          <Form.Item name="dialect" label="SQL 方言" rules={[{ required: true }]}>
            <Select
              options={[
                { label: 'PostgreSQL', value: 'postgresql' },
                { label: 'MySQL', value: 'mysql' },
              ]}
            />
          </Form.Item>
          <Form.Item name="sql_text" label="标准只读 SELECT SQL" rules={[{ required: true }]}>
            <Input.TextArea rows={4} placeholder="SELECT ..." />
          </Form.Item>
          <Form.Item name="business_note" label="业务注释">
            <Input.TextArea rows={2} />
          </Form.Item>
          <Button
            type="primary"
            block
            loading={exampleMutation.isPending}
            onClick={async () => {
              const vals = await exampleForm.validateFields();
              exampleMutation.mutate({
                type: 'create',
                payload: {
                  question: vals.question.trim(),
                  sql_text: vals.sql_text.trim(),
                  dialect: vals.dialect,
                  business_note: vals.business_note || '',
                  dependency_field_ids: [],
                  human_confirmed: false,
                  status: 'DRAFT',
                },
              });
            }}
          >
            保存为草稿
          </Button>
        </Form>
      </Drawer>
    </Space>
  );
}
