import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Alert,
  Button,
  Card,
  Checkbox,
  Form,
  Input,
  InputNumber,
  Radio,
  Select,
  Space,
  Table,
  Tag,
  Typography,
  Upload,
  message,
} from 'antd';
import type { UploadFile } from 'antd';
import {
  ArrowLeftOutlined,
  CheckCircleOutlined,
  DatabaseOutlined,
  FileExcelOutlined,
  InboxOutlined,
  WarningOutlined,
} from '@ant-design/icons';
import {
  createDatasource,
  createMysqlDataset,
  importDatasetFile,
  listDatasources,
  previewDatasetFile,
  testDatasource,
} from '../../api/datasets';
import { ApiError } from '../../api/client';

const { Title, Text } = Typography;

interface PreviewSheetItem {
  name: string;
  hidden: boolean;
  selected_by_default: boolean;
  row_estimate: number;
  column_count: number;
  skipped_empty_rows: number;
  columns: Array<Record<string, unknown>>;
  sample_rows: Array<Record<string, unknown>>;
}

export function CreateDatasetPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();

  const [mode, setMode] = useState<'FILE' | 'MYSQL'>('FILE');
  const [datasetName, setDatasetName] = useState('');
  const [description, setDescription] = useState('');
  const [timezone, setTimezone] = useState('Asia/Shanghai');

  // File upload & preview state
  const [rawFile, setRawFile] = useState<File | null>(null);
  const [fileList, setFileList] = useState<UploadFile[]>([]);
  const [csvEncoding, setCsvEncoding] = useState<string>('AUTO');
  const [previewData, setPreviewData] = useState<{
    source_type: 'EXCEL' | 'CSV';
    detected_encoding: string | null;
    sheets: PreviewSheetItem[];
    issues: Array<Record<string, unknown>>;
  } | null>(null);
  const [selectedSheets, setSelectedSheets] = useState<string[]>([]);

  // MySQL state
  const [selectedConnId, setSelectedConnId] = useState<string>('NEW');
  const [availableMysqlTables, setAvailableMysqlTables] = useState<
    Array<{ name: string; object_type: string; row_estimate: number; column_count: number }>
  >([]);
  const [selectedMysqlTables, setSelectedMysqlTables] = useState<string[]>([]);
  const [mysqlTested, setMysqlTested] = useState(false);
  const [newConnForm] = Form.useForm();

  const datasourcesQuery = useQuery({
    queryKey: ['datasources'],
    queryFn: () => listDatasources(),
  });

  const datasources = datasourcesQuery.data?.items || [];

  useEffect(() => {
    if (selectedConnId === 'NEW' && datasources.length > 0) {
      setSelectedConnId(datasources[0].id);
    }
  }, [datasources, selectedConnId]);

  const previewMutation = useMutation({
    mutationFn: async (targetFile: File) => {
      const formData = new FormData();
      formData.append('file', targetFile);
      if (csvEncoding !== 'AUTO') {
        formData.append('csv_encoding', csvEncoding);
      }
      return previewDatasetFile(formData);
    },
    onSuccess: (res) => {
      setPreviewData(res);
      const defaults = res.sheets
        .filter((s) => s.selected_by_default)
        .map((s) => s.name);
      setSelectedSheets(defaults);
      if (!datasetName.trim() && rawFile) {
        setDatasetName(rawFile.name.replace(/\.(xlsx|csv)$/i, ''));
      }
      if (res.issues.length > 0) {
        message.warning(`预检发现 ${res.issues.length} 个校验问题，请检查后导入`);
      } else {
        message.success('文件预检完成，未发现阻塞性格式问题');
      }
    },
    onError: (err) => {
      message.error(err instanceof ApiError ? err.message : '文件预检失败');
    },
  });

  const importMutation = useMutation({
    mutationFn: async () => {
      if (!rawFile) throw new Error('请先选择待导入的 Excel 或 CSV 文件');
      if (!datasetName.trim()) throw new Error('请填写数据集名称');
      if (selectedSheets.length === 0) throw new Error('请至少勾选一个需要导入的 Sheet');

      const formData = new FormData();
      formData.append('file', rawFile);
      formData.append('name', datasetName.trim());
      formData.append('description', description.trim());
      formData.append('timezone', timezone);
      if (csvEncoding !== 'AUTO') {
        formData.append('csv_encoding', csvEncoding);
      }
      formData.append('selected_sheets', JSON.stringify(selectedSheets));
      return importDatasetFile(formData);
    },
    onSuccess: (created) => {
      message.success('数据集严格校验并导入成功！');
      void queryClient.invalidateQueries({ queryKey: ['datasets'] });
      void queryClient.invalidateQueries({ queryKey: ['workspace-summary'] });
      void queryClient.invalidateQueries({ queryKey: ['tasks'] });
      navigate(`/datasets/${created.id}`);
    },
    onError: (err) => {
      message.error(err instanceof ApiError ? err.message : (err as Error).message);
    },
  });

  const testMysqlMutation = useMutation({
    mutationFn: async () => {
      const vals = await newConnForm.validateFields();
      return testDatasource({
        host: vals.host,
        port: Number(vals.port),
        database: vals.database,
        username: vals.username,
        password: vals.password,
      });
    },
    onSuccess: (res) => {
      setMysqlTested(true);
      setAvailableMysqlTables(res.available_tables);
      message.success(`只读连通测试成功 (${res.server_version})，发现 ${res.available_tables.length} 张可选表`);
    },
    onError: (err) => {
      setMysqlTested(false);
      message.error(err instanceof ApiError ? err.message : 'MySQL 连接测试失败');
    },
  });

  const createMysqlMutation = useMutation({
    mutationFn: async () => {
      if (!datasetName.trim()) throw new Error('请填写数据集名称');
      let dsConnId = selectedConnId;
      if (dsConnId === 'NEW') {
        const vals = await newConnForm.validateFields();
        const createdConn = await createDatasource({
          name: vals.name || `${vals.host}_${vals.database}`,
          host: vals.host,
          port: Number(vals.port),
          database: vals.database,
          username: vals.username,
          password: vals.password,
        });
        dsConnId = createdConn.id;
        void queryClient.invalidateQueries({ queryKey: ['datasources'] });
      }
      if (selectedMysqlTables.length === 0) {
        throw new Error('请至少选择一张显式授权表或视图');
      }
      return createMysqlDataset({
        name: datasetName.trim(),
        description: description.trim(),
        datasource_id: dsConnId,
        selected_tables: selectedMysqlTables,
        timezone,
      });
    },
    onSuccess: (created) => {
      message.success('MySQL 只读数据集已创建并完成授权范围锁定！');
      void queryClient.invalidateQueries({ queryKey: ['datasets'] });
      void queryClient.invalidateQueries({ queryKey: ['workspace-summary'] });
      navigate(`/datasets/${created.id}`);
    },
    onError: (err) => {
      message.error(err instanceof ApiError ? err.message : (err as Error).message);
    },
  });

  return (
    <Space direction="vertical" size="middle" style={{ width: '100%' }}>
      <Button icon={<ArrowLeftOutlined />} onClick={() => navigate('/datasets')}>
        返回数据集列表
      </Button>

      <Card>
        <Title level={4} style={{ marginTop: 0 }}>
          接入新数据集
        </Title>

        <Space direction="vertical" size="large" style={{ width: '100%' }}>
          <Radio.Group
            optionType="button"
            buttonStyle="solid"
            value={mode}
            onChange={(e) => setMode(e.target.value)}
          >
            <Radio.Button value="FILE">
              <Space>
                <FileExcelOutlined />
                <span>Excel (.xlsx) / CSV 严格上传</span>
              </Space>
            </Radio.Button>
            <Radio.Button value="MYSQL">
              <Space>
                <DatabaseOutlined />
                <span>MySQL 外部只读数据源</span>
              </Space>
            </Radio.Button>
          </Radio.Group>

          <Space wrap style={{ width: '100%' }}>
            <Input
              style={{ width: 320 }}
              addonBefore="数据集名称"
              placeholder="例如：2026 销售订单明细"
              value={datasetName}
              onChange={(e) => setDatasetName(e.target.value)}
            />
            <Input
              style={{ width: 280 }}
              addonBefore="描述"
              placeholder="可选说明"
              value={description}
              onChange={(e) => setDescription(e.target.value)}
            />
            <Select
              style={{ width: 180 }}
              value={timezone}
              onChange={setTimezone}
              options={[
                { label: 'Asia/Shanghai', value: 'Asia/Shanghai' },
                { label: 'UTC', value: 'UTC' },
              ]}
            />
          </Space>

          {mode === 'FILE' ? (
            <Space direction="vertical" size="middle" style={{ width: '100%' }}>
              <Alert
                type="info"
                showIcon
                message="严格数据导入规范"
                description="仅支持 .xlsx 与 .csv；CSV 自动识别 UTF-8 / UTF-8-BOM / GB18030；隐藏 Sheet 默认不勾选；出现重复列名或类型错误将定位报错并阻断正式导入，全空行自动跳过并统计。"
              />

              <Upload.Dragger
                multiple={false}
                maxCount={1}
                accept=".xlsx,.csv"
                fileList={fileList}
                beforeUpload={(file) => {
                  setRawFile(file);
                  setFileList([{ uid: file.uid, name: file.name, status: 'done' }]);
                  previewMutation.mutate(file);
                  return false;
                }}
                onRemove={() => {
                  setRawFile(null);
                  setFileList([]);
                  setPreviewData(null);
                  setSelectedSheets([]);
                }}
              >
                <p className="ant-upload-drag-icon">
                  <InboxOutlined />
                </p>
                <p className="ant-upload-text">点击或拖拽 `.xlsx` / `.csv` 文件到此处进行预检</p>
                <p className="ant-upload-hint">单文件上传上限以服务端安全配置为准，超限会直接拒绝而不截断。</p>
              </Upload.Dragger>

              <Space wrap>
                <Text>CSV 编码选项：</Text>
                <Select
                  style={{ width: 180 }}
                  value={csvEncoding}
                  onChange={(v) => setCsvEncoding(v)}
                  options={[
                    { label: '自动识别', value: 'AUTO' },
                    { label: 'UTF-8', value: 'UTF-8' },
                    { label: 'UTF-8-BOM', value: 'UTF-8-BOM' },
                    { label: 'GB18030', value: 'GB18030' },
                  ]}
                />
                {rawFile && (
                  <Button
                    loading={previewMutation.isPending}
                    onClick={() => previewMutation.mutate(rawFile)}
                  >
                    重新预检文件
                  </Button>
                )}
              </Space>

              {previewData && (
                <>
                  {previewData.detected_encoding && (
                    <Alert
                      type="success"
                      showIcon
                      message={`文件类型：${previewData.source_type} · 识别编码：${previewData.detected_encoding}`}
                    />
                  )}

                  {previewData.issues.length > 0 && (
                    <Alert
                      type="error"
                      showIcon
                      icon={<WarningOutlined />}
                      message={`严格校验发现 ${previewData.issues.length} 个问题（需先修复后才能正式导入）`}
                      description={previewData.issues
                        .slice(0, 5)
                        .map((iss) => JSON.stringify(iss))
                        .join('；')}
                    />
                  )}

                  <Table<PreviewSheetItem>
                    rowKey="name"
                    size="small"
                    pagination={false}
                    dataSource={previewData.sheets}
                    columns={[
                      {
                        title: '导入选择',
                        width: 90,
                        render: (_, rec) => (
                          <Checkbox
                            checked={selectedSheets.includes(rec.name)}
                            onChange={(e) =>
                              setSelectedSheets((prev) =>
                                e.target.checked
                                  ? [...prev, rec.name]
                                  : prev.filter((n) => n !== rec.name)
                              )
                            }
                          />
                        ),
                      },
                      {
                        title: 'Sheet / 表名',
                        dataIndex: 'name',
                        render: (name: string, rec) => (
                          <Space>
                            <Text strong>{name}</Text>
                            {rec.hidden && <Tag color="default">隐藏 Sheet（默认不选）</Tag>}
                          </Space>
                        ),
                      },
                      { title: '预估行数', dataIndex: 'row_estimate', width: 100 },
                      { title: '列数', dataIndex: 'column_count', width: 80 },
                      { title: '跳过全空行', dataIndex: 'skipped_empty_rows', width: 110 },
                    ]}
                  />
                </>
              )}

              <div>
                <Button
                  type="primary"
                  size="large"
                  disabled={!rawFile}
                  loading={importMutation.isPending}
                  onClick={() => importMutation.mutate()}
                >
                  执行严格校验并正式导入
                </Button>
              </div>
            </Space>
          ) : (
            <Space direction="vertical" size="middle" style={{ width: '100%' }}>
              <Alert
                type="info"
                showIcon
                message="MySQL 只读接入安全规范"
                description="系统禁止连接内网/回环危险地址，连接密码将加密保存，仅您显式勾选的表和视图可供 AI 问数查询。"
              />

              <Space wrap>
                <Text strong>选择数据源连接：</Text>
                <Select
                  style={{ width: 340 }}
                  value={selectedConnId}
                  onChange={(v) => {
                    setSelectedConnId(v);
                    setMysqlTested(v !== 'NEW');
                  }}
                  options={[
                    ...datasources.map((c) => ({
                      label: `${c.name} (${c.host}:${c.port}/${c.database})`,
                      value: c.id,
                    })),
                    { label: '+ 新建只读 MySQL 连接', value: 'NEW' },
                  ]}
                />
              </Space>

              {selectedConnId === 'NEW' && (
                <Card size="small" title="新建只读 MySQL 连接（需通过连通测试）">
                  <Form
                    form={newConnForm}
                    layout="inline"
                    initialValues={{
                      name: '业务只读库',
                      host: 'db.example.com',
                      port: 3306,
                      database: 'analytics',
                      username: 'bi_readonly',
                    }}
                    style={{ rowGap: 12 }}
                  >
                    <Form.Item name="name" label="连接名称" rules={[{ required: true }]}>
                      <Input placeholder="业务只读库" />
                    </Form.Item>
                    <Form.Item name="host" label="主机" rules={[{ required: true }]}>
                      <Input placeholder="db.example.com" />
                    </Form.Item>
                    <Form.Item name="port" label="端口" rules={[{ required: true }]}>
                      <InputNumber min={1} max={65535} />
                    </Form.Item>
                    <Form.Item name="database" label="数据库" rules={[{ required: true }]}>
                      <Input />
                    </Form.Item>
                    <Form.Item name="username" label="只读账号" rules={[{ required: true }]}>
                      <Input />
                    </Form.Item>
                    <Form.Item name="password" label="密码" rules={[{ required: true }]}>
                      <Input.Password />
                    </Form.Item>
                    <Form.Item>
                      <Button
                        loading={testMysqlMutation.isPending}
                        onClick={() => testMysqlMutation.mutate()}
                      >
                        测试只读连接
                      </Button>
                    </Form.Item>
                  </Form>
                  {mysqlTested && (
                    <div style={{ marginTop: 10 }}>
                      <Tag color="success" icon={<CheckCircleOutlined />}>
                        连接测试通过
                      </Tag>
                    </div>
                  )}
                </Card>
              )}

              <div>
                <Text strong style={{ display: 'block', marginBottom: 8 }}>
                  显式授权可选表 / 视图（支持输入或选择已探测的表）：
                </Text>
                <Select
                  mode="tags"
                  style={{ width: '100%', maxWidth: 640 }}
                  placeholder="选择或输入要授权的表名（例如 orders, users）"
                  value={selectedMysqlTables}
                  onChange={setSelectedMysqlTables}
                  options={availableMysqlTables.map((t) => ({
                    label: `${t.name} (${t.object_type}, ~${t.row_estimate} 行)`,
                    value: t.name,
                  }))}
                />
              </div>

              <div>
                <Button
                  type="primary"
                  size="large"
                  loading={createMysqlMutation.isPending}
                  onClick={() => createMysqlMutation.mutate()}
                >
                  创建 MySQL 只读数据集
                </Button>
              </div>
            </Space>
          )}
        </Space>
      </Card>
    </Space>
  );
}
