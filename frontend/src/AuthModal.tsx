import { LockOutlined, MailOutlined, SmileOutlined, UserOutlined } from '@ant-design/icons';
import { Alert, Form, Input, Modal, Segmented, Select } from 'antd';
import { useEffect, useState } from 'react';

import { login, register } from './api';
import type { AuthSession, LoginType } from './types';

const DEMO_ACCOUNT =
  import.meta.env.VITE_DEMO_ACCOUNT ?? (import.meta.env.DEV ? 'test' : '');
const DEMO_PASSWORD =
  import.meta.env.VITE_DEMO_PASSWORD ?? (import.meta.env.DEV ? 'test123' : '');
const ENABLE_DEMO_LOGIN = Boolean(
  (import.meta.env.VITE_ENABLE_DEMO_LOGIN === 'true' || import.meta.env.DEV) &&
    DEMO_ACCOUNT &&
    DEMO_PASSWORD,
);

interface AuthModalProps {
  open: boolean;
  onCancel: () => void;
  onSuccess: (session: AuthSession) => void;
}

type AuthMode = 'login' | 'register';

interface LoginFormValues {
  account: string;
  password: string;
  loginType: LoginType;
}

interface RegisterFormValues {
  username: string;
  email: string;
  displayName?: string;
  password: string;
  confirmPassword: string;
}

export function AuthModal({ open, onCancel, onSuccess }: AuthModalProps) {
  const [mode, setMode] = useState<AuthMode>('login');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [loginForm] = Form.useForm<LoginFormValues>();
  const [registerForm] = Form.useForm<RegisterFormValues>();

  useEffect(() => {
    if (!ENABLE_DEMO_LOGIN || !open || mode !== 'login') return;
    const currentAccount = loginForm.getFieldValue('account');
    const currentPassword = loginForm.getFieldValue('password');
    if (!currentAccount && !currentPassword) {
      loginForm.setFieldsValue({
        account: DEMO_ACCOUNT,
        password: DEMO_PASSWORD,
      });
    }
  }, [loginForm, mode, open]);

  function switchMode(nextMode: AuthMode) {
    setMode(nextMode);
    setError(null);
  }

  function handleCancel() {
    if (submitting) return;
    setError(null);
    onCancel();
  }

  async function submitLogin(values: LoginFormValues) {
    setSubmitting(true);
    setError(null);
    try {
      const session = await login({
        account: values.account.trim(),
        password: values.password,
        login_type: values.loginType,
      });
      loginForm.resetFields();
      onSuccess(session);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '登录失败，请稍后重试');
    } finally {
      setSubmitting(false);
    }
  }

  async function submitRegister(values: RegisterFormValues) {
    setSubmitting(true);
    setError(null);
    try {
      const session = await register({
        username: values.username.trim(),
        email: values.email.trim(),
        password: values.password,
        displayName: values.displayName?.trim() || undefined,
      });
      registerForm.resetFields(['password', 'confirmPassword']);
      onSuccess(session);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '注册失败，请稍后重试');
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <Modal
      className="auth-modal"
      open={open}
      title={null}
      footer={null}
      width={420}
      onCancel={handleCancel}
      destroyOnHidden
      centered
    >
      <div className="auth-modal__header">
        <h2>{mode === 'login' ? '欢迎来到安心保' : '创建安心保账号'}</h2>
        <p>{mode === 'login' ? '登录后可使用智能顾问与方案管理服务' : '注册后立即进入智能保险顾问'}</p>
      </div>

      <div className="auth-modal__switch">
        <Segmented<AuthMode>
          block
          value={mode}
          options={[
            { label: '账号登录', value: 'login' },
            { label: '新用户注册', value: 'register' },
          ]}
          disabled={submitting}
          onChange={switchMode}
        />
      </div>

      {error ? (
        <Alert className="auth-modal__alert" type="error" showIcon message={error} />
      ) : null}

      {mode === 'login' ? (
        <Form<LoginFormValues>
          form={loginForm}
          layout="vertical"
          initialValues={{
            account: ENABLE_DEMO_LOGIN ? DEMO_ACCOUNT : '',
            password: ENABLE_DEMO_LOGIN ? DEMO_PASSWORD : '',
            loginType: 'auto',
          }}
          onFinish={(values) => void submitLogin(values)}
          requiredMark={false}
        >
          <Form.Item label="登录方式" name="loginType">
            <Select options={[
              { label: '自动识别', value: 'auto' },
              { label: '用户名', value: 'username' },
              { label: '邮箱', value: 'email' },
            ]} />
          </Form.Item>
          <Form.Item
            label="用户名或邮箱"
            name="account"
            rules={[{ required: true, whitespace: true, message: '请输入用户名或邮箱' }]}
          >
            <Input
              prefix={<UserOutlined />}
              size="large"
              autoComplete="username"
              placeholder="请输入用户名或邮箱"
            />
          </Form.Item>
          <Form.Item
            label="密码"
            name="password"
            rules={[{ required: true, message: '请输入登录密码' }]}
          >
            <Input.Password
              prefix={<LockOutlined />}
              size="large"
              autoComplete="current-password"
              placeholder="请输入密码"
            />
          </Form.Item>
          <button className="auth-submit" type="submit" disabled={submitting}>
            {submitting ? '登录中...' : '登录'}
          </button>
          {ENABLE_DEMO_LOGIN ? (
            <p className="auth-demo-hint">
              已自动填入演示账号（<code>{DEMO_ACCOUNT}</code> / <code>{DEMO_PASSWORD}</code>），可直接登录查看完整聊天、保单、理赔与工单示例，也可切到「新用户注册」自建账号。
            </p>
          ) : null}
        </Form>
      ) : (
        <Form<RegisterFormValues>
          form={registerForm}
          layout="vertical"
          onFinish={(values) => void submitRegister(values)}
          requiredMark={false}
        >
          <Form.Item
            label="用户名"
            name="username"
            rules={[{ required: true, whitespace: true, message: '请输入用户名' }]}
          >
            <Input
              prefix={<UserOutlined />}
              size="large"
              maxLength={80}
              autoComplete="username"
              placeholder="请输入用户名"
            />
          </Form.Item>
          <Form.Item
            label="邮箱"
            name="email"
            rules={[
              { required: true, whitespace: true, message: '请输入邮箱' },
              { type: 'email', message: '请输入有效的邮箱地址' },
            ]}
          >
            <Input
              prefix={<MailOutlined />}
              size="large"
              autoComplete="email"
              placeholder="name@example.com"
            />
          </Form.Item>
          <Form.Item label="昵称（可选）" name="displayName">
            <Input
              prefix={<SmileOutlined />}
              size="large"
              maxLength={100}
              placeholder="不填默认使用用户名"
            />
          </Form.Item>
          <Form.Item
            label="密码"
            name="password"
            rules={[
              { required: true, message: '请设置密码' },
              { min: 6, message: '密码至少需要 6 位' },
              {
                validator: (_, value: string) =>
                  !value || value.trim() ? Promise.resolve() : Promise.reject(new Error('密码不能全为空白字符')),
              },
            ]}
          >
            <Input.Password
              prefix={<LockOutlined />}
              size="large"
              autoComplete="new-password"
              placeholder="至少 6 位"
            />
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
            <Input.Password
              prefix={<LockOutlined />}
              size="large"
              autoComplete="new-password"
              placeholder="请再次输入密码"
            />
          </Form.Item>
          <button className="auth-submit" type="submit" disabled={submitting}>
            {submitting ? '注册中...' : '注册并登录'}
          </button>
        </Form>
      )}
    </Modal>
  );
}
