import { Tag } from 'antd';

export function DatasetStatusTag({ status }: { status: string }) {
  switch (status) {
    case 'AVAILABLE':
    case 'ACTIVE':
      return <Tag color="success">可用</Tag>;
    case 'IMPORTING':
      return <Tag color="processing">导入中</Tag>;
    case 'REPLACING':
      return <Tag color="processing">替换中</Tag>;
    case 'NEEDS_REPAIR':
      return <Tag color="warning">需修复</Tag>;
    case 'CONNECTION_ERROR':
      return <Tag color="error">连接异常</Tag>;
    case 'DATASET_DELETED':
      return <Tag color="default">数据集已删除</Tag>;
    case 'DELETED':
      return <Tag color="default">已删除</Tag>;
    default:
      return <Tag>{status}</Tag>;
  }
}

export function SemanticStatusTag({ status }: { status: string }) {
  switch (status) {
    case 'ACTIVE':
      return <Tag color="success">已启用</Tag>;
    case 'DRAFT':
      return <Tag color="gold">草稿待审核</Tag>;
    case 'NEEDS_REVALIDATION':
      return <Tag color="warning">需修复</Tag>;
    case 'DISABLED':
      return <Tag color="default">已停用</Tag>;
    default:
      return <Tag>{status}</Tag>;
  }
}
