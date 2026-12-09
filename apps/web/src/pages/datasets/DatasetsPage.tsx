import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Button,
  Card,
  Input,
  Modal,
  Select,
  Space,
  Table,
  Tabs,
  Tag,
  Typography,
  message,
} from 'antd';
import {
  DeleteOutlined,
  EyeOutlined,
  LinkOutlined,
  MessageOutlined,
  PlusOutlined,
  ReloadOutlined,
  SearchOutlined,
} from '@ant-design/icons';
import {
  deleteDataset,
  deleteDatasource,
  listDatasets,
  listDatasources,
  type DatasetDto,
  type DatasourceDto,
} from '../../api/datasets';
import { createQuerySession } from '../../api/query';
import { ApiError } from '../../api/client';
import { DatasetStatusTag } from '../../components/StatusTag';

const { Text } = Typography;

export function DatasetsPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();

  const [keyword, setKeyword] = useState('');
  const [sourceFilter, setSourceFilter] = useState<string>('ALL');
  const [statusFilter, setStatusFilter] = useState<string>('ALL');
  const [deletingDataset, setDeletingDataset] = useState<DatasetDto | null>(null);

  const datasetsQuery = useQuery({
    queryKey: ['datasets'],
    queryFn: () => listDatasets(),
  });

  const datasourcesQuery = useQuery({
    queryKey: ['datasources'],
    queryFn: () => listDatasources(),
  });

  const deleteDatasetMutation = useMutation({
    mutationFn: (id: string) => deleteDataset(id),
    onSuccess: (res) => {
      message.success(
        res.preserved_datasource_id
          ? '已删除数据集。关联分析已标记为“数据集已删除”，共享 MySQL 连接已独立保留。'
          : '已删除数据集，并清理专属语义、向量及私有文件对象。'
      );
      setDeletingDataset(null);
      void queryClient.invalidateQueries({ queryKey: ['datasets'] });
      void queryClient.invalidateQueries({ queryKey: ['datasources'] });
      void queryClient.invalidateQueries({ queryKey: ['analyses'] });
      void queryClient.invalidateQueries({ queryKey: ['workspace-summary'] });
    },
    onError: (err) => {
      message.error(err instanceof ApiError ? err.message : '删除数据集失败');
    },
  });

  const deleteDatasourceMutation = useMutation({
    mutationFn: (id: string) => deleteDatasource(id),
    onSuccess: () => {
      message.success('已显式删除该 MySQL 连接');
      void queryClient.invalidateQueries({ queryKey: ['datasources'] });
    },
    onError: (err) => {
      if (err instanceof ApiError && err.status === 409) {
        Modal.error({
          title: '无法删除 MySQL 连接',
          content: err.message,
        });
      } else {
        message.error(err instanceof ApiError ? err.message : '删除连接失败');
      }
    },
  });

  const startSessionMutation = useMutation({
    mutationFn: (datasetId: string) => createQuerySession(datasetId),
    onSuccess: (sess) => {
      navigate('/query', {
        state: { sessionId: sess.id, datasetId: sess.dataset_id },
      });
    },
    onError: (err) => {
      message.error(err instanceof ApiError ? err.message : '创建会话失败');
    },
  });

  const datasets = datasetsQuery.data?.items || [];
  const datasources = datasourcesQuery.data?.items || [];

  const filteredDatasets = datasets.filter((d) => {
    const matchKw =
      !keyword.trim() || d.name.toLowerCase().includes(keyword.trim().toLowerCase());
    const matchSource = sourceFilter === 'ALL' || d.source_type === sourceFilter;
    const matchStatus = statusFilter === 'ALL' || d.status === statusFilter;
    return matchKw && matchSource && matchStatus;
  });

  const handleTryDeleteDatasource = (conn: DatasourceDto) => {
    if (conn.referencing_dataset_count > 0) {
      Modal.error({
        title: '无法删除 MySQL 连接',
        content: `当前仍有 ${conn.referencing_dataset_count} 个数据集正在引用「${conn.name}」，请先删除关联数据集后再试。`,
      });
      return;
    }
    Modal.confirm({
      title: '确认显式删除空引用 MySQL 连接？',
      content: `连接「${conn.name}」当前引用数为 0。确认后将永久删除加密连接凭证。`,
      okText: '确认删除连接',
      okButtonProps: { danger: true },
      onOk: () => deleteDatasourceMutation.mutateAsync(conn.id),
    });
  };

  return (
    <Card>
      <Tabs
        defaultActiveKey="datasets"
        tabBarExtraContent={
          <Space>
            <Button
              icon={<ReloadOutlined />}
              onClick={() => {
                void datasetsQuery.refetch();
                void datasourcesQuery.refetch();
              }}
            >
              刷新
            </Button>
            <Button type="primary" icon={<PlusOutlined />} onClick={() => navigate('/datasets/new')}>
              新建数据集
            </Button>
          </Space>
        }
        items={[
          {
            key: 'datasets',
            label: `我的数据集 (${datasets.length})`,
            children: (
              <Space direction="vertical" size="middle" style={{ width: '100%' }}>
                <Space wrap>
                  <Input
                    allowClear
                    style={{ width: 240 }}
                    prefix={<SearchOutlined />}
                    placeholder="搜索数据集名称"
                    value={keyword}
                    onChange={(e) => setKeyword(e.target.value)}
                  />
                  <Select
                    style={{ width: 150 }}
                    value={sourceFilter}
                    onChange={setSourceFilter}
                    options={[
                      { label: '全部来源', value: 'ALL' },
                      { label: 'Excel (.xlsx)', value: 'EXCEL' },
                      { label: 'CSV', value: 'CSV' },
                      { label: 'MySQL 只读', value: 'MYSQL' },
                    ]}
                  />
                  <Select
                    style={{ width: 150 }}
                    value={statusFilter}
                    onChange={setStatusFilter}
                    options={[
                      { label: '全部状态', value: 'ALL' },
                      { label: '可用', value: 'AVAILABLE' },
                      { label: '需修复', value: 'NEEDS_REPAIR' },
                      { label: '连接异常', value: 'CONNECTION_ERROR' },
                    ]}
                  />
                </Space>

                <Table<DatasetDto>
                  rowKey="id"
                  loading={datasetsQuery.isLoading}
                  dataSource={filteredDatasets}
                  pagination={false}
                  columns={[
                    {
                      title: '数据集名称',
                      dataIndex: 'name',
                      render: (_, rec) => (
                        <div>
                          <Button
                            type="link"
                            style={{ padding: 0, fontWeight: 600 }}
                            onClick={() => navigate(`/datasets/${rec.id}`)}
                          >
                            {rec.name}
                          </Button>
                          {rec.description && (
                            <div style={{ fontSize: 12, color: '#64748B' }}>{rec.description}</div>
                          )}
                        </div>
                      ),
                    },
                    {
                      title: '来源类型',
                      dataIndex: 'source_type',
                      render: (v: string, rec) => (
                        <Space>
                          <Tag color={v === 'MYSQL' ? 'geekblue' : v === 'EXCEL' ? 'blue' : 'cyan'}>
                            {v === 'MYSQL' ? 'MySQL' : v === 'EXCEL' ? 'Excel' : 'CSV'}
                          </Tag>
                          {rec.active_version_label && (
                            <Tag color="geekblue">{rec.active_version_label}</Tag>
                          )}
                        </Space>
                      ),
                    },
                    {
                      title: '表 / Sheet 数',
                      dataIndex: 'table_count',
                      width: 110,
                    },
                    {
                      title: '版本与更新',
                      width: 150,
                      render: (_, rec) => (
                        <Text type="secondary" style={{ fontSize: 12 }}>
                          {rec.active_version_label || `v${rec.schema_revision}`} ·{' '}
                          {new Date(rec.updated_at).toLocaleDateString()}
                        </Text>
                      ),
                    },
                    {
                      title: '状态',
                      dataIndex: 'status',
                      width: 110,
                      render: (s: string) => <DatasetStatusTag status={s} />,
                    },
                    {
                      title: '操作',
                      width: 240,
                      render: (_, rec) => (
                        <Space>
                          <Button
                            size="small"
                            icon={<EyeOutlined />}
                            onClick={() => navigate(`/datasets/${rec.id}`)}
                          >
                            详情
                          </Button>
                          <Button
                            size="small"
                            type="primary"
                            ghost
                            icon={<MessageOutlined />}
                            disabled={rec.status !== 'AVAILABLE'}
                            loading={startSessionMutation.isPending}
                            onClick={() => startSessionMutation.mutate(rec.id)}
                          >
                            问数
                          </Button>
                          <Button
                            size="small"
                            danger
                            icon={<DeleteOutlined />}
                            onClick={() => setDeletingDataset(rec)}
                          >
                            删除
                          </Button>
                        </Space>
                      ),
                    },
                  ]}
                />
              </Space>
            ),
          },
          {
            key: 'datasources',
            label: `MySQL 连接管理 (${datasources.length})`,
            children: (
              <Space direction="vertical" size="middle" style={{ width: '100%' }}>
                <Table<DatasourceDto>
                  rowKey="id"
                  loading={datasourcesQuery.isLoading}
                  dataSource={datasources}
                  pagination={false}
                  columns={[
                    {
                      title: '连接名称',
                      dataIndex: 'name',
                      render: (name: string) => (
                        <Space>
                          <LinkOutlined style={{ color: '#2563EB' }} />
                          <Text strong>{name}</Text>
                        </Space>
                      ),
                    },
                    {
                      title: '主机与库名',
                      render: (_, rec) => (
                        <Text code>{`${rec.host}:${rec.port}/${rec.database}`}</Text>
                      ),
                    },
                    {
                      title: '只读账号',
                      dataIndex: 'username',
                    },
                    {
                      title: '引用数据集数',
                      dataIndex: 'referencing_dataset_count',
                      render: (count: number) => (
                        <Tag color={count > 0 ? 'blue' : 'default'}>
                          {count > 0 ? `${count} 个引用中` : '0（可显式删除）'}
                        </Tag>
                      ),
                    },
                    {
                      title: '连接状态',
                      dataIndex: 'status',
                      render: (s: string) =>
                        s === 'CONNECTED' ? (
                          <Tag color="success">只读连通</Tag>
                        ) : (
                          <Tag color="error">连接异常</Tag>
                        ),
                    },
                    {
                      title: '操作',
                      render: (_, rec) => (
                        <Space>
                          <Button
                            size="small"
                            type="primary"
                            ghost
                            icon={<PlusOutlined />}
                            onClick={() =>
                              navigate('/datasets/new', {
                                state: { mode: 'MYSQL', datasourceId: rec.id },
                              })
                            }
                          >
                            新建数据集
                          </Button>
                          <Button
                            size="small"
                            danger
                            icon={<DeleteOutlined />}
                            loading={deleteDatasourceMutation.isPending}
                            onClick={() => handleTryDeleteDatasource(rec)}
                          >
                            删除连接
                          </Button>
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

      <Modal
        title="确认删除数据集"
        open={Boolean(deletingDataset)}
        confirmLoading={deleteDatasetMutation.isPending}
        onOk={() => deletingDataset && deleteDatasetMutation.mutate(deletingDataset.id)}
        onCancel={() => setDeletingDataset(null)}
        okText="确认删除"
        okButtonProps={{ danger: true }}
        cancelText="取消"
      >
        <Space direction="vertical">
          <Text>
            即将删除数据集 <Text strong>{deletingDataset?.name}</Text>：
          </Text>
          <ul style={{ margin: 0, paddingLeft: 20, color: '#475569' }}>
            <li>将同步停用该数据集下全部语义配置与精选 SQL 示例，并清理专属导出/结果文件。</li>
            <li>关联「我的分析」将保留静态定义并标记为“数据集已删除”，不会再尝试对已删除数据重跑。</li>
            {deletingDataset?.source_type === 'MYSQL' && (
              <li>关联的 MySQL 数据源连接将独立保留，不会自动级联删除。</li>
            )}
          </ul>
        </Space>
      </Modal>
    </Card>
  );
}
