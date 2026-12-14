import { useCallback, useEffect, useRef, useState } from 'react';
import * as api from '../api';
import { Badge, Empty, Notice, Spinner } from '../components/ui';
import { Markdown } from '../components/Markdown';
import { PlusIcon, RefreshIcon, SendIcon, StopIcon } from '../components/icons';
import { errorHint, pretty, stopReasonText, timeStr, truncate } from '../format';
import type {
  ChatEvent,
  RunRecord,
  SessionInfo,
  SessionSummary,
  TraceEntry,
} from '../types';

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

// 示例问题用 pi 的技能命令语法 /skill:<name>：带前缀才会展开 SKILL.md 触发 skill_invoked
const SUGGESTIONS = [
  { label: 'MCP + 技能全链路', text: '/skill:calculator 帮我算一下 3*7+1，并查询北京天气' },
  { label: '仅技能', text: '/skill:calculator 帮我算一下 3*7+1 是多少' },
  { label: '纯对话', text: '你好，简单介绍一下你能做什么' },
];

/** 历史 run 的事件 → 与实时轨迹同一套渲染结构 */
function runToTrace(run: RunRecord | undefined): TraceEntry[] {
  if (!run) return [];
  const out: TraceEntry[] = [];
  for (const e of run.events) {
    const p = (e.payload ?? {}) as Record<string, any>;
    const at = Date.parse(e.at) || Date.now();
    if (e.type === 'skill') {
      out.push({
        kind: 'skill',
        key: `s_${run.runId}_${e.seq}`,
        at,
        name: String(e.name ?? '技能'),
        description: p.description ? String(p.description) : undefined,
        via: p.via ? String(p.via) : undefined,
      });
    } else if (e.type === 'mcp_call') {
      const [server, tool] = String(e.name ?? '?').split('.');
      out.push({
        kind: 'mcp',
        key: `m_${run.runId}_${e.seq}`,
        at,
        callId: String(p.callId ?? ''),
        server: server ?? '?',
        tool: tool ?? '?',
        args: p.args ?? undefined,
        outputText: p.output ? String(p.output) : undefined,
        isError: e.status === 'error',
        durationMs: e.durationMs ?? undefined,
        status: e.status === 'error' ? 'error' : e.status === 'running' ? 'running' : 'ok',
      });
    } else if (e.type === 'agent_call') {
      out.push({
        kind: 'agent',
        key: `a_${run.runId}_${e.seq}`,
        at,
        provider: String((p.model as any)?.provider ?? run.model.provider ?? '?'),
        model: String((p.model as any)?.id ?? run.model.id ?? '?'),
        input: Number((p.usage as any)?.input ?? run.usage.input ?? 0),
        output: Number((p.usage as any)?.output ?? run.usage.output ?? 0),
        durationMs: e.durationMs ?? undefined,
        stopReason: p.stopReason ? String(p.stopReason) : undefined,
      });
    }
  }
  return out;
}

