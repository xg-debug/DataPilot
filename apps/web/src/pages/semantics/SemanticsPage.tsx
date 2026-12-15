import { useEffect, useMemo, useState } from 'react';
import { Link, useLocation, useSearchParams } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Alert,
  Button,
  Card,
  Col,
  Divider,
  Drawer,
  Empty,
  Form,
  Input,
  Modal,
  Popconfirm,
  Row,
  Segmented,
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
  BulbOutlined,
  CheckOutlined,
  DeleteOutlined,
  EditOutlined,
  PlusOutlined,
  SafetyCertificateOutlined,
  SyncOutlined,
} from '@ant-design/icons';
import {
  getDatasetDetail,
  listDatasets,
  type DatasetFieldDto,
  type DatasetTableDto,
} from '../../api/datasets';
import {
  batchConfirmFields,
  confirmSqlExample,
  createMetric,
  createRelation,
  createRule,
  createSqlExample,
  createTerm,
  deleteMetric,
  deleteRelation,
  deleteRule,
  deleteSqlExample,
  deleteTerm,
  draftMetricFormula,
  getSemanticsOverview,
  listMetrics,
  listRelations,
  listRules,
  listSqlExamples,
  listTerms,
  syncSemanticEmbeddings,
  updateDatasetField,
  updateMetric,
  updateRelation,
  updateRule,
  updateSqlExample,
  updateTerm,
  type AttributionDimensionDto,
  type FormulaTypeDto,
  type MetricFactorDto,
  type SemanticMetricDto,
  type SemanticRuleDto,
  type SemanticStatusDto,
  type SemanticTermDto,
  type SqlExampleDto,
  type TableRelationDto,
} from '../../api/semantics';
import { ApiError } from '../../api/client';
import { SemanticStatusTag } from '../../components/StatusTag';

const { Text } = Typography;

type FieldRow = DatasetFieldDto & { tableName: string; tableId: string };

const FORMULA_TYPE_LABELS: Record<FormulaTypeDto, string> = {
  SIMPLE: '标准指标',
  MULTIPLICATIVE: '乘法拆解',
  ADDITIVE: '加法拆解',
  RATIO: '比率拆解',
};

const FILTER_OP_OPTIONS = [
  { label: '等于 (=)', value: 'eq' },
  { label: '不等于 (!=)', value: 'neq' },
  { label: '大于 (>)', value: 'gt' },
  { label: '大于等于 (>=)', value: 'gte' },
  { label: '小于 (<)', value: 'lt' },
  { label: '小于等于 (<=)', value: 'lte' },
  { label: '包含于 (IN)', value: 'in' },
  { label: '不包含于 (NOT IN)', value: 'not_in' },
  { label: '为空 (IS NULL)', value: 'is_null' },
  { label: '非空 (IS NOT NULL)', value: 'is_not_null' },
];

const OP_DISPLAY: Record<string, string> = {
  eq: '=',
  neq: '!=',
  gt: '>',
  gte: '>=',
  lt: '<',
  lte: '<=',
  in: 'IN',
  not_in: 'NOT IN',
  is_null: 'IS NULL',
  is_not_null: 'IS NOT NULL',
};

