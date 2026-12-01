import { useEffect } from 'react';
import { BrowserRouter, Navigate, Route, Routes, useLocation } from 'react-router-dom';
import { ConfigProvider, Spin } from 'antd';
import zhCN from 'antd/locale/zh_CN';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { AppLayout } from './components/AppLayout';
import { AuthPage } from './pages/auth/AuthPage';
import { WorkbenchPage } from './pages/workbench/WorkbenchPage';
import { DatasetsPage } from './pages/datasets/DatasetsPage';
import { CreateDatasetPage } from './pages/datasets/CreateDatasetPage';
import { DatasetDetailPage } from './pages/datasets/DatasetDetailPage';
import { QueryPage } from './pages/query/QueryPage';
import { SemanticsPage } from './pages/semantics/SemanticsPage';
import { AnalysesPage } from './pages/analyses/AnalysesPage';
import { useAuthStore } from './store/useAuthStore';

const queryClient = new QueryClient();

function ProtectedRoute({ children }: { children: JSX.Element }) {
  const location = useLocation();
  const status = useAuthStore((s) => s.status);

  if (status === 'bootstrapping') {
    return (
      <div
        style={{
          minHeight: '100vh',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          background: '#F6F8FB',
        }}
      >
        <Spin size="large" tip="正在校验安全登录会话..." />
      </div>
    );
  }

  if (status !== 'authenticated') {
    return <Navigate to="/auth" replace state={{ from: location }} />;
  }

  return children;
}

function AppRoutes() {
  const bootstrap = useAuthStore((s) => s.bootstrap);

  useEffect(() => {
    void bootstrap();
  }, [bootstrap]);

  return (
    <Routes>
      <Route path="/auth" element={<AuthPage />} />
      <Route path="/auth/verify-email" element={<AuthPage initialMode="verify" />} />
      <Route path="/auth/reset-password" element={<AuthPage initialMode="reset" />} />
      <Route
        path="/"
        element={
          <ProtectedRoute>
            <AppLayout />
          </ProtectedRoute>
        }
      >
        <Route index element={<Navigate to="/workbench" replace />} />
        <Route path="workbench" element={<WorkbenchPage />} />
        <Route path="datasets" element={<DatasetsPage />} />
        <Route path="datasets/new" element={<CreateDatasetPage />} />
        <Route path="datasets/:id" element={<DatasetDetailPage />} />
        <Route path="query" element={<QueryPage />} />
        <Route path="semantics" element={<SemanticsPage />} />
        <Route path="analyses" element={<AnalysesPage />} />
      </Route>
      <Route path="*" element={<Navigate to="/workbench" replace />} />
    </Routes>
  );
}

export function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <ConfigProvider
        locale={zhCN}
        theme={{
          token: {
            colorPrimary: '#2563EB',
            borderRadius: 8,
            colorBgLayout: '#F7F8FA',
            colorBorder: '#E5E7EB',
            colorBorderSecondary: '#E5E7EB',
            colorText: '#111827',
            colorTextSecondary: '#4B5563',
            fontSize: 13.5,
          },
          components: {
            Card: {
              paddingLG: 20,
            },
            Button: {
              borderRadius: 8,
              controlHeight: 34,
            },
            Segmented: {
              itemSelectedBg: '#FFFFFF',
              trackBg: '#F3F4F6',
            },
            Layout: {
              headerBg: '#FFFFFF',
              siderBg: '#FFFFFF',
            },
          },
        }}
      >
        <BrowserRouter>
          <AppRoutes />
        </BrowserRouter>
      </ConfigProvider>
    </QueryClientProvider>
  );
}

export default App;
