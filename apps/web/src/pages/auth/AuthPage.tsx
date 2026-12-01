import { useEffect, useState } from 'react';
import { Navigate, useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import {
  Alert,
  Button,
  Card,
  Form,
  Input,
  Result,
  Space,
  Tabs,
  Typography,
  message,
} from 'antd';
import {
  CheckCircleOutlined,
  KeyOutlined,
  LockOutlined,
  MailOutlined,
} from '@ant-design/icons';
import * as authApi from '../../api/auth';
import { ApiError } from '../../api/client';
import { useAuthStore } from '../../store/useAuthStore';

const { Title, Text } = Typography;

type AuthMode = 'login' | 'register' | 'verify' | 'forgot' | 'reset';

interface AuthPageProps {
  initialMode?: AuthMode;
}

export function AuthPage({ initialMode = 'login' }: AuthPageProps) {
  const navigate = useNavigate();
  const location = useLocation();
  const [searchParams] = useSearchParams();
  const queryEmail = searchParams.get('email') || '';

  const {
    status,
    sessionExpiredNotice,
    setAuthenticated,
    clearExpiredNotice,
  } = useAuthStore();

  const [tab, setTab] = useState<'login' | 'register' | 'forgot'>(
    initialMode === 'register'
      ? 'register'
      : initialMode === 'forgot' || initialMode === 'reset'
        ? 'forgot'
        : 'login'
  );
  const [pendingVerifyEmail, setPendingVerifyEmail] = useState<string | null>(
    initialMode === 'verify' ? queryEmail || '' : null
  );
  const [resendCooldown, setResendCooldown] = useState<number>(0);

  const [resetStep, setResetStep] = useState<'request' | 'confirm'>(
    initialMode === 'reset' ? 'confirm' : 'request'
  );
  const [resetEmail, setResetEmail] = useState<string>(queryEmail);

  const [loginLoading, setLoginLoading] = useState(false);
  const [registerLoading, setRegisterLoading] = useState(false);
  const [resendLoading, setResendLoading] = useState(false);
  const [verifyManualLoading, setVerifyManualLoading] = useState(false);
  const [forgotLoading, setForgotLoading] = useState(false);
  const [resetLoading, setResetLoading] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);

  const [verifyForm] = Form.useForm();
  const [resetForm] = Form.useForm();

  const redirectTarget =
    (location.state as { from?: { pathname?: string; search?: string } } | null)?.from
      ?.pathname || '/workbench';

  useEffect(() => {
    if (resendCooldown <= 0) return;
    const timer = window.setTimeout(() => {
      setResendCooldown((prev) => Math.max(0, prev - 1));
    }, 1000);
    return () => window.clearTimeout(timer);
  }, [resendCooldown]);

  useEffect(() => {
    if (resetStep === 'confirm' && resetEmail) {
      resetForm.setFieldsValue({ email: resetEmail });
    }
  }, [resetStep, resetEmail, resetForm]);

  useEffect(() => {
    if (pendingVerifyEmail !== null) {
      verifyForm.setFieldsValue({ email: pendingVerifyEmail });
    }
  }, [pendingVerifyEmail, verifyForm]);

  if (
    status === 'authenticated' &&
    initialMode !== 'verify' &&
    initialMode !== 'reset'
  ) {
    return <Navigate to={redirectTarget} replace />;
  }

  const formatApiError = (err: unknown, fallback: string) => {
    if (err instanceof ApiError) {
      return err.message;
    }
    return fallback;
  };

  const handleLogin = async (values: { email: string; password: string }) => {
    setFormError(null);
    setLoginLoading(true);
    try {
      const res = await authApi.login(values.email, values.password);
      setAuthenticated(res.access_token, res.user);
      message.success('登录成功，欢迎回来');
      navigate(redirectTarget, { replace: true });
    } catch (err) {
      if (err instanceof ApiError && err.code === 'ACCOUNT_EMAIL_UNVERIFIED') {
        const cleanEmail = values.email.trim().toLowerCase();
        setPendingVerifyEmail(cleanEmail);
        message.warning('账号尚未激活，请输入邮箱验证码完成激活。');
      } else {
        setFormError(formatApiError(err, '登录失败，请检查邮箱与密码。'));
      }
    } finally {
      setLoginLoading(false);
    }
  };

  const handleRegister = async (values: { email: string; password: string }) => {
    setFormError(null);
    setRegisterLoading(true);
    try {
      const res = await authApi.register(values.email, values.password);
      setPendingVerifyEmail(res.email);
      setResendCooldown(60);
      message.success(res.message);
    } catch (err) {
      setFormError(formatApiError(err, '注册失败，请稍后重试。'));
    } finally {
      setRegisterLoading(false);
    }
  };

  const handleResendVerification = async () => {
    const emailToUse = (
      pendingVerifyEmail ||
      String(verifyForm.getFieldValue('email') || '')
    ).trim();
    if (!emailToUse) {
      message.warning('请先填写需要激活的邮箱地址');
      return;
    }
    setFormError(null);
    setResendLoading(true);
    try {
      const res = await authApi.resendVerification(emailToUse);
      setResendCooldown(60);
      message.info(res.message);
    } catch (err) {
      message.error(formatApiError(err, '重发验证码失败，请稍后再试。'));
    } finally {
      setResendLoading(false);
    }
  };

  const handleVerifyCode = async (values: { email?: string; code: string }) => {
    const targetEmail = (pendingVerifyEmail || values.email || '').trim();
    if (!targetEmail) {
      setFormError('请填写待激活的邮箱地址');
      return;
    }
    setFormError(null);
    setVerifyManualLoading(true);
    try {
      const res = await authApi.verifyEmail(targetEmail, values.code.trim());
      message.success(res.message);
      setPendingVerifyEmail(null);
      setTab('login');
      verifyForm.resetFields();
      if (initialMode === 'verify') {
        navigate('/auth', { replace: true });
      }
    } catch (err) {
      setFormError(formatApiError(err, '验证码无效或已过期，请重新获取。'));
    } finally {
      setVerifyManualLoading(false);
    }
  };

  const handleForgotPassword = async (values: { email: string }) => {
    const cleanEmail = values.email.trim().toLowerCase();
    setFormError(null);
    setForgotLoading(true);
    try {
      const res = await authApi.forgotPassword(cleanEmail);
      setResetEmail(cleanEmail);
      setResendCooldown(60);
      message.success(res.message);
      setResetStep('confirm');
    } catch (err) {
      setFormError(formatApiError(err, '发起重置密码请求失败。'));
    } finally {
      setForgotLoading(false);
    }
  };

  const handleResetPassword = async (values: {
    email: string;
    code: string;
    new_password: string;
  }) => {
    setFormError(null);
    setResetLoading(true);
    try {
      const res = await authApi.resetPassword(
        values.email.trim(),
        values.code.trim(),
        values.new_password
      );
      message.success(res.message);
      resetForm.resetFields();
      setResetStep('request');
      setTab('login');
      if (initialMode === 'reset') {
        navigate('/auth', { replace: true });
      }
    } catch (err) {
      setFormError(formatApiError(err, '重置密码失败，请检查邮箱验证码是否正确。'));
    } finally {
      setResetLoading(false);
    }
  };

  return (
    <div
      style={{
        minHeight: '100vh',
        background: '#F7F8FA',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        padding: 24,
      }}
    >
      <Card
        style={{
          width: 440,
          borderRadius: 12,
          border: '1px solid #E5E7EB',
          boxShadow: '0 4px 16px rgba(17, 24, 39, 0.04)',
        }}
      >
        <Space direction="vertical" size={6} style={{ width: '100%', marginBottom: 18 }}>
          <Space size={10} align="center">
            <div
              style={{
                width: 28,
                height: 28,
                borderRadius: 6,
                background: '#2563EB',
                color: '#FFFFFF',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                fontWeight: 700,
                fontSize: 14,
              }}
            >
              D
            </div>
            <Title level={4} style={{ margin: 0, letterSpacing: '-0.02em' }}>
              DataPilot
            </Title>
          </Space>
          <Text type="secondary" style={{ fontSize: 13 }}>
            用自然语言洞察业务数据，让分析更简单
          </Text>
        </Space>

        {sessionExpiredNotice && (
          <Alert
            type="warning"
            showIcon
            closable
            onClose={clearExpiredNotice}
            style={{ marginBottom: 14 }}
            message="登录状态已失效，请重新登录。"
          />
        )}

        {formError && (
          <Alert
            type="error"
            showIcon
            closable
            onClose={() => setFormError(null)}
            style={{ marginBottom: 14 }}
            message={formError}
          />
        )}

        {pendingVerifyEmail !== null ? (
          <Space direction="vertical" size="middle" style={{ width: '100%' }}>
            <Result
              status="info"
              style={{ padding: '12px 0' }}
              title="请输入邮箱验证码完成激活"
              subTitle={
                pendingVerifyEmail
                  ? `已向 ${pendingVerifyEmail} 发送 6 位数字验证码，未验证前暂不可登录。`
                  : '请输入注册邮箱及收到的 6 位数字验证码。'
              }
              extra={[
                <Button
                  key="resend"
                  loading={resendLoading}
                  disabled={resendCooldown > 0}
                  onClick={handleResendVerification}
                >
                  {resendCooldown > 0 ? `重新发送 (${resendCooldown}s)` : '重新发送验证码'}
                </Button>,
                <Button
                  key="back"
                  type="link"
                  onClick={() => {
                    setPendingVerifyEmail(null);
                    setFormError(null);
                    setTab('login');
                    if (initialMode === 'verify') {
                      navigate('/auth', { replace: true });
                    }
                  }}
                >
                  返回登录
                </Button>,
              ]}
            />
            <Form form={verifyForm} layout="vertical" onFinish={handleVerifyCode}>
              {!pendingVerifyEmail && (
                <Form.Item
                  label="注册邮箱"
                  name="email"
                  rules={[
                    { required: true, message: '请输入注册邮箱' },
                    { type: 'email', message: '请输入合法邮箱' },
                  ]}
                >
                  <Input prefix={<MailOutlined />} placeholder="name@company.com" />
                </Form.Item>
              )}
              <Form.Item
                label="6 位邮箱验证码"
                name="code"
                rules={[
                  { required: true, message: '请输入 6 位数字验证码' },
                  { pattern: /^\d{6}$/, message: '验证码为 6 位数字' },
                ]}
              >
                <Input
                  prefix={<KeyOutlined />}
                  maxLength={6}
                  placeholder="请输入邮件中的 6 位数字验证码"
                />
              </Form.Item>
              <Button
                type="primary"
                htmlType="submit"
                block
                size="large"
                icon={<CheckCircleOutlined />}
                loading={verifyManualLoading}
              >
                验证邮箱并激活账号
              </Button>
            </Form>
          </Space>
        ) : (
          <Tabs
            activeKey={tab}
            onChange={(k) => {
              setTab(k as 'login' | 'register' | 'forgot');
              setFormError(null);
              if (k !== 'forgot') {
                setResetStep('request');
              }
            }}
            items={[
              {
                key: 'login',
                label: '账号登录',
                children: (
                  <Form layout="vertical" onFinish={handleLogin}>
                    <Form.Item
                      label="工作邮箱"
                      name="email"
                      rules={[
                        { required: true, message: '请输入邮箱' },
                        { type: 'email', message: '邮箱格式不正确' },
                      ]}
                    >
                      <Input prefix={<MailOutlined />} placeholder="name@company.com" />
                    </Form.Item>
                    <Form.Item
                      label="密码"
                      name="password"
                      rules={[{ required: true, message: '请输入密码' }]}
                    >
                      <Input.Password prefix={<LockOutlined />} placeholder="请输入登录密码" />
                    </Form.Item>
                    <Button
                      type="primary"
                      htmlType="submit"
                      block
                      size="large"
                      loading={loginLoading}
                    >
                      登录进入工作台
                    </Button>
                  </Form>
                ),
              },
              {
                key: 'register',
                label: '邮箱注册',
                children: (
                  <Form layout="vertical" onFinish={handleRegister}>
                    <Form.Item
                      label="注册邮箱"
                      name="email"
                      rules={[
                        { required: true, message: '请输入邮箱' },
                        { type: 'email', message: '请输入合法邮箱' },
                      ]}
                    >
                      <Input prefix={<MailOutlined />} placeholder="newuser@company.com" />
                    </Form.Item>
                    <Form.Item
                      label="设置密码（至少 8 位，需含字母和数字）"
                      name="password"
                      rules={[
                        { required: true, message: '请输入密码' },
                        { min: 8, message: '密码至少 8 位' },
                        {
                          pattern: /^(?=.*[A-Za-z])(?=.*\d).{8,128}$/,
                          message: '密码须同时包含字母和数字',
                        },
                      ]}
                    >
                      <Input.Password prefix={<LockOutlined />} />
                    </Form.Item>
                    <Form.Item
                      label="确认密码"
                      name="confirmPassword"
                      dependencies={['password']}
                      rules={[
                        { required: true, message: '请再次输入密码' },
                        ({ getFieldValue }) => ({
                          validator(_, value) {
                            if (!value || getFieldValue('password') === value) {
                              return Promise.resolve();
                            }
                            return Promise.reject(new Error('两次输入的密码不一致'));
                          },
                        }),
                      ]}
                    >
                      <Input.Password prefix={<LockOutlined />} />
                    </Form.Item>
                    <Button
                      type="primary"
                      htmlType="submit"
                      block
                      size="large"
                      loading={registerLoading}
                    >
                      注册并发送验证码
                    </Button>
                  </Form>
                ),
              },
              {
                key: 'forgot',
                label: '找回密码',
                children:
                  resetStep === 'request' ? (
                    <Form layout="vertical" onFinish={handleForgotPassword}>
                      <Form.Item
                        label="已激活账号邮箱"
                        name="email"
                        rules={[{ required: true, type: 'email', message: '请输入合法邮箱' }]}
                      >
                        <Input prefix={<MailOutlined />} placeholder="name@company.com" />
                      </Form.Item>
                      <Space direction="vertical" style={{ width: '100%' }}>
                        <Button
                          type="primary"
                          htmlType="submit"
                          block
                          size="large"
                          loading={forgotLoading}
                        >
                          发送重置验证码
                        </Button>
                        <Button
                          type="link"
                          block
                          onClick={() => setResetStep('confirm')}
                        >
                          已收到验证码？直接重置密码
                        </Button>
                      </Space>
                    </Form>
                  ) : (
                    <Form form={resetForm} layout="vertical" onFinish={handleResetPassword}>
                      <Form.Item
                        label="账号邮箱"
                        name="email"
                        rules={[
                          { required: true, message: '请输入账号邮箱' },
                          { type: 'email', message: '请输入合法邮箱' },
                        ]}
                      >
                        <Input prefix={<MailOutlined />} placeholder="name@company.com" />
                      </Form.Item>
                      <Form.Item
                        label="6 位邮箱验证码"
                        name="code"
                        rules={[
                          { required: true, message: '请输入 6 位数字验证码' },
                          { pattern: /^\d{6}$/, message: '验证码为 6 位数字' },
                        ]}
                      >
                        <Input
                          prefix={<KeyOutlined />}
                          maxLength={6}
                          placeholder="请输入邮件中的 6 位数字验证码"
                        />
                      </Form.Item>
                      <Form.Item
                        label="新密码（至少 8 位，需含字母和数字）"
                        name="new_password"
                        rules={[
                          { required: true, message: '请输入新密码' },
                          { min: 8, message: '至少 8 位' },
                          {
                            pattern: /^(?=.*[A-Za-z])(?=.*\d).{8,128}$/,
                            message: '密码须同时包含字母和数字',
                          },
                        ]}
                      >
                        <Input.Password prefix={<LockOutlined />} />
                      </Form.Item>
                      <Space direction="vertical" style={{ width: '100%' }}>
                        <Button
                          type="primary"
                          htmlType="submit"
                          block
                          size="large"
                          loading={resetLoading}
                        >
                          确认重置密码
                        </Button>
                        <Button
                          type="link"
                          block
                          onClick={() => setResetStep('request')}
                        >
                          重新获取验证码
                        </Button>
                      </Space>
                    </Form>
                  ),
              },
            ]}
          />
        )}
      </Card>
    </div>
  );
}
