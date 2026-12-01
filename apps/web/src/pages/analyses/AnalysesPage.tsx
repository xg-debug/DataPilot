import { useEffect, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Alert,
  Button,
  Card,
  Col,
  Descriptions,
  Divider,
  Empty,
  Input,
  InputNumber,
  List,
  Modal,
  Popconfirm,
  Radio,
  Row,
  Select,
  Space,
  Spin,
  Table,
  Tag,
  Typography,
  message,
} from 'antd';
import {
  DeleteOutlined,
  DownloadOutlined,
  EditOutlined,
  ExperimentOutlined,
  PlayCircleOutlined,
  SaveOutlined,
  SearchOutlined,
} from '@ant-design/icons';
import {
  deleteSavedAnalysis,
  listSavedAnalyses,
  runSavedAnalysis,
  saveAsSavedAnalysis,
  updateSavedAnalysis,
  type SavedAnalysisSummary,
} from '../../api/analyses';
import { exportQueryResult } from '../../api/query';
import { ApiError, downloadAuthenticatedFile } from '../../api/client';
import { EChartView, normalizeChartColumns, type ChartKind } from '../../components/EChartView';

const { Title, Text } = Typography;

interface SnapshotShape {
  result_id?: string;
  row_count?: number;
  schema?: Array<{ name: string; label?: string; type?: string }>;
  preview_rows?: Array<Record<string, unknown>>;
  chart_recommendation?: { chart_type?: string } | null;
  sql_redacted?: string;
  captured_at?: string;
}

function analysisStatusTag(status: SavedAnalysisSummary['status']) {
  switch (status) {
    case 'ACTIVE':
      return <Tag color="success">正常</Tag>;
    case 'NEEDS_REPAIR':
      return <Tag color="warning">需修复</Tag>;
    case 'DATASET_DELETED':
      return <Tag color="default">数据集已删除</Tag>;
    case 'DELETED':
      return <Tag color="default">已删除</Tag>;
  }
}