const fmtTime = (iso: string) => {
  const d = new Date(iso);
  return `${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')} ${String(
    d.getHours(),
  ).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
};

export default function ChatPage() {
  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [session, setSession] = useState<SessionInfo | null>(null);
  const [sessionLoading, setSessionLoading] = useState(false);
  const [sessionError, setSessionError] = useState<{ code: string; message: string; hint: string } | null>(
    null,
  );

  const [messages, setMessages] = useState<Msg[]>([]);
  const [trace, setTrace] = useState<TraceEntry[]>([]);
  const [rawEvents, setRawEvents] = useState<RawEvent[]>([]);
  const [thinking, setThinking] = useState('');
  const [traceOpen, setTraceOpen] = useState(false);
  const [runs, setRuns] = useState<RunRecord[]>([]);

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

  /* ------------------------------ 会话列表 ------------------------------ */

  const refreshSessions = useCallback(async () => {
    try {
      const res = await api.listSessions();
      setSessions(res.items ?? []);
      return res.items ?? [];
    } catch {
      return [];
    }
  }, []);

  const loadDetail = useCallback(async (id: string) => {
    setSessionLoading(true);
    setSessionError(null);
    try {
      const detail = await api.getSessionDetail(id);
      setSession({ sessionId: detail.sessionId, status: 'ready', title: detail.title } as SessionInfo);
      setMessages(
        detail.messages.map((m) => ({
          id: `h_${m.seq}`,
          role: m.role,
          text: m.content,
          at: Date.parse(m.at) || Date.now(),
        })),
      );
      setRuns(detail.runs ?? []);
      setTrace(runToTrace(detail.runs[detail.runs.length - 1]));
      setRawEvents([]);
      setLastRun(
        detail.runs.length
          ? { runId: detail.runs[detail.runs.length - 1].runId, stopReason: detail.runs[detail.runs.length - 1].stopReason ?? undefined }
          : null,
      );
    } catch (e) {
      const err = e as api.ApiError;
      setSessionError({ code: err.code ?? 'UNKNOWN', message: err.message, hint: errorHint(err.code ?? '') });
    } finally {
      setSessionLoading(false);
    }
  }, []);

  const openSession = useCallback(async () => {
    setSessionLoading(true);
    setSessionError(null);
    try {
      const created = await api.createSession({ title: '新会话' });
      setSession(created);
      setMessages([]);
      setTrace([]);
      setRuns([]);
      setRawEvents([]);
      setThinking('');
      setRunError(null);
      setLastRun(null);
      await refreshSessions();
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
  }, [refreshSessions]);

  useEffect(() => {
    if (bootRef.current) return; // 严格模式双跑守卫
    bootRef.current = true;
    void (async () => {
      const items = await refreshSessions();
      if (items.length) await loadDetail(items[0].sessionId);
      else await openSession();
    })();
  }, [refreshSessions, loadDetail, openSession]);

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
          const usage = (data.usage ?? {}) as { input?: number; output?: number };
          setTrace((prev) => [
            ...prev,
            {
              kind: 'agent',
              key: `agent_${data.seq}`,
              at: Date.now(),
              provider: session?.model?.provider ?? '?',
              model: session?.model?.id ?? '?',
              input: Number(usage.input ?? 0),
              output: Number(usage.output ?? 0),
              stopReason: data.stopReason ? String(data.stopReason) : undefined,
            },
          ]);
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
    [ensureAssistant, session],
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
      setTrace([]);
      setRawEvents([]);

      setMessages((prev) => [...prev, { id: `u_${Date.now()}`, role: 'user', text, at: Date.now() }]);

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
        setStreaming(false);
        abortRef.current = null;
        setMessages((prev) => prev.map((m) => (m.streaming ? { ...m, streaming: false } : m)));
        void refreshSessions();
      }
    },
    [input, streaming, session, openSession, handleEvent, refreshSessions],
  );

  const stop = useCallback(() => {
    abortRef.current?.abort();
    abortRef.current = null;
    setStreaming(false);
    setMessages((prev) => prev.map((m) => (m.streaming ? { ...m, streaming: false } : m)));
  }, []);

  const selectSession = useCallback(
    async (id: string) => {
      if (streaming) stop();
      await loadDetail(id);
    },
    [streaming, stop, loadDetail],
  );

  const skillsCount = session?.skills?.length ?? 0;
  const mcpOnline = (session?.mcpServers ?? []).filter((s) => s.state === 'connected').length;
  const activeId = session?.sessionId ?? '';

  return (
    <div className="page chat-page">
      <header className="page-head">
        <div>
          <h1>智能体</h1>
          <p className="muted">输入问题 → Pi 规划 → 技能/MCP 调用 → 最终回答（SSE 实时事件）</p>
        </div>
        <div className="row gap">
          <button
            type="button"
            className="btn btn-ghost"
            onClick={() => void refreshSessions()}
            disabled={streaming}
          >
            <RefreshIcon /> 刷新列表
          </button>
          <button
            type="button"
            className="btn btn-primary"
            onClick={() => void openSession()}
            disabled={sessionLoading || streaming}
          >
            {sessionLoading ? <Spinner label="建会话" /> : <><PlusIcon /> 新建会话</>}
          </button>
        </div>
      </header>

      {sessionError ? (
        <Notice tone="error" title={`会话加载失败 ${sessionError.code}`} onClose={() => setSessionError(null)}>
          {sessionError.message}
          <div className="muted small">{sessionError.hint}</div>
        </Notice>
      ) : null}

      {runError ? (
        <Notice tone="error" title={`运行错误 ${runError.code}`} onClose={() => setRunError(null)}>
          {runError.message}
          <div className="muted small">{runError.hint}</div>
        </Notice>
      ) : null}

      <div className={`agent-shell ${traceOpen ? 'trace-open' : 'trace-closed'}`}>
        {/* 左侧：会话列表 */}
        <aside className="sessions-panel">
          <div className="panel-head">
            <span>会话</span>
            <span className="muted small">{sessions.length}</span>
          </div>
          <div className="session-list">
            {sessions.length === 0 ? (
              <div className="muted small" style={{ padding: '10px 12px' }}>
                还没有会话，点右上角「新建会话」。
              </div>
            ) : null}
            {sessions.map((s) => (
              <button
                key={s.sessionId}
                type="button"
                className={`session-item ${s.sessionId === activeId ? 'active' : ''}`}
                onClick={() => void selectSession(s.sessionId)}
              >
                <span className="session-title ellipsis">{s.title || '新会话'}</span>
                <span className="session-meta muted small">
                  {fmtTime(s.updatedAt ?? '')} · {s.runCount ?? 0} 轮 ·{' '}
                  {((s.tokens?.input ?? 0) + (s.tokens?.output ?? 0)).toLocaleString()} tok
                </span>
              </button>
            ))}
          </div>
        </aside>

        {/* 中间：对话 */}
        <section className="messages-card">
          <div className="panel-head">
            <span className="ellipsis">{session?.title ?? '新会话'}</span>
            <span className="muted small mono">
              {session?.sessionId ?? '—'} · {skillsCount} 技能 · MCP {mcpOnline}
              {lastRun?.stopReason ? ` · 上一轮 ${stopReasonText(lastRun.stopReason)}` : ''}
            </span>
          </div>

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
                    if (e.nativeEvent.isComposing) return; // 中文输入法选词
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
                  <button
                    type="button"
                    className="btn btn-primary"
                    onClick={() => void send()}
                    disabled={!input.trim()}
                  >
                    <SendIcon /> 发送
                  </button>
                )}
              </div>
            </div>
            <div className="composer-foot muted small">
              {session
                ? `共 ${Math.max(runs.length, Math.ceil(messages.length / 2))} 轮记录；当前 ${
                    streaming ? '流式接收中' : '空闲'
                  }`
                : '等待会话创建'}
            </div>
          </div>
        </section>

        {/* 右侧：调用轨迹（默认折叠） */}
        <aside className={`trace-card ${traceOpen ? '' : 'is-collapsed'}`}>
          <button type="button" className="trace-toggle" onClick={() => setTraceOpen((v) => !v)}>
            <span className="trace-toggle-ico">{traceOpen ? '›' : '‹'}</span>
            <span className="trace-toggle-label">{traceOpen ? '收起轨迹' : '调用轨迹'}</span>
            <span className="muted small">{trace.length} 条</span>
          </button>

          {traceOpen ? (
            <>
              <div className="trace-list">
                {trace.length === 0 ? (
                  <Empty>本轮还没有技能 / MCP / 模型调用记录。</Empty>
                ) : null}
                {trace.map((t) => renderTrace(t))}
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
            </>
          ) : null}
        </aside>
      </div>
    </div>
  );
}

function renderTrace(t: TraceEntry) {
  if (t.kind === 'skill') {
    return (
      <div key={t.key} className="trace-item skill">
        <div className="trace-head">
          <Badge tone="info">技能</Badge>
          <span className="mono">{t.name}</span>
          <span className="muted small">{timeStr(t.at)}</span>
        </div>
        {t.description ? <div className="trace-desc">{t.description}</div> : null}
        {t.via ? (
          <div className="muted small">
            触发方式：{t.via === 'command' ? '显式 /skill 调用' : '模型读取 SKILL.md'}
          </div>
        ) : null}
      </div>
    );
  }
  if (t.kind === 'agent') {
    return (
      <div key={t.key} className="trace-item agent">
        <div className="trace-head">
          <Badge tone="ok">模型</Badge>
          <span className="mono ellipsis" title={`${t.provider}/${t.model}`}>
            {t.provider}/{t.model}
          </span>
          <span className="muted small">{timeStr(t.at)}</span>
          {typeof t.durationMs === 'number' ? <span className="muted small">{t.durationMs}ms</span> : null}
        </div>
        <div className="muted small">
          tokens 入 {t.input} / 出 {t.output}
          {t.stopReason ? ` · ${t.stopReason}` : ''}
        </div>
      </div>
    );
  }
  return (
    <div key={t.key} className={`trace-item mcp ${t.status}`}>
      <div className="trace-head">
        <Badge tone={t.status === 'error' ? 'error' : t.status === 'running' ? 'warn' : 'ok'}>MCP</Badge>
        <span className="mono">
          {t.server}.{t.tool}
        </span>
        <span className="muted small">{timeStr(t.at)}</span>
        {t.status === 'running' ? <Spinner /> : null}
        {typeof t.durationMs === 'number' ? <span className="muted small">{t.durationMs}ms</span> : null}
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
  );
}
