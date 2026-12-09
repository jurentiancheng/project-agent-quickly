import { useCallback, useEffect, useState } from 'react';
import { NavLink, Navigate, Route, Routes } from 'react-router-dom';
import * as api from './api';
import { Badge } from './components/ui';
import ChatPage from './pages/ChatPage';
import SkillsPage from './pages/SkillsPage';
import McpPage from './pages/McpPage';
import type { Health } from './types';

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
      ? '正常'
      : health?.status === 'degraded'
        ? '降级（mock）'
        : '未知';

  return (
    <div className="app">
      <aside className="sidebar">
        <div className="brand">
          <span className="brand-dot" />
          <div>
            <div className="brand-title">Pi 智能体基座</div>
            <div className="brand-sub">Demo 控制台</div>
          </div>
        </div>

        <nav className="nav">
          <NavLink to="/chat" className={({ isActive }) => (isActive ? 'nav-item active' : 'nav-item')}>
            <span className="nav-ico">💬</span> 对话
          </NavLink>
          <NavLink to="/skills" className={({ isActive }) => (isActive ? 'nav-item active' : 'nav-item')}>
            <span className="nav-ico">🧩</span> 技能管理
          </NavLink>
          <NavLink to="/mcp" className={({ isActive }) => (isActive ? 'nav-item active' : 'nav-item')}>
            <span className="nav-ico">🔌</span> MCP 管理
          </NavLink>
        </nav>

        <div className="sidebar-foot">
          <div className="health-row">
            <Badge tone={statusTone}>{statusText}</Badge>
            <span className="muted">
              {health?.model ? `${health.model.provider}/${health.model.id}` : ''}
            </span>
          </div>
          <div className="muted small">
            Pi {health?.pi?.version ?? '—'} · 会话 {health?.sessions?.active ?? 0} 个
          </div>
          <div className="muted small">
            技能 {health?.skills?.enabled ?? 0} 启用 / {health?.skills?.disabled ?? 0} 停用
          </div>
          <div className="muted small">
            MCP {health?.mcp?.connected ?? 0}／{health?.mcp?.servers ?? 0} 在线
          </div>
          <div className="muted small ellipsis" title={api.API_PREFIX}>
            后端 {api.API_PREFIX}
          </div>
          {healthError ? (
            <button type="button" className="btn btn-ghost tiny" onClick={() => void loadHealth()}>
              重试
            </button>
          ) : null}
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