export function SemanticsPage() {
  const location = useLocation();
  const [searchParams, setSearchParams] = useSearchParams();
  const queryClient = useQueryClient();

  const initialDs =
    searchParams.get('datasetId') ||
    (location.state as { datasetId?: string } | null)?.datasetId ||
    '';

  const [datasetId, setDatasetId] = useState<string>(initialDs);
  const [activeTab, setActiveTab] = useState(searchParams.get('tab') === 'relations' ? 'relations' : 'overview');
  const [selectedFieldKeys, setSelectedFieldKeys] = useState<React.Key[]>([]);
  const [exampleFilter, setExampleFilter] = useState<'ALL' | 'PENDING' | 'ACTIVE'>('ALL');

  // Field edit modal
  const [editingField, setEditingField] = useState<FieldRow | null>(null);
  const [fieldForm] = Form.useForm();

  // Term drawer
  const [termDrawerOpen, setTermDrawerOpen] = useState(false);
  const [termForm] = Form.useForm();

  // Metric drawer (create + edit + decomposition)
  const [metricDrawerOpen, setMetricDrawerOpen] = useState(false);
  const [editingMetric, setEditingMetric] = useState<SemanticMetricDto | null>(null);
  const [metricForm] = Form.useForm();
  const metricTableId = Form.useWatch('table_id', metricForm) as string | undefined;
  const metricFormulaType = (Form.useWatch('formula_type', metricForm) as FormulaTypeDto | undefined) || 'SIMPLE';

  // Relation drawer
  const [relationDrawerOpen, setRelationDrawerOpen] = useState(false);
  const [relationForm] = Form.useForm();
  const leftTableId = Form.useWatch('left_table_id', relationForm) as string | undefined;
  const rightTableId = Form.useWatch('right_table_id', relationForm) as string | undefined;

  // Rule drawer
  const [ruleDrawerOpen, setRuleDrawerOpen] = useState(false);
  const [ruleForm] = Form.useForm();
  const ruleTableId = Form.useWatch('table_id', ruleForm) as string | undefined;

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

  const rulesQuery = useQuery({
    queryKey: ['semantics-rules', activeDsId],
    queryFn: () => listRules(activeDsId),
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
    void queryClient.invalidateQueries({ queryKey: ['semantics-rules', activeDsId] });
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
  const syncEmbeddingsMutation = useMutation({
    mutationFn: () => syncSemanticEmbeddings(activeDsId),
    onSuccess: (res) => {
      message.success(`语义向量索引已同步（共 ${res.indexed_count} 项）`);
    },
    onError: (err) => message.error(err instanceof ApiError ? err.message : '同步语义索引失败'),
  });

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
    mutationFn: async (
      action:
        | { type: 'create'; payload: { name: string; aliases: string[]; description: string; status: SemanticStatusDto } }
        | { type: 'patch'; id: string; status: SemanticStatusDto }
        | { type: 'delete'; id: string }
    ) => {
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

  const draftFormulaMutation = useMutation({
    mutationFn: (payload: { table_id: string; metric_name?: string; total_field_id?: string | null }) =>
      draftMetricFormula(activeDsId, payload),
    onSuccess: (draft) => {
      metricForm.setFieldsValue({
        formula_type: draft.formula_type,
        field_id: draft.field_id,
        factors: draft.decomposition?.factors || [],
        attribution_dimension_ids: (draft.attribution_dimensions || []).map((d) => d.field_id),
      });
      message.success(`已智能草拟「${FORMULA_TYPE_LABELS[draft.formula_type]}」结构，请核对后保存`);
    },
    onError: (err) => message.error(err instanceof ApiError ? err.message : '智能草拟失败'),
  });

  const metricMutation = useMutation({
    mutationFn: async (
      action:
        | { type: 'create'; payload: Record<string, unknown> }
        | { type: 'edit'; id: string; payload: Record<string, unknown> }
        | { type: 'patch'; id: string; status: SemanticStatusDto }
        | { type: 'delete'; id: string }
    ) => {
      if (action.type === 'create') return createMetric(activeDsId, action.payload);
      if (action.type === 'edit') return updateMetric(activeDsId, action.id, action.payload);
      if (action.type === 'patch') return updateMetric(activeDsId, action.id, { status: action.status });
      return deleteMetric(activeDsId, action.id);
    },
    onSuccess: (_data, vars) => {
      if (vars.type === 'create' || vars.type === 'edit') {
        setMetricDrawerOpen(false);
        setEditingMetric(null);
        metricForm.resetFields();
        message.success(vars.type === 'create' ? '指标草稿已保存（启用后参与正式问数）' : '指标配置已更新');
      } else {
        message.success('指标状态已更新');
      }
      invalidateAllSemantics();
    },
    onError: (err) => message.error(err instanceof ApiError ? err.message : '指标操作失败'),
  });

  const relationMutation = useMutation({
    mutationFn: async (
      action:
        | { type: 'create'; payload: Record<string, unknown> }
        | { type: 'patch'; id: string; status: SemanticStatusDto }
        | { type: 'delete'; id: string }
    ) => {
      if (action.type === 'create') return createRelation(activeDsId, action.payload);
      if (action.type === 'patch') return updateRelation(activeDsId, action.id, { status: action.status });
      return deleteRelation(activeDsId, action.id);
    },
    onSuccess: (_data, vars) => {
      if (vars.type === 'create') {
        setRelationDrawerOpen(false);
        relationForm.resetFields();
        message.success('表关系草稿已创建（确认启用后才允许关联查询）');
      } else {
        message.success('表关系已更新');
      }
      invalidateAllSemantics();
    },
    onError: (err) => message.error(err instanceof ApiError ? err.message : '关系操作失败'),
  });

  const ruleMutation = useMutation({
    mutationFn: async (
      action:
        | {
            type: 'create';
            payload: {
              table_id: string;
              name: string;
              description?: string;
              filter_spec: { field_id: string; op: string; value?: unknown }[];
              status?: SemanticStatusDto;
            };
          }
        | { type: 'patch'; id: string; status: SemanticStatusDto }
        | { type: 'delete'; id: string }
    ) => {
      if (action.type === 'create') return createRule(activeDsId, action.payload);
      if (action.type === 'patch') return updateRule(activeDsId, action.id, { status: action.status });
      return deleteRule(activeDsId, action.id);
    },
    onSuccess: (_data, vars) => {
      if (vars.type === 'create') {
        setRuleDrawerOpen(false);
        ruleForm.resetFields();
        message.success('表级规则草稿已创建（确认启用后自动约束问数口径）');
      } else {
        message.success('表级规则已更新');
      }
      invalidateAllSemantics();
    },
    onError: (err) => message.error(err instanceof ApiError ? err.message : '规则操作失败'),
  });

  const exampleMutation = useMutation({
    mutationFn: async (
      action:
        | { type: 'create'; payload: Record<string, unknown> }
        | { type: 'confirm'; id: string }
        | { type: 'patch'; id: string; payload: Record<string, unknown> }
        | { type: 'delete'; id: string }
    ) => {
      if (action.type === 'create') return createSqlExample(activeDsId, action.payload);
      if (action.type === 'confirm') return confirmSqlExample(activeDsId, action.id);
      if (action.type === 'patch') return updateSqlExample(activeDsId, action.id, action.payload);
      return deleteSqlExample(activeDsId, action.id);
    },
    onSuccess: (_data, vars) => {
      if (vars.type === 'create') {
        setExampleDrawerOpen(false);
        exampleForm.resetFields();
        message.success('SQL 示例草稿已创建，人工确认后生效');
      } else if (vars.type === 'confirm') {
        message.success('已审核通过并启用该 SQL 示例');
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
  const dsRules = rulesQuery.data?.items || [];
  const dsExamples = examplesQuery.data?.items || [];

  const filteredExamples = useMemo(() => {
    if (exampleFilter === 'PENDING') {
      return dsExamples.filter((e) => !e.human_confirmed || e.status === 'DRAFT');
    }
    if (exampleFilter === 'ACTIVE') {
      return dsExamples.filter((e) => e.human_confirmed && e.status === 'ACTIVE');
    }
    return dsExamples;
  }, [dsExamples, exampleFilter]);

  const metricTableFields = (metricTableId ? tableMap.get(metricTableId)?.fields : undefined) || [];
  const leftTableFields = (leftTableId ? tableMap.get(leftTableId)?.fields : undefined) || [];
  const rightTableFields = (rightTableId ? tableMap.get(rightTableId)?.fields : undefined) || [];
  const ruleTableFields = (ruleTableId ? tableMap.get(ruleTableId)?.fields : undefined) || [];

  const openMetricDrawer = (metric: SemanticMetricDto | null) => {
    setEditingMetric(metric);
    if (metric) {
      metricForm.setFieldsValue({
        name: metric.name,
        description: metric.description,
        table_id: metric.table_id,
        aggregation: metric.aggregation,
        field_id: metric.field_id || undefined,
        default_time_field_id: metric.default_time_field_id || undefined,
        formula_type: metric.formula_type || 'SIMPLE',
        factors: metric.decomposition?.factors || [],
        attribution_dimension_ids: (metric.attribution_dimensions || []).map((d) => d.field_id),
      });
    } else {
      metricForm.resetFields();
      metricForm.setFieldsValue({
        table_id: tables[0]?.id,
        aggregation: 'SUM',
        formula_type: 'SIMPLE',
        factors: [],
        attribution_dimension_ids: [],
      });
    }
    setMetricDrawerOpen(true);
  };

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
                label: `${d.name} (${d.source_type === 'MYSQL' ? 'MySQL' : d.source_type === 'EXCEL' ? 'Excel' : 'CSV'})`,
              }))}
            />
            {currentDataset && (
              <>
                <Tag color="blue">结构 v{currentDataset.schema_revision}</Tag>
                <Tag color="geekblue">语义 v{currentDataset.semantic_revision}</Tag>
              </>
            )}
          </Space>

          <Space wrap>
            <Button
              size="small"
              icon={<SyncOutlined />}
              loading={syncEmbeddingsMutation.isPending}
              disabled={!activeDsId}
              onClick={() => syncEmbeddingsMutation.mutate()}
            >
              同步语义索引
            </Button>
          </Space>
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
                      <Card hoverable onClick={() => setActiveTab('rules')}>
                        <Statistic
                          title="已启用表级规则"
                          value={dsRules.filter((r) => r.status === 'ACTIVE').length}
                          suffix={`/ ${dsRules.length}`}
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
                        ? `当前结构版本 v${overviewQuery.data.schema_revision ?? currentDataset?.schema_revision ?? 1} · 已禁止问数字段数：${allFields.filter((f) => !f.is_query_allowed).length} · 未启用的草稿指标、表级规则、表关系及未人工确认的 SQL 示例不会参与检索和查询生成。`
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
                    onClick={() => openMetricDrawer(null)}
                  >
                    新建指标（支持拆解配置）
                  </Button>
                  <Table<SemanticMetricDto>
                    rowKey="id"
                    size="small"
                    pagination={false}
                    loading={metricsQuery.isLoading}
                    dataSource={dsMetrics}
                    columns={[
                      {
                        title: '指标名称',
                        dataIndex: 'name',
                        render: (v: string, rec) => (
                          <Space size={6} wrap>
                            <Text strong>{v}</Text>
                            {rec.formula_type && rec.formula_type !== 'SIMPLE' && (
                              <Tag color="blue">{FORMULA_TYPE_LABELS[rec.formula_type]}</Tag>
                            )}
                          </Space>
                        ),
                      },
                      {
                        title: '聚合与拆解',
                        render: (_, r) => {
                          const tName = tableMap.get(r.table_id)?.display_name || r.table_id;
                          const fName = r.field_id ? fieldMap.get(r.field_id)?.physical_name || r.field_id : '*';
                          const factors = r.decomposition?.factors || [];
                          return (
                            <div>
                              <Text code>{`${r.aggregation}(${tName}.${fName})`}</Text>
                              {factors.length > 0 && (
                                <div style={{ fontSize: 12, color: '#4B5563', marginTop: 3 }}>
                                  拆解因子：{factors.map((f) => f.label || f.name).join(' × ')}
                                </div>
                              )}
                            </div>
                          );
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
                        title: '操作',
                        width: 240,
                        render: (_, rec) => (
                          <Space>
                            <Button
                              size="small"
                              icon={<EditOutlined />}
                              onClick={() => openMetricDrawer(rec)}
                            >
                              配置
                            </Button>
                            {rec.status !== 'ACTIVE' ? (
                              <Button
                                size="small"
                                type="primary"
                                ghost
                                onClick={() => metricMutation.mutate({ type: 'patch', id: rec.id, status: 'ACTIVE' })}
                              >
                                启用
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
              key: 'rules',
              label: `表级规则 (${dsRules.length})`,
              children: (
                <Space direction="vertical" size="middle" style={{ width: '100%' }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', flexWrap: 'wrap', gap: 10 }}>
                    <Button
                      type="primary"
                      icon={<PlusOutlined />}
                      disabled={tables.length === 0}
                      onClick={() => {
                        ruleForm.resetFields();
                        if (tables[0]) {
                          const firstField = tables[0].fields[0];
                          ruleForm.setFieldsValue({
                            table_id: tables[0].id,
                            filter_spec: firstField
                              ? [{ field_id: firstField.id, op: 'eq', value: '' }]
                              : [{ op: 'eq', value: '' }],
                          });
                        }
                        setRuleDrawerOpen(true);
                      }}
                    >
                      新建表级规则
                    </Button>
                    <Text type="secondary" style={{ fontSize: 12 }}>
                      已启用的表级规则会在查询涉及该表时自动作为强制口径条件注入。
                    </Text>
                  </div>

                  <Table<SemanticRuleDto>
                    rowKey="id"
                    size="small"
                    pagination={false}
                    loading={rulesQuery.isLoading}
                    dataSource={dsRules}
                    columns={[
                      {
                        title: '所属表',
                        dataIndex: 'table_id',
                        width: 140,
                        render: (tid: string) => tableMap.get(tid)?.display_name || tid,
                      },
                      {
                        title: '规则名称',
                        dataIndex: 'name',
                        render: (v: string) => <Text strong>{v}</Text>,
                      },
                      {
                        title: '强制过滤条件',
                        dataIndex: 'filter_spec',
                        render: (specs: SemanticRuleDto['filter_spec']) => (
                          <Space wrap size={[4, 4]}>
                            {(specs || []).map((cond, idx) => {
                              const fname = fieldMap.get(cond.field_id)?.physical_name || cond.field_id;
                              const opText = OP_DISPLAY[cond.op] || cond.op;
                              const valText =
                                cond.op === 'is_null' || cond.op === 'is_not_null'
                                  ? ''
                                  : ` ${Array.isArray(cond.value) ? cond.value.join(', ') : String(cond.value ?? '')}`;
                              return (
                                <Tag key={idx} color="blue">
                                  {`${fname} ${opText}${valText}`}
                                </Tag>
                              );
                            })}
                          </Space>
                        ),
                      },
                      {
                        title: '说明',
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
                      {
                        title: '状态',
                        dataIndex: 'status',
                        width: 110,
                        render: (s: string) => <SemanticStatusTag status={s} />,
                      },
                      {
                        title: '审核操作',
                        width: 180,
                        render: (_, rec) => (
                          <Space>
                            {rec.status !== 'ACTIVE' ? (
                              <Button
                                size="small"
                                type="primary"
                                ghost
                                onClick={() => ruleMutation.mutate({ type: 'patch', id: rec.id, status: 'ACTIVE' })}
                              >
                                启用
                              </Button>
                            ) : (
                              <Button
                                size="small"
                                onClick={() => ruleMutation.mutate({ type: 'patch', id: rec.id, status: 'DISABLED' })}
                              >
                                停用
                              </Button>
                            )}
                            <Popconfirm
                              title="删除该表级规则？"
                              onConfirm={() => ruleMutation.mutate({ type: 'delete', id: rec.id })}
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
                  {tables.length > 1 && (
                    <Space wrap>
                      <Text type="secondary">
                        {dsRelations.length
                          ? '请核对关联键和一对多方向。跨表问数只使用已启用的关系。'
                          : '请选择两张表并指定关联字段，核对后启用关系即可跨表问数。'}
                      </Text>
                      <Link to={`/datasets/${activeDsId}`}>查看数据集</Link>
                    </Space>
                  )}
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
                        当前数据集仅包含 1 张表，多表数据集支持定义跨表关联关系。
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
                                确认启用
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
                  <div style={{ display: 'flex', justifyContent: 'space-between', flexWrap: 'wrap', gap: 10 }}>
                    <Space wrap>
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
                      <Segmented
                        value={exampleFilter}
                        onChange={(v) => setExampleFilter(v as 'ALL' | 'PENDING' | 'ACTIVE')}
                        options={[
                          { label: `全部 (${dsExamples.length})`, value: 'ALL' },
                          {
                            label: `待审核 (${dsExamples.filter((e) => !e.human_confirmed || e.status === 'DRAFT').length})`,
                            value: 'PENDING',
                          },
                          {
                            label: `已生效 (${dsExamples.filter((e) => e.human_confirmed && e.status === 'ACTIVE').length})`,
                            value: 'ACTIVE',
                          },
                        ]}
                      />
                    </Space>
                    <Text type="secondary" style={{ fontSize: 12 }}>
                      仅人工审核通过并启用的示例参与对话检索参考。
                    </Text>
                  </div>

                  <Table<SqlExampleDto>
                    rowKey="id"
                    size="small"
                    pagination={false}
                    loading={examplesQuery.isLoading}
                    dataSource={filteredExamples}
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
                        title: '审核状态',
                        dataIndex: 'human_confirmed',
                        width: 145,
                        render: (v: boolean, rec) =>
                          v && rec.status === 'ACTIVE' ? (
                            <Tag color="success">已生效（可检索）</Tag>
                          ) : (
                            <Tag color="gold">待审核（未参与检索）</Tag>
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
                                loading={exampleMutation.isPending}
                                onClick={() => exampleMutation.mutate({ type: 'confirm', id: rec.id })}
                              >
                                审核通过并启用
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

      {/* Metric Drawer (Create / Edit + Formula Decomposition) */}
      <Drawer
        title={editingMetric ? `配置指标：${editingMetric.name}` : '新建指标（支持拆解配置）'}
        width={600}
        open={metricDrawerOpen}
        onClose={() => {
          setMetricDrawerOpen(false);
          setEditingMetric(null);
        }}
      >
        <Form form={metricForm} layout="vertical">
          <Row gutter={12}>
            <Col span={14}>
              <Form.Item name="name" label="指标名称" rules={[{ required: true, message: '请输入指标名称' }]}>
                <Input placeholder="例如：GMV / 活跃订单数" />
              </Form.Item>
            </Col>
            <Col span={10}>
              <Form.Item name="formula_type" label="公式类型" initialValue="SIMPLE">
                <Select
                  options={[
                    { label: '标准指标', value: 'SIMPLE' },
                    { label: '乘法拆解', value: 'MULTIPLICATIVE' },
                    { label: '加法拆解', value: 'ADDITIVE' },
                    { label: '比率拆解', value: 'RATIO' },
                  ]}
                />
              </Form.Item>
            </Col>
          </Row>

          <Form.Item name="description" label="口径说明">
            <Input.TextArea rows={2} />
          </Form.Item>

          <Row gutter={12}>
            <Col span={12}>
              <Form.Item name="table_id" label="所属数据表" rules={[{ required: true }]}>
                <Select
                  options={tables.map((t) => ({
                    label: t.display_name || t.logical_name,
                    value: t.id,
                  }))}
                />
              </Form.Item>
            </Col>
            <Col span={12}>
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
            </Col>
          </Row>

          <Row gutter={12}>
            <Col span={12}>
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
            </Col>
            <Col span={12}>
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
            </Col>
          </Row>

          <div style={{ marginBottom: 14 }}>
            <Button
              size="small"
              icon={<BulbOutlined />}
              disabled={!metricTableId}
              loading={draftFormulaMutation.isPending}
              onClick={() => {
                if (!metricTableId) return;
                draftFormulaMutation.mutate({
                  table_id: metricTableId,
                  metric_name: (metricForm.getFieldValue('name') as string | undefined) || '',
                  total_field_id: (metricForm.getFieldValue('field_id') as string | undefined) || null,
                });
              }}
            >
              智能草拟拆解公式
            </Button>
          </div>

          {metricFormulaType !== 'SIMPLE' && (
            <>
              <Divider style={{ margin: '12px 0' }} />
              <Form.Item
                name="attribution_dimension_ids"
                label="归因下钻维度"
                extra="用于波动归因诊断逐层下钻定位驱动因子"
              >
                <Select
                  mode="multiple"
                  placeholder="选择可下钻分析的维度字段"
                  options={metricTableFields.map((f) => ({
                    label: `${f.display_name || f.physical_name} (${f.physical_name})`,
                    value: f.id,
                  }))}
                />
              </Form.Item>

              {(metricFormulaType === 'MULTIPLICATIVE' || metricFormulaType === 'RATIO') && (
                <div>
                  <Text strong style={{ display: 'block', marginBottom: 8, fontSize: 13 }}>
                    拆解因子构成
                  </Text>
                  <Form.List name="factors">
                    {(fields, { add, remove }) => (
                      <Space direction="vertical" size={8} style={{ width: '100%', marginBottom: 12 }}>
                        {fields.map((field) => (
                          <Card
                            key={field.key}
                            size="small"
                            styles={{ body: { padding: 10, background: '#F9FAFB' } }}
                          >
                            <Row gutter={8} align="middle">
                              <Col span={6}>
                                <Form.Item
                                  {...field}
                                  name={[field.name, 'name']}
                                  label="编码"
                                  rules={[{ required: true }]}
                                  style={{ marginBottom: 6 }}
                                >
                                  <Input size="small" placeholder="如 UV / AOV" />
                                </Form.Item>
                              </Col>
                              <Col span={7}>
                                <Form.Item
                                  {...field}
                                  name={[field.name, 'label']}
                                  label="名称"
                                  rules={[{ required: true }]}
                                  style={{ marginBottom: 6 }}
                                >
                                  <Input size="small" placeholder="如 客单价" />
                                </Form.Item>
                              </Col>
                              <Col span={7}>
                                <Form.Item
                                  {...field}
                                  name={[field.name, 'kind']}
                                  label="因子类型"
                                  initialValue="column"
                                  style={{ marginBottom: 6 }}
                                >
                                  <Select
                                    size="small"
                                    options={[
                                      { label: '单列指标', value: 'column' },
                                      { label: '分子/分母比率', value: 'ratio' },
                                    ]}
                                  />
                                </Form.Item>
                              </Col>
                              <Col span={4} style={{ textAlign: 'right', paddingTop: 18 }}>
                                <Button
                                  size="small"
                                  danger
                                  type="text"
                                  icon={<DeleteOutlined />}
                                  onClick={() => remove(field.name)}
                                />
                              </Col>
                            </Row>

                            <Form.Item noStyle shouldUpdate>
                              {() => {
                                const kind = metricForm.getFieldValue(['factors', field.name, 'kind']) || 'column';
                                if (kind === 'ratio') {
                                  return (
                                    <Row gutter={8}>
                                      <Col span={12}>
                                        <Form.Item
                                          {...field}
                                          name={[field.name, 'numerator_field_id']}
                                          label="分子字段"
                                          rules={[{ required: true }]}
                                          style={{ marginBottom: 0 }}
                                        >
                                          <Select
                                            size="small"
                                            options={metricTableFields.map((f) => ({
                                              label: f.display_name || f.physical_name,
                                              value: f.id,
                                            }))}
                                          />
                                        </Form.Item>
                                      </Col>
                                      <Col span={12}>
                                        <Form.Item
                                          {...field}
                                          name={[field.name, 'denominator_field_id']}
                                          label="分母字段"
                                          rules={[{ required: true }]}
                                          style={{ marginBottom: 0 }}
                                        >
                                          <Select
                                            size="small"
                                            options={metricTableFields.map((f) => ({
                                              label: f.display_name || f.physical_name,
                                              value: f.id,
                                            }))}
                                          />
                                        </Form.Item>
                                      </Col>
                                    </Row>
                                  );
                                }
                                return (
                                  <Form.Item
                                    {...field}
                                    name={[field.name, 'column_field_id']}
                                    label="对应字段"
                                    rules={[{ required: true }]}
                                    style={{ marginBottom: 0 }}
                                  >
                                    <Select
                                      size="small"
                                      options={metricTableFields.map((f) => ({
                                        label: f.display_name || f.physical_name,
                                        value: f.id,
                                      }))}
                                    />
                                  </Form.Item>
                                );
                              }}
                            </Form.Item>
                          </Card>
                        ))}
                        <Button
                          size="small"
                          type="dashed"
                          block
                          icon={<PlusOutlined />}
                          onClick={() => add({ name: '', label: '', kind: 'column' })}
                        >
                          添加拆解因子
                        </Button>
                      </Space>
                    )}
                  </Form.List>
                </div>
              )}
            </>
          )}

          <Button
            type="primary"
            block
            loading={metricMutation.isPending}
            onClick={async () => {
              const vals = await metricForm.validateFields();
              const fType = (vals.formula_type || 'SIMPLE') as FormulaTypeDto;
              const dimIds = (vals.attribution_dimension_ids || []) as string[];
              const attributionDimensions: AttributionDimensionDto[] = dimIds.map((fid) => {
                const fld = fieldMap.get(fid);
                return {
                  field_id: fid,
                  label: fld?.display_name || fld?.physical_name || fid,
                  perspective: 'business',
                };
              });

              let decompositionPayload: { total_field_id: string; factors: MetricFactorDto[] } | null = null;
              if (fType !== 'SIMPLE') {
                if (!vals.field_id) {
                  message.warning('配置拆解公式时需选择目标度量字段');
                  return;
                }
                const factors: MetricFactorDto[] = ((vals.factors || []) as MetricFactorDto[]).map((fac) =>
                  fac.kind === 'ratio'
                    ? {
                        name: fac.name.trim(),
                        label: fac.label.trim(),
                        kind: 'ratio',
                        numerator_field_id: fac.numerator_field_id,
                        denominator_field_id: fac.denominator_field_id,
                      }
                    : {
                        name: fac.name.trim(),
                        label: fac.label.trim(),
                        kind: 'column',
                        column_field_id: fac.column_field_id,
                      }
                );
                decompositionPayload = {
                  total_field_id: vals.field_id,
                  factors,
                };
              }

              const basePayload: Record<string, unknown> = {
                name: vals.name.trim(),
                description: vals.description || '',
                table_id: vals.table_id,
                aggregation: vals.aggregation,
                field_id: vals.field_id || null,
                default_time_field_id: vals.default_time_field_id || null,
                formula_type: fType,
                decomposition: decompositionPayload,
                attribution_dimensions: attributionDimensions,
              };

              if (editingMetric) {
                metricMutation.mutate({
                  type: 'edit',
                  id: editingMetric.id,
                  payload: basePayload,
                });
              } else {
                metricMutation.mutate({
                  type: 'create',
                  payload: {
                    ...basePayload,
                    filters: [],
                    status: 'DRAFT',
                  },
                });
              }
            }}
          >
            {editingMetric ? '保存指标修改' : '保存为指标草稿'}
          </Button>
        </Form>
      </Drawer>

      {/* Rule Drawer */}
      <Drawer
        title="新建表级规则"
        width={540}
        open={ruleDrawerOpen}
        onClose={() => setRuleDrawerOpen(false)}
      >
        <Form form={ruleForm} layout="vertical">
          <Form.Item name="table_id" label="所属数据表" rules={[{ required: true }]}>
            <Select
              options={tables.map((t) => ({
                label: t.display_name || t.logical_name,
                value: t.id,
              }))}
            />
          </Form.Item>
          <Form.Item name="name" label="规则名称" rules={[{ required: true }]}>
            <Input placeholder="例如：仅统计已完成订单" />
          </Form.Item>
          <Form.Item name="description" label="规则说明">
            <Input.TextArea rows={2} placeholder="可选：解释该规则的业务口径" />
          </Form.Item>

          <Text strong style={{ display: 'block', marginBottom: 8, fontSize: 13 }}>
            强制过滤条件
          </Text>
          <Form.List name="filter_spec">
            {(fields, { add, remove }) => (
              <Space direction="vertical" size={8} style={{ width: '100%', marginBottom: 16 }}>
                {fields.map((field) => (
                  <Row key={field.key} gutter={8} align="middle">
                    <Col span={8}>
                      <Form.Item
                        {...field}
                        name={[field.name, 'field_id']}
                        rules={[{ required: true, message: '选字段' }]}
                        style={{ marginBottom: 0 }}
                      >
                        <Select
                          size="small"
                          placeholder="字段"
                          options={ruleTableFields.map((f) => ({
                            label: `${f.display_name} (${f.physical_name})`,
                            value: f.id,
                          }))}
                        />
                      </Form.Item>
                    </Col>
                    <Col span={7}>
                      <Form.Item
                        {...field}
                        name={[field.name, 'op']}
                        rules={[{ required: true }]}
                        style={{ marginBottom: 0 }}
                      >
                        <Select size="small" options={FILTER_OP_OPTIONS} />
                      </Form.Item>
                    </Col>
                    <Col span={7}>
                      <Form.Item noStyle shouldUpdate>
                        {() => {
                          const op = ruleForm.getFieldValue(['filter_spec', field.name, 'op']);
                          const needsVal = op !== 'is_null' && op !== 'is_not_null';
                          return (
                            <Form.Item
                              {...field}
                              name={[field.name, 'value']}
                              rules={needsVal ? [{ required: true, message: '填值' }] : []}
                              style={{ marginBottom: 0 }}
                            >
                              <Input
                                size="small"
                                disabled={!needsVal}
                                placeholder={op === 'in' || op === 'not_in' ? '逗号分隔' : '匹配值'}
                              />
                            </Form.Item>
                          );
                        }}
                      </Form.Item>
                    </Col>
                    <Col span={2} style={{ textAlign: 'right' }}>
                      {fields.length > 1 && (
                        <Button
                          size="small"
                          type="text"
                          danger
                          icon={<DeleteOutlined />}
                          onClick={() => remove(field.name)}
                        />
                      )}
                    </Col>
                  </Row>
                ))}
                <Button
                  size="small"
                  type="dashed"
                  block
                  icon={<PlusOutlined />}
                  onClick={() => add({ op: 'eq', value: '' })}
                >
                  添加条件
                </Button>
              </Space>
            )}
          </Form.List>

          <Button
            type="primary"
            block
            loading={ruleMutation.isPending}
            onClick={async () => {
              const vals = await ruleForm.validateFields();
              const specs = ((vals.filter_spec || []) as Array<{ field_id: string; op: string; value?: unknown }>).map(
                (cond) => {
                  if (cond.op === 'is_null' || cond.op === 'is_not_null') {
                    return { field_id: cond.field_id, op: cond.op };
                  }
                  if (cond.op === 'in' || cond.op === 'not_in') {
                    const arr = String(cond.value ?? '')
                      .split(/[,，]/)
                      .map((s) => s.trim())
                      .filter(Boolean);
                    return { field_id: cond.field_id, op: cond.op, value: arr };
                  }
                  return { field_id: cond.field_id, op: cond.op, value: String(cond.value ?? '').trim() };
                }
              );
              ruleMutation.mutate({
                type: 'create',
                payload: {
                  table_id: vals.table_id,
                  name: vals.name.trim(),
                  description: vals.description || '',
                  filter_spec: specs,
                  status: 'DRAFT',
                },
              });
            }}
          >
            保存表级规则草稿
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
