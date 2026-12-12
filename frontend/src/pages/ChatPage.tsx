import { useCallback, useEffect, useRef, useState } from 'react';
import * as api from '../api';
import { Badge, Code, Empty, Notice, Spinner } from '../components/ui';
import { Markdown } from '../components/Markdown';
import { RefreshIcon, SendIcon, StopIcon, TrashIcon } from '../components/icons';
import { errorHint, pretty, stopReasonText, timeStr, truncate } from '../format';
import type { ChatEvent, SessionInfo, TraceEntry } from '../types';

interface Msg {
  id: string;
  role: 'user' | 'assistant';
  text: string;
  at: number;
  streaming?: boolean;
}

interface RawEvent {
  seq: number;
  event: string;
  data: ChatEvent;
}

// 示例问题直接用 pi 的技能命令语法 `/skill:<name>`：
// 只有带命令前缀时 pi 才会把 SKILL.md 展开并触发 skill_invoked 事件（契约 §5.4），
// 否则「问天气」只会命中 MCP 工具，轨迹里看不到技能卡片。
const SUGGESTIONS = [
  {
    label: 'MCP + 技能全链路',
    text: '/skill:weather-query 北京天气怎么样？请用技能和 MCP 工具查询',
  },
  { label: '仅技能', text: '/skill:calculator 帮我算一下 3*7+1 是多少' },
  { label: '纯对话', text: '你好，简单介绍一下你能做什么' },
];

