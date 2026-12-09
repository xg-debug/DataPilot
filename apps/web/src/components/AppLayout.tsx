import { useMemo, useState } from 'react';
import { Outlet, useLocation, useNavigate } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import {
  Avatar,
  Badge,
  Dropdown,
  Input,
  Layout,
  Space,
  Tooltip,
  Typography,
  message,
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
  RightOutlined,
  SearchOutlined,
  UserOutlined,
} from '@ant-design/icons';
import { useAuthStore } from '../store/useAuthStore';
import { listBackgroundTasks } from '../api/workspace';
import { listAllFeedback } from '../api/feedback';
import { listDatasets } from '../api/datasets';
import { listSavedAnalyses } from '../api/analyses';
import { createQuerySession } from '../api/query';
import { TasksDrawer } from './TasksDrawer';
import { FeedbackDrawer } from './FeedbackDrawer';

const { Header, Sider, Content } = Layout;
const { Text } = Typography;

const PAGE_LABELS: Record<string, string> = {
  '/workbench': '工作台',
  '/datasets': '数据集',
  '/query': '智能问数',
  '/semantics': '语义管理',
  '/analyses': '我的分析',
};

export function AppLayout() {
  const location = useLocation();
  const navigate = useNavigate();
  const { user, logout } = useAuthStore();

  const [tasksOpen, setTasksOpen] = useState(false);
  const [feedbackOpen, setFeedbackOpen] = useState(false);
  const [quickSearch, setQuickSearch] = useState('');

  const tasksQuery = useQuery({
    queryKey: ['tasks'],
    queryFn: () => listBackgroundTasks(),
    refetchInterval: (query) => {
      const items = query.state.data?.items || [];
      const hasActive = items.some((t) => t.status === 'RUNNING' || t.status === 'QUEUED');
      return hasActive ? 5000 : false;
    },
  });

  const feedbackQuery = useQuery({
    queryKey: ['feedback'],
    queryFn: () => listAllFeedback(),
  });

  const datasetsQuery = useQuery({
    queryKey: ['datasets'],
    queryFn: () => listDatasets(),
  });

  const analysesQuery = useQuery({
    queryKey: ['analyses'],
    queryFn: () => listSavedAnalyses(),
  });

  const tasks = tasksQuery.data?.items || [];
  const feedbacks = feedbackQuery.data?.items || [];
  const datasets = datasetsQuery.data?.items || [];
  const analyses = analysesQuery.data?.items || [];

  const activeRouteKey = useMemo(() => {
    const found = Object.keys(PAGE_LABELS).find((prefix) => location.pathname.startsWith(prefix));
    return found || '/workbench';
  }, [location.pathname]);

  const isQueryRoute = activeRouteKey === '/query';

  const currentLabel = PAGE_LABELS[activeRouteKey] || '工作台';
  const pendingFeedbackCount = feedbacks.filter((f) => f.status === 'PENDING').length;
  const activeTaskCount = tasks.filter(
    (t) => t.status === 'RUNNING' || t.status === 'QUEUED'
  ).length;

  const handleQuickAsk = async () => {
    const q = quickSearch.trim();
    if (!q) {
      navigate('/query');
      return;
    }
    setQuickSearch('');
    const avail = datasets.find((d) => d.status === 'AVAILABLE');
    if (avail) {
      try {
        const sess = await createQuerySession(avail.id, q.slice(0, 32));
        navigate('/query', {
          state: { sessionId: sess.id, datasetId: sess.dataset_id, initialQuestion: q },
        });
        return;
      } catch {
        message.info('已打开问数工作区');
      }
    }
    navigate('/query', { state: { initialQuestion: q } });
  };

  return (
    <Layout style={{ minHeight: '100vh', background: 'var(--dp-bg-canvas)' }}>
      <Sider
        width={220}
        theme="light"
        style={{
          background: 'var(--dp-bg-sidebar)',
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
            height: 56,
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
              width: 26,
              height: 26,
              borderRadius: 6,
              background: '#2563EB',
              color: '#FFFFFF',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              fontWeight: 700,
              fontSize: 13.5,
            }}
          >
            D
          </div>
          <span style={{ fontWeight: 700, fontSize: 15.5, letterSpacing: '-0.02em', color: '#111827' }}>
            DataPilot
          </span>
        </div>

        <div style={{ padding: '12px 12px 6px' }}>
          <button
            type="button"
            className="dp-primary-cta"
            onClick={() => navigate('/query', { state: { startNew: Date.now() } })}
          >
            <MessageOutlined />
            <span>新建问数</span>
          </button>
        </div>

        <div style={{ padding: '2px 12px', flex: 1, overflowY: 'auto' }}>
          <div className="dp-nav-section-label">工作空间</div>
          <button
            type="button"
            className={`dp-nav-item ${activeRouteKey === '/workbench' ? 'is-active' : ''}`}
            onClick={() => navigate('/workbench')}
          >
            <Space size={9}>
              <HomeOutlined />
              <span>工作台</span>
            </Space>
          </button>

          <button
            type="button"
            className={`dp-nav-item ${activeRouteKey === '/query' ? 'is-active' : ''}`}
            onClick={() => navigate('/query')}
          >
            <Space size={9}>
              <MessageOutlined />
              <span>智能问数</span>
            </Space>
          </button>

          <div className="dp-nav-section-label">数据与资产</div>
          <button
            type="button"
            className={`dp-nav-item ${activeRouteKey === '/datasets' ? 'is-active' : ''}`}
            onClick={() => navigate('/datasets')}
          >
            <Space size={9}>
              <DatabaseOutlined />
              <span>数据集</span>
            </Space>
            {datasets.length > 0 && <span className="dp-nav-count">{datasets.length}</span>}
          </button>

          <button
            type="button"
            className={`dp-nav-item ${activeRouteKey === '/semantics' ? 'is-active' : ''}`}
            onClick={() => navigate('/semantics')}
          >
            <Space size={9}>
              <ApartmentOutlined />
              <span>语义管理</span>
            </Space>
          </button>

          <button
            type="button"
            className={`dp-nav-item ${activeRouteKey === '/analyses' ? 'is-active' : ''}`}
            onClick={() => navigate('/analyses')}
          >
            <Space size={9}>
              <BarChartOutlined />
              <span>我的分析</span>
            </Space>
            {analyses.length > 0 && <span className="dp-nav-count">{analyses.length}</span>}
          </button>
        </div>
      </Sider>

      <Layout style={{ background: 'var(--dp-bg-canvas)' }}>
        <Header
          style={{
            height: 56,
            background: '#ffffff',
            borderBottom: '1px solid var(--dp-border)',
            padding: '0 28px',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            position: 'sticky',
            top: 0,
            zIndex: 20,
          }}
        >
          <Space size={8} style={{ fontSize: 13.5 }}>
            <Text type="secondary" style={{ cursor: 'pointer' }} onClick={() => navigate('/workbench')}>
              工作空间
            </Text>
            <RightOutlined style={{ fontSize: 10, color: 'var(--dp-text-muted)' }} />
            <Text strong style={{ color: 'var(--dp-text-primary)' }}>
              {currentLabel}
            </Text>
          </Space>

          <Space size={10}>
            <Input
              prefix={<SearchOutlined style={{ color: 'var(--dp-text-muted)' }} />}
              placeholder="输入问题快速问数..."
              value={quickSearch}
              onChange={(e) => setQuickSearch(e.target.value)}
              onPressEnter={() => void handleQuickAsk()}
              style={{
                width: 240,
                height: 34,
                borderRadius: 8,
                background: '#F9FAFB',
                borderColor: 'var(--dp-border)',
              }}
            />

            <Tooltip title="反馈追踪">
              <Badge count={pendingFeedbackCount} size="small" offset={[-3, 3]}>
                <button
                  type="button"
                  className="dp-topbar-icon-btn"
                  onClick={() => setFeedbackOpen(true)}
                  aria-label="反馈追踪"
                >
                  <BugOutlined />
                </button>
              </Badge>
            </Tooltip>

            <Tooltip title="后台任务与导出">
              <Badge count={activeTaskCount} size="small" offset={[-3, 3]}>
                <button
                  type="button"
                  className="dp-topbar-icon-btn"
                  onClick={() => setTasksOpen(true)}
                  aria-label="后台任务与导出"
                >
                  <BellOutlined />
                </button>
              </Badge>
            </Tooltip>

            <Dropdown
              menu={{
                items: [
                  {
                    key: 'logout',
                    icon: <LogoutOutlined />,
                    label: '退出登录',
                    onClick: async () => {
                      await logout();
                      navigate('/auth', { replace: true });
                    },
                  },
                ],
              }}
            >
              <Space
                style={{
                  cursor: 'pointer',
                  height: 34,
                  padding: '0 10px 0 6px',
                  borderRadius: 8,
                  border: '1px solid var(--dp-border)',
                  background: '#ffffff',
                }}
              >
                <Avatar
                  size={22}
                  icon={<UserOutlined />}
                  style={{ backgroundColor: '#1E293B' }}
                />
                <Text style={{ fontSize: 13 }}>{user?.email || '已登录'}</Text>
              </Space>
            </Dropdown>
          </Space>
        </Header>

        <Content
          style={
            isQueryRoute
              ? {
                  padding: '16px 20px',
                  height: 'calc(100vh - 56px)',
                  display: 'flex',
                  flexDirection: 'column',
                  overflow: 'hidden',
                }
              : { padding: '24px 28px', overflowX: 'hidden' }
          }
        >
          <Outlet />
        </Content>
      </Layout>

      <TasksDrawer open={tasksOpen} onClose={() => setTasksOpen(false)} />
      <FeedbackDrawer open={feedbackOpen} onClose={() => setFeedbackOpen(false)} />
    </Layout>
  );
}
