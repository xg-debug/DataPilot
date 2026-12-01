import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Alert,
  Badge,
  Button,
  Drawer,
  Empty,
  List,
  Progress,
  Space,
  Tabs,
  Tag,
  Typography,
  message,
} from 'antd';
import {
  CheckCircleOutlined,
  CloseCircleOutlined,
  DownloadOutlined,
  ReloadOutlined,
  StopOutlined,
  SyncOutlined,
} from '@ant-design/icons';
import {
  cancelBackgroundTask,
  listBackgroundTasks,
  type BackgroundTaskDto,
} from '../api/workspace';
import { listExportJobs, type ExportJobItem } from '../api/query';
import { ApiError, downloadAuthenticatedFile } from '../api/client';

const { Text } = Typography;

interface TasksDrawerProps {
  open: boolean;
  onClose: () => void;
}

const TASK_TYPE_LABELS: Record<string, string> = {
  IMPORT_DATASET: '数据集导入',
  REPLACE_DATASET: '数据文件替换',
  REFRESH_SCHEMA: '数据源结构刷新',
  EXPORT_RESULT: '分析结果导出',
};

const SOURCE_MODE_LABELS: Record<string, string> = {
  EXCEL_VERSION: '版本快照导出',
  MYSQL_REQUERY: '数据源实时重查',
  SAVED_SNAPSHOT: '保存分析快照',
};

function renderTaskTag(status: BackgroundTaskDto['status']) {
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
  const queryClient = useQueryClient();
  const [downloadingId, setDownloadingId] = useState<string | null>(null);

  const tasksQuery = useQuery({
    queryKey: ['tasks'],
    queryFn: () => listBackgroundTasks(),
    enabled: open,
  });

  const exportsQuery = useQuery({
    queryKey: ['export-jobs'],
    queryFn: () => listExportJobs(),
    enabled: open,
  });

  const cancelMutation = useMutation({
    mutationFn: (taskId: string) => cancelBackgroundTask(taskId),
    onSuccess: () => {
      message.success('任务已取消');
      void queryClient.invalidateQueries({ queryKey: ['tasks'] });
    },
    onError: (err) => {
      message.error(err instanceof ApiError ? err.message : '取消任务失败');
    },
  });

  const tasks = tasksQuery.data?.items || [];
  const exportsList = exportsQuery.data?.items || [];

  const handleDownloadExport = async (job: ExportJobItem) => {
    if (!job.download_url) return;
    setDownloadingId(job.export_id);
    try {
      await downloadAuthenticatedFile(job.download_url, job.filename);
      message.success(`已下载 ${job.filename}`);
    } catch (err) {
      message.error(err instanceof ApiError ? err.message : '下载失败');
    } finally {
      setDownloadingId(null);
    }
  };

  return (
    <Drawer
      title={
        <Space>
          <span>后台任务与导出中心</span>
          <Badge count={tasks.filter((t) => t.status === 'RUNNING' || t.status === 'QUEUED').length} />
        </Space>
      }
      extra={
        <Button
          size="small"
          icon={<ReloadOutlined />}
          onClick={() => {
            void tasksQuery.refetch();
            void exportsQuery.refetch();
          }}
        >
          刷新
        </Button>
      }
      width={560}
      open={open}
      onClose={onClose}
    >
      <Alert
        type="info"
        showIcon
        style={{ marginBottom: 16 }}
        message="后台异步任务与受控导出"
        description="数据导入、文件更新、表结构刷新与大结果导出均在后台异步执行，离开页面后仍可恢复最新进度；导出文件仅限本人鉴权下载。"
      />

      <Tabs
        items={[
          {
            key: 'tasks',
            label: `后台任务 (${tasks.length})`,
            children:
              tasks.length === 0 ? (
                <Empty description="暂无后台任务记录" />
              ) : (
                <List
                  loading={tasksQuery.isLoading}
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
                        <Text strong>{TASK_TYPE_LABELS[task.task_type] || task.task_type}</Text>
                        {renderTaskTag(task.status)}
                      </div>
                      <div style={{ marginTop: 6 }}>
                        <Text type="secondary" style={{ fontSize: 12 }}>
                          更新于 {new Date(task.updated_at).toLocaleString()}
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
                      <Text style={{ fontSize: 13 }}>{task.stage_message}</Text>
                      {task.error_message && (
                        <Alert
                          type="error"
                          showIcon
                          style={{ marginTop: 8 }}
                          message={task.error_message}
                        />
                      )}
                      {(task.status === 'QUEUED' || task.status === 'RUNNING') && (
                        <div style={{ marginTop: 10 }}>
                          <Button
                            size="small"
                            danger
                            icon={<StopOutlined />}
                            loading={cancelMutation.isPending}
                            onClick={() => cancelMutation.mutate(task.id)}
                          >
                            取消任务
                          </Button>
                        </div>
                      )}
                    </List.Item>
                  )}
                />
              ),
          },
          {
            key: 'exports',
            label: `导出记录 (${exportsList.length})`,
            children:
              exportsList.length === 0 ? (
                <Empty description="暂无导出记录" />
              ) : (
                <List
                  loading={exportsQuery.isLoading}
                  dataSource={exportsList}
                  renderItem={(job) => (
                    <List.Item
                      key={job.export_id}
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
                        <Text strong>{job.filename}</Text>
                        <Tag color={job.status === 'SUCCEEDED' ? 'success' : 'error'}>
                          {job.status === 'SUCCEEDED' ? '已完成' : '失败'}
                        </Tag>
                      </div>
                      <Space wrap size={[6, 6]} style={{ marginTop: 8 }}>
                        <Tag color="blue">{job.format}</Tag>
                        <Tag>{job.scope === 'FULL_RESULT' ? '完整结果' : '当前展示'}</Tag>
                        <Tag color="default">{SOURCE_MODE_LABELS[job.source_mode] || job.source_mode}</Tag>
                        <Tag color={job.is_complete_coverage ? 'green' : 'orange'}>
                          {job.is_complete_coverage ? '完整覆盖' : '部分覆盖'}
                        </Tag>
                        <Tag>{job.row_count} 行</Tag>
                      </Space>
                      <div style={{ marginTop: 6 }}>
                        <Text type="secondary" style={{ fontSize: 12 }}>
                          导出时间：{new Date(job.export_executed_at).toLocaleString()}
                        </Text>
                      </div>
                      {job.requery_notice && (
                        <Alert
                          type="info"
                          showIcon
                          style={{ marginTop: 8 }}
                          message={job.requery_notice}
                        />
                      )}
                      {job.download_url && job.status === 'SUCCEEDED' && (
                        <div style={{ marginTop: 10 }}>
                          <Button
                            size="small"
                            type="primary"
                            ghost
                            icon={<DownloadOutlined />}
                            loading={downloadingId === job.export_id}
                            onClick={() => void handleDownloadExport(job)}
                          >
                            受控签名下载
                          </Button>
                        </div>
                      )}
                    </List.Item>
                  )}
                />
              ),
          },
        ]}
      />
    </Drawer>
  );
}