export function AnalysesPage() {
  const queryClient = useQueryClient();

  const [keyword, setKeyword] = useState('');
  const [selectedId, setSelectedId] = useState<string | undefined>(undefined);
  const [chartKind, setChartKind] = useState<ChartKind>('bar');

  // Temporary rerun state
  const [tempOpen, setTempOpen] = useState(false);
  const [tempTimeRange, setTempTimeRange] = useState<string>('');
  const [tempLimit, setTempLimit] = useState<number>(200);
  const [tempResult, setTempResult] = useState<{
    result_id: string;
    temporary_plan: Record<string, unknown> | null;
    schema: Array<{ name: string; label?: string; type?: string }>;
    preview_rows: Array<Record<string, unknown>>;
    sql_redacted?: string;
    executed_at: string;
  } | null>(null);

  // Edit / Save-as modal
  const [editModalOpen, setEditModalOpen] = useState(false);
  const [editName, setEditName] = useState('');
  const [editDesc, setEditDesc] = useState('');
  const [saveAsModalOpen, setSaveAsModalOpen] = useState(false);
  const [saveAsName, setSaveAsName] = useState('');
  const [saveAsFromTemp, setSaveAsFromTemp] = useState(false);

  // Export modal
  const [exportOpen, setExportOpen] = useState(false);
  const [exportFormat, setExportFormat] = useState<'CSV' | 'XLSX'>('XLSX');

  const analysesQuery = useQuery({
    queryKey: ['analyses'],
    queryFn: () => listSavedAnalyses(),
  });

  const analyses = analysesQuery.data?.items || [];
  const filtered = analyses.filter(
    (a) => !keyword.trim() || a.name.toLowerCase().includes(keyword.trim().toLowerCase())
  );

  useEffect(() => {
    if (!selectedId && filtered.length > 0) {
      setSelectedId(filtered[0].id);
    }
  }, [filtered, selectedId]);

  const selected = filtered.find((a) => a.id === selectedId) || filtered[0];

  const formalRerunMutation = useMutation({
    mutationFn: (id: string) => runSavedAnalysis(id, { mode: 'original' }),
    onSuccess: (res) => {
      message.success(
        res.snapshot_updated
          ? '正式重跑成功，已更新最新结果快照'
          : '正式重跑完成'
      );
      setTempResult(null);
      void queryClient.invalidateQueries({ queryKey: ['analyses'] });
      void queryClient.invalidateQueries({ queryKey: ['workspace-summary'] });
    },
    onError: (err) => {
      message.error(
        err instanceof ApiError
          ? `${err.message}（已保留上次成功快照）`
          : '正式重跑失败'
      );
      void queryClient.invalidateQueries({ queryKey: ['analyses'] });
    },
  });

  const tempRerunMutation = useMutation({
    mutationFn: (id: string) => {
      const overrides: Record<string, unknown> = { limit: tempLimit };
      if (tempTimeRange) {
        overrides.time_range = tempTimeRange;
      }
      return runSavedAnalysis(id, { mode: 'temporary', overrides });
    },
    onSuccess: (res) => {
      setTempResult({
        result_id: res.result.result_id,
        temporary_plan: res.temporary_plan || null,
        schema: res.result.schema || [],
        preview_rows: res.result.preview_rows || [],
        sql_redacted: res.result.sql_redacted,
        executed_at: res.result.executed_at,
      });
      setTempOpen(false);
      message.info('临时试算完成（不会覆盖原分析定义与正式快照）');
    },
    onError: (err) => {
      message.error(err instanceof ApiError ? err.message : '临时试算失败');
    },
  });

  const updateMutation = useMutation({
    mutationFn: () =>
      updateSavedAnalysis(selected!.id, {
        name: editName.trim(),
        description: editDesc.trim(),
      }),
    onSuccess: (updated) => {
      if (updated.duplicate_name_warning) {
        message.warning('已更新名称（提示：与您其他分析同名，已按独立 ID 保留）');
      } else {
        message.success('分析信息已更新');
      }
      setEditModalOpen(false);
      void queryClient.invalidateQueries({ queryKey: ['analyses'] });
    },
    onError: (err) => {
      message.error(err instanceof ApiError ? err.message : '更新失败');
    },
  });

  const saveAsMutation = useMutation({
    mutationFn: async () => {
      if (!selected) throw new Error('未选择分析');
      if (!saveAsName.trim()) throw new Error('请输入新分析名称');
      const useTemp = saveAsFromTemp && tempResult;
      const planJson = (useTemp && tempResult.temporary_plan) || selected.plan_json;
      const resultId = (useTemp && tempResult.result_id) || selected.latest_result_id;
      if (!resultId) throw new Error('缺少可用快照结果 ID');
      return saveAsSavedAnalysis(selected.id, {
        name: saveAsName.trim(),
        description: selected.description,
        plan_json: planJson,
        query_result_id: resultId,
      });
    },
    onSuccess: (created) => {
      message.success(
        created.duplicate_name_warning
          ? '已另存为独立分析（提示：存在同名分析，已独立保存）'
          : '已另存为独立新分析'
      );
      setSaveAsModalOpen(false);
      setSelectedId(created.id);
      void queryClient.invalidateQueries({ queryKey: ['analyses'] });
    },
    onError: (err) => {
      message.error(err instanceof ApiError ? err.message : (err as Error).message);
    },
  });

  const deleteMutation = useMutation({
    mutationFn: (id: string) => deleteSavedAnalysis(id),
    onSuccess: () => {
      message.success('已删除该保存分析');
      setSelectedId(undefined);
      setTempResult(null);
      void queryClient.invalidateQueries({ queryKey: ['analyses'] });
      void queryClient.invalidateQueries({ queryKey: ['workspace-summary'] });
    },
    onError: (err) => {
      message.error(err instanceof ApiError ? err.message : '删除失败');
    },
  });

  const exportSnapshotMutation = useMutation({
    mutationFn: async () => {
      if (!selected?.latest_result_id) throw new Error('暂无可导出的历史快照');
      return exportQueryResult(selected.latest_result_id, {
        format: exportFormat,
        scope: 'FULL_RESULT',
        source_mode: 'SAVED_SNAPSHOT',
        snapshot_id: selected.id,
      });
    },
    onSuccess: async (job) => {
      void queryClient.invalidateQueries({ queryKey: ['export-jobs'] });
      if (job.download_url) {
        await downloadAuthenticatedFile(job.download_url, job.filename);
        message.success(`快照导出成功：${job.filename}`);
      }
      setExportOpen(false);
    },
    onError: (err) => {
      message.error(err instanceof ApiError ? err.message : (err as Error).message);
    },
  });

  const snapshot = (selected?.latest_snapshot || null) as SnapshotShape | null;
  const canRerun = selected && selected.status !== 'DATASET_DELETED' && selected.dataset_id;

  return (
    <Row gutter={16}>
      <Col xs={24} lg={8}>
        <Card
          title={`我的分析资产 (${analyses.length})`}
          extra={<Tag color="blue">支持同名 · 独立快照</Tag>}
        >
          <Input
            allowClear
            prefix={<SearchOutlined />}
            placeholder="搜索分析名称（含同名项）"
            value={keyword}
            onChange={(e) => setKeyword(e.target.value)}
            style={{ marginBottom: 12 }}
          />
          {analysesQuery.isLoading ? (
            <div style={{ textAlign: 'center', padding: 24 }}>
              <Spin />
            </div>
          ) : (
            <List
              dataSource={filtered}
              locale={{ emptyText: '暂无保存分析，可在「智能问数」结果中点击保存' }}
              renderItem={(item) => (
                <List.Item
                  onClick={() => {
                    setSelectedId(item.id);
                    setTempResult(null);
                  }}
                  style={{
                    padding: '10px 12px',
                    borderRadius: 10,
                    cursor: 'pointer',
                    marginBottom: 8,
                    border: item.id === selected?.id ? '1px solid #2563EB' : '1px solid #E2E8F0',
                    background: item.id === selected?.id ? '#EFF6FF' : '#fff',
                    display: 'block',
                  }}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                    <Text strong>{item.name}</Text>
                    {analysisStatusTag(item.status)}
                  </div>
                  <div style={{ marginTop: 4 }}>
                    <Text type="secondary" style={{ fontSize: 12 }}>
                      {item.dataset_name || '数据集已清理'} · 最近运行：
                      {item.last_run_status === 'SUCCEEDED' ? '成功' : '失败'}
                    </Text>
                  </div>
                </List.Item>
              )}
            />
          )}
        </Card>
      </Col>

      <Col xs={24} lg={16}>
        {!selected ? (
          <Card>
            <Empty description="选择左侧分析以查看历史快照与重跑" />
          </Card>
        ) : (
          <Card>
            <div style={{ display: 'flex', justifyContent: 'space-between', flexWrap: 'wrap', gap: 12 }}>
              <div>
                <Space align="center">
                  <Title level={4} style={{ margin: 0 }}>
                    {selected.name}
                  </Title>
                  {analysisStatusTag(selected.status)}
                </Space>
                {selected.description && (
                  <div style={{ marginTop: 4 }}>
                    <Text type="secondary">{selected.description}</Text>
                  </div>
                )}
              </div>

              <Space wrap>
                <Button
                  type="primary"
                  icon={<PlayCircleOutlined />}
                  disabled={!canRerun}
                  loading={formalRerunMutation.isPending}
                  onClick={() => formalRerunMutation.mutate(selected.id)}
                >
                  正式重跑
                </Button>
                <Button
                  icon={<ExperimentOutlined />}
                  disabled={!canRerun}
                  onClick={() => {
                    const existingTr = selected.plan_json?.time_range as
                      | { expression?: string }
                      | undefined;
                    setTempTimeRange(existingTr?.expression || '');
                    setTempLimit(Number(selected.plan_json?.limit || 200));
                    setTempOpen(true);
                  }}
                >
                  临时修改试算
                </Button>
                <Button
                  icon={<SaveOutlined />}
                  disabled={!selected.latest_result_id}
                  onClick={() => {
                    setSaveAsFromTemp(false);
                    setSaveAsName(`${selected.name}（副本）`);
                    setSaveAsModalOpen(true);
                  }}
                >
                  另存为
                </Button>
                <Button
                  icon={<DownloadOutlined />}
                  disabled={!selected.latest_result_id}
                  onClick={() => setExportOpen(true)}
                >
                  导出快照
                </Button>
                <Button
                  icon={<EditOutlined />}
                  onClick={() => {
                    setEditName(selected.name);
                    setEditDesc(selected.description || '');
                    setEditModalOpen(true);
                  }}
                >
                  重命名
                </Button>
                <Popconfirm
                  title="确认删除该保存的分析资产？"
                  onConfirm={() => deleteMutation.mutate(selected.id)}
                >
                  <Button danger icon={<DeleteOutlined />} loading={deleteMutation.isPending}>
                    删除
                  </Button>
                </Popconfirm>
              </Space>
            </div>

            {selected.last_run_status === 'FAILED' && (
              <Alert
                type="warning"
                showIcon
                style={{ marginTop: 14 }}
                message="最近一次正式重跑失败（已保留上次成功结果快照）"
                description={selected.last_run_error_message || selected.last_run_error_code}
              />
            )}

            {selected.status === 'DATASET_DELETED' && (
              <Alert
                type="info"
                showIcon
                style={{ marginTop: 14 }}
                message="所属数据集已被删除"
                description="该分析已保留静态定义并停止重新执行底层查询。"
              />
            )}

            <Descriptions bordered size="small" column={2} style={{ marginTop: 14 }}>
              <Descriptions.Item label="分析 ID">{selected.id}</Descriptions.Item>
              <Descriptions.Item label="所属数据集">
                {selected.dataset_name || selected.dataset_id || '已删除'}
              </Descriptions.Item>
              <Descriptions.Item label="最近成功时间">
                {selected.last_success_at
                  ? new Date(selected.last_success_at).toLocaleString()
                  : '—'}
              </Descriptions.Item>
              <Descriptions.Item label="最近运行状态">
                <Tag color={selected.last_run_status === 'SUCCEEDED' ? 'success' : 'error'}>
                  {selected.last_run_status === 'SUCCEEDED' ? '成功' : '失败'}
                </Tag>
              </Descriptions.Item>
            </Descriptions>

            {tempResult && (
              <Card
                type="inner"
                style={{ marginTop: 16, borderColor: '#F59E0B', background: '#FFFBEB' }}
                title="临时试算结果（未覆盖原分析定义与正式快照）"
                extra={
                  <Space>
                    <Button
                      size="small"
                      type="primary"
                      icon={<SaveOutlined />}
                      onClick={() => {
                        setSaveAsFromTemp(true);
                        setSaveAsName(`${selected.name}（临时口吻另存）`);
                        setSaveAsModalOpen(true);
                      }}
                    >
                      另存为新分析
                    </Button>
                    <Button size="small" onClick={() => setTempResult(null)}>
                      收起
                    </Button>
                  </Space>
                }
              >
                <EChartView
                  columns={normalizeChartColumns(tempResult.schema)}
                  rows={tempResult.preview_rows}
                  chartKind="bar"
                  height={220}
                />
                <Table
                  size="small"
                  rowKey={(_, idx) => String(idx)}
                  pagination={false}
                  style={{ marginTop: 12 }}
                  dataSource={tempResult.preview_rows}
                  columns={tempResult.schema.map((c) => ({
                    title: c.label || c.name,
                    dataIndex: c.name,
                    key: c.name,
                  }))}
                />
              </Card>
            )}

            {snapshot && snapshot.schema ? (
              <>
                <Divider />
                <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 12 }}>
                  <Text strong>最新持久化快照（共 {snapshot.row_count ?? snapshot.preview_rows?.length ?? 0} 行）</Text>
                  <Radio.Group
                    size="small"
                    value={chartKind}
                    onChange={(e) => setChartKind(e.target.value)}
                  >
                    <Radio.Button value="bar">柱状图</Radio.Button>
                    <Radio.Button value="line">折线图</Radio.Button>
                    <Radio.Button value="pie">饼图</Radio.Button>
                  </Radio.Group>
                </div>

                <EChartView
                  columns={normalizeChartColumns(snapshot.schema)}
                  rows={snapshot.preview_rows || []}
                  chartKind={chartKind}
                  height={240}
                />

                <Table
                  size="small"
                  rowKey={(_, idx) => String(idx)}
                  pagination={{ pageSize: 10 }}
                  style={{ marginTop: 12 }}
                  dataSource={snapshot.preview_rows || []}
                  columns={snapshot.schema.map((c) => ({
                    title: c.label || c.name,
                    dataIndex: c.name,
                    key: c.name,
                  }))}
                />

                {snapshot.sql_redacted && (
                  <pre
                    style={{
                      marginTop: 12,
                      padding: 10,
                      background: '#F8FAFC',
                      borderRadius: 6,
                      fontSize: 12,
                      overflowX: 'auto',
                    }}
                  >
                    {snapshot.sql_redacted}
                  </pre>
                )}
              </>
            ) : (
              <div style={{ marginTop: 20 }}>
                <Empty description="暂无快照明细（可能所属数据集已被删除清理）" />
              </div>
            )}
          </Card>
        )}
      </Col>

      {/* Temp Rerun Modal */}
      <Modal
        title="临时修改并试算（不修改原定义与正式快照）"
        open={tempOpen}
        confirmLoading={tempRerunMutation.isPending}
        onOk={() => selected && tempRerunMutation.mutate(selected.id)}
        onCancel={() => setTempOpen(false)}
        okText="执行临时试算"
        cancelText="取消"
      >
        <Space direction="vertical" style={{ width: '100%' }} size="middle">
          {Boolean(selected?.plan_json?.time_range) && (
            <div>
              <Text strong>临时时间窗口覆盖：</Text>
              <Select
                style={{ width: '100%', marginTop: 6 }}
                value={tempTimeRange || undefined}
                onChange={setTempTimeRange}
                allowClear
                placeholder="保持原时间范围"
                options={[
                  { label: '最近 7 天 (last_7_days)', value: 'last_7_days' },
                  { label: '最近 30 天 (last_30_days)', value: 'last_30_days' },
                  { label: '最近 90 天 (last_90_days)', value: 'last_90_days' },
                  { label: '本月 (this_month)', value: 'this_month' },
                ]}
              />
            </div>
          )}
          <div>
            <Text strong>返回行数上限 (limit)：</Text>
            <InputNumber
              style={{ width: '100%', marginTop: 6 }}
              min={1}
              max={10000}
              value={tempLimit}
              onChange={(v) => setTempLimit(v || 200)}
            />
          </div>
        </Space>
      </Modal>

      {/* Edit Modal */}
      <Modal
        title="重命名 / 更新分析说明"
        open={editModalOpen}
        confirmLoading={updateMutation.isPending}
        onOk={() => updateMutation.mutate()}
        onCancel={() => setEditModalOpen(false)}
        okText="保存"
        cancelText="取消"
      >
        <Space direction="vertical" style={{ width: '100%' }} size="middle">
          <Input addonBefore="名称" value={editName} onChange={(e) => setEditName(e.target.value)} />
          <Input.TextArea
            rows={2}
            placeholder="分析说明"
            value={editDesc}
            onChange={(e) => setEditDesc(e.target.value)}
          />
        </Space>
      </Modal>

      {/* Save-As Modal */}
      <Modal
        title="另存为独立分析"
        open={saveAsModalOpen}
        confirmLoading={saveAsMutation.isPending}
        onOk={() => saveAsMutation.mutate()}
        onCancel={() => setSaveAsModalOpen(false)}
        okText="确认另存"
        cancelText="取消"
      >
        <Input
          addonBefore="新分析名称"
          value={saveAsName}
          onChange={(e) => setSaveAsName(e.target.value)}
          placeholder="请输入新分析名称"
        />
      </Modal>

      {/* Export Snapshot Modal */}
      <Modal
        title="导出已保存快照"
        open={exportOpen}
        confirmLoading={exportSnapshotMutation.isPending}
        onOk={() => exportSnapshotMutation.mutate()}
        onCancel={() => setExportOpen(false)}
        okText="生成并下载"
        cancelText="取消"
      >
        <Space direction="vertical" style={{ width: '100%' }}>
          <Radio.Group value={exportFormat} onChange={(e) => setExportFormat(e.target.value)}>
            <Radio value="XLSX">Excel (.xlsx)</Radio>
            <Radio value="CSV">CSV</Radio>
          </Radio.Group>
          <Alert
            type="info"
            showIcon
            message="将导出当前保存的分析快照，并完整记录导出时间与数据版本。"
          />
        </Space>
      </Modal>
    </Row>
  );
}
