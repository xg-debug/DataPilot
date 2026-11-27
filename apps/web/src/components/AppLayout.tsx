import { useState } from 'react';
import { Outlet, useLocation, useNavigate } from 'react-router-dom';
import {
  Avatar,
  Badge,
  Button,
  Dropdown,
  Layout,
  Menu,
  Space,
  Tag,
  Typography,
} from 'antd';
import {
  ApartmentOutlined,
  BarChartOutlined,
  BellOutlined,
  BugOutlined,
  DatabaseOutlined,
  HomeOutlined,
  LogoutOutlined,
  MessageOutlined,
  SafetyCertificateOutlined,
  UserOutlined,
} from '@ant-design/icons';
import { usePrototypeStore } from '../store/usePrototypeStore';
import { useAuthStore } from '../store/useAuthStore';
import { TasksDrawer } from './TasksDrawer';
import { FeedbackDrawer } from './FeedbackDrawer';

const { Header, Sider, Content } = Layout;
const { Text } = Typography;

const NAV_ITEMS = [
  { key: '/workbench', icon: <HomeOutlined />, label: '工作台' },
  { key: '/datasets', icon: <DatabaseOutlined />, label: '数据集' },
  { key: '/query', icon: <MessageOutlined />, label: '智能问数' },
  { key: '/semantics', icon: <ApartmentOutlined />, label: '语义管理' },
  { key: '/analyses', icon: <BarChartOutlined />, label: '我的分析' },
];

export function AppLayout() {
  const location = useLocation();
  const navigate = useNavigate();
  const { tasks, feedbacks } = usePrototypeStore();
  const { user, logout } = useAuthStore();

  const [tasksOpen, setTasksOpen] = useState(false);
  const [feedbackOpen, setFeedbackOpen] = useState(false);

  const selectedKey =
    NAV_ITEMS.find((item) => location.pathname.startsWith(item.key))?.key || '/workbench';

  const pendingFeedbackCount = feedbacks.filter((f) => f.status === 'PENDING').length;
  const activeTaskCount = tasks.filter(
    (t) => t.status === 'RUNNING' || t.status === 'QUEUED'
  ).length;

  return (
    <Layout style={{ minHeight: '100vh' }}>
      <Sider
        width={220}
        theme="light"
        style={{
          borderRight: '1px solid var(--dp-border)',
          position: 'sticky',
          top: 0,
          height: '100vh',
          display: 'flex',
          flexDirection: 'column',
        }}
      >
        <div
          style={{
            height: 60,
            padding: '0 18px',
            display: 'flex',
            alignItems: 'center',
            gap: 10,
            borderBottom: '1px solid var(--dp-border)',
            cursor: 'pointer',
          }}
          onClick={() => navigate('/workbench')}
        >
          <div
            style={{
              width: 30,
              height: 30,
              borderRadius: 8,
              background: 'linear-gradient(135deg, #2563EB 0%, #1D4ED8 100%)',
              color: '#fff',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              fontWeight: 700,
              fontSize: 15,
            }}
          >
            D
          </div>
          <div>
            <div style={{ fontWeight: 700, fontSize: 15, lineHeight: 1.2 }}>DataPilot</div>
            <div style={{ fontSize: 11, color: 'var(--dp-text-muted)' }}>AI 智能数据分析</div>
          </div>
        </div>

        <Menu
          mode="inline"
          selectedKeys={[selectedKey]}
          items={NAV_ITEMS}
          onClick={({ key }) => navigate(key)}
          style={{ borderRight: 0, padding: '10px 8px', flex: 1 }}
        />

        <div
          style={{
            padding: '12px 14px',
            borderTop: '1px solid var(--dp-border)',
            fontSize: 12,
            color: 'var(--dp-text-muted)',
          }}
        >
          <Space size={6}>
            <SafetyCertificateOutlined style={{ color: '#10B981' }} />
            <span>个人数据空间已隔离 (V1)</span>
          </Space>
        </div>
      </Sider>

      <Layout>
        <Header
          style={{
            height: 60,
            background: '#fff',
            borderBottom: '1px solid var(--dp-border)',
            padding: '0 24px',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            position: 'sticky',
            top: 0,
            zIndex: 20,
          }}
        >
          <Space>
            <Text strong style={{ fontSize: 15 }}>
              {NAV_ITEMS.find((i) => i.key === selectedKey)?.label || 'DataPilot'}
            </Text>
            <Tag color="blue">Phase 1 认证联调版 · 对齐 PRD V1.4 / SDD V1.2</Tag>
          </Space>

          <Space size="middle">
            <Badge count={pendingFeedbackCount} size="small">
              <Button icon={<BugOutlined />} onClick={() => setFeedbackOpen(true)}>
                反馈与错题
              </Button>
            </Badge>

            <Badge count={activeTaskCount} size="small">
              <Button icon={<BellOutlined />} onClick={() => setTasksOpen(true)}>
                后台任务 ({tasks.length})
              </Button>
            </Badge>

            <Dropdown
              menu={{
                items: [
                  {
                    key: 'logout',
                    icon: <LogoutOutlined />,
                    label: '退出登录（撤销 Refresh 会话）',
                    onClick: async () => {
                      await logout();
                      navigate('/auth', { replace: true });
                    },
                  },
                ],
              }}
            >
              <Space style={{ cursor: 'pointer' }}>
                <Avatar size="small" icon={<UserOutlined />} style={{ backgroundColor: '#2563EB' }} />
                <Text style={{ fontSize: 13 }}>{user?.email || '已登录用户'}</Text>
              </Space>
            </Dropdown>
          </Space>
        </Header>

        <Content style={{ padding: 20, overflowX: 'hidden' }}>
          <Outlet />
        </Content>
      </Layout>

      <TasksDrawer open={tasksOpen} onClose={() => setTasksOpen(false)} />
      <FeedbackDrawer open={feedbackOpen} onClose={() => setFeedbackOpen(false)} />
    </Layout>
  );
}
