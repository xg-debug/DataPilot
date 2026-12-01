import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Alert,
  Button,
  Drawer,
  Empty,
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
import {
  listAllFeedback,
  patchFeedbackStatus,
  type QueryFeedbackItem,
} from '../api/feedback';
import { ApiError } from '../api/client';

const { Text } = Typography;

interface FeedbackDrawerProps {
  open: boolean;
  onClose: () => void;
}

function feedbackTag(status: QueryFeedbackItem['status']) {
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
  const queryClient = useQueryClient();
  const [filterStatus, setFilterStatus] = useState<'ALL' | QueryFeedbackItem['status']>('ALL');
  const [handlingItem, setHandlingItem] = useState<QueryFeedbackItem | null>(null);
  const [resType, setResType] = useState<'FIXED' | 'NO_FIX_NEEDED'>('FIXED');
  const [resNote, setResNote] = useState('');

  const feedbackQuery = useQuery({
    queryKey: ['feedback'],
    queryFn: () => listAllFeedback(),
    enabled: open,
  });

  const patchMutation = useMutation({
    mutationFn: ({
      feedbackId,
      payload,
    }: {
      feedbackId: string;
      payload: {
        action: 'resolve' | 'close' | 'reopen';
        resolution_type?: 'FIXED' | 'NO_FIX_NEEDED';
        resolution_note?: string;
      };
    }) => patchFeedbackStatus(feedbackId, payload),
    onSuccess: (_data, vars) => {
      if (vars.payload.action === 'resolve') {
        message.success('反馈已标记为“已处理”并记录结论');
        setHandlingItem(null);
        setResNote('');
      } else if (vars.payload.action === 'close') {
        message.success('反馈已归档关闭');
      } else {
        message.info('已重新打开为“待处理”，旧处理履历已保留');
      }
      void queryClient.invalidateQueries({ queryKey: ['feedback'] });
      void queryClient.invalidateQueries({ queryKey: ['workspace-summary'] });
    },
    onError: (err) => {
      message.error(err instanceof ApiError ? err.message : '操作失败');
    },
  });

  const feedbacks = feedbackQuery.data?.items || [];
  const filtered =
    filterStatus === 'ALL' ? feedbacks : feedbacks.filter((f) => f.status === filterStatus);

  const handleConfirmResolve = () => {
    if (!handlingItem) return;
    if (!resNote.trim()) {
      message.warning('请填写处理结论说明（需注明修正动作或无需修正理由）');
      return;
    }
    patchMutation.mutate({
      feedbackId: handlingItem.id,
      payload: {
        action: 'resolve',
        resolution_type: resType,
        resolution_note: resNote.trim(),
      },
    });
  };

  return (
    <Drawer title="用户反馈与错题追踪（轻量三态闭环）" width={600} open={open} onClose={onClose}>
      <Alert
        type="info"
        showIcon
        style={{ marginBottom: 14 }}
        message="纠错反馈三态处理规范"
        description="状态支持：待处理 → 已处理（记录修正/无需修正结论）→ 已关闭（支持重新打开）。处理反馈不会自动将 SQL 加入推荐示例库，如需加入请前往“语义管理”单独人工确认。"
      />

      <Segmented
        block
        style={{ marginBottom: 16 }}
        value={filterStatus}
        onChange={(v) => setFilterStatus(v as 'ALL' | QueryFeedbackItem['status'])}
        options={[
          { label: `全部 (${feedbacks.length})`, value: 'ALL' },
          { label: `待处理 (${feedbacks.filter((f) => f.status === 'PENDING').length})`, value: 'PENDING' },
          { label: `已处理 (${feedbacks.filter((f) => f.status === 'RESOLVED').length})`, value: 'RESOLVED' },
          { label: `已关闭 (${feedbacks.filter((f) => f.status === 'CLOSED').length})`, value: 'CLOSED' },
        ]}
      />

      {filtered.length === 0 ? (
        <Empty description="暂无匹配反馈记录" />
      ) : (
        <List
          loading={feedbackQuery.isLoading}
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
                <Space wrap>
                  {feedbackTag(item.status)}
                  <Tag color={item.feedback_type === 'accurate' ? 'green' : 'volcano'}>
                    {item.feedback_type === 'accurate' ? '准确' : '纠错'}
                  </Tag>
                  {item.reason_type && <Tag color="blue">{item.reason_type}</Tag>}
                </Space>
                <Text type="secondary" style={{ fontSize: 12 }}>
                  {new Date(item.created_at).toLocaleString()}
                </Text>
              </div>

              <div style={{ marginTop: 8 }}>
                <Text strong>原问题：{item.question || '（无原问题记录）'}</Text>
              </div>
              <div style={{ marginTop: 4 }}>
                <Text type="secondary">反馈说明：{item.comment || '无'}</Text>
              </div>
              <div style={{ marginTop: 4 }}>
                <Text type="secondary" style={{ fontSize: 12 }}>
                  所属数据集：{item.dataset_name || item.dataset_id || '已清理'}
                </Text>
              </div>
              {item.sql_redacted && (
                <pre
                  style={{
                    marginTop: 8,
                    padding: '6px 10px',
                    background: '#F8FAFC',
                    borderRadius: 6,
                    fontSize: 12,
                    overflowX: 'auto',
                  }}
                >
                  {item.sql_redacted}
                </pre>
              )}

              {item.resolution_note && (
                <Alert
                  type="success"
                  style={{ marginTop: 8 }}
                  message={`处理结论（${item.resolution_type === 'FIXED' ? '已修正' : '无需修正'}）`}
                  description={item.resolution_note}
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
                    loading={patchMutation.isPending}
                    onClick={() =>
                      patchMutation.mutate({
                        feedbackId: item.id,
                        payload: { action: 'close' },
                      })
                    }
                  >
                    归档关闭
                  </Button>
                )}
                {item.status === 'CLOSED' && (
                  <Button
                    size="small"
                    icon={<RedoOutlined />}
                    loading={patchMutation.isPending}
                    onClick={() =>
                      patchMutation.mutate({
                        feedbackId: item.id,
                        payload: { action: 'reopen' },
                      })
                    }
                  >
                    重新打开
                  </Button>
                )}
              </div>
            </List.Item>
          )}
        />
      )}

      <Modal
        title="处理查询反馈（记录结论）"
        open={Boolean(handlingItem)}
        onOk={handleConfirmResolve}
        confirmLoading={patchMutation.isPending}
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
