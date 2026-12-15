import { useEffect, useMemo, useRef, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Alert,
  Button,
  Card,
  Checkbox,
  Col,
  Empty,
  Form,
  Input,
  InputNumber,
  Row,
  Segmented,
  Select,
  Space,
  Spin,
  Steps,
  Table,
  Tag,
  Tooltip,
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
  ReloadOutlined,
  SearchOutlined,
  TableOutlined,
  WarningOutlined,
} from '@ant-design/icons';
import {
  createDatasource,
  createMysqlDataset,
  importDatasetFile,
  listDatasources,
  listDatasourceTables,
  previewDatasetFile,
  testDatasource,
  type MysqlAvailableTableDto,
  type PreviewColumnDto,
  type PreviewValidationIssueDto,
} from '../../api/datasets';
import { ApiError } from '../../api/client';

const { Title, Text } = Typography;

interface CreateDatasetLocationState {
  mode?: 'FILE' | 'MYSQL';
  datasourceId?: string;
}

interface PreviewSheetItem {
  name: string;
  hidden: boolean;
  selected_by_default: boolean;
  row_estimate: number;
  column_count: number;
  skipped_empty_rows: number;
  columns: PreviewColumnDto[];
  sample_rows: Array<Record<string, unknown>>;
}

interface MysqlConnFormValues {
  name: string;
  host: string;
  port: number;
  database: string;
  username: string;
  password: string;
}

function MysqlTableLinks({ tables, selected, onAdd }: {
  tables: MysqlAvailableTableDto[];
  selected: string[];
  onAdd: (name: string) => void;
}) {
  const links = useMemo(() => {
    const available = new Set(tables.map(t => t.name));
    const picked = new Set(selected);
    const neighbors = new Map<string, Set<string>>(selected.map(name => [name, new Set()]));
    const suggestions = new Map<string, string[]>();
    const paths: string[] = [];
    for (const table of tables) {
      for (const fk of table.foreign_keys ?? []) {
        const from = table.name;
        const to = fk.target_table;
        if (from === to || !available.has(to) || (!picked.has(from) && !picked.has(to))) continue;
        const path = fk.columns.map((col, i) => `${from}.${col} → ${to}.${fk.target_columns[i]}`).join('、');
        if (picked.has(from) && picked.has(to)) {
          paths.push(path);
          neighbors.get(from)?.add(to);
          neighbors.get(to)?.add(from);
        } else {
          const name = picked.has(from) ? to : from;
          const reasons = suggestions.get(name) ?? [];
          reasons.push(path);
          suggestions.set(name, reasons);
        }
      }
    }
    const visited = new Set<string>();
    let groups = 0;
    for (const name of selected) {
      if (visited.has(name)) continue;
      groups++;
      const stack = [name];
      while (stack.length) {
        const item = stack.pop()!;
        if (visited.has(item)) continue;
        visited.add(item);
        neighbors.get(item)?.forEach(next => stack.push(next));
      }
    }
    return { paths, groups, suggestions: Array.from(suggestions) };
  }, [tables, selected]);

  return (
    <div style={{ padding: '10px 14px', background: '#F8FAFC', border: '1px solid #E2E8F0',
      borderRadius: 8, fontSize: 13, color: '#4B5563', overflowWrap: 'anywhere' }}>
      {selected.length < 2
        ? selected.length === 0 ? '先选择一张业务表，系统会根据数据库外键推荐相关表。'
          : links.suggestions.length ? '可直接创建单表数据集，也可加入相关表一起分析。'
          : '未发现直接外键。需要联合分析时，可继续勾选其他表，创建后配置关联。'
        : links.groups > 1
          ? `已选 ${selected.length} 张表，按外键分为 ${links.groups} 组。可补选中间表，或创建后手动配置跨组关系。`
          : `已选 ${selected.length} 张表。创建后请核对并启用关系，再进行跨表问数。`}
      {links.paths.length > 0 && (
        <details style={{ marginTop: 6 }}>
          <summary style={{ cursor: 'pointer' }}>查看待确认的关联（{links.paths.length}）</summary>
          {links.paths.map((path, i) => <div key={i}>{path}</div>)}
        </details>
      )}
      {links.suggestions.length > 0 && (
        <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8,
          marginTop: 8, maxHeight: 96, overflowY: 'auto' }}>
          <Text strong>外键关联表</Text>
          {links.suggestions.map(([name, reasons]) => (
            <Tooltip key={name} title={reasons.join('；')}>
              <Button size="small" onClick={() => onAdd(name)}>加入 {name}</Button>
            </Tooltip>
          ))}
        </div>
      )}
    </div>
  );
}

