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

export type TraceEntry =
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
