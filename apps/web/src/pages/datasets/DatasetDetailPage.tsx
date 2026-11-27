import { useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import {
  Alert,
  Button,
  Card,
  Descriptions,
  Modal,
  Space,
  Switch,
  Table,
  Tag,
  Typography,
  message,
} from 'antd';
import {
  ApartmentOutlined,
  ArrowLeftOutlined,
  MessageOutlined,
  ReloadOutlined,
  SwapOutlined,
} from '@ant-design/icons';
import { usePrototypeStore } from '../../store/usePrototypeStore';
import { DatasetStatusTag, SemanticStatusTag } from '../../components/StatusTag';
import type { DatasetField } from '../../types/domain';

const { Title, Text } = Typography;

export function DatasetDetailPage() {
  const { id } = useParams();
  const navigate = useNavigate();
  const {
    datasets,
    replaceExcelDataset,
    refreshMySQLSchema,
    createSession,
  } = usePrototypeStore();

  const dataset = datasets.find((d) => d.id === id) || datasets[0];
  const [replaceModalOpen, setReplaceModalOpen] = useState(false);
  const [simulateReplaceFail, setSimulateReplaceFail] = useState(false);

  if (!dataset) {
    return <Alert type="error" message="未找到数据集" />;
  }

  const handleRunReplace = () => {
    const res = replaceExcelDataset(dataset.id, simulateReplaceFail);
    if (res.ok) {
      message.success(res.message);
      setReplaceModalOpen(false);
    } else {
      message.error(res.message);
    }
  };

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
              <Tag color={dataset.sourceType === 'MYSQL' ? 'purple' : 'blue'}>
                {dataset.sourceType}
              </Tag>
              {dataset.activeVersionLabel && (
                <Tag color="geekblue">当前物理版本：{dataset.activeVersionLabel}</Tag>
              )}
              <DatasetStatusTag status={dataset.status} />
            </Space>
            <div style={{ marginTop: 6 }}>
              <Text type="secondary">{dataset.description}</Text>
            </div>
          </div>

          <Space>
            <Button
              icon={<ApartmentOutlined />}
              onClick={() => navigate('/semantics', { state: { datasetId: dataset.id } })}
            >
              语义管理
            </Button>
            {dataset.sourceType === 'MYSQL' ? (
              <Button
                icon={<ReloadOutlined />}
                onClick={() => {
                  const msg = refreshMySQLSchema(dataset.id);
                  message.success(msg);
                }}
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
              onClick={() => {
                const s = createSession(dataset.id);
                if (s) navigate('/query');
              }}
            >
              发起问数
            </Button>
          </Space>
        </div>

        <Descriptions bordered size="small" column={3} style={{ marginTop: 16 }}>
          <Descriptions.Item label="数据集 ID">{dataset.id}</Descriptions.Item>
          <Descriptions.Item label="Schema 修订号">rev.{dataset.schemaRevision}</Descriptions.Item>
          <Descriptions.Item label="语义修订号">sem.{dataset.semanticRevision}</Descriptions.Item>
          <Descriptions.Item label="授权表/视图数量">{dataset.tableCount}</Descriptions.Item>
          <Descriptions.Item label="统计时区">{dataset.timezone}</Descriptions.Item>
          <Descriptions.Item label="最近更新时间">{dataset.updatedAt}</Descriptions.Item>
        </Descriptions>

        {dataset.schemaDiffNote && (
          <Alert
            type={dataset.status === 'AVAILABLE' ? 'info' : 'warning'}
            showIcon
            style={{ marginTop: 14 }}
            message="版本与结构变更说明"
            description={dataset.schemaDiffNote}
          />
        )}
      </Card>

      {dataset.tables.map((tbl) => (
        <Card
          key={tbl.id}
          title={
            <Space>
              <Text strong>{tbl.displayName}</Text>
              <Tag>{tbl.objectType}</Tag>
              <Text type="secondary" className="dp-mono" style={{ fontSize: 12 }}>
                {tbl.physicalName}
              </Text>
            </Space>
          }
          extra={<Text type="secondary">预估行数：{tbl.rowEstimate.toLocaleString()}</Text>}
        >
          <Table<DatasetField>
            rowKey="id"
            size="small"
            pagination={false}
            dataSource={tbl.fields}
            columns={[
              { title: '物理字段', dataIndex: 'physicalName', render: (v) => <code>{v}</code> },
              { title: '业务名称', dataIndex: 'displayName' },
              { title: '数据类型', dataIndex: 'dataType', render: (v) => <Tag>{v}</Tag> },
              { title: '业务说明', dataIndex: 'businessDescription' },
              {
                title: '问数权限',
                dataIndex: 'isQueryAllowed',
                render: (allowed, rec) =>
                  allowed ? (
                    <Tag color="success">允许问数</Tag>
                  ) : (
                    <Tag color="error" title={rec.sensitiveRiskReason}>
                      禁止问数
                    </Tag>
                  ),
              },
              {
                title: '语义状态',
                dataIndex: 'status',
                render: (s) => <SemanticStatusTag status={s} />,
              },
            ]}
          />
        </Card>
      ))}

      <Modal
        title={`Excel Copy-on-Write 原子替换（当前版本 ${dataset.activeVersionLabel || 'v1'}）`}
        open={replaceModalOpen}
        onOk={handleRunReplace}
        onCancel={() => setReplaceModalOpen(false)}
        okText="执行校验与版本切换"
        cancelText="取消"
      >
        <Space direction="vertical" size="middle" style={{ width: '100%' }}>
          <Alert
            type="info"
            showIcon
            message="P-08 & D-02 数据版本一致性保证"
            description="新文件先写入新物理版本表并执行全量严格校验：校验通过后原子切换 active_version_id，已启动的在飞查询继续绑定旧版本直到结束；若新文件校验失败，旧版本保持有效不受影响。"
          />
          <div>
            <Text strong>模拟替换结果分支：</Text>
            <Switch
              style={{ marginLeft: 10 }}
              checked={simulateReplaceFail}
              onChange={setSimulateReplaceFail}
              checkedChildren="模拟新文件类型报错（保留旧版）"
              unCheckedChildren="校验通过并切换新版"
            />
          </div>
          {simulateReplaceFail ? (
            <Alert
              type="warning"
              message="将模拟第 142 行 pay_amount='待定' 转换失败，触发回滚并保留当前版本。"
            />
          ) : (
            <Alert
              type="success"
              message="将模拟新版本物理表校验通过并原子切换指针，Schema Diff 仅影响变更字段。"
            />
          )}
        </Space>
      </Modal>
    </Space>
  );
}