export default function ChatPage() {
  const [session, setSession] = useState<SessionInfo | null>(null);
  const [sessionLoading, setSessionLoading] = useState(false);
  const [sessionError, setSessionError] = useState<{ code: string; message: string; hint: string } | null>(
    null,
  );

  const [messages, setMessages] = useState<Msg[]>([]);
  const [trace, setTrace] = useState<TraceEntry[]>([]);
  const [rawEvents, setRawEvents] = useState<RawEvent[]>([]);
  const [thinking, setThinking] = useState('');

  const [input, setInput] = useState('');
  const [streaming, setStreaming] = useState(false);
  const [runError, setRunError] = useState<{ code: string; message: string; hint: string } | null>(null);
  const [lastRun, setLastRun] = useState<{ runId?: string; stopReason?: string; usage?: unknown } | null>(
    null,
  );

  const abortRef = useRef<AbortController | null>(null);
  const bootRef = useRef(false);
  const seenSeqRef = useRef<Set<number>>(new Set());
  const assistantIdRef = useRef<string | null>(null);
  const messageListRef = useRef<HTMLDivElement | null>(null);

  /* ------------------------------ 会话管理 ------------------------------ */

  const openSession = useCallback(async () => {
    setSessionLoading(true);
    setSessionError(null);
    try {
      const created = await api.createSession({ title: 'Web 试用会话' });
      setSession(created);
      return created;
    } catch (e) {
      const err = e as api.ApiError;
      setSessionError({
        code: err.code ?? 'UNKNOWN',
        message: err.message,
        hint: errorHint(err.code ?? ''),
      });
      return null;
    } finally {
      setSessionLoading(false);
    }
  }, []);

  const refreshSession = useCallback(async (id: string) => {
    try {
      setSession(await api.getSession(id));
    } catch {
      /* 状态刷新失败不打断对话 */
    }
  }, []);

  useEffect(() => {
    // React 严格模式会双跑 effect：用 ref 守卫，避免建出两个会话（§5.5）
    if (bootRef.current) return;
    bootRef.current = true;
    void openSession();
  }, [openSession]);

  useEffect(() => {
    const el = messageListRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [messages, thinking]);

  /* ------------------------------ 事件处理 ------------------------------ */

  const ensureAssistant = useCallback((): string => {
    if (assistantIdRef.current) return assistantIdRef.current;
    const id = `a_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`;
    assistantIdRef.current = id;
    setMessages((prev) => [...prev, { id, role: 'assistant', text: '', at: Date.now(), streaming: true }]);
    return id;
  }, []);

  const handleEvent = useCallback(
    (event: string, data: ChatEvent) => {
      // seq 去重（流内唯一，§5.1）
      if (typeof data.seq === 'number') {
        if (seenSeqRef.current.has(data.seq)) return;
        seenSeqRef.current.add(data.seq);
      }
      setRawEvents((prev) => [...prev, { seq: Number(data.seq ?? -1), event, data }]);

      switch (event) {
        case 'session_ready': {
          setSession((prev) =>
            prev
              ? {
                  ...prev,
                  model: (data.model as SessionInfo['model']) ?? prev.model,
                  skills: (data.skills as SessionInfo['skills']) ?? prev.skills,
                  mcpServers: (data.mcpServers as SessionInfo['mcpServers']) ?? prev.mcpServers,
                }
              : prev,
          );
          break;
        }
        case 'run_started': {
          setLastRun({ runId: String(data.runId ?? '') });
          break;
        }
        case 'text_delta': {
          const id = ensureAssistant();
          const delta = String(data.delta ?? '');
          setMessages((prev) => prev.map((m) => (m.id === id ? { ...m, text: m.text + delta } : m)));
          break;
        }
        case 'thinking_delta': {
          setThinking((prev) => prev + String(data.delta ?? ''));
          break;
        }
        case 'skill_invoked': {
          const skill = (data.skill ?? {}) as { name?: string; description?: string };
          setTrace((prev) => [
            ...prev,
            {
              kind: 'skill',
              key: `skill_${data.seq}_${skill.name ?? ''}`,
              at: Date.now(),
              name: String(skill.name ?? '未知技能'),
              description: skill.description,
              via: data.via ? String(data.via) : undefined,
              callId: data.callId ? String(data.callId) : undefined,
            },
          ]);
          break;
        }
        case 'mcp_call_started': {
          const callId = String(data.callId ?? `call_${data.seq}`);
          setTrace((prev) => [
            ...prev,
            {
              kind: 'mcp',
              key: callId,
              at: Date.now(),
              callId,
              server: String(data.server ?? '?'),
              tool: String(data.tool ?? '?'),
              fullName: data.fullName ? String(data.fullName) : undefined,
              args: data.args,
              status: 'running',
            },
          ]);
          break;
        }
        case 'mcp_call_finished': {
          const callId = String(data.callId ?? '');
          const isError = Boolean(data.isError);
          setTrace((prev) => {
            const idx = prev.findIndex((t) => t.kind === 'mcp' && t.callId === callId);
            const patch = {
              isError,
              durationMs: typeof data.durationMs === 'number' ? data.durationMs : undefined,
              outputText: data.outputText ? String(data.outputText) : undefined,
              structuredContent: data.structuredContent,
              status: (isError ? 'error' : 'ok') as 'error' | 'ok',
            };
            if (idx >= 0) {
              return prev.map((t, i) => (i === idx && t.kind === 'mcp' ? { ...t, ...patch } : t));
            }
            // 没收到 started 的兜底：补一张已完成的卡
            return [
              ...prev,
              {
                kind: 'mcp',
                key: callId || `call_${data.seq}`,
                at: Date.now(),
                callId,
                server: String(data.server ?? '?'),
                tool: String(data.tool ?? '?'),
                ...patch,
              },
            ];
          });
          break;
        }
        case 'final_answer': {
          const id = ensureAssistant();
          setMessages((prev) =>
            prev.map((m) => (m.id === id ? { ...m, text: String(data.text ?? m.text), streaming: false } : m)),
          );
          setLastRun((prev) => ({
            runId: prev?.runId,
            stopReason: data.stopReason ? String(data.stopReason) : prev?.stopReason,
            usage: data.usage ?? prev?.usage,
          }));
          break;
        }
        case 'run_error': {
          const code = String(data.code ?? 'RUN_ERROR');
          setRunError({ code, message: String(data.message ?? '未知错误'), hint: errorHint(code) });
          break;
        }
        case 'done': {
          setLastRun((prev) => ({
            runId: prev?.runId,
            stopReason: String(data.stopReason ?? prev?.stopReason ?? 'stop'),
            usage: prev?.usage,
          }));
          setStreaming(false);
          abortRef.current = null;
          assistantIdRef.current = null;
          setMessages((prev) => prev.map((m) => (m.streaming ? { ...m, streaming: false } : m)));
          break;
        }
        default:
          break;
      }
    },
    [ensureAssistant],
  );

  /* -------------------------------- 发送 -------------------------------- */

  const send = useCallback(
    async (raw?: string) => {
      const text = (raw ?? input).trim();
      if (!text || streaming) return;

      let sess = session;
      if (!sess) {
        sess = await openSession();
        if (!sess) return;
      }

      setRunError(null);
      setThinking('');
      setInput('');
      setStreaming(true);
      assistantIdRef.current = null;
      seenSeqRef.current = new Set();

      setMessages((prev) => [
        ...prev,
        { id: `u_${Date.now()}`, role: 'user', text, at: Date.now() },
      ]);

      const controller = new AbortController();
      abortRef.current = controller;
      const requestId = `r_${Date.now().toString(36)}`;

      try {
        await api.streamChat(
          { sessionId: sess.sessionId, message: text, requestId },
          { onEvent: handleEvent },
          controller.signal,
        );
      } catch (e) {
        if ((e as Error).name !== 'AbortError') {
          const err = e as api.ApiError;
          const code = err.code ?? 'UNKNOWN';
          setRunError({ code, message: err.message, hint: errorHint(code) });
        }
      } finally {
        // abort 后也要立刻解禁（§6.1：500ms 内可再发）
        setStreaming(false);
        abortRef.current = null;
        setMessages((prev) => prev.map((m) => (m.streaming ? { ...m, streaming: false } : m)));
        void refreshSession(sess.sessionId);
      }
    },
    [input, streaming, session, openSession, handleEvent, refreshSession],
  );

  const stop = useCallback(() => {
    abortRef.current?.abort();
    abortRef.current = null;
    setStreaming(false);
    setMessages((prev) => prev.map((m) => (m.streaming ? { ...m, streaming: false } : m)));
  }, []);

  const resetConversation = useCallback(async () => {
    if (!session) return;
    abortRef.current?.abort();
    try {
      await api.resetSession(session.sessionId);
      setMessages([]);
      setTrace([]);
      setRawEvents([]);
      setThinking('');
      setRunError(null);
      setLastRun(null);
      assistantIdRef.current = null;
      seenSeqRef.current = new Set();
      void refreshSession(session.sessionId);
    } catch (e) {
      setRunError({ code: 'RESET_FAILED', message: (e as Error).message, hint: errorHint('') });
    }
  }, [session, refreshSession]);

  const skillsCount = session?.skills?.length ?? 0;
  const mcpOnline = (session?.mcpServers ?? []).filter((s) => s.state === 'connected').length;

  return (
    <div className="page chat-page">
      <header className="page-head">
        <div>
          <h1>对话</h1>
          <p className="muted">输入问题 → Pi 规划 → 技能/MCP 调用 → 最终回答（SSE 实时事件）</p>
        </div>
        <div className="row gap">
          <button type="button" className="btn btn-ghost" onClick={() => void openSession()} disabled={sessionLoading || streaming}>
            {sessionLoading ? <Spinner label="建会话" /> : <><RefreshIcon /> 重建会话</>}
          </button>
          <button type="button" className="btn btn-ghost" onClick={() => void resetConversation()} disabled={!session || streaming}>
            <TrashIcon /> 清空对话
          </button>
        </div>
      </header>

      <section className="session-bar">
        <div className="stat">
          <span className="stat-label">会话</span>
          <Code>{session?.sessionId ?? (sessionLoading ? '创建中…' : '未创建')}</Code>
        </div>
        <div className="stat">
          <span className="stat-label">状态</span>
          <Badge tone={session?.status === 'busy' ? 'warn' : session ? 'ok' : 'neutral'}>
            {session?.status ?? 'closed'}
          </Badge>
        </div>
        <div className="stat">
          <span className="stat-label">模型</span>
          <span className="mono small">{session?.model ? `${session.model.provider}/${session.model.id}` : '—'}</span>
        </div>
        <div className="stat">
          <span className="stat-label">技能</span>
          <span className="mono small">{skillsCount}</span>
        </div>
        <div className="stat">
          <span className="stat-label">MCP</span>
          <span className="mono small">{mcpOnline} 在线</span>
        </div>
        {session?.pendingRestart ? <Badge tone="warn">配置待重启生效</Badge> : null}
        {lastRun?.stopReason ? (
          <div className="stat">
            <span className="stat-label">上一轮</span>
            <span className="small">{stopReasonText(lastRun.stopReason)}</span>
          </div>
        ) : null}
      </section>

      {sessionError ? (
        <Notice tone="error" title={`会话创建失败 ${sessionError.code}`}>
          {sessionError.message}
          <div className="muted small">{sessionError.hint}</div>
          <button type="button" className="btn btn-ghost tiny" onClick={() => void openSession()}>
            重试
          </button>
        </Notice>
      ) : null}

      {runError ? (
        <Notice tone="error" title={`运行错误 ${runError.code}`} onClose={() => setRunError(null)}>
          {runError.message}
          <div className="muted small">{runError.hint}</div>
        </Notice>
      ) : null}

      <div className="chat-grid">
        <section className="messages-card">
          <div className="messages" ref={messageListRef}>
            {messages.length === 0 && !thinking ? (
              <Empty>
                <div className="empty-title">开始一轮对话</div>
                <div>选一个示例直接跑通链路，或在下方向输入框提问。</div>
                <div className="suggest-grid">
                  {SUGGESTIONS.map((s) => (
                    <button
                      key={s.label}
                      type="button"
                      className="suggest"
                      onClick={() => void send(s.text)}
                      disabled={streaming}
                    >
                      <span className="suggest-label">{s.label}</span>
                      <span className="suggest-text mono">{s.text}</span>
                    </button>
                  ))}
                </div>
              </Empty>
            ) : null}

            {messages.map((m) => (
              <div key={m.id} className={`bubble-row ${m.role}`}>
                {m.role === 'assistant' ? <span className="avatar">π</span> : null}
                <div className="bubble">
                  <div className="bubble-meta">
                    <span className="who">{m.role === 'user' ? '我' : 'Pi'}</span>
                    <span className="muted small">{timeStr(m.at)}</span>
                    {m.streaming ? <Badge tone="info">输出中</Badge> : null}
                  </div>
                  <div className="bubble-text">
                    {m.role === 'assistant' ? (
                      <>
                        {m.text ? <Markdown text={m.text} /> : null}
                        {m.streaming ? <span className="cursor">▍</span> : null}
                      </>
                    ) : (
                      m.text
                    )}
                  </div>
                </div>
                {m.role === 'user' ? <span className="avatar me">我</span> : null}
              </div>
            ))}

            {thinking ? (
              <details className="thinking">
                <summary>思考过程（{thinking.length} 字符）</summary>
                <pre>{thinking}</pre>
              </details>
            ) : null}
          </div>

          <div className="composer">
            <div className="composer-box">
            <textarea
              className="composer-input"
              placeholder="输入问题，Enter 发送 / Shift+Enter 换行"
              value={input}
              rows={2}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && !e.shiftKey) {
                  // 中文输入法选词时的 Enter 不能当发送（isComposing 守卫）
                  if (e.nativeEvent.isComposing) return;
                  e.preventDefault();
                  void send();
                }
              }}
              disabled={streaming}
            />
            <div className="composer-actions">
              <span className="composer-hint">Enter 发送 · Shift+Enter 换行</span>
              {streaming ? (
                <button type="button" className="btn btn-danger" onClick={stop}>
                  <StopIcon /> 停止
                </button>
              ) : (
                <button type="button" className="btn btn-primary" onClick={() => void send()} disabled={!input.trim()}>
                  <SendIcon /> 发送
                </button>
              )}
            </div>
            </div>
            <div className="composer-foot muted small">
              {session ? `requestId 每次重试都换新；当前 ${streaming ? '流式接收中' : '空闲'}` : '等待会话创建'}
            </div>
          </div>
        </section>

        <aside className="trace-card">
          <div className="card-head">
            <h2>调用轨迹</h2>
            <span className="muted small">{trace.length} 条</span>
          </div>
          <div className="trace-list">
            {trace.length === 0 ? (
              <Empty>本轮还没有技能 / MCP 事件。技能是否加载看顶部「技能」数量。</Empty>
            ) : null}
            {trace.map((t) =>
              t.kind === 'skill' ? (
                <div key={t.key} className="trace-item skill">
                  <div className="trace-head">
                    <Badge tone="info">技能</Badge>
                    <span className="mono">{t.name}</span>
                    <span className="muted small">{timeStr(t.at)}</span>
                  </div>
                  {t.description ? <div className="trace-desc">{t.description}</div> : null}
                  {t.via ? <div className="muted small">触发方式：{t.via === 'command' ? '显式 /skill 调用' : '模型读取 SKILL.md'}</div> : null}
                </div>
              ) : (
                <div key={t.key} className={`trace-item mcp ${t.status}`}>
                  <div className="trace-head">
                    <Badge tone={t.status === 'error' ? 'error' : t.status === 'running' ? 'warn' : 'ok'}>MCP</Badge>
                    <span className="mono">
                      {t.server}.{t.tool}
                    </span>
                    <span className="muted small">{timeStr(t.at)}</span>
                    {t.status === 'running' ? <Spinner /> : null}
                    {typeof t.durationMs === 'number' ? (
                      <span className="muted small">{t.durationMs}ms</span>
                    ) : null}
                  </div>
                  {t.fullName ? <div className="muted small mono">{t.fullName}</div> : null}
                  {t.args !== undefined ? (
                    <details className="trace-detail">
                      <summary>入参</summary>
                      <pre>{pretty(t.args)}</pre>
                    </details>
                  ) : null}
                  {t.outputText ? (
                    <details className="trace-detail" open={Boolean(t.isError)}>
                      <summary>{t.isError ? '错误输出' : '返回结果'}</summary>
                      <pre className={t.isError ? 'err' : ''}>{truncate(t.outputText, 1200)}</pre>
                    </details>
                  ) : null}
                  {t.structuredContent ? (
                    <details className="trace-detail">
                      <summary>structuredContent</summary>
                      <pre>{truncate(pretty(t.structuredContent), 1200)}</pre>
                    </details>
                  ) : null}
                </div>
              ),
            )}
          </div>

          <details className="raw-events">
            <summary>原始事件流（{rawEvents.length} 帧）</summary>
            <div className="raw-list">
              {rawEvents.map((r, i) => (
                <div key={`${r.seq}-${i}`} className="raw-row">
                  <span className="raw-seq">#{r.seq}</span>
                  <span className={`raw-event ev-${r.event}`}>{r.event}</span>
                  <span className="raw-data" title={pretty(r.data)}>
                    {truncate(JSON.stringify(r.data), 160)}
                  </span>
                </div>
              ))}
            </div>
          </details>
        </aside>
      </div>
    </div>
  );
}
