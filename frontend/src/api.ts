/** 后端 REST + SSE 客户端。契约见 docs/pi-integration-spec.md §4 / §5。 */
import type {
  ApiErrorBody,
  ChatEvent,
  Health,
  McpServerItem,
  PatchResult,
  SessionInfo,
  SkillFile,
  SkillItem,
} from './types';

const envBase = (import.meta.env.VITE_API_BASE ?? '').trim();
/** 空字符串 = 走 vite dev proxy（见 vite.config.ts） */
export const API_BASE = envBase.replace(/\/+$/, '');
export const API_PREFIX = `${API_BASE}/api`;

export class ApiError extends Error {
  code: string;
  status: number;
  retryable: boolean;

  constructor(code: string, message: string, status = 0, retryable = false) {
    super(message);
    this.name = 'ApiError';
    this.code = code;
    this.status = status;
    this.retryable = retryable;
  }
}

function safeJson(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return null;
  }
}

/**
 * 统一错误体解析：后端契约是 { error: { code, message, retryable } }。
 * 若不是 JSON（典型情况：后端没启动，Vite dev 代理返回 500 Internal Server Error 纯文本），
 * 要给出「后端不可达」这类可操作文案，而不是把 "Internal Server Error" 直接丢给用户。
 */
function toApiError(res: Response, text: string): ApiError {
  const body = safeJson(text) as ApiErrorBody | null;
  const err = body?.error;
  if (err?.code) return new ApiError(err.code, err.message, res.status, Boolean(err.retryable));

  const plainText = text.trim().slice(0, 200);
  const isJson = body !== null;
  const guided = isJson
    ? `HTTP ${res.status}：${plainText || res.statusText}`
    : `HTTP ${res.status} ${res.statusText || ''} —— 后端未返回 JSON，通常是后端未启动或 dev 代理连不上 ${API_PREFIX}。`;
  return new ApiError(`HTTP_${res.status}`, guided, res.status, res.status >= 500);
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${API_PREFIX}${path}`, {
      ...init,
      headers: { 'Content-Type': 'application/json', ...(init?.headers ?? {}) },
    });
  } catch (e) {
    throw new ApiError(
      'NETWORK_ERROR',
      `无法连接后端 ${API_PREFIX}：${(e as Error).message}。请确认后端已启动（VITE_PROXY_TARGET / VITE_API_BASE）。`,
      0,
      true,
    );
  }

  const text = await res.text();
  const body = text ? safeJson(text) : null;

  if (!res.ok) {
    throw toApiError(res, text);
  }
  return (body ?? {}) as T;
}

/* ------------------------------- 健康 / 会话 ------------------------------- */

export const getHealth = () => request<Health>('/health');

export const createSession = (payload: { title?: string; clientId?: string } = {}) =>
  request<SessionInfo>('/sessions', {
    method: 'POST',
    body: JSON.stringify({ clientId: 'web-dev', ...payload }),
  });

export const getSession = (id: string) => request<SessionInfo>(`/sessions/${encodeURIComponent(id)}`);

export const resetSession = (id: string) =>
  request<{ ok?: boolean }>(`/sessions/${encodeURIComponent(id)}/reset`, { method: 'POST', body: '{}' });

export const deleteSession = (id: string) =>
  request<{ ok?: boolean }>(`/sessions/${encodeURIComponent(id)}`, { method: 'DELETE' });

/* --------------------------------- 技能 --------------------------------- */

export const listSkills = () => request<{ items: SkillItem[] }>('/skills');

export const createSkill = (payload: {
  name: string;
  description: string;
  body: string;
  files?: SkillFile[];
}) =>
  request<{ item: SkillItem } & PatchResult>('/skills', {
    method: 'POST',
    body: JSON.stringify(payload),
  });

export const patchSkill = (name: string, patch: { enabled?: boolean }) =>
  request<{ item: SkillItem } & PatchResult>(`/skills/${encodeURIComponent(name)}`, {
    method: 'PATCH',
    body: JSON.stringify(patch),
  });

export const removeSkill = (name: string) =>
  request<{ ok?: boolean }>(`/skills/${encodeURIComponent(name)}`, { method: 'DELETE' });

/* --------------------------------- MCP --------------------------------- */

export const listMcpServers = () =>
  request<{ items: McpServerItem[]; errors?: unknown[]; piNote?: string | null }>('/mcp/servers');

export const createMcpServer = (payload: {
  name: string;
  command?: string;
  args?: string[];
  env?: Record<string, string>;
  url?: string;
  headers?: Record<string, string>;
  description?: string;
}) =>
  request<{ item: McpServerItem } & PatchResult>('/mcp/servers', {
    method: 'POST',
    body: JSON.stringify(payload),
  });

export const patchMcpServer = (
  name: string,
  patch: { enabled?: boolean; exposure?: string; description?: string },
) =>
  request<{ item: McpServerItem } & PatchResult>(`/mcp/servers/${encodeURIComponent(name)}`, {
    method: 'PATCH',
    body: JSON.stringify(patch),
  });

export const removeMcpServer = (name: string) =>
  request<{ ok?: boolean }>(`/mcp/servers/${encodeURIComponent(name)}`, { method: 'DELETE' });

export const reconnectMcpServer = (name: string) =>
  request<{ ok?: boolean } & PatchResult>(`/mcp/servers/${encodeURIComponent(name)}/reconnect`, {
    method: 'POST',
    body: '{}',
  });

/* --------------------------------- 问答 SSE --------------------------------- */

export interface ChatCallbacks {
  onEvent: (event: string, data: ChatEvent) => void;
}

/**
 * POST /api/chat 上跑 SSE：EventSource 不支持 POST body，只能手工切帧（§5.5）。
 * 返回 promise 在流结束时 resolve；网络/协议错误抛 ApiError。
 */
export async function streamChat(
  payload: { sessionId: string; message: string; requestId: string },
  callbacks: ChatCallbacks,
  signal?: AbortSignal,
): Promise<void> {
  let res: Response;
  try {
    res = await fetch(`${API_PREFIX}/chat`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
      body: JSON.stringify(payload),
      signal,
    });
  } catch (e) {
    if ((e as Error).name === 'AbortError') throw e;
    throw new ApiError('NETWORK_ERROR', `无法连接后端 ${API_PREFIX}：${(e as Error).message}`, 0, true);
  }

  if (!res.ok) {
    throw toApiError(res, await res.text());
  }

  const reader = res.body?.getReader();
  if (!reader) throw new ApiError('NO_STREAM', '后端未返回可读的事件流（response.body 为空）', 0, true);

  const decoder = new TextDecoder('utf-8');
  let buf = '';

  const dispatchFrame = (frame: string) => {
    // 心跳注释帧以 ':' 开头，不是事件
    if (!frame || frame.startsWith(':')) return;
    let event = 'message';
    let data = '';
    for (const line of frame.split('\n')) {
      if (line.startsWith('event:')) event = line.slice(6).trim();
      else if (line.startsWith('data:')) data += line.slice(5).trimStart();
    }
    if (!data) return;
    const parsed = safeJson(data);
    if (parsed && typeof parsed === 'object') callbacks.onEvent(event, parsed as ChatEvent);
  };

  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      const frames = buf.split('\n\n');
      buf = frames.pop() ?? '';
      frames.forEach(dispatchFrame);
    }
    buf += decoder.decode();
    if (buf.trim()) dispatchFrame(buf);
  } finally {
    reader.releaseLock();
  }
}
