import { useCallback, useEffect, useMemo, useState } from 'react';
import * as api from '../api';
import { Badge, Code, Empty, Field, Modal, Notice, Spinner, Toggle } from '../components/ui';
import { errorHint, pretty } from '../format';
import type { McpServerItem, McpState } from '../types';

const NAME_RE = /^[a-z0-9_-]+$/i;

type Transport = 'stdio' | 'http';

interface FormState {
  name: string;
  transport: Transport;
  command: string;
  args: string;
  url: string;
  description: string;
  envRows: Array<{ key: string; value: string }>;
  headerRows: Array<{ key: string; value: string }>;
}

const EMPTY_FORM: FormState = {
  name: '',
  transport: 'stdio',
  command: 'python3',
  args: '',
  url: '',
  description: '',
  envRows: [{ key: '', value: '' }],
  headerRows: [{ key: '', value: '' }],
};

function stateTone(state: McpState) {
  switch (state) {
    case 'connected':
      return 'ok' as const;
    case 'error':
      return 'error' as const;
    case 'connecting':
      return 'warn' as const;
    default:
      return 'neutral' as const;
  }
}

function stateText(state: McpState) {
  switch (state) {
    case 'connected':
      return '已连接';
    case 'error':
      return '连接失败';
    case 'connecting':
      return '连接中';
    default:
      return '已停用';
  }
}

