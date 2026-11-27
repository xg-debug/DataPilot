import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  Alert,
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
  SearchOutlined,
} from '@ant-design/icons';
import { usePrototypeStore } from '../../store/usePrototypeStore';
import { DatasetStatusTag } from '../../components/StatusTag';
import type { Dataset, MySQLDatasource } from '../../types/domain';

const { Text } = Typography;

export function DatasetsPage() {
  const navigate = useNavigate();
  const { datasets, datasources, deleteDataset, deleteDatasource, createSession } =
    usePrototypeStore();

  const [keyword, setKeyword] = useState('');
  const [sourceFilter, setSourceFilter] = useState<string>('ALL');
  const [statusFilter, setStatusFilter] = useState<string>('ALL');
  const [deletingDataset, setDeletingDataset] = useState<Dataset | null>(null);

  const filteredDatasets = datasets.filter((d) => {
    const matchKw =
      !keyword.trim() || d.name.toLowerCase().includes(keyword.trim().toLowerCase());
    const matchSource = sourceFilter === 'ALL' || d.sourceType === sourceFilter;
    const matchStatus = statusFilter === 'ALL' || d.status === statusFilter;
    return matchKw && matchSource && matchStatus;
  });

  const handleConfirmDeleteDataset = () => {
    if (!deletingDataset) return;
    deleteDataset(deletingDataset.id);
    message.success(
      `已删除数据集「${deletingDataset.name}」。关联分析已标为“数据源已删除”；共享 MySQL 连接未被级联删除（P-09）。`
    );
    setDeletingDataset(null);
  };

  const handleTryDeleteDatasource = (conn: MySQLDatasource) => {
    const res = deleteDatasource(conn.id);
    if (!res.ok) {
      Modal.error({
        title: '无法删除 MySQL 连接（DATASOURCE_IN_USE）',
        content: res.message,
      });
      return;
    }
    Modal.confirm({
      title: '确认显式删除空引用 MySQL 连接？',
      content: `连接「${conn.name}」当前引用数为 0。确认后将永久删除加密连接凭证。`,
      okText: '确认删除连接',
      okButtonProps: { danger: true },
      onOk: () => message.success('已显式删除该 MySQL 连接'),
    });
  };

  return (
    <Card>
      <Tabs
        defaultActiveKey="datasets"
        tabBarExtraContent={
          <Button type="primary" icon={<PlusOutlined />} onClick={() => navigate('/datasets/new')}>
            新建数据集
          </Button>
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

                <Table<Dataset>
                  rowKey="id"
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
                          <div style={{ fontSize: 12, color: 'var(--dp-text-muted)' }}>
                            {rec.description}
                          </div>
                        </div>
                      ),
                    },
                    {
                      title: '数据来源',
                      dataIndex: 'sourceType',
                      width: 140,
                      render: (v, rec) => (
                        <Space>
                          <Tag color={v === 'MYSQL' ? 'purple' : 'blue'}>{v}</Tag>
                          {rec.activeVersionLabel && <Tag>{rec.activeVersionLabel}</Tag>}
                        </Space>
                      ),
                    },
                    {
                      title: '授权表/视图',
                      dataIndex: 'tableCount',
                      width: 110,
                      render: (v) => `${v} 个`,
                    },
                    {
                      title: '状态',
                      dataIndex: 'status',
                      width: 110,
                      render: (s) => <DatasetStatusTag status={s} />,
                    },
                    {
                      title: '最近更新时间',
                      dataIndex: 'updatedAt',
                      width: 170,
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
                            onClick={() => {
                              const s = createSession(rec.id);
                              if (s) navigate('/query');
                            }}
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
            label: `MySQL 只读连接管理 (${datasources.length})`,
            children: (
              <Space direction="vertical" size="middle" style={{ width: '100%' }}>
                <Alert
                  type="info"
                  showIcon
                  message="P-09 共享连接保护规则"
                  description="一个 MySQL 连接可被多个数据集复用（各自独立选择表和语义）。删除数据集仅解除引用，不会自动删除连接；当连接仍被至少 1 个数据集引用时，服务端阻断删除（DATASOURCE_IN_USE）。"
                />
                <Table<MySQLDatasource>
                  rowKey="id"
                  dataSource={datasources}
                  pagination={false}
                  columns={[
                    {
                      title: '连接名称',
                      dataIndex: 'name',
                      render: (v, rec) => (
                        <Space>
                          <LinkOutlined />
                          <Text strong>{v}</Text>
                          {rec.status === 'CONNECTED' ? (
                            <Tag color="success">只读正常</Tag>
                          ) : (
                            <Tag color="error">连接异常</Tag>
                          )}
                        </Space>
                      ),
                    },
                    {
                      title: '目标库地址（密码永不回显）',
                      render: (_, rec) => (
                        <span className="dp-mono">
                          {rec.username}@{rec.host}:{rec.port}/{rec.database}
                        </span>
                      ),
                    },
                    {
                      title: '关联数据集引用数',
                      render: (_, rec) => {
                        const refs = datasets.filter((d) => d.datasourceId === rec.id);
                        return (
                          <Space wrap>
                            <Tag color={refs.length > 0 ? 'blue' : 'default'}>
                              {refs.length} 个数据集
                            </Tag>
                            {refs.map((r) => (
                              <Text key={r.id} type="secondary" style={{ fontSize: 12 }}>
                                {r.name}
                              </Text>
                            ))}
                          </Space>
                        );
                      },
                    },
                    {
                      title: '操作',
                      width: 140,
                      render: (_, rec) => (
                        <Button
                          size="small"
                          danger
                          icon={<DeleteOutlined />}
                          onClick={() => handleTryDeleteDatasource(rec)}
                        >
                          显式删除连接
                        </Button>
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
        title="确认删除数据集？"
        open={Boolean(deletingDataset)}
        onOk={handleConfirmDeleteDataset}
        onCancel={() => setDeletingDataset(null)}
        okText="确认删除"
        okButtonProps={{ danger: true }}
        cancelText="取消"
      >
        <Space direction="vertical" size="small">
          <Text strong>即将删除数据集：{deletingDataset?.name}</Text>
          <Alert
            type="warning"
            showIcon
            message="PRD §4.3.8 生命周期清理说明"
            description={
              <ul style={{ margin: 0, paddingLeft: 18 }}>
                <li>删除后不可继续问数，私有导出链接立即失效。</li>
                <li>清理内部物理表、结果快照、敏感 SQL 参数及精选 SQL 向量索引。</li>
                <li>已保存的分析保留非敏感定义摘要，状态标记为“数据源已删除”且不可重跑。</li>
                <li>
                  <strong>不会自动删除</strong>共享 MySQL 连接，也不删除底层 MySQL 源库数据（P-09）。
                </li>
              </ul>
            }
          />
        </Space>
      </Modal>
    </Card>
  );
}
