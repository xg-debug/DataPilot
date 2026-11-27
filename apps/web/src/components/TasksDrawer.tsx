import { Alert, Badge, Button, Drawer, List, Progress, Space, Tag, Typography } from 'antd';
import { CheckCircleOutlined, CloseCircleOutlined, DownloadOutlined, SyncOutlined } from '@ant-design/icons';
import { usePrototypeStore } from '../store/usePrototypeStore';
import type { TaskStatus } from '../types/domain';

const { Text } = Typography;

interface TasksDrawerProps {
  open: boolean;
  onClose: () => void;
}

function renderTaskTag(status: TaskStatus) {
  switch (status) {
    case 'QUEUED':
      return <Tag color="default">待执行</Tag>;
    case 'RUNNING':
      return (
        <Tag color="processing" icon={<SyncOutlined spin />}>
          处理中
        </Tag>
      );
    case 'SUCCEEDED':
      return (
        <Tag color="success" icon={<CheckCircleOutlined />}>
          成功
        </Tag>
      );
    case 'FAILED':
      return (
        <Tag color="error" icon={<CloseCircleOutlined />}>
          失败
        </Tag>
      );
    case 'CANCELLED':
      return <Tag color="default">已取消</Tag>;
  }
}

export function TasksDrawer({ open, onClose }: TasksDrawerProps) {
  const tasks = usePrototypeStore((s) => s.tasks);

  return (
    <Drawer
      title={
        <Space>
          <span>后台任务与导出中心</span>
          <Badge count={tasks.filter((t) => t.status === 'RUNNING' || t.status === 'QUEUED').length} />
        </Space>
      }
      width={520}
      open={open}
      onClose={onClose}
    >
      <Alert
        type="info"
        showIcon
        style={{ marginBottom: 16 }}
        message="后台长任务架构（D-05）"
        description="导入、Excel 原子替换、Schema 刷新与大结果导出由 Celery + Redis Broker 异步执行，PostgreSQL 保存权威状态；离开页面后重新进入仍可恢复最新进度与终态。"
      />

      <List
        dataSource={tasks}
        renderItem={(task) => (
          <List.Item
            key={task.id}
            style={{
              background: '#FAFAFA',
              border: '1px solid #E2E8F0',
              borderRadius: 10,
              padding: 14,
              marginBottom: 12,
              display: 'block',
            }}
          >
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <Text strong>{task.title}</Text>
              {renderTaskTag(task.status)}
            </div>
            <div style={{ marginTop: 6 }}>
              <Text type="secondary" style={{ fontSize: 12 }}>
                数据集：{task.datasetName} · 更新于 {task.updatedAt}
              </Text>
            </div>
            <Progress
              percent={task.progress}
              size="small"
              status={
                task.status === 'FAILED'
                  ? 'exception'
                  : task.status === 'SUCCEEDED'
                  ? 'success'
                  : 'active'
              }
              style={{ marginTop: 8, marginBottom: 6 }}
            />
            <Text style={{ fontSize: 13 }}>{task.stageMessage}</Text>
            {task.detailMeta && (
              <div style={{ marginTop: 6 }}>
                <Tag color="blue">{task.detailMeta}</Tag>
              </div>
            )}
            {task.errorMessage && (
              <Alert
                type="error"
                showIcon
                style={{ marginTop: 8 }}
                message={task.errorMessage}
              />
            )}
            {task.taskType === 'EXPORT_RESULT' && task.status === 'SUCCEEDED' && (
              <div style={{ marginTop: 10 }}>
                <Button
                  size="small"
                  type="primary"
                  ghost
                  icon={<DownloadOutlined />}
                  onClick={() => {
                    const blob = new Blob([`\ufeff${task.title}\n${task.detailMeta || ''}\n示例导出文件已通过私有签名下载`], {
                      type: 'text/csv;charset=utf-8;',
                    });
                    const url = URL.createObjectURL(blob);
                    const a = document.createElement('a');
                    a.href = url;
                    a.download = `${task.id}.csv`;
                    a.click();
                    URL.revokeObjectURL(url);
                  }}
                >
                  受控签名下载（仅本人鉴权可访问）
                </Button>
              </div>
            )}
          </List.Item>
        )}
      />
    </Drawer>
  );
}
