import { useState } from 'react';
import * as api from '../api';
import { LogoMark } from '../components/icons';
import { Notice, Spinner } from '../components/ui';

/** 登录 / 注册：demo 级账号密码，成功后 token 存 localStorage。 */
export default function LoginPage({ onDone }: { onDone: () => void }) {
  const [mode, setMode] = useState<'login' | 'register'>('login');
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [displayName, setDisplayName] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async () => {
    if (!username.trim() || !password) return;
    setBusy(true);
    setError(null);
    try {
      const res =
        mode === 'login'
          ? await api.login({ username: username.trim(), password })
          : await api.register({ username: username.trim(), password, displayName: displayName.trim() });
      api.setToken(res.token);
      onDone();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="login-wrap">
      <form
        className="login-card"
        onSubmit={(e) => {
          e.preventDefault();
          void submit();
        }}
      >
        <div className="login-brand">
          <span className="brand-logo">
            <LogoMark />
          </span>
          <div>
            <div className="brand-title">Pi 智能体基座</div>
            <div className="brand-sub">登录后即可保存会话与调用记录</div>
          </div>
        </div>

        <div className="login-tabs">
          {(['login', 'register'] as const).map((m) => (
            <button
              key={m}
              type="button"
              className={`login-tab ${mode === m ? 'active' : ''}`}
              onClick={() => {
                setMode(m);
                setError(null);
              }}
            >
              {m === 'login' ? '登录' : '注册'}
            </button>
          ))}
        </div>

        {error ? <Notice tone="error">{error}</Notice> : null}

        <label className="field">
          <span className="field-label">用户名</span>
          <input
            className="input mono"
            value={username}
            autoComplete="username"
            placeholder="alice"
            onChange={(e) => setUsername(e.target.value)}
          />
        </label>
        {mode === 'register' ? (
          <label className="field">
            <span className="field-label">显示名（可选）</span>
            <input
              className="input"
              value={displayName}
              placeholder="Alice"
              onChange={(e) => setDisplayName(e.target.value)}
            />
          </label>
        ) : null}
        <label className="field">
          <span className="field-label">密码</span>
          <input
            className="input"
            type="password"
            value={password}
            autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
            placeholder="至少 6 位"
            onChange={(e) => setPassword(e.target.value)}
          />
        </label>

        <button
          type="submit"
          className="btn btn-primary login-submit"
          disabled={busy || !username.trim() || password.length < 6}
        >
          {busy ? <Spinner label="提交中" /> : mode === 'login' ? '登录' : '注册并登录'}
        </button>

        <p className="muted small login-foot">
          会话与调用记录按账号隔离，密码经 scrypt 加盐存储，服务端只存 token 的哈希。
        </p>
      </form>
    </div>
  );
}