export default function McpPage() {
  const [items, setItems] = useState<McpServerItem[]>([]);
  const [piNote, setPiNote] = useState<string | null>(null);
  const [listErrors, setListErrors] = useState<unknown[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<{ code: string; message: string; hint: string } | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busyName, setBusyName] = useState<string | null>(null);
  const [expanded, setExpanded] = useState<string | null>(null);

  const [modalOpen, setModalOpen] = useState(false);
  const [form, setForm] = useState<FormState>(EMPTY_FORM);
  const [submitting, setSubmitting] = useState(false);

  const load = useCallback(async (silent = false) => {
    if (!silent) setLoading(true);
    try {
      const res = await api.listMcpServers();
      setItems(res.items ?? []);
      setPiNote(res.piNote ?? null);
      setListErrors(res.errors ?? []);
      setError(null);
    } catch (e) {
      const err = e as api.ApiError;
      setError({ code: err.code ?? 'UNKNOWN', message: err.message, hint: errorHint(err.code ?? '') });
    } finally {
      if (!silent) setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const fail = (e: unknown) => {
    const err = e as api.ApiError;
    setError({ code: err.code ?? 'UNKNOWN', message: err.message, hint: errorHint(err.code ?? '') });
  };

  const toggle = async (item: McpServerItem, next: boolean) => {
    setBusyName(item.name);
    setError(null);
    setNotice(null);
    try {
      const res = await api.patchMcpServer(item.name, { enabled: next });
      setNotice(
        `${item.name} 已${next ? '启用' : '停用'}` +
          (res.appliedToSessions?.length ? `；已应用到会话 ${res.appliedToSessions.join(', ')}` : '') +
          (res.deferredSessions?.length ? `；${res.deferredSessions.join(', ')} 将在本轮结束后重启` : ''),
      );
      await load(true);
    } catch (e) {
      fail(e);
    } finally {
      setBusyName(null);
    }
  };

  const reconnect = async (item: McpServerItem) => {
    setBusyName(item.name);
    setError(null);
    setNotice(null);
    try {
      await api.reconnectMcpServer(item.name);
      setNotice(`${item.name} 已触发重连（后端重启会话），状态即将刷新`);
      window.setTimeout(() => void load(true), 800);
      window.setTimeout(() => void load(true), 2500);
    } catch (e) {
      fail(e);
    } finally {
      setBusyName(null);
    }
  };

  const remove = async (item: McpServerItem) => {
    if (!window.confirm(`确认删除 MCP Server「${item.name}」？将同时从 mcp.json 移除。`)) return;
    setBusyName(item.name);
    setError(null);
    setNotice(null);
    try {
      await api.removeMcpServer(item.name);
      setNotice(`已删除 ${item.name}`);
      await load(true);
    } catch (e) {
      fail(e);
    } finally {
      setBusyName(null);
    }
  };

  const nameError = useMemo(() => {
    if (!form.name) return '必填：字母/数字/下划线/连字符';
    if (!NAME_RE.test(form.name)) return '只允许字母、数字、下划线、连字符（如 mock-weather）';
    return null;
  }, [form.name]);

  const transportError = useMemo(() => {
    if (form.transport === 'stdio') return form.command.trim() ? null : 'stdio 必须填写 command';
    return /^https?:\/\//.test(form.url.trim()) ? null : 'http 必须填写 http(s):// 地址';
  }, [form]);

  const submit = async () => {
    if (nameError || transportError) return;
    const env = Object.fromEntries(
      form.envRows.filter((r) => r.key.trim()).map((r) => [r.key.trim(), r.value]),
    );
    const headers = Object.fromEntries(
      form.headerRows.filter((r) => r.key.trim()).map((r) => [r.key.trim(), r.value]),
    );
    setSubmitting(true);
    setError(null);
    try {
      await api.createMcpServer({
        name: form.name.trim(),
        description: form.description.trim() || undefined,
        ...(form.transport === 'stdio'
          ? {
              command: form.command.trim(),
              args: form.args
                .split('\n')
                .map((s) => s.trim())
                .filter(Boolean),
              env: Object.keys(env).length ? env : undefined,
            }
          : { url: form.url.trim(), headers: Object.keys(headers).length ? headers : undefined }),
      });
      setModalOpen(false);
      setForm(EMPTY_FORM);
      setNotice('已注册 MCP Server（exposure 由后端强制写 direct）；连接是异步的，正在刷新状态…');
      // 注册响应里 state 可能还是 connecting，必须再拉一次 GET（§6.3）
      window.setTimeout(() => void load(true), 600);
      window.setTimeout(() => void load(true), 2000);
      await load(true);
    } catch (e) {
      fail(e);
    } finally {
      setSubmitting(false);
    }
  };

  const connected = items.filter((i) => i.state === 'connected').length;

  return (
    <div className="page">
      <header className="page-head">
        <div>
          <h1>MCP 管理</h1>
          <p className="muted">
            列表与状态来自 <Code>pi mcp list --json</Code>；<Code>exposure=direct</Code> 才能被模型直接调用。
          </p>
        </div>
        <div className="row gap">
          <Badge tone="ok">{connected} 在线</Badge>
          <Badge tone="neutral">{items.length} 个</Badge>
          <button type="button" className="btn btn-ghost" onClick={() => void load()} disabled={loading}>
            刷新
          </button>
          <button type="button" className="btn btn-primary" onClick={() => setModalOpen(true)}>
            注册 Server
          </button>
        </div>
      </header>

      {error ? (
        <Notice tone="error" title={`操作失败 ${error.code}`} onClose={() => setError(null)}>
          {error.message}
          <div className="muted small">{error.hint}</div>
        </Notice>
      ) : null}
      {notice ? (
        <Notice tone="ok" onClose={() => setNotice(null)}>
          {notice}
        </Notice>
      ) : null}
      {piNote ? (
        <Notice tone="warn" title="Pi 提示">
          {piNote}
        </Notice>
      ) : null}
      {listErrors.length > 0 ? (
        <Notice tone="warn" title="mcp list 错误">
          <pre className="inline-pre">{pretty(listErrors)}</pre>
        </Notice>
      ) : null}

      <section className="table-card">
        <table className="table">
          <thead>
            <tr>
              <th style={{ width: '18%' }}>名称</th>
              <th>传输</th>
              <th style={{ width: 130 }}>状态</th>
              <th style={{ width: 100 }}>工具</th>
              <th style={{ width: 100 }}>Exposure</th>
              <th style={{ width: 130 }}>启停</th>
              <th style={{ width: 150 }}>操作</th>
            </tr>
          </thead>
          <tbody>
            {loading ? (
              <tr>
                <td colSpan={7}>
                  <Spinner label="加载 MCP 列表" />
                </td>
              </tr>
            ) : null}
            {!loading && items.length === 0 ? (
              <tr>
                <td colSpan={7}>
                  <Empty>
                    还没有 MCP Server。点右上角「注册 Server」添加（stdio：command + args；http：url）。
                  </Empty>
                </td>
              </tr>
            ) : null}
            {items.map((item) => (
              <tr key={item.name} className={item.state === 'disabled' ? 'row-disabled' : ''}>
                <td>
                  <div className="mono strong">{item.name}</div>
                  {item.description ? <div className="muted small clamp-1">{item.description}</div> : null}
                </td>
                <td>
                  <div className="mono small clamp-1" title={item.url ?? item.command}>
                    {item.url ?? item.command ?? item.transport ?? '—'}
                  </div>
                  {item.args?.length ? (
                    <div className="muted small mono clamp-1">{item.args.join(' ')}</div>
                  ) : null}
                </td>
                <td>
                  <Badge tone={stateTone(item.state)}>{stateText(item.state)}</Badge>
                  {item.error ? (
                    <div className="err-text small" title={item.error}>
                      {item.error.slice(0, 80)}
                    </div>
                  ) : null}
                </td>
                <td>
                  <button
                    type="button"
                    className="btn btn-link"
                    onClick={() => setExpanded(expanded === item.name ? null : item.name)}
                  >
                    {item.tools?.length ?? 0} 个
                  </button>
                </td>
                <td>
                  <Badge tone={item.exposure === 'direct' ? 'ok' : 'warn'}>{item.exposure ?? '—'}</Badge>
                </td>
                <td>
                  <Toggle
                    checked={item.enabled}
                    disabled={busyName === item.name}
                    label={`切换 ${item.name} 启停`}
                    onChange={(next) => void toggle(item, next)}
                  />
                </td>
                <td>
                  <div className="row gap">
                    <button
                      type="button"
                      className="btn btn-link"
                      disabled={busyName === item.name}
                      onClick={() => void reconnect(item)}
                    >
                      重连
                    </button>
                    <button
                      type="button"
                      className="btn btn-link danger"
                      disabled={busyName === item.name}
                      onClick={() => void remove(item)}
                    >
                      删除
                    </button>
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>

        {expanded ? (
          <div className="files-panel">
            <div className="files-title">
              Server <Code>{expanded}</Code> 的工具（fullName = mcp__&lt;server&gt;__&lt;tool&gt;）
            </div>
            <ul className="file-list">
              {(items.find((i) => i.name === expanded)?.tools ?? []).map((t) => {
                const tool = typeof t === 'string' ? { name: t, fullName: undefined } : t;
                return (
                  <li key={tool.name} className="mono">
                    {tool.name}
                    {tool.fullName ? <span className="muted"> · {tool.fullName}</span> : null}
                  </li>
                );
              })}
            </ul>
          </div>
        ) : null}
      </section>

      <Modal
        open={modalOpen}
        title="注册 MCP Server"
        wide
        onClose={() => setModalOpen(false)}
        footer={
          <>
            <button type="button" className="btn btn-ghost" onClick={() => setModalOpen(false)}>
              取消
            </button>
            <button
              type="button"
              className="btn btn-primary"
              disabled={Boolean(nameError || transportError) || submitting}
              onClick={() => void submit()}
            >
              {submitting ? <Spinner label="提交中" /> : '注册'}
            </button>
          </>
        }
      >
        <div className="row gap wide">
          <Field label="名称" hint="字母/数字/下划线/连字符" error={form.name ? nameError : null}>
            <input
              className="input mono"
              value={form.name}
              placeholder="mock-weather"
              onChange={(e) => setForm({ ...form, name: e.target.value })}
            />
          </Field>
          <Field label="传输类型">
            <div className="row gap">
              {(['stdio', 'http'] as Transport[]).map((t) => (
                <button
                  key={t}
                  type="button"
                  className={`btn btn-chip ${form.transport === t ? 'active' : ''}`}
                  onClick={() => setForm({ ...form, transport: t })}
                >
                  {t}
                </button>
              ))}
            </div>
          </Field>
        </div>

        {form.transport === 'stdio' ? (
          <>
            <div className="row gap wide">
              <Field label="command">
                <input
                  className="input mono"
                  value={form.command}
                  placeholder="python3"
                  onChange={(e) => setForm({ ...form, command: e.target.value })}
                />
              </Field>
            </div>
            <Field label="args（每行一个参数）" error={form.command ? null : transportError}>
              <textarea
                className="input mono"
                rows={3}
                value={form.args}
                placeholder={'/abs/path/mock_mcp_server.py'}
                onChange={(e) => setForm({ ...form, args: e.target.value })}
              />
            </Field>
            <div className="field">
              <span className="field-label">env（可选）</span>
              {form.envRows.map((r, idx) => (
                <div key={idx} className="row gap">
                  <input
                    className="input mono"
                    placeholder="KEY"
                    value={r.key}
                    onChange={(e) =>
                      setForm({
                        ...form,
                        envRows: form.envRows.map((x, i) => (i === idx ? { ...x, key: e.target.value } : x)),
                      })
                    }
                  />
                  <input
                    className="input mono"
                    placeholder="value"
                    value={r.value}
                    onChange={(e) =>
                      setForm({
                        ...form,
                        envRows: form.envRows.map((x, i) => (i === idx ? { ...x, value: e.target.value } : x)),
                      })
                    }
                  />
                </div>
              ))}
              <button
                type="button"
                className="btn btn-ghost tiny"
                onClick={() => setForm({ ...form, envRows: [...form.envRows, { key: '', value: '' }] })}
              >
                + 添加环境变量
              </button>
            </div>
          </>
        ) : (
          <>
            <Field label="url" error={form.url ? transportError : null}>
              <input
                className="input mono"
                value={form.url}
                placeholder="https://example.com/mcp"
                onChange={(e) => setForm({ ...form, url: e.target.value })}
              />
            </Field>
            <div className="field">
              <span className="field-label">headers（可选）</span>
              {form.headerRows.map((r, idx) => (
                <div key={idx} className="row gap">
                  <input
                    className="input mono"
                    placeholder="Authorization"
                    value={r.key}
                    onChange={(e) =>
                      setForm({
                        ...form,
                        headerRows: form.headerRows.map((x, i) =>
                          i === idx ? { ...x, key: e.target.value } : x,
                        ),
                      })
                    }
                  />
                  <input
                    className="input mono"
                    placeholder="Bearer ${TOKEN}"
                    value={r.value}
                    onChange={(e) =>
                      setForm({
                        ...form,
                        headerRows: form.headerRows.map((x, i) =>
                          i === idx ? { ...x, value: e.target.value } : x,
                        ),
                      })
                    }
                  />
                </div>
              ))}
              <button
                type="button"
                className="btn btn-ghost tiny"
                onClick={() =>
                  setForm({ ...form, headerRows: [...form.headerRows, { key: '', value: '' }] })
                }
              >
                + 添加 header
              </button>
            </div>
          </>
        )}

        <Field label="description（可选）">
          <input
            className="input"
            value={form.description}
            placeholder="本地天气查询服务（Demo 用）"
            onChange={(e) => setForm({ ...form, description: e.target.value })}
          />
        </Field>

        <Notice tone="info">
          exposure 由后端强制写 <Code>direct</Code>（默认 codemode 会导致模型「找不到工具」）。注册后连接是异步的，
          列表会自动刷新状态。
        </Notice>
      </Modal>
    </div>
  );
}