export function CreateDatasetPage() {
  const navigate = useNavigate();
  const location = useLocation();
  const queryClient = useQueryClient();
  const navState = (location.state as CreateDatasetLocationState | null) || null;

  const [step, setStep] = useState<number>(navState?.mode ? 1 : 0);
  const [mode, setMode] = useState<'FILE' | 'MYSQL'>(navState?.mode || 'FILE');

  // Metadata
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
    issues: PreviewValidationIssueDto[];
  } | null>(null);
  const [selectedSheets, setSelectedSheets] = useState<string[]>([]);
  const [filePreviewTab, setFilePreviewTab] = useState<'columns' | 'samples'>('columns');
  const [asyncImport, setAsyncImport] = useState(false);

  // MySQL state
  const [connSourceMode, setConnSourceMode] = useState<'EXISTING' | 'NEW'>(
    navState?.datasourceId ? 'EXISTING' : 'NEW'
  );
  const [selectedConnId, setSelectedConnId] = useState<string | undefined>(navState?.datasourceId);
  const [availableMysqlTables, setAvailableMysqlTables] = useState<MysqlAvailableTableDto[]>([]);
  const [selectedMysqlTables, setSelectedMysqlTables] = useState<string[]>([]);
  // The connection form unmounts when the table picker opens. Keep only the
  // validated connection in memory, outside query cache and navigation state.
  const testedConnection = useRef<MysqlConnFormValues | null>(null);
  const connectionChoiceMade = useRef(false);
  const [mysqlTested, setMysqlTested] = useState(false);
  const resetConnection = () => {
    testedConnection.current = null;
    setMysqlTested(false);
    setMysqlServerVersion('');
    setAvailableMysqlTables([]);
    setSelectedMysqlTables([]);
  };
  const [mysqlServerVersion, setMysqlServerVersion] = useState<string>('');
  const [newConnForm] = Form.useForm<MysqlConnFormValues>();

  // Step 3 table/sheet picker state
  const [tableSearch, setTableSearch] = useState('');
  const [previewTargetName, setPreviewTargetName] = useState<string | undefined>(undefined);
  const autoLoadedConnRef = useRef<string | null>(null);

  const datasourcesQuery = useQuery({
    queryKey: ['datasources'],
    queryFn: () => listDatasources(),
  });

  const datasources = datasourcesQuery.data?.items || [];

  useEffect(() => {
    if (!connectionChoiceMade.current && !navState?.datasourceId && datasources.length > 0 && connSourceMode === 'NEW' && !mysqlTested) {
      connectionChoiceMade.current = true;
      setConnSourceMode('EXISTING');
      setSelectedConnId(datasources[0].id);
    }
  }, [datasources, navState?.datasourceId, connSourceMode, mysqlTested]);

  const previewMutation = useMutation({
    mutationFn: async ({ file, encoding }: { file: File; encoding: string }) => {
      const formData = new FormData();
      formData.append('file', file);
      if (encoding !== 'AUTO') {
        formData.append('csv_encoding', encoding);
      }
      return previewDatasetFile(formData);
    },
    onSuccess: (res, variables) => {
      setPreviewData(res);
      const defaults = res.sheets.filter((s) => s.selected_by_default).map((s) => s.name);
      setSelectedSheets(defaults);
      setPreviewTargetName(defaults[0] || res.sheets[0]?.name);
      setAsyncImport(variables.file.size >= 5 * 1024 * 1024);
      if (!datasetName.trim()) {
        setDatasetName(variables.file.name.replace(/\.(xlsx|csv)$/i, ''));
      }
      if (res.issues.length > 0) {
        message.warning(`文件校验发现 ${res.issues.length} 个问题，请查看下方明细`);
      }
    },
    onError: (err) => {
      setPreviewData(null);
      setSelectedSheets([]);
      message.error(err instanceof ApiError ? err.message : '文件解析失败');
    },
  });

  const loadExistingTablesMutation = useMutation({
    mutationFn: (datasourceId: string) => listDatasourceTables(datasourceId),
    onSuccess: (res, datasourceId) => {
      setAvailableMysqlTables(res.items);
      setSelectedMysqlTables([]);
      setPreviewTargetName(res.items[0]?.name);
      const matchedConn = datasources.find((c) => c.id === datasourceId);
      if (!datasetName.trim()) {
        setDatasetName(matchedConn?.name || res.database || '');
      }
      setStep(2);
    },
    onError: (err) => {
      message.error(err instanceof ApiError ? err.message : '读取数据库表结构失败');
    },
  });

  // Auto-load tables when navigated from "MySQL 连接管理 -> 新建数据集"
  useEffect(() => {
    if (
      navState?.mode === 'MYSQL' &&
      navState?.datasourceId &&
      autoLoadedConnRef.current !== navState.datasourceId
    ) {
      autoLoadedConnRef.current = navState.datasourceId;
      setConnSourceMode('EXISTING');
      setSelectedConnId(navState.datasourceId);
      loadExistingTablesMutation.mutate(navState.datasourceId);
    }
  }, [navState?.mode, navState?.datasourceId]);

  const testMysqlMutation = useMutation({
    mutationFn: async () => {
      resetConnection();
      const vals = await newConnForm.validateFields();
      const config = {
        host: vals.host.trim(),
        port: Number(vals.port),
        database: vals.database.trim(),
        username: vals.username.trim(),
        password: vals.password,
      };
      const res = await testDatasource(config);
      testedConnection.current = { ...config, name: vals.name.trim() };
      return res;
    },
    onSuccess: (res) => {
      setMysqlTested(true);
      setMysqlServerVersion(res.server_version || '');
      setAvailableMysqlTables(res.available_tables);
      setSelectedMysqlTables([]);
      setPreviewTargetName(res.available_tables[0]?.name);
      if (!datasetName.trim()) setDatasetName(testedConnection.current?.name ?? '');
      if (res.available_tables.length === 0) {
        message.warning('连接成功，但未探测到可读的数据表或视图');
      } else {
        message.success(`连接测试通过，发现 ${res.available_tables.length} 个表/视图`);
      }
    },
    onError: (err) => {
      setMysqlTested(false);
      setMysqlServerVersion('');
      setAvailableMysqlTables([]);
      message.error(err instanceof ApiError ? err.message : 'MySQL 连接测试失败');
    },
  });

  const importMutation = useMutation({
    mutationFn: async () => {
      if (!rawFile) throw new Error('请先选择待导入的文件');
      if (!datasetName.trim()) throw new Error('请填写数据集名称');
      if (selectedSheets.length === 0) throw new Error('请至少选择一个工作表');

      const formData = new FormData();
      formData.append('file', rawFile);
      formData.append('name', datasetName.trim());
      formData.append('description', description.trim());
      formData.append('timezone', timezone);
      if (csvEncoding !== 'AUTO') {
        formData.append('csv_encoding', csvEncoding);
      }
      formData.append('selected_sheets', JSON.stringify(selectedSheets));
      if (asyncImport) {
        formData.append('async_mode', 'true');
      }
      return importDatasetFile(formData);
    },
    onSuccess: (created) => {
      void queryClient.invalidateQueries({ queryKey: ['datasets'] });
      void queryClient.invalidateQueries({ queryKey: ['workspace-summary'] });
      void queryClient.invalidateQueries({ queryKey: ['tasks'] });
      if (!('id' in created)) {
        message.success('已提交后台导入任务，可在右上角任务中心查看进度');
        navigate('/datasets');
        return;
      }
      message.success('数据集创建成功');
      navigate(`/datasets/${created.id}`);
    },
    onError: (err) => {
      message.error(err instanceof ApiError ? err.message : (err as Error).message);
    },
  });

  const createMysqlMutation = useMutation({
    mutationFn: async () => {
      if (!datasetName.trim()) throw new Error('请填写数据集名称');
      if (selectedMysqlTables.length === 0) {
        throw new Error('请至少选择一张数据表或视图');
      }

      let dsConnId = selectedConnId;
      if (connSourceMode === 'NEW') {
        const config = testedConnection.current;
        if (!config) throw new Error('连接信息已失效，请返回上一步重新测试连接');
        const createdConn = await createDatasource(config);
        dsConnId = createdConn.id;
        // If dataset creation fails, retry against the saved connection.
        testedConnection.current = null;
        newConnForm.setFieldValue('password', undefined);
        setSelectedConnId(dsConnId);
        setConnSourceMode('EXISTING');
        void queryClient.invalidateQueries({ queryKey: ['datasources'] });
      }
      if (!dsConnId) {
        throw new Error('请选择或新建一个 MySQL 连接');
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
      message.success('MySQL 数据集创建成功');
      void queryClient.invalidateQueries({ queryKey: ['datasets'] });
      void queryClient.invalidateQueries({ queryKey: ['datasources'] });
      void queryClient.invalidateQueries({ queryKey: ['workspace-summary'] });
      if (created.table_count > 1) {
        navigate(`/semantics?datasetId=${encodeURIComponent(created.id)}&tab=relations`);
      } else {
        navigate(`/datasets/${created.id}`);
      }
    },
    onError: (err) => {
      message.error(err instanceof ApiError ? err.message : (err as Error).message);
    },
  });

  const totalEstimatedFileRows = useMemo(
    () => (previewData?.sheets || []).reduce((acc, s) => acc + s.row_estimate, 0),
    [previewData]
  );

  const totalSkippedEmptyRows = useMemo(
    () => (previewData?.sheets || []).reduce((acc, s) => acc + s.skipped_empty_rows, 0),
    [previewData]
  );

  const isCsvFile = useMemo(() => {
    if (previewData?.source_type === 'CSV') return true;
    return Boolean(rawFile && rawFile.name.toLowerCase().endsWith('.csv'));
  }, [previewData, rawFile]);

  const filteredMysqlTables = useMemo(() => {
    const kw = tableSearch.trim().toLowerCase();
    if (!kw) return availableMysqlTables;
    return availableMysqlTables.filter(
      (t) =>
        t.name.toLowerCase().includes(kw) ||
        (t.comment || '').toLowerCase().includes(kw)
    );
  }, [availableMysqlTables, tableSearch]);

  const filteredFileSheets = useMemo(() => {
    const sheets = previewData?.sheets || [];
    const kw = tableSearch.trim().toLowerCase();
    if (!kw) return sheets;
    return sheets.filter((s) => s.name.toLowerCase().includes(kw));
  }, [previewData, tableSearch]);

  const activeMysqlTable = useMemo(() => {
    if (!availableMysqlTables.length) return undefined;
    return (
      availableMysqlTables.find((t) => t.name === previewTargetName) ||
      availableMysqlTables[0]
    );
  }, [availableMysqlTables, previewTargetName]);

  const activeFileSheet = useMemo(() => {
    const sheets = previewData?.sheets || [];
    if (!sheets.length) return undefined;
    return sheets.find((s) => s.name === previewTargetName) || sheets[0];
  }, [previewData, previewTargetName]);

  const handleToggleItem = (name: string, checked: boolean) => {
    if (mode === 'MYSQL') {
      setSelectedMysqlTables((prev) =>
        checked ? (prev.includes(name) ? prev : [...prev, name]) : prev.filter((item) => item !== name)
      );
    } else {
      setSelectedSheets((prev) =>
        checked ? (prev.includes(name) ? prev : [...prev, name]) : prev.filter((item) => item !== name)
      );
    }
  };

  const handleSelectAllItems = () => {
    if (mode === 'MYSQL') {
      const visibleNames = filteredMysqlTables.map((t) => t.name);
      setSelectedMysqlTables((prev) => Array.from(new Set([...prev, ...visibleNames])));
    } else {
      const visibleNames = filteredFileSheets.map((s) => s.name);
      setSelectedSheets((prev) => Array.from(new Set([...prev, ...visibleNames])));
    }
  };

  const handleClearAllItems = () => {
    if (mode === 'MYSQL') {
      const visibleSet = new Set(filteredMysqlTables.map((t) => t.name));
      setSelectedMysqlTables((prev) => prev.filter((n) => !visibleSet.has(n)));
    } else {
      const visibleSet = new Set(filteredFileSheets.map((s) => s.name));
      setSelectedSheets((prev) => prev.filter((n) => !visibleSet.has(n)));
    }
  };

  const handleStep2Next = () => {
    setTableSearch('');
    if (mode === 'FILE') {
      if (!previewData || previewData.issues.length > 0) return;
      setPreviewTargetName(selectedSheets[0] || previewData.sheets[0]?.name);
      setStep(2);
      return;
    }

    if (connSourceMode === 'EXISTING') {
      if (!selectedConnId) {
        message.warning('请选择一个 MySQL 连接');
        return;
      }
      loadExistingTablesMutation.mutate(selectedConnId);
    } else {
      if (!mysqlTested || availableMysqlTables.length === 0) {
        message.warning('请先完成连接测试并确保库中存在可读表');
        return;
      }
      setPreviewTargetName(availableMysqlTables[0]?.name);
      setStep(2);
    }
  };

  const selectedCount = mode === 'MYSQL' ? selectedMysqlTables.length : selectedSheets.length;
  const totalCount =
    mode === 'MYSQL' ? availableMysqlTables.length : (previewData?.sheets.length ?? 0);
  const canSubmit = Boolean(datasetName.trim()) && selectedCount > 0;
  const isSubmitting = importMutation.isPending || createMysqlMutation.isPending;

  return (
    <div style={{ maxWidth: 1120, margin: '0 auto' }}>
      <Space direction="vertical" size={16} style={{ width: '100%' }}>
        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            flexWrap: 'wrap',
            gap: 12,
          }}
        >
          <Space size={12}>
            <Button icon={<ArrowLeftOutlined />} onClick={() => navigate('/datasets')}>
              返回数据集列表
            </Button>
            <Title level={4} style={{ margin: 0, letterSpacing: '-0.02em' }}>
              接入数据集
            </Title>
          </Space>
        </div>

        <Card styles={{ body: { padding: '20px 24px' } }}>
          <Steps
            current={step}
            size="small"
            style={{ marginBottom: 28, maxWidth: 720 }}
            items={[
              { title: '选择来源' },
              { title: mode === 'FILE' ? '上传文件' : '配置连接' },
              { title: '选择数据表与确认' },
            ]}
          />

          {/* Step 1: Source Type */}
          {step === 0 && (
            <Space direction="vertical" size={24} style={{ width: '100%' }}>
              <Row gutter={[16, 16]}>
                <Col xs={24} md={12}>
                  <div
                    className={`dp-source-card ${mode === 'FILE' ? 'is-selected' : ''}`}
                    onClick={() => setMode('FILE')}
                  >
                    <Space align="start" size={14}>
                      <span
                        className="dp-icon-badge"
                        style={{
                          width: 40,
                          height: 40,
                          borderRadius: 10,
                          fontSize: 18,
                          background: 'var(--dp-sky-bg)',
                          color: 'var(--dp-sky-fg)',
                        }}
                      >
                        <FileExcelOutlined />
                      </span>
                      <div>
                        <Text strong style={{ fontSize: 15, display: 'block', marginBottom: 6 }}>
                          Excel / CSV 文件
                        </Text>
                        <Text type="secondary" style={{ fontSize: 13, lineHeight: 1.6 }}>
                          上传本地 .xlsx 或 .csv 表格，支持多工作表解析、字段类型推断与样例预览。
                        </Text>
                      </div>
                    </Space>
                  </div>
                </Col>

                <Col xs={24} md={12}>
                  <div
                    className={`dp-source-card ${mode === 'MYSQL' ? 'is-selected' : ''}`}
                    onClick={() => setMode('MYSQL')}
                  >
                    <Space align="start" size={14}>
                      <span
                        className="dp-icon-badge"
                        style={{
                          width: 40,
                          height: 40,
                          borderRadius: 10,
                          fontSize: 18,
                          background: 'var(--dp-slate-bg)',
                          color: 'var(--dp-slate-fg)',
                        }}
                      >
                        <DatabaseOutlined />
                      </span>
                      <div>
                        <Text strong style={{ fontSize: 15, display: 'block', marginBottom: 6 }}>
                          MySQL 数据库
                        </Text>
                        <Text type="secondary" style={{ fontSize: 13, lineHeight: 1.6 }}>
                          只读连接外部 MySQL 数据库，支持复用已有连接并按表精细授权。
                        </Text>
                      </div>
                    </Space>
                  </div>
                </Col>
              </Row>

              <div style={{ display: 'flex', justifyContent: 'flex-end' }}>
                <Button type="primary" onClick={() => setStep(1)}>
                  下一步
                </Button>
              </div>
            </Space>
          )}

          {/* Step 2: Configure Data Source */}
          {step === 1 && mode === 'FILE' && (
            <Space direction="vertical" size={16} style={{ width: '100%' }}>
              <Upload.Dragger
                multiple={false}
                maxCount={1}
                accept=".xlsx,.csv"
                fileList={fileList}
                beforeUpload={(file) => {
                  setRawFile(file);
                  setFileList([{ uid: file.uid, name: file.name, status: 'done' }]);
                  previewMutation.mutate({ file, encoding: csvEncoding });
                  return false;
                }}
                onRemove={() => {
                  setRawFile(null);
                  setFileList([]);
                  setPreviewData(null);
                  setSelectedSheets([]);
                  setPreviewTargetName(undefined);
                }}
              >
                <p className="ant-upload-drag-icon">
                  <InboxOutlined />
                </p>
                <p className="ant-upload-text">点击或拖拽 .xlsx / .csv 文件到此处上传并预检</p>
                <p className="ant-upload-hint">
                  自动识别工作表结构、列数据类型与 CSV 编码，隐藏工作表默认不选中
                </p>
              </Upload.Dragger>

              {(isCsvFile || rawFile) && (
                <div
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'space-between',
                    flexWrap: 'wrap',
                    gap: 12,
                  }}
                >
                  {isCsvFile ? (
                    <Space size={8}>
                      <Text type="secondary" style={{ fontSize: 13 }}>
                        CSV 编码：
                      </Text>
                      <Select
                        size="small"
                        style={{ width: 150 }}
                        value={csvEncoding}
                        onChange={(val) => {
                          setCsvEncoding(val);
                          if (rawFile) {
                            previewMutation.mutate({ file: rawFile, encoding: val });
                          }
                        }}
                        options={[
                          { label: '自动识别', value: 'AUTO' },
                          { label: 'UTF-8', value: 'UTF-8' },
                          { label: 'UTF-8-BOM', value: 'UTF-8-BOM' },
                          { label: 'GB18030', value: 'GB18030' },
                        ]}
                      />
                    </Space>
                  ) : (
                    <span />
                  )}

                  {rawFile && (
                    <Button
                      size="small"
                      icon={<ReloadOutlined />}
                      loading={previewMutation.isPending}
                      onClick={() => previewMutation.mutate({ file: rawFile, encoding: csvEncoding })}
                    >
                      重新校验
                    </Button>
                  )}
                </div>
              )}

              {previewMutation.isPending && (
                <div style={{ textAlign: 'center', padding: 24 }}>
                  <Spin tip="正在解析文件结构..." />
                </div>
              )}

              {previewData && !previewMutation.isPending && (
                <>
                  <div
                    style={{
                      display: 'flex',
                      flexWrap: 'wrap',
                      gap: 16,
                      padding: '10px 14px',
                      background: '#F8FAFC',
                      border: '1px solid var(--dp-border)',
                      borderRadius: 8,
                      fontSize: 13,
                    }}
                  >
                    <span>
                      格式：<Text strong>{previewData.source_type === 'CSV' ? 'CSV' : 'Excel'}</Text>
                    </span>
                    {previewData.detected_encoding && (
                      <span>
                        识别编码：<Text strong>{previewData.detected_encoding}</Text>
                      </span>
                    )}
                    <span>
                      工作表：<Text strong>{previewData.sheets.length} 个</Text>
                    </span>
                    <span>
                      预估总行数：<Text strong>{totalEstimatedFileRows.toLocaleString()}</Text>
                    </span>
                    {totalSkippedEmptyRows > 0 && (
                      <span>
                        已跳过空行：<Text strong>{totalSkippedEmptyRows}</Text>
                      </span>
                    )}
                  </div>

                  {previewData.issues.length > 0 && (
                    <Alert
                      type="error"
                      showIcon
                      icon={<WarningOutlined />}
                      message={`发现 ${previewData.issues.length} 个数据校验问题，修复后方可继续`}
                      description={
                        <Table<PreviewValidationIssueDto>
                          size="small"
                          rowKey={(r, i) => `${r.sheet}-${r.row_number}-${r.column}-${i}`}
                          pagination={false}
                          dataSource={previewData.issues.slice(0, 10)}
                          style={{ marginTop: 8 }}
                          columns={[
                            { title: '工作表', dataIndex: 'sheet', width: 120 },
                            {
                              title: '行号',
                              dataIndex: 'row_number',
                              width: 70,
                              render: (v: number | null) => (v !== null ? v : '表头'),
                            },
                            {
                              title: '列名',
                              dataIndex: 'column',
                              width: 140,
                              render: (v: string | null) => v || '—',
                            },
                            { title: '问题说明', dataIndex: 'message' },
                          ]}
                        />
                      }
                    />
                  )}
                </>
              )}

              <div style={{ display: 'flex', justifyContent: 'space-between', marginTop: 8 }}>
                <Button onClick={() => setStep(0)}>上一步</Button>
                <Button
                  type="primary"
                  disabled={!previewData || previewData.issues.length > 0 || previewMutation.isPending}
                  onClick={handleStep2Next}
                >
                  下一步（选择工作表）
                </Button>
              </div>
            </Space>
          )}

          {step === 1 && mode === 'MYSQL' && (
            <Space direction="vertical" size={16} style={{ width: '100%' }}>
              {datasources.length > 0 && (
                <Segmented
                  value={connSourceMode}
                  disabled={testMysqlMutation.isPending || loadExistingTablesMutation.isPending}
                  onChange={(val) => {
                    connectionChoiceMade.current = true;
                    resetConnection();
                    setConnSourceMode(val as 'EXISTING' | 'NEW');
                  }}
                  options={[
                    { label: `选择已有连接 (${datasources.length})`, value: 'EXISTING' },
                    { label: '新建连接', value: 'NEW' },
                  ]}
                />
              )}

              {connSourceMode === 'EXISTING' && datasources.length > 0 ? (
                <Space direction="vertical" size={10} style={{ width: '100%' }}>
                  {datasources.map((conn) => {
                    const selected = conn.id === selectedConnId;
                    return (
                      <div
                        key={conn.id}
                        className={`dp-conn-card ${selected ? 'is-selected' : ''}`}
                        onClick={() => setSelectedConnId(conn.id)}
                      >
                        <Space size={12}>
                          <span
                            className="dp-icon-badge"
                            style={{
                              width: 34,
                              height: 34,
                              borderRadius: 8,
                              background: selected ? '#DBEAFE' : 'var(--dp-slate-bg)',
                              color: selected ? 'var(--dp-primary)' : 'var(--dp-slate-fg)',
                            }}
                          >
                            <DatabaseOutlined />
                          </span>
                          <div>
                            <Text strong style={{ display: 'block', fontSize: 14 }}>
                              {conn.name}
                            </Text>
                            <Text type="secondary" style={{ fontSize: 12.5 }}>
                              {conn.host}:{conn.port}/{conn.database} · 账号 {conn.username}
                            </Text>
                          </div>
                        </Space>
                        <Space size={8}>
                          <Tag color={conn.status === 'CONNECTED' ? 'success' : 'error'}>
                            {conn.status === 'CONNECTED' ? '连通' : '异常'}
                          </Tag>
                          {selected && <CheckCircleOutlined style={{ color: 'var(--dp-primary)' }} />}
                        </Space>
                      </div>
                    );
                  })}
                </Space>
              ) : (
                <div>
                  <Form<MysqlConnFormValues>
                    form={newConnForm}
                    layout="vertical"
                    initialValues={{ port: 3306 }}
                    disabled={testMysqlMutation.isPending}
                    onValuesChange={() => {
                      connectionChoiceMade.current = true;
                      resetConnection();
                    }}
                  >
                    <Row gutter={16}>
                      <Col xs={24} md={12}>
                        <Form.Item
                          name="name"
                          label="连接名称"
                          rules={[{ required: true, whitespace: true, message: '请输入连接名称' }]}
                        >
                          <Input placeholder="例如：业务订单只读库" />
                        </Form.Item>
                      </Col>
                      <Col xs={24} md={12}>
                        <Form.Item
                          name="database"
                          label="数据库名"
                          rules={[{ required: true, whitespace: true, message: '请输入数据库名' }]}
                        >
                          <Input placeholder="例如：sales_analytics" />
                        </Form.Item>
                      </Col>
                      <Col xs={24} md={16}>
                        <Form.Item
                          name="host"
                          label="主机地址"
                          rules={[{ required: true, whitespace: true, message: '请输入主机地址' }]}
                        >
                          <Input placeholder="例如：rm-xxx.mysql.rds.aliyuncs.com" />
                        </Form.Item>
                      </Col>
                      <Col xs={24} md={8}>
                        <Form.Item
                          name="port"
                          label="端口"
                          rules={[{ required: true, message: '请输入端口' }]}
                        >
                          <InputNumber style={{ width: '100%' }} min={1} max={65535} />
                        </Form.Item>
                      </Col>
                      <Col xs={24} md={12}>
                        <Form.Item
                          name="username"
                          label="只读账号"
                          rules={[{ required: true, whitespace: true, message: '请输入只读账号' }]}
                        >
                          <Input placeholder="输入只读数据库账号" autoComplete="off" />
                        </Form.Item>
                      </Col>
                      <Col xs={24} md={12}>
                        <Form.Item
                          name="password"
                          label="密码"
                          rules={[{ required: true, message: '请输入密码' }]}
                        >
                          <Input.Password placeholder="输入密码" autoComplete="new-password" />
                        </Form.Item>
                      </Col>
                    </Row>
                  </Form>

                  <Text type="secondary" style={{ fontSize: 12.5, display: 'block', marginBottom: 12 }}>
                    连接凭证将加密保存，且仅执行只读查询。
                  </Text>

                  {mysqlTested && availableMysqlTables.length > 0 && (
                    <Space size={8} style={{ color: '#047857', fontSize: 13 }}>
                      <CheckCircleOutlined />
                      <span>
                        连接测试通过
                        {mysqlServerVersion ? ` (${mysqlServerVersion})` : ''}
                        ，已探测到 {availableMysqlTables.length} 个表/视图
                      </span>
                    </Space>
                  )}

                  {mysqlTested && availableMysqlTables.length === 0 && (
                    <Alert
                      type="warning"
                      showIcon
                      message="连接成功，但当前数据库下未发现可读的数据表或视图，请检查只读账号权限。"
                    />
                  )}
                </div>
              )}

              <div
                style={{
                  display: 'flex',
                  justifyContent: 'space-between',
                  alignItems: 'center',
                  flexWrap: 'wrap',
                  gap: 8,
                  marginTop: 8,
                }}
              >
                <Button disabled={testMysqlMutation.isPending || loadExistingTablesMutation.isPending} onClick={() => setStep(0)}>上一步</Button>
                <Space>
                  {connSourceMode === 'NEW' && (
                    <Button
                      loading={testMysqlMutation.isPending}
                      onClick={() => testMysqlMutation.mutate()}
                    >
                      测试连接
                    </Button>
                  )}
                  <Button
                    type="primary"
                    loading={loadExistingTablesMutation.isPending}
                    disabled={
                      connSourceMode === 'EXISTING'
                        ? !selectedConnId
                        : !mysqlTested || availableMysqlTables.length === 0
                    }
                    onClick={handleStep2Next}
                  >
                    下一步（选择数据表）
                  </Button>
                </Space>
              </div>
            </Space>
          )}

          {/* Step 3: Pick Tables/Sheets & Confirm */}
          {step === 2 && (
            <Space direction="vertical" size={16} style={{ width: '100%' }}>
              <Row gutter={[12, 12]}>
                <Col xs={24} md={10}>
                  <Text type="secondary" style={{ fontSize: 12, display: 'block', marginBottom: 4 }}>
                    数据集名称 <span style={{ color: '#DC2626' }}>*</span>
                  </Text>
                  <Input
                    placeholder="输入数据集名称"
                    value={datasetName}
                    onChange={(e) => setDatasetName(e.target.value)}
                  />
                </Col>
                <Col xs={24} md={9}>
                  <Text type="secondary" style={{ fontSize: 12, display: 'block', marginBottom: 4 }}>
                    描述（可选）
                  </Text>
                  <Input
                    placeholder="简要说明数据用途或业务口径"
                    value={description}
                    onChange={(e) => setDescription(e.target.value)}
                  />
                </Col>
                <Col xs={24} md={5}>
                  <Text type="secondary" style={{ fontSize: 12, display: 'block', marginBottom: 4 }}>
                    时区
                  </Text>
                  <Select
                    style={{ width: '100%' }}
                    value={timezone}
                    onChange={setTimezone}
                    options={[
                      { label: 'Asia/Shanghai', value: 'Asia/Shanghai' },
                      { label: 'UTC', value: 'UTC' },
                    ]}
                  />
                </Col>
              </Row>

              {mode === 'MYSQL' && (
                <MysqlTableLinks tables={availableMysqlTables} selected={selectedMysqlTables}
                  onAdd={(name) => { handleToggleItem(name, true); setPreviewTargetName(name); setTableSearch(''); }}
                />
              )}
              <div className="dp-table-picker-grid">
                {/* Left pane: Table/Sheet Checklist */}
                <div className="dp-table-picker-pane">
                  <div
                    style={{
                      padding: '10px 12px',
                      borderBottom: '1px solid var(--dp-border)',
                      background: '#F9FAFB',
                    }}
                  >
                    <Space direction="vertical" size={8} style={{ width: '100%' }}>
                      <div style={{ display: 'flex', gap: 6 }}>
                        <Input
                          size="small"
                          allowClear
                          prefix={<SearchOutlined style={{ color: 'var(--dp-text-muted)' }} />}
                          placeholder={mode === 'MYSQL' ? '搜索表名或注释...' : '搜索工作表名称...'}
                          value={tableSearch}
                          onChange={(e) => setTableSearch(e.target.value)}
                        />
                        {mode === 'MYSQL' && connSourceMode === 'EXISTING' && selectedConnId && (
                          <Tooltip title="刷新表列表">
                            <Button
                              size="small"
                              icon={<ReloadOutlined />}
                              loading={loadExistingTablesMutation.isPending}
                              onClick={() => loadExistingTablesMutation.mutate(selectedConnId)}
                            />
                          </Tooltip>
                        )}
                      </div>
                      <div
                        style={{
                          display: 'flex',
                          justifyContent: 'space-between',
                          alignItems: 'center',
                          fontSize: 12,
                        }}
                      >
                        <Text type="secondary" style={{ fontSize: 12 }}>
                          已选 {selectedCount} / {totalCount}
                        </Text>
                        <Space size={8}>
                          <Button type="link" size="small" style={{ padding: 0 }} onClick={handleSelectAllItems}>
                            全选
                          </Button>
                          <Button type="link" size="small" style={{ padding: 0 }} onClick={handleClearAllItems}>
                            清空
                          </Button>
                        </Space>
                      </div>
                    </Space>
                  </div>

                  <div style={{ flex: 1, overflowY: 'auto', maxHeight: 420 }}>
                    {mode === 'MYSQL' ? (
                      filteredMysqlTables.length === 0 ? (
                        <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="无匹配数据表" />
                      ) : (
                        filteredMysqlTables.map((tbl) => {
                          const checked = selectedMysqlTables.includes(tbl.name);
                          const active = activeMysqlTable?.name === tbl.name;
                          return (
                            <div
                              key={tbl.name}
                              className={`dp-table-picker-row ${active ? 'is-active' : ''}`}
                              onClick={() => setPreviewTargetName(tbl.name)}
                            >
                              <Checkbox
                                checked={checked}
                                onClick={(e) => e.stopPropagation()}
                                onChange={(e) => handleToggleItem(tbl.name, e.target.checked)}
                              />
                              <div style={{ minWidth: 0, flex: 1 }}>
                                <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                                  <Text strong ellipsis style={{ fontSize: 13 }}>
                                    {tbl.name}
                                  </Text>
                                  {tbl.object_type === 'VIEW' && <Tag>视图</Tag>}
                                </div>
                                <Text type="secondary" style={{ fontSize: 11.5, display: 'block' }}>
                                  ~{tbl.row_estimate.toLocaleString()} 行 · {tbl.column_count} 列
                                </Text>
                                {tbl.comment && (
                                  <Text type="secondary" ellipsis style={{ fontSize: 11.5, display: 'block' }}>
                                    {tbl.comment}
                                  </Text>
                                )}
                              </div>
                            </div>
                          );
                        })
                      )
                    ) : filteredFileSheets.length === 0 ? (
                      <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="无匹配工作表" />
                    ) : (
                      filteredFileSheets.map((sheet) => {
                        const checked = selectedSheets.includes(sheet.name);
                        const active = activeFileSheet?.name === sheet.name;
                        return (
                          <div
                            key={sheet.name}
                            className={`dp-table-picker-row ${active ? 'is-active' : ''}`}
                            onClick={() => setPreviewTargetName(sheet.name)}
                          >
                            <Checkbox
                              checked={checked}
                              onClick={(e) => e.stopPropagation()}
                              onChange={(e) => handleToggleItem(sheet.name, e.target.checked)}
                            />
                            <div style={{ minWidth: 0, flex: 1 }}>
                              <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                                <Text strong ellipsis style={{ fontSize: 13 }}>
                                  {sheet.name}
                                </Text>
                                {sheet.hidden && <Tag>隐藏</Tag>}
                              </div>
                              <Text type="secondary" style={{ fontSize: 11.5, display: 'block' }}>
                                {sheet.row_estimate.toLocaleString()} 行 · {sheet.column_count} 列
                              </Text>
                            </div>
                          </div>
                        );
                      })
                    )}
                  </div>
                </div>

                {/* Right pane: Live Field / Sample Preview */}
                <div className="dp-table-picker-pane">
                  {mode === 'MYSQL' ? (
                    activeMysqlTable ? (
                      <>
                        <div
                          style={{
                            padding: '12px 16px',
                            borderBottom: '1px solid var(--dp-border)',
                            display: 'flex',
                            justifyContent: 'space-between',
                            alignItems: 'center',
                            flexWrap: 'wrap',
                            gap: 8,
                          }}
                        >
                          <Space size={8}>
                            <TableOutlined style={{ color: 'var(--dp-primary)' }} />
                            <Text strong style={{ fontSize: 14 }}>
                              {activeMysqlTable.name}
                            </Text>
                            <Tag>{activeMysqlTable.object_type === 'VIEW' ? '视图' : '数据表'}</Tag>
                            {activeMysqlTable.comment && (
                              <Text type="secondary" style={{ fontSize: 12.5 }}>
                                {activeMysqlTable.comment}
                              </Text>
                            )}
                          </Space>
                          <Text type="secondary" style={{ fontSize: 12.5 }}>
                            预估 {activeMysqlTable.row_estimate.toLocaleString()} 行 ·{' '}
                            {activeMysqlTable.column_count} 个字段
                          </Text>
                        </div>

                        <div style={{ flex: 1, overflow: 'auto', padding: 12 }}>
                          <Table
                            size="small"
                            rowKey="name"
                            pagination={false}
                            dataSource={activeMysqlTable.columns || []}
                            locale={{ emptyText: '暂无字段详情' }}
                            columns={[
                              {
                                title: '字段名',
                                dataIndex: 'name',
                                render: (val: string) => <Text strong>{val}</Text>,
                              },
                              {
                                title: '类型',
                                dataIndex: 'data_type',
                                width: 140,
                                render: (val: string) => <Tag>{val}</Tag>,
                              },
                              {
                                title: '约束',
                                width: 100,
                                render: (_, col) =>
                                  col.is_primary_key ? (
                                    <Tag color="blue">主键</Tag>
                                  ) : col.nullable ? (
                                    <Text type="secondary" style={{ fontSize: 12 }}>
                                      可空
                                    </Text>
                                  ) : (
                                    <Text style={{ fontSize: 12 }}>必填</Text>
                                  ),
                              },
                              {
                                title: '注释',
                                dataIndex: 'comment',
                                render: (val: string) => val || <Text type="secondary">—</Text>,
                              },
                            ]}
                          />
                        </div>
                      </>
                    ) : (
                      <div style={{ margin: 'auto' }}>
                        <Empty description="请在左侧选择一张数据表查看字段结构" />
                      </div>
                    )
                  ) : activeFileSheet ? (
                    <>
                      <div
                        style={{
                          padding: '10px 16px',
                          borderBottom: '1px solid var(--dp-border)',
                          display: 'flex',
                          justifyContent: 'space-between',
                          alignItems: 'center',
                          flexWrap: 'wrap',
                          gap: 8,
                        }}
                      >
                        <Space size={8}>
                          <TableOutlined style={{ color: 'var(--dp-primary)' }} />
                          <Text strong style={{ fontSize: 14 }}>
                            {activeFileSheet.name}
                          </Text>
                          <Text type="secondary" style={{ fontSize: 12.5 }}>
                            {activeFileSheet.row_estimate.toLocaleString()} 行
                            {activeFileSheet.skipped_empty_rows > 0
                              ? `（已跳过 ${activeFileSheet.skipped_empty_rows} 个空行）`
                              : ''}
                          </Text>
                        </Space>
                        <Segmented
                          size="small"
                          value={filePreviewTab}
                          onChange={(val) => setFilePreviewTab(val as 'columns' | 'samples')}
                          options={[
                            { label: '字段结构', value: 'columns' },
                            { label: '样例数据', value: 'samples' },
                          ]}
                        />
                      </div>

                      <div style={{ flex: 1, overflow: 'auto', padding: 12 }}>
                        {filePreviewTab === 'columns' ? (
                          <Table<PreviewColumnDto>
                            size="small"
                            rowKey="physical_name"
                            pagination={false}
                            dataSource={activeFileSheet.columns}
                            columns={[
                              {
                                title: '列名',
                                dataIndex: 'display_name',
                                render: (val: string, col) => (
                                  <Text strong>{val || col.physical_name}</Text>
                                ),
                              },
                              {
                                title: '推断类型',
                                dataIndex: 'data_type',
                                width: 120,
                                render: (val: string) => <Tag>{val}</Tag>,
                              },
                              {
                                title: '可空',
                                dataIndex: 'nullable',
                                width: 80,
                                render: (v: boolean) => (v ? '是' : '否'),
                              },
                              {
                                title: '敏感提示',
                                dataIndex: 'sensitive_risk_reason',
                                render: (v: string | null | undefined) =>
                                  v ? <Tag color="warning">{v}</Tag> : <Text type="secondary">—</Text>,
                              },
                            ]}
                          />
                        ) : (
                          <Table
                            size="small"
                            rowKey={(_, idx) => String(idx)}
                            pagination={false}
                            scroll={{ x: true }}
                            dataSource={activeFileSheet.sample_rows}
                            locale={{ emptyText: '暂无样例行数据' }}
                            columns={activeFileSheet.columns.map((col) => ({
                              title: col.display_name || col.physical_name,
                              dataIndex: col.physical_name,
                              key: col.physical_name,
                              ellipsis: true,
                              render: (val: unknown) =>
                                val === null || val === undefined || val === '' ? (
                                  <Text type="secondary">—</Text>
                                ) : (
                                  String(val)
                                ),
                            }))}
                          />
                        )}
                      </div>
                    </>
                  ) : (
                    <div style={{ margin: 'auto' }}>
                      <Empty description="请在左侧选择一个工作表查看结构与样例" />
                    </div>
                  )}
                </div>
              </div>

              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 12, marginTop: 4 }}>
                <Button disabled={isSubmitting} onClick={() => setStep(1)}>上一步</Button>
                <Space size={16}>
                  {mode === 'FILE' && (
                    <Checkbox
                      checked={asyncImport}
                      onChange={(e) => setAsyncImport(e.target.checked)}
                    >
                      后台异步导入（大文件推荐）
                    </Checkbox>
                  )}
                  <Button
                    type="primary"
                    disabled={!canSubmit}
                    loading={isSubmitting}
                    onClick={() => {
                      if (mode === 'MYSQL') {
                        createMysqlMutation.mutate();
                      } else {
                        importMutation.mutate();
                      }
                    }}
                  >
                    {mode === 'MYSQL' && selectedCount > 1 ? '创建数据集并核对表关系' : '完成并创建数据集'}
                  </Button>
                </Space>
              </div>
            </Space>
          )}
        </Card>
      </Space>
    </div>
  );
}
