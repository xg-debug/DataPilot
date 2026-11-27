import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  Alert,
  Button,
  Card,
  Checkbox,
  Form,
  Input,
  Radio,
  Select,
  Space,
  Switch,
  Table,
  Tag,
  Typography,
  message,
} from 'antd';
import {
  ArrowLeftOutlined,
  CheckCircleOutlined,
  DatabaseOutlined,
  FileExcelOutlined,
  WarningOutlined,
} from '@ant-design/icons';
import { usePrototypeStore } from '../../store/usePrototypeStore';
import type { Dataset } from '../../types/domain';

const { Title, Text } = Typography;

interface SheetDraft {
  key: string;
  name: string;
  hidden: boolean;
  rows: number;
  cols: number;
  selected: boolean;
}

export function CreateDatasetPage() {
  const navigate = useNavigate();
  const { datasources, createDatasource, addDataset } = usePrototypeStore();

  const [mode, setMode] = useState<'FILE' | 'MYSQL'>('FILE');
  const [fileFormat, setFileFormat] = useState<'EXCEL' | 'CSV'>('EXCEL');
  const [csvEncoding, setCsvEncoding] = useState<'UTF-8' | 'UTF-8-BOM' | 'GB18030'>('UTF-8-BOM');
  const [datasetName, setDatasetName] = useState('2026 Q4 区域销售明细');
  const [simulateValidationError, setSimulateValidationError] = useState(false);

  const [sheets, setSheets] = useState<SheetDraft[]>([
    { key: 's1', name: '销售订单流水', hidden: false, rows: 12450, cols: 8, selected: true },
    { key: 's2', name: '门店维表', hidden: false, rows: 168, cols: 5, selected: true },
    { key: 's3', name: '_草稿核对备份 (隐藏Sheet)', hidden: true, rows: 320, cols: 6, selected: false },
  ]);

  // MySQL mode state
  const [selectedConnId, setSelectedConnId] = useState<string>(datasources[0]?.id || 'NEW');
  const [mysqlTested, setMysqlTested] = useState(true);
  const [selectedMysqlTables, setSelectedMysqlTables] = useState<string[]>([
    'dwd_trade_order',
    'dim_channel',
  ]);
  const [newConnForm] = Form.useForm();

  const handleImportFile = () => {
    if (!datasetName.trim()) {
      message.warning('请填写数据集名称');
      return;
    }
    if (fileFormat === 'EXCEL' && sheets.filter((s) => s.selected).length === 0) {
      message.warning('请至少勾选一个需要导入的 Sheet');
      return;
    }
    if (simulateValidationError) {
      message.error('严格校验阻断正式导入：请修复类型转换错误或重复列名后再提交（P-02）');
      return;
    }

    const chosenCount = fileFormat === 'EXCEL' ? sheets.filter((s) => s.selected).length : 1;
    const newDs: Dataset = {
      id: `ds_new_${Date.now()}`,
      name: datasetName.trim(),
      description:
        fileFormat === 'EXCEL'
          ? `严格导入 .xlsx（已选 ${chosenCount} 个 Sheet，自动跳过全空行 9 行）`
          : `CSV 导入（编码 ${csvEncoding}，已校验无乱码）`,
      sourceType: fileFormat,
      activeVersionLabel: 'v1',
      schemaRevision: 1,
      semanticRevision: 1,
      tableCount: chosenCount,
      status: 'AVAILABLE',
      updatedAt: '2026-11-27 14:50:00',
      timezone: 'Asia/Shanghai',
      tables: [
        {
          id: `tbl_new_${Date.now()}`,
          datasetId: `ds_new_${Date.now()}`,
          physicalName: 'imported.new_sheet_v1',
          displayName: fileFormat === 'EXCEL' ? '销售订单流水' : datasetName.trim(),
          objectType: 'SHEET',
          rowEstimate: 12450,
          comment: '已完成全量严格类型校验',
          fields: [
            {
              id: `fld_new_1_${Date.now()}`,
              tableId: `tbl_new_${Date.now()}`,
              physicalName: 'order_amount',
              displayName: '订单金额',
              dataType: 'DECIMAL(12,2)',
              nullable: false,
              comment: '元',
              businessDescription: '销售实付金额',
              isQueryAllowed: true,
              status: 'DRAFT',
            },
          ],
        },
      ],
    };

    addDataset(
      newDs,
      `严格导入完成：跳过完全空行 9 行，0 行类型错误，${chosenCount} 个数据表已就绪`
    );
    message.success('数据集创建并严格导入成功！');
    navigate(`/datasets/${newDs.id}`);
  };

  const handleCreateMysqlDataset = () => {
    if (!datasetName.trim()) {
      message.warning('请填写数据集名称');
      return;
    }
    if (!mysqlTested) {
      message.warning('请先通过只读连接测试');
      return;
    }
    if (selectedMysqlTables.length === 0) {
      message.warning('请至少选择一张授权表或视图（未勾选表不可进入问数范围）');
      return;
    }

    let dsConnId = selectedConnId;
    if (selectedConnId === 'NEW') {
      const vals = newConnForm.getFieldsValue();
      const createdConn = createDatasource({
        name: vals.name || '新只读 MySQL 连接',
        host: vals.host || '10.18.30.12',
        port: Number(vals.port || 3306),
        database: vals.database || 'analytics_ro',
        username: vals.username || 'readonly_user',
      });
      dsConnId = createdConn.id;
    }

    const newDs: Dataset = {
      id: `ds_mysql_${Date.now()}`,
      name: datasetName.trim(),
      description: `MySQL 只读直连，已明确授权 ${selectedMysqlTables.length} 张对象`,
      sourceType: 'MYSQL',
      datasourceId: dsConnId,
      schemaRevision: 1,
      semanticRevision: 1,
      tableCount: selectedMysqlTables.length,
      status: 'AVAILABLE',
      updatedAt: '2026-11-27 14:52:00',
      timezone: 'Asia/Shanghai',
      tables: [],
    };
    addDataset(newDs, `MySQL 只读 Schema 读取完成，仅授权 ${selectedMysqlTables.length} 个对象`);
    message.success('MySQL 数据集创建成功！');
    navigate('/datasets');
  };

  return (
    <Space direction="vertical" size="middle" style={{ width: '100%' }}>
      <Button icon={<ArrowLeftOutlined />} onClick={() => navigate('/datasets')}>
        返回数据集列表
      </Button>

      <Card>
        <Title level={4} style={{ marginTop: 0 }}>
          新建个人数据集
        </Title>

        <Space direction="vertical" size="large" style={{ width: '100%' }}>
          <div>
            <div style={{ marginBottom: 8, fontWeight: 600 }}>1. 选择数据接入方式</div>
            <Radio.Group
              value={mode}
              onChange={(e) => setMode(e.target.value)}
              optionType="button"
              buttonStyle="solid"
            >
              <Radio.Button value="FILE">
                <FileExcelOutlined /> 上传 Excel (.xlsx) / CSV
              </Radio.Button>
              <Radio.Button value="MYSQL">
                <DatabaseOutlined /> 连接只读 MySQL（支持复用连接）
              </Radio.Button>
            </Radio.Group>
          </div>

          <div style={{ maxWidth: 480 }}>
            <div style={{ marginBottom: 6, fontWeight: 600 }}>2. 数据集名称</div>
            <Input value={datasetName} onChange={(e) => setDatasetName(e.target.value)} />
          </div>

          {mode === 'FILE' ? (
            <Space direction="vertical" size="middle" style={{ width: '100%' }}>
              <Alert
                type="info"
                showIcon
                message="P-02 / P-10 严格解析与可配置预算"
                description="仅接收 .xlsx（不支持旧式 .xls）与 CSV（UTF-8 / UTF-8 BOM / GB18030）；单文件初始建议上限 100 MB；全空行跳过并计数，重复列名与非空类型异常将阻断正式导入。"
              />

              <Space wrap size="large">
                <div>
                  <Text strong>文件类型：</Text>
                  <Radio.Group
                    value={fileFormat}
                    onChange={(e) => setFileFormat(e.target.value)}
                  >
                    <Radio value="EXCEL">Excel (.xlsx)</Radio>
                    <Radio value="CSV">CSV (.csv)</Radio>
                  </Radio.Group>
                </div>

                {fileFormat === 'CSV' && (
                  <div>
                    <Text strong>CSV 编码选择（防乱码）：</Text>
                    <Select
                      style={{ width: 180 }}
                      value={csvEncoding}
                      onChange={setCsvEncoding}
                      options={[
                        { label: 'UTF-8', value: 'UTF-8' },
                        { label: 'UTF-8 BOM', value: 'UTF-8-BOM' },
                        { label: 'GB18030 (国标中文)', value: 'GB18030' },
                      ]}
                    />
                  </div>
                )}

                <div>
                  <Text strong>演示异常阻断分支：</Text>
                  <Switch
                    checked={simulateValidationError}
                    onChange={setSimulateValidationError}
                    checkedChildren="模拟类型错误/重复列"
                    unCheckedChildren="正常通过"
                  />
                </div>
              </Space>

              {fileFormat === 'EXCEL' && (
                <Card size="small" title="工作簿 Sheet 选择（隐藏 Sheet 默认不勾选 · AC-45）">
                  <Table<SheetDraft>
                    rowKey="key"
                    size="small"
                    pagination={false}
                    dataSource={sheets}
                    columns={[
                      {
                        title: '导入',
                        width: 70,
                        render: (_, rec) => (
                          <Checkbox
                            checked={rec.selected}
                            onChange={(e) =>
                              setSheets((prev) =>
                                prev.map((s) =>
                                  s.key === rec.key ? { ...s, selected: e.target.checked } : s
                                )
                              )
                            }
                          />
                        ),
                      },
                      {
                        title: 'Sheet 名称',
                        dataIndex: 'name',
                        render: (v, rec) => (
                          <Space>
                            <Text>{v}</Text>
                            {rec.hidden && <Tag color="default">隐藏 Sheet（默认不选）</Tag>}
                          </Space>
                        ),
                      },
                      { title: '预估行数', dataIndex: 'rows' },
                      { title: '列数', dataIndex: 'cols' },
                    ]}
                  />
                </Card>
              )}

              {simulateValidationError ? (
                <Alert
                  type="error"
                  showIcon
                  icon={<WarningOutlined />}
                  message="严格校验已阻止正式导入（AC-46）"
                  description={
                    <ul style={{ margin: 0, paddingLeft: 18 }}>
                      <li>
                        <strong>重复列名冲突</strong>：Sheet「销售订单流水」第 4 列与第 9 列规范化列名均为{' '}
                        <code>order_amount</code>。
                      </li>
                      <li>
                        <strong>类型转换错误</strong>：第 142 行 字段 <code>paid_at</code> 原值{' '}
                        <code>"待补充"</code> 无法转为 <code>TIMESTAMP</code>（绝不静默丢弃异常行）。
                      </li>
                      <li>已识别并跳过完全空行：9 行（仅完全空白行允许跳过并计数）。</li>
                    </ul>
                  }
                />
              ) : (
                <Alert
                  type="success"
                  showIcon
                  icon={<CheckCircleOutlined />}
                  message="全量严格校验预览通过"
                  description="0 列名冲突 · 0 行类型异常 · 已自动跳过完全空白行 9 行（将在导入摘要中展示）。"
                />
              )}

              <Button type="primary" size="large" onClick={handleImportFile}>
                提交后台严格导入任务
              </Button>
            </Space>
          ) : (
            <Space direction="vertical" size="middle" style={{ width: '100%' }}>
              <Card size="small" title="选择已有连接或新建只读连接（P-09 支持连接复用）">
                <Select
                  style={{ width: 420, marginBottom: 14 }}
                  value={selectedConnId}
                  onChange={(v) => {
                    setSelectedConnId(v);
                    setMysqlTested(v !== 'NEW');
                  }}
                  options={[
                    ...datasources.map((c) => ({
                      value: c.id,
                      label: `复用：${c.name} (${c.host}:${c.port}/${c.database})`,
                    })),
                    { value: 'NEW', label: '+ 新建 MySQL 只读连接' },
                  ]}
                />

                {selectedConnId === 'NEW' && (
                  <Form form={newConnForm} layout="inline" style={{ rowGap: 12 }}>
                    <Form.Item name="name" label="连接名称">
                      <Input placeholder="业务只读库" />
                    </Form.Item>
                    <Form.Item name="host" label="Host (含 SSRF 校验)">
                      <Input placeholder="10.18.30.12" />
                    </Form.Item>
                    <Form.Item name="port" label="端口" initialValue={3306}>
                      <Input style={{ width: 90 }} />
                    </Form.Item>
                    <Form.Item name="database" label="Database">
                      <Input placeholder="analytics_ro" />
                    </Form.Item>
                    <Form.Item name="username" label="只读账号">
                      <Input placeholder="bi_readonly" />
                    </Form.Item>
                    <Form.Item name="password" label="密码">
                      <Input.Password placeholder="加密存储，永不回显" />
                    </Form.Item>
                    <Button
                      onClick={() => {
                        setMysqlTested(true);
                        message.success('MySQL 只读连通性测试通过（已校验 SSRF 与 SELECT 权限）');
                      }}
                    >
                      测试只读连接
                    </Button>
                  </Form>
                )}
              </Card>

              <Card
                size="small"
                title="AI 推荐表/视图与人工授权范围勾选（AC-04：未勾选对象不可被问数）"
              >
                <Checkbox.Group
                  style={{ width: '100%' }}
                  value={selectedMysqlTables}
                  onChange={(vals) => setSelectedMysqlTables(vals as string[])}
                >
                  <Space direction="vertical">
                    <Checkbox value="dwd_trade_order">
                      <code>dwd_trade_order</code>（TABLE · 主交易订单表）{' '}
                      <Tag color="blue">AI 推荐：核心订单指标来源</Tag>
                    </Checkbox>
                    <Checkbox value="dim_channel">
                      <code>dim_channel</code>（VIEW · 渠道维表）{' '}
                      <Tag color="blue">AI 推荐：与订单表存在 channel_code 关联</Tag>
                    </Checkbox>
                    <Checkbox value="sys_admin_audit_log">
                      <code>sys_admin_audit_log</code>（TABLE · 后台运维审计日志）{' '}
                      <Tag color="default">未推荐：不勾选则完全隔离于模型之外</Tag>
                    </Checkbox>
                  </Space>
                </Checkbox.Group>
              </Card>

              <Button type="primary" size="large" onClick={handleCreateMysqlDataset}>
                确认授权表范围并创建 MySQL 数据集
              </Button>
            </Space>
          )}
        </Space>
      </Card>
    </Space>
  );
}
