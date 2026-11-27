import { useEffect, useState } from 'react';
import { Navigate, useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import {
  Alert,
  Button,
  Card,
  Divider,
  Form,
  Input,
  Result,
  Space,
  Spin,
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
  const queryToken = searchParams.get('token') || '';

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
  const [pendingVerifyEmail, setPendingVerifyEmail] = useState<string | null>(null);
  const [resetStep, setResetStep] = useState<'request' | 'confirm'>(
    initialMode === 'reset' || (initialMode !== 'verify' && Boolean(queryToken))
      ? 'confirm'
      : 'request'
  );
  const [verifyState, setVerifyState] = useState<{
    submitting: boolean;
    succeeded: boolean;
    errorMessage?: string;
    verifiedEmail?: string;
  }>({
    submitting: false,
    succeeded: false,
  });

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
    if (initialMode === 'reset' && queryToken) {
      setTab('forgot');
      setResetStep('confirm');
      resetForm.setFieldsValue({ reset_token: queryToken });
    }
  }, [initialMode, queryToken, resetForm]);

  useEffect(() => {
    if (initialMode !== 'verify' || !queryToken) {
      return;
    }
    let cancelled = false;
    setVerifyState({ submitting: true, succeeded: false });
    authApi
      .verifyEmail(queryToken)
      .then((res) => {
        if (cancelled) return;
        setVerifyState({
          submitting: false,
          succeeded: true,
          verifiedEmail: res.user.email,
        });
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        const msg =
          err instanceof ApiError
            ? `${err.code}: ${err.message}`
            : '邮箱验证失败，请重新申请验证邮件。';
        setVerifyState({
          submitting: false,
          succeeded: false,
          errorMessage: msg,
        });
      });
    return () => {
      cancelled = true;
    };
  }, [initialMode, queryToken]);

  if (
    status === 'authenticated' &&
    initialMode !== 'verify' &&
    initialMode !== 'reset'
  ) {
    return <Navigate to={redirectTarget} replace />;
  }

  const formatApiError = (err: unknown, fallback: string) => {
    if (err instanceof ApiError) {
      return `${err.code}: ${err.message}`;
    }
    return fallback;
  };

  const handleLogin = async (values: { email: string; password: string }) => {
    setFormError(null);
    setLoginLoading(true);
    try {
      const res = await authApi.login(values.email, values.password);
      setAuthenticated(res.access_token, res.user);
      message.success('登录成功，已建立安全 HttpOnly Refresh 会话');
      navigate(redirectTarget, { replace: true });
    } catch (err) {
      if (err instanceof ApiError && err.code === 'ACCOUNT_EMAIL_UNVERIFIED') {
        setPendingVerifyEmail(values.email.trim().toLowerCase());
        message.warning('ACCOUNT_EMAIL_UNVERIFIED: 请先完成邮箱验证后再登录。');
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
      message.success(res.message);
    } catch (err) {
      setFormError(formatApiError(err, '注册失败，请稍后重试。'));
    } finally {
      setRegisterLoading(false);
    }
  };

  const handleResendVerification = async () => {
    if (!pendingVerifyEmail) return;
    setFormError(null);
    setResendLoading(true);
    try {
      const res = await authApi.resendVerification(pendingVerifyEmail);
      message.info(res.message);
    } catch (err) {
      message.error(formatApiError(err, '重发验证邮件失败，请稍后再试。'));
    } finally {
      setResendLoading(false);
    }
  };

  const handleManualVerify = async (values: { verification_token: string }) => {
    setFormError(null);
    setVerifyManualLoading(true);
    try {
      const res = await authApi.verifyEmail(values.verification_token.trim());
      message.success(res.message);
      setPendingVerifyEmail(null);
      setTab('login');
      verifyForm.resetFields();
    } catch (err) {
      setFormError(formatApiError(err, '验证凭证无效或已过期。'));
    } finally {
      setVerifyManualLoading(false);
    }
  };

  const handleForgotPassword = async (values: { email: string }) => {
    setFormError(null);
    setForgotLoading(true);
    try {
      const res = await authApi.forgotPassword(values.email);
      message.success(res.message);
      setResetStep('confirm');
    } catch (err) {
      setFormError(formatApiError(err, '发起重置密码请求失败。'));
    } finally {
      setForgotLoading(false);
    }
  };

  const handleResetPassword = async (values: {
    reset_token: string;
    new_password: string;
  }) => {
    setFormError(null);
    setResetLoading(true);
    try {
      const res = await authApi.resetPassword(values.reset_token.trim(), values.new_password);
      message.success(res.message);
      resetForm.resetFields();
      setResetStep('request');
      setTab('login');
      if (initialMode === 'reset') {
        navigate('/auth', { replace: true });
      }
    } catch (err) {
      setFormError(formatApiError(err, '重置密码失败，请检查一次性重置凭证。'));
    } finally {
      setResetLoading(false);
    }
  };

  if (initialMode === 'verify') {
    return (
      <div
        style={{
          minHeight: '100vh',
          background: 'linear-gradient(135deg, #EFF6FF 0%, #F8FAFC 55%, #ECFEFF 100%)',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          padding: 24,
        }}
      >
        <Card style={{ width: 480, borderRadius: 16, boxShadow: '0 12px 32px rgba(15,23,42,0.08)' }}>
          {verifyState.submitting ? (
            <div style={{ textAlign: 'center', padding: '32px 0' }}>
              <Spin size="large" tip="正在校验一次性邮箱激活凭证..." />
            </div>
          ) : verifyState.succeeded ? (
            <Result
              status="success"
              title="邮箱验证成功，账号已激活"
              subTitle={`账号 ${verifyState.verifiedEmail || ''} 已启用（AC-42），一次性验证凭证已消费。`}
              extra={[
                <Button
                  key="to-login"
                  type="primary"
                  onClick={() => navigate('/auth', { replace: true })}
                >
                  前往登录工作台
                </Button>,
              ]}
            />
          ) : (
            <Space direction="vertical" size="middle" style={{ width: '100%' }}>
              <Result
                status="error"
                title="邮箱激活失败或链接已失效"
                subTitle={
                  verifyState.errorMessage ||
                  '请确认一次性激活链接未过期或未被重复使用，您也可以粘贴邮件中的 Token 手动激活。'
                }
              />
              <Form form={verifyForm} layout="vertical" onFinish={handleManualVerify}>
                <Form.Item
                  label="一次性验证 Token"
                  name="verification_token"
                  rules={[{ required: true, min: 16, message: '请输入完整的验证 Token' }]}
                >
                  <Input prefix={<KeyOutlined />} placeholder="粘贴验证邮件中的 token" />
                </Form.Item>
                <Space style={{ width: '100%', justifyContent: 'space-between' }}>
                  <Button onClick={() => navigate('/auth', { replace: true })}>返回登录</Button>
                  <Button type="primary" htmlType="submit" loading={verifyManualLoading}>
                    提交验证
                  </Button>
                </Space>
              </Form>
            </Space>
          )}
        </Card>
      </div>
    );
  }

  return (
    <div
      style={{
        minHeight: '100vh',
        background: 'linear-gradient(135deg, #EFF6FF 0%, #F8FAFC 55%, #ECFEFF 100%)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        padding: 24,
      }}
    >
      <Card style={{ width: 470, borderRadius: 16, boxShadow: '0 12px 32px rgba(15,23,42,0.08)' }}>
        <Space direction="vertical" size={4} style={{ width: '100%', marginBottom: 16 }}>
          <Title level={3} style={{ margin: 0 }}>
            DataPilot 智能数据分析工作台
          </Title>
          <Text type="secondary">
            个人数据隔离空间 · JWT Access + HttpOnly Refresh Cookie (P-01 / D-11)
          </Text>
        </Space>

        {sessionExpiredNotice && (
          <Alert
            type="warning"
            showIcon
            closable
            onClose={clearExpiredNotice}
            style={{ marginBottom: 14 }}
            message="登录会话已失效或已被撤销，请重新登录。"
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

        {pendingVerifyEmail ? (
          <Space direction="vertical" size="middle" style={{ width: '100%' }}>
            <Result
              status="info"
              title="请前往邮箱完成账号激活"
              subTitle={`已向 ${pendingVerifyEmail} 发送一次性验证邮件。未验证前无法进入正常登录态（AC-41）。`}
              extra={[
                <Button
                  key="resend"
                  loading={resendLoading}
                  onClick={handleResendVerification}
                >
                  重新发送验证邮件
                </Button>,
                <Button
                  key="back"
                  type="link"
                  onClick={() => {
                    setPendingVerifyEmail(null);
                    setFormError(null);
                    setTab('login');
                  }}
                >
                  返回登录
                </Button>,
              ]}
            />
            <Divider plain style={{ margin: '4px 0' }}>
              或粘贴邮件中的一次性验证 Token
            </Divider>
            <Form form={verifyForm} layout="vertical" onFinish={handleManualVerify}>
              <Form.Item
                label="验证 Token"
                name="verification_token"
                rules={[{ required: true, min: 16, message: '请输入至少 16 位验证 Token' }]}
              >
                <Input prefix={<KeyOutlined />} placeholder="粘贴验证邮件链接中的 token 参数" />
              </Form.Item>
              <Button
                type="primary"
                htmlType="submit"
                block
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
                    <Alert
                      type="info"
                      showIcon
                      style={{ marginBottom: 14 }}
                      message="P-01 决策：注册后处于待激活态，须完成邮箱验证才可使用数据集与问数。"
                    />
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
                      注册并发送激活邮件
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
                        label="已验证账号邮箱"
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
                          loading={forgotLoading}
                        >
                          发送重置密码邮件
                        </Button>
                        <Button
                          type="link"
                          block
                          onClick={() => setResetStep('confirm')}
                        >
                          已有重置 Token？直接填写新密码
                        </Button>
                      </Space>
                    </Form>
                  ) : (
                    <Form form={resetForm} layout="vertical" onFinish={handleResetPassword}>
                      <Alert
                        type="warning"
                        showIcon
                        style={{ marginBottom: 14 }}
                        message="重置密码后，所有设备上的历史 Refresh 会话将立即撤销（AC-43）。"
                      />
                      <Form.Item
                        label="一次性重置 Token"
                        name="reset_token"
                        rules={[{ required: true, min: 16, message: '请输入重置邮件中的 Token' }]}
                      >
                        <Input prefix={<KeyOutlined />} placeholder="粘贴重置邮件中的 token" />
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
                          loading={resetLoading}
                        >
                          确认重置密码
                        </Button>
                        <Button
                          type="link"
                          block
                          onClick={() => setResetStep('request')}
                        >
                          重新发送重置邮件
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
