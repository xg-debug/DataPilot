import { TableScope } from '../../components/TableScope';
import { useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Alert,
  Button,
  Card,
  Descriptions,
  Modal,
  Select,
  Space,
  Spin,
  Table,
  Tag,
  Typography,
  Upload,
  message,
} from 'antd';
import type { UploadFile } from 'antd';
import {
  ApartmentOutlined,
  ArrowLeftOutlined,
  DeleteOutlined,
  InboxOutlined,
  MessageOutlined,
  ReloadOutlined,
  SwapOutlined,
} from '@ant-design/icons';
import {
  deleteDataset,
  getDatasetDetail,
  refreshDatasetSchema,
  replaceDatasetFile,
  type DatasetFieldDto,
} from '../../api/datasets';
import { createQuerySession } from '../../api/query';
import { ApiError } from '../../api/client';
import { DatasetStatusTag, SemanticStatusTag } from '../../components/StatusTag';

const { Title, Text } = Typography;

export function DatasetDetailPage() {
  const { id } = useParams<{ id: string }>();
  const navigate = useNavigate();
  const queryClient = useQueryClient();

  const [replaceModalOpen, setReplaceModalOpen] = useState(false);
  const [replaceFile, setReplaceFile] = useState<File | null>(null);
  const [replaceFileList, setReplaceFileList] = useState<UploadFile[]>([]);
  const [csvEncoding, setCsvEncoding] = useState<string>('AUTO');

  const detailQuery = useQuery({
    queryKey: ['dataset', id],
    queryFn: () => getDatasetDetail(id!),
    enabled: Boolean(id),
  });

  const refreshMutation = useMutation({
    mutationFn: () => refreshDatasetSchema(id!),
    onSuccess: (res) => {
      message.success(
        `Schema 刷新完成（状态：${res.status}，Schema rev.${res.schema_revision}）`
      );
      void queryClient.invalidateQueries({ queryKey: ['dataset', id] });
      void queryClient.invalidateQueries({ queryKey: ['datasets'] });
      void queryClient.invalidateQueries({ queryKey: ['workspace-summary'] });
    },
    onError: (err) => {
      message.error(err instanceof ApiError ? err.message : '刷新 Schema 失败');
    },
  });

  const replaceMutation = useMutation({
    mutationFn: async () => {
      if (!replaceFile || !id) throw new Error('请选择新的数据文件');
      const formData = new FormData();
      formData.append('file', replaceFile);
      if (csvEncoding !== 'AUTO') {
        formData.append('csv_encoding', csvEncoding);
      }
      return replaceDatasetFile(id, formData);
    },
    onSuccess: (res) => {
      message.success(
        `数据文件替换成功，已平滑切换至 ${res.active_version_label || '新版本'}`
      );
      setReplaceModalOpen(false);
      setReplaceFile(null);
      setReplaceFileList([]);
      void queryClient.invalidateQueries({ queryKey: ['dataset', id] });
      void queryClient.invalidateQueries({ queryKey: ['datasets'] });
      void queryClient.invalidateQueries({ queryKey: ['analyses'] });
    },
    onError: (err) => {
      message.error(err instanceof ApiError ? err.message : (err as Error).message);
    },
  });

  const deleteMutation = useMutation({
    mutationFn: () => deleteDataset(id!),
    onSuccess: () => {
      message.success('数据集已删除');
      void queryClient.invalidateQueries({ queryKey: ['datasets'] });
      void queryClient.invalidateQueries({ queryKey: ['workspace-summary'] });
      navigate('/datasets');
    },
    onError: (err) => {
      message.error(err instanceof ApiError ? err.message : '删除失败');
    },
  });

  const startAskMutation = useMutation({
    mutationFn: () => createQuerySession(id!),
    onSuccess: (sess) => {
      navigate('/query', {
        state: { sessionId: sess.id, datasetId: sess.dataset_id },
      });
    },
    onError: (err) => {
      message.error(err instanceof ApiError ? err.message : '创建会话失败');
    },
  });

  if (detailQuery.isLoading) {
    return (
      <div style={{ textAlign: 'center', padding: 48 }}>
        <Spin tip="正在加载数据集详情..." />
      </div>
    );
  }

  const dataset = detailQuery.data;
  if (!dataset) {
    return (
      <Alert
        type="error"
        message="未找到数据集或无权访问"
        action={
          <Button size="small" onClick={() => navigate('/datasets')}>
            返回列表
          </Button>
        }
      />
    );
  }

  const tables = dataset.tables || [];

  return (
    <Space direction="vertical" size="middle" style={{ width: '100%' }}>
      <Button icon={<ArrowLeftOutlined />} onClick={() => navigate('/datasets')}>
        返回数据集列表
      </Button>

      <Card>
        <div style={{ display: 'flex', justifyContent: 'space-between', flexWrap: 'wrap', gap: 12 }}>
          <div>
            <Space align="center">
              <Title level={4} style={{ margin: 0 }}>
                {dataset.name}
              </Title>
              <Tag color={dataset.source_type === 'MYSQL' ? 'geekblue' : 'blue'}>
                {dataset.source_type}
              </Tag>
              {dataset.active_version_label && (
                <Tag color="geekblue">当前物理版本：{dataset.active_version_label}</Tag>
              )}
              <DatasetStatusTag status={dataset.status} />
            </Space>
            {dataset.description && (
              <div style={{ marginTop: 6 }}>
                <Text type="secondary">{dataset.description}</Text>
              </div>
            )}
          </div>

          <Space wrap>
            <Button
              icon={<ApartmentOutlined />}
              onClick={() => navigate('/semantics', { state: { datasetId: dataset.id } })}
            >
              语义管理
            </Button>
            {dataset.source_type === 'MYSQL' && <TableScope dataset={dataset} />}
            {dataset.source_type === 'MYSQL' ? (
              <Button
                icon={<ReloadOutlined />}
                loading={refreshMutation.isPending}
                onClick={() => refreshMutation.mutate()}
              >
                手动刷新 Schema
              </Button>
            ) : (
              <Button icon={<SwapOutlined />} onClick={() => setReplaceModalOpen(true)}>
                更新/替换数据文件
              </Button>
            )}
            <Button
              type="primary"
              icon={<MessageOutlined />}
              disabled={dataset.status !== 'AVAILABLE'}
              loading={startAskMutation.isPending}
              onClick={() => startAskMutation.mutate()}
            >
              发起问数
            </Button>
            <Button
              danger
              icon={<DeleteOutlined />}
              loading={deleteMutation.isPending}
              onClick={() =>
                Modal.confirm({
                  title: `确认删除数据集「${dataset.name}」？`,
                  content: '将清理专属语义、私有存储文件与执行明细；关联分析将标记为“数据集已删除”。',
                  okText: '确认删除',
                  okButtonProps: { danger: true },
                  onOk: () => deleteMutation.mutateAsync(),
                })
              }
            >
              删除
            </Button>
          </Space>
        </div>

        <Descriptions bordered size="small" column={3} style={{ marginTop: 16 }}>
          <Descriptions.Item label="数据集 ID">{dataset.id}</Descriptions.Item>
          <Descriptions.Item label="Schema 修订号">rev.{dataset.schema_revision}</Descriptions.Item>
          <Descriptions.Item label="语义修订号">sem.{dataset.semantic_revision}</Descriptions.Item>
          <Descriptions.Item label="授权表/视图数量">{dataset.table_count}</Descriptions.Item>
          <Descriptions.Item label="统计时区">{dataset.timezone}</Descriptions.Item>
          <Descriptions.Item label="最近更新时间">
            {new Date(dataset.updated_at).toLocaleString()}
          </Descriptions.Item>
        </Descriptions>

        {dataset.import_summary && (
          <Alert
            type={dataset.status === 'AVAILABLE' ? 'info' : 'warning'}
            showIcon
            style={{ marginTop: 14 }}
            message="导入与版本摘要"
            description={JSON.stringify(dataset.import_summary)}
          />
        )}
      </Card>

      {tables.map((tbl) => (
        <Card
          key={tbl.id}
          title={
            <Space>
              <Text strong>{tbl.display_name || tbl.logical_name}</Text>
              <Tag>{tbl.object_type}</Tag>
              <Text code style={{ fontSize: 12 }}>
                {tbl.physical_schema ? `${tbl.physical_schema}.${tbl.physical_name}` : tbl.physical_name}
              </Text>
              <Tag color="blue">~{tbl.row_estimate.toLocaleString()} 行</Tag>
            </Space>
          }
        >
          <Table<DatasetFieldDto>
            rowKey="id"
            size="small"
            pagination={false}
            dataSource={tbl.fields}
            columns={[
              {
                title: '物理字段名',
                dataIndex: 'physical_name',
                render: (v: string) => <Text code>{v}</Text>,
              },
              { title: '展示名称', dataIndex: 'display_name' },
              {
                title: '数据类型',
                dataIndex: 'data_type',
                render: (v: string) => <Tag>{v}</Tag>,
              },
              {
                title: '可空',
                dataIndex: 'nullable',
                width: 70,
                render: (v: boolean) => (v ? '是' : '否'),
              },
              {
                title: '字段说明',
                dataIndex: 'business_description',
                render: (v: string, rec) => v || rec.comment || '—',
              },
              {
                title: '问数权限',
                dataIndex: 'is_query_allowed',
                render: (allowed: boolean, rec) =>
                  allowed ? (
                    <Tag color="success">允许问数</Tag>
                  ) : (
                    <Tag color="error">
                      禁止问数{rec.sensitive_risk_reason ? ` (${rec.sensitive_risk_reason})` : ''}
                    </Tag>
                  ),
              },
              {
                title: '审核状态',
                dataIndex: 'status',
                render: (s: string) => <SemanticStatusTag status={s} />,
              },
            ]}
          />
        </Card>
      ))}

      <Modal
        title="Excel / CSV 安全更新替换"
        open={replaceModalOpen}
        confirmLoading={replaceMutation.isPending}
        onOk={() => replaceMutation.mutate()}
        onCancel={() => setReplaceModalOpen(false)}
        okText="执行更新替换"
        cancelText="取消"
      >
        <Space direction="vertical" style={{ width: '100%' }} size="middle">
          <Alert
            type="info"
            showIcon
            message="版本租约保护与结构 Diff 校验"
            description="新文件先严格校验并写入新物理版本（如 v2）；在途查询继续使用旧版本（如 v1）直到租约释放。若新文件校验失败，将保留原活跃版本且不影响业务。"
          />

          <Upload.Dragger
            multiple={false}
            maxCount={1}
            accept=".xlsx,.csv"
            fileList={replaceFileList}
            beforeUpload={(file) => {
              setReplaceFile(file);
              setReplaceFileList([{ uid: file.uid, name: file.name, status: 'done' }]);
              return false;
            }}
            onRemove={() => {
              setReplaceFile(null);
              setReplaceFileList([]);
            }}
          >
            <p className="ant-upload-drag-icon">
              <InboxOutlined />
            </p>
            <p className="ant-upload-text">选择用于替换的新版本 `.xlsx` / `.csv` 文件</p>
          </Upload.Dragger>

          <Space>
            <Text>CSV 编码：</Text>
            <Select
              style={{ width: 160 }}
              value={csvEncoding}
              onChange={setCsvEncoding}
              options={[
                { label: '自动识别', value: 'AUTO' },
                { label: 'UTF-8', value: 'UTF-8' },
                { label: 'UTF-8-BOM', value: 'UTF-8-BOM' },
                { label: 'GB18030', value: 'GB18030' },
              ]}
            />
          </Space>
        </Space>
      </Modal>
    </Space>
  );
}
