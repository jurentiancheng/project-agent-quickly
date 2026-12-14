/** 后端契约类型（唯一依据：docs/pi-integration-spec.md §4/§5） */

export interface ApiErrorBody {
  error: { code: string; message: string; retryable?: boolean };
}

export interface HealthModel {
  provider: string;
  id: string;
  name?: string;
}

export interface Health {
  status: 'ok' | 'degraded';
  driver?: string;
  pi?: { installed?: boolean; version?: string; path?: string };
  model?: HealthModel;
  sessions?: { active?: number; busy?: number };
  skills?: { enabled?: number; disabled?: number };
  mcp?: { servers?: number; connected?: number };
  /** 后端是否启用了账号体系（未配 PG_DSN 时为 false，单机模式免登录） */
  auth?: { enabled?: boolean; schema?: string | null };
}

export interface SessionSkillRef {
  name: string;
  description?: string;
  enabled?: boolean;
}

export interface SessionMcpRef {
  name: string;
  state?: string;
  tools?: string[];
}

export interface SessionInfo {
  sessionId: string;
  status: string;
  title?: string;
  createdAt?: string;
  messageCount?: number;
  pendingRestart?: boolean;
  model?: { provider: string; id: string; name?: string };
  skills?: SessionSkillRef[];
  mcpServers?: SessionMcpRef[];
  pi?: { pid?: number; restarts?: number; uptimeSec?: number };
}

export interface SkillItem {
  name: string;
  description: string;
  enabled: boolean;
  source?: string;
  files?: string[];
  registeredAt?: string;
}

export interface SkillFile {
  path: string;
  content: string;
}

export interface McpTool {
  name: string;
  fullName?: string;
}

export type McpState = 'connected' | 'disabled' | 'error' | 'connecting';

export interface McpServerItem {
  name: string;
  transport?: string;
  command?: string;
  args?: string[];
  url?: string;
  description?: string;
  enabled: boolean;
  exposure?: string;
  state: McpState;
  tools?: Array<McpTool | string>;
  error?: string | null;
}

export interface PatchResult {
  appliedToSessions?: string[];
  deferredSessions?: string[];
}

/** SSE 事件（data 部分）：所有事件都带 seq / runId */
export interface ChatEvent {
  seq: number;
  runId?: string;
  [key: string]: unknown;
}

export interface AuthUser {
  id: string;
  username: string;
  displayName: string;
  createdAt?: string | null;
}

export interface AuthResult {
  token: string;
  user: AuthUser;
  expiresInSec: number;
}

/** 会话列表项（来自 PG，重启后仍在） */
export interface SessionSummary {
  sessionId: string;
  title: string;
  createdAt: string;
  // 单机模式（未配 PG_DSN）后端只返回会话基础字段，这几个字段缺省
  updatedAt?: string;
  messageCount?: number;
  runCount?: number;
  tokens?: { input: number; output: number };
  live?: boolean;
  status?: string;
}

/** 一轮问答里的一次工具/模型调用（来自 PG） */
export interface RunEvent {
  seq: number;
  type: 'skill' | 'mcp_call' | 'agent_call' | 'error';
  name: string | null;
  status: 'ok' | 'error' | 'running' | null;
  durationMs: number | null;
  payload: Record<string, unknown> | null;
  at: string;
}

export interface RunRecord {
  runId: string;
  requestId?: string | null;
  startedAt: string;
  endedAt?: string | null;
  stopReason: string | null;
  model: { provider: string | null; id: string | null };
  usage: { input: number; output: number };
  durationMs: number | null;
  error: { code: string; message: string } | null;
  events: RunEvent[];
}

export interface SessionDetail {
  sessionId: string;
  title: string;
  createdAt: string;
  updatedAt: string;
  messages: Array<{ seq: number; role: 'user' | 'assistant'; content: string; at: string }>;
  runs: RunRecord[];
}

export type TraceEntry =
  | {
      /** 一次模型调用（智能体调用记录） */
      kind: 'agent';
      key: string;
      at: number;
      provider: string;
      model: string;
      input: number;
      output: number;
      durationMs?: number;
      stopReason?: string;
    }
  | {
      kind: 'skill';
      key: string;
      at: number;
      name: string;
      description?: string;
      via?: string;
      callId?: string;
    }
  | {
      kind: 'mcp';
      key: string;
      at: number;
      callId: string;
      server: string;
      tool: string;
      fullName?: string;
      args?: unknown;
      outputText?: string;
      structuredContent?: unknown;
      isError?: boolean;
      durationMs?: number;
      status: 'running' | 'ok' | 'error';
    };
