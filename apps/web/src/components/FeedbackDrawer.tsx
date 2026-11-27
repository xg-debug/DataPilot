import { useState } from 'react';
import {
  Alert,
  Button,
  Drawer,
  Input,
  List,
  Modal,
  Radio,
  Segmented,
  Space,
  Tag,
  Typography,
  message,
} from 'antd';
import { CheckOutlined, RedoOutlined } from '@ant-design/icons';
import { usePrototypeStore } from '../store/usePrototypeStore';
import type { FeedbackResolutionType, FeedbackStatus, QueryFeedback } from '../types/domain';

const { Text } = Typography;

interface FeedbackDrawerProps {
  open: boolean;
  onClose: () => void;
}

function feedbackTag(status: FeedbackStatus) {
  switch (status) {
    case 'PENDING':
      return <Tag color="warning">待处理</Tag>;
    case 'RESOLVED':
      return <Tag color="success">已处理</Tag>;
    case 'CLOSED':
      return <Tag color="default">已关闭</Tag>;
  }
}

export function FeedbackDrawer({ open, onClose }: FeedbackDrawerProps) {
  const { feedbacks, resolveFeedback, closeFeedback, reopenFeedback } = usePrototypeStore();
  const [filterStatus, setFilterStatus] = useState<'ALL' | FeedbackStatus>('ALL');
  const [handlingItem, setHandlingItem] = useState<QueryFeedback | null>(null);
  const [resType, setResType] = useState<FeedbackResolutionType>('FIXED');
  const [resNote, setResNote] = useState('');

  const filtered =
    filterStatus === 'ALL' ? feedbacks : feedbacks.filter((f) => f.status === filterStatus);

  const handleConfirmResolve = () => {
    if (!handlingItem) return;
    if (!resNote.trim()) {
      message.warning('请填写处理结论说明（P-06 要求必须记录修正或无需修正理由）');
      return;
    }
    resolveFeedback(handlingItem.id, resType, resNote.trim());
    message.success('反馈已标记为“已处理”并记录结论');
    setHandlingItem(null);
    setResNote('');
  };

  return (
    <Drawer title="用户反馈与错题追踪（轻量三态闭环）" width={580} open={open} onClose={onClose}>
      <Alert
        type="info"
        showIcon
        style={{ marginBottom: 14 }}
        message="P-06 三态流转与精选案例门控"
        description="状态流转：待处理 → 已处理（记录修正/无需修正结论）→ 已关闭（支持重新打开回到待处理）。注意：标记为已处理或已关闭不会自动将 SQL 晋升为 Few-shot 正向示例，必须单独人工确认。"
      />

      <Segmented
        block
        style={{ marginBottom: 16 }}
        value={filterStatus}
        onChange={(v) => setFilterStatus(v as 'ALL' | FeedbackStatus)}
        options={[
          { label: `全部 (${feedbacks.length})`, value: 'ALL' },
          { label: `待处理 (${feedbacks.filter((f) => f.status === 'PENDING').length})`, value: 'PENDING' },
          { label: `已处理 (${feedbacks.filter((f) => f.status === 'RESOLVED').length})`, value: 'RESOLVED' },
          { label: `已关闭 (${feedbacks.filter((f) => f.status === 'CLOSED').length})`, value: 'CLOSED' },
        ]}
      />

      <List
        dataSource={filtered}
        renderItem={(item) => (
          <List.Item
            key={item.id}
            style={{
              background: '#fff',
              border: '1px solid #E2E8F0',
              borderRadius: 10,
              padding: 14,
              marginBottom: 12,
              display: 'block',
            }}
          >
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <Space>
                {feedbackTag(item.status)}
                <Tag color="blue">{item.reasonType}</Tag>
                <Text type="secondary" style={{ fontSize: 12 }}>
                  Plan v{item.planVersion}
                </Text>
              </Space>
              <Text type="secondary" style={{ fontSize: 12 }}>
                {item.createdAt}
              </Text>
            </div>

            <div style={{ marginTop: 8 }}>
              <Text strong>原问题：{item.question}</Text>
            </div>
            <div style={{ marginTop: 4 }}>
              <Text type="secondary">反馈说明：{item.comment || '无'}</Text>
            </div>
            <div style={{ marginTop: 4 }}>
              <Text type="secondary" style={{ fontSize: 12 }}>
                所属数据集：{item.datasetName}
              </Text>
            </div>

            {item.resolutionNote && (
              <Alert
                type="success"
                style={{ marginTop: 8 }}
                message={`处理结论（${item.resolutionType === 'FIXED' ? '已修正' : '无需修正'}）`}
                description={item.resolutionNote}
              />
            )}

            <div style={{ marginTop: 10, display: 'flex', gap: 8 }}>
              {item.status === 'PENDING' && (
                <Button
                  size="small"
                  type="primary"
                  icon={<CheckOutlined />}
                  onClick={() => {
                    setHandlingItem(item);
                    setResType('FIXED');
                    setResNote('');
                  }}
                >
                  记录处理结论
                </Button>
              )}
              {item.status === 'RESOLVED' && (
                <Button
                  size="small"
                  onClick={() => {
                    closeFeedback(item.id);
                    message.success('反馈已归档关闭');
                  }}
                >
                  归档关闭
                </Button>
              )}
              {item.status === 'CLOSED' && (
                <Button
                  size="small"
                  icon={<RedoOutlined />}
                  onClick={() => {
                    reopenFeedback(item.id);
                    message.info('已重新打开为“待处理”，旧处理履历已保留');
                  }}
                >
                  重新打开
                </Button>
              )}
            </div>
          </List.Item>
        )}
      />

      <Modal
        title="处理查询反馈（记录结论）"
        open={Boolean(handlingItem)}
        onOk={handleConfirmResolve}
        onCancel={() => setHandlingItem(null)}
        okText="确认标记已处理"
        cancelText="取消"
      >
        <Space direction="vertical" style={{ width: '100%' }} size="middle">
          <div>
            <Text type="secondary">原问题：</Text>
            <Text strong>{handlingItem?.question}</Text>
          </div>
          <div>
            <div style={{ marginBottom: 6 }}>结论类型：</div>
            <Radio.Group value={resType} onChange={(e) => setResType(e.target.value)}>
              <Radio value="FIXED">已修正（如更新指标口径或补充 SQL 示例）</Radio>
              <Radio value="NO_FIX_NEEDED">无需修正（口吻/原始数据口径无误）</Radio>
            </Radio.Group>
          </div>
          <div>
            <div style={{ marginBottom: 6 }}>处理结论说明（必填）：</div>
            <Input.TextArea
              rows={3}
              value={resNote}
              onChange={(e) => setResNote(e.target.value)}
              placeholder="请写明具体核查依据或修改动作（例如：已将统计口径修正为 order_status = 'PAID'）"
            />
          </div>
        </Space>
      </Modal>
    </Drawer>
  );
}
