import { useCallback, useEffect, useState } from 'react';
import { NavLink, Navigate, Route, Routes } from 'react-router-dom';
import * as api from './api';
import { Badge } from './components/ui';
import { ChatIcon, LogoMark, PlugIcon, SkillIcon } from './components/icons';
import ChatPage from './pages/ChatPage';
import SkillsPage from './pages/SkillsPage';
import McpPage from './pages/McpPage';
import type { Health } from './types';

const NAV = [
  { to: '/chat', label: '对话', icon: <ChatIcon /> },
  { to: '/skills', label: '技能管理', icon: <SkillIcon /> },
  { to: '/mcp', label: 'MCP 管理', icon: <PlugIcon /> },
];

export default function App() {
  const [health, setHealth] = useState<Health | null>(null);
  const [healthError, setHealthError] = useState<string | null>(null);

  const loadHealth = useCallback(async () => {
    try {
      setHealth(await api.getHealth());
      setHealthError(null);
    } catch (e) {
      setHealth(null);
      setHealthError((e as Error).message);
    }
  }, []);

  useEffect(() => {
    void loadHealth();
    const timer = window.setInterval(() => void loadHealth(), 10_000);
    return () => window.clearInterval(timer);
  }, [loadHealth]);

  const statusTone = healthError ? 'error' : health?.status === 'ok' ? 'ok' : 'warn';
  const statusText = healthError
    ? '后端未连通'
    : health?.status === 'ok'
      ? '运行正常'
      : health?.status === 'degraded'
        ? '降级（mock）'
        : '未知';

  return (
    <div className="app">
      <aside className="sidebar">
        <div className="brand">
          <span className="brand-logo">
            <LogoMark />
          </span>
          <div className="brand-text">
            <div className="brand-title">Pi 智能体基座</div>
            <div className="brand-sub">Demo 控制台</div>
          </div>
        </div>

        <div className="nav-group">
          <div className="nav-group-title">工作区</div>
          <nav className="nav">
            {NAV.map((item) => (
              <NavLink
                key={item.to}
                to={item.to}
                className={({ isActive }) => (isActive ? 'nav-item active' : 'nav-item')}
              >
                <span className="nav-ico">{item.icon}</span>
                <span>{item.label}</span>
              </NavLink>
            ))}
          </nav>
        </div>

        <div className="status-card">
          <div className="status-card-head">
            <span className="status-card-title">运行状态</span>
            <Badge tone={statusTone}>{statusText}</Badge>
          </div>
          <dl className="status-list">
            <div className="status-row">
              <dt>模型</dt>
              <dd className="ellipsis" title={health?.model ? `${health.model.provider}/${health.model.id}` : ''}>
                {health?.model ? `${health.model.provider}/${health.model.id}` : '—'}
              </dd>
            </div>
            <div className="status-row">
              <dt>Pi</dt>
              <dd>{health?.pi?.version ?? '—'}</dd>
            </div>
            <div className="status-row">
              <dt>会话</dt>
              <dd>{health?.sessions?.active ?? 0} 个</dd>
            </div>
            <div className="status-row">
              <dt>技能</dt>
              <dd>
                {health?.skills?.enabled ?? 0} 启用 · {health?.skills?.disabled ?? 0} 停用
              </dd>
            </div>
            <div className="status-row">
              <dt>MCP</dt>
              <dd>
                {health?.mcp?.connected ?? 0} / {health?.mcp?.servers ?? 0} 在线
              </dd>
            </div>
          </dl>
          <div className="status-foot">
            <span className="mono small ellipsis" title={api.API_PREFIX}>
              {api.API_PREFIX}
            </span>
            {healthError ? (
              <button type="button" className="btn btn-ghost tiny" onClick={() => void loadHealth()}>
                重试
              </button>
            ) : null}
          </div>
        </div>
      </aside>

      <main className="main">
        <Routes>
          <Route path="/" element={<Navigate to="/chat" replace />} />
          <Route path="/chat" element={<ChatPage />} />
          <Route path="/skills" element={<SkillsPage />} />
          <Route path="/mcp" element={<McpPage />} />
          <Route path="*" element={<Navigate to="/chat" replace />} />
        </Routes>
      </main>
    </div>
  );
}
