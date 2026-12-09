import { useCallback, useEffect, useMemo, useState } from 'react';
import * as api from '../api';
import { Badge, Code, Empty, Field, Modal, Notice, Spinner, Toggle } from '../components/ui';
import { errorHint, pretty } from '../format';
import type { SkillFile, SkillItem } from '../types';

const NAME_RE = /^[a-z0-9]+(?:-[a-z0-9]+)*$/;

interface FormState {
  name: string;
  description: string;
  body: string;
  files: SkillFile[];
}

const EMPTY_FORM: FormState = {
  name: '',
  description: '',
  body: '# 技能说明\n\n用 `scripts/xxx.sh` 做某事。\n',
  files: [{ path: 'scripts/run.sh', content: '#!/usr/bin/env bash\necho "hello skill"\n' }],
};

export default function SkillsPage() {
  const [items, setItems] = useState<SkillItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<{ code: string; message: string; hint: string } | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busyName, setBusyName] = useState<string | null>(null);
  const [expanded, setExpanded] = useState<string | null>(null);

  const [modalOpen, setModalOpen] = useState(false);
  const [form, setForm] = useState<FormState>(EMPTY_FORM);
  const [submitting, setSubmitting] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await api.listSkills();
      setItems(res.items ?? []);
    } catch (e) {
      const err = e as api.ApiError;
      setError({ code: err.code ?? 'UNKNOWN', message: err.message, hint: errorHint(err.code ?? '') });
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const fail = (e: unknown) => {
    const err = e as api.ApiError;
    setError({ code: err.code ?? 'UNKNOWN', message: err.message, hint: errorHint(err.code ?? '') });
  };

  const toggle = async (item: SkillItem, next: boolean) => {
    setBusyName(item.name);
    setError(null);
    setNotice(null);
    try {
      const res = await api.patchSkill(item.name, { enabled: next });
      setItems((prev) => prev.map((s) => (s.name === item.name ? { ...s, enabled: next } : s)));
      const applied = res.appliedToSessions ?? [];
      const deferred = res.deferredSessions ?? [];
      setNotice(
        `${item.name} 已${next ? '启用' : '停用'}` +
          (applied.length ? `；已应用到会话 ${applied.join(', ')}` : '') +
          (deferred.length ? `；${deferred.join(', ')} 将在本轮结束后重启` : ''),
      );
    } catch (e) {
      fail(e);
    } finally {
      setBusyName(null);
    }
  };

  const remove = async (item: SkillItem) => {
    if (!window.confirm(`确认删除技能「${item.name}」？目录会被整目录移除，不可恢复。`)) return;
    setBusyName(item.name);
    setError(null);
    setNotice(null);
    try {
      await api.removeSkill(item.name);
      setItems((prev) => prev.filter((s) => s.name !== item.name));
      setNotice(`已删除 ${item.name}`);
    } catch (e) {
      fail(e);
    } finally {
      setBusyName(null);
    }
  };

  const nameError = useMemo(() => {
    if (!form.name) return '必填：小写字母/数字，单词间用 - 连接';
    if (form.name.length > 64) return 'name 不能超过 64 字符';
    if (!NAME_RE.test(form.name)) return '不符合 ^[a-z0-9]+(?:-[a-z0-9]+)*$（例：weather-query）';
    return null;
  }, [form.name]);

  const descError = useMemo(() => {
    if (!form.description.trim()) return '必填：说明「何时用」，这是模型的路由信息';
    if (form.description.length > 1024) return 'description 不能超过 1024 字符';
    return null;
  }, [form.description]);

  const submit = async () => {
    if (nameError || descError) return;
    setSubmitting(true);
    setError(null);
    try {
      const res = await api.createSkill({
        name: form.name.trim(),
        description: form.description.trim(),
        body: form.body,
        files: form.files.filter((f) => f.path.trim()),
      });
      setModalOpen(false);
      setForm(EMPTY_FORM);
      setNotice(`已注册技能 ${res.item?.name ?? form.name}（默认启用）`);
      await load();
    } catch (e) {
      fail(e);
    } finally {
      setSubmitting(false);
    }
  };

  const enabledCount = items.filter((i) => i.enabled).length;

  return (
    <div className="page">
      <header className="page-head">
        <div>
          <h1>技能管理</h1>
          <p className="muted">
            技能 = 目录 + <Code>SKILL.md</Code>；启停通过 <Code>skills/ ↔ skills-disabled/</Code> 移动实现，
            停用后需重启会话才彻底不可见（Pi 只在启动时扫描）。
          </p>
        </div>
        <div className="row gap">
          <Badge tone="ok">{enabledCount} 启用</Badge>
          <Badge tone="neutral">{items.length - enabledCount} 停用</Badge>
          <button type="button" className="btn btn-ghost" onClick={() => void load()} disabled={loading}>
            刷新
          </button>
          <button type="button" className="btn btn-primary" onClick={() => setModalOpen(true)}>
            注册技能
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

      <section className="table-card">
        <table className="table">
          <thead>
            <tr>
              <th style={{ width: '22%' }}>名称</th>
              <th>用途（description）</th>
              <th style={{ width: 130 }}>状态</th>
              <th style={{ width: 110 }}>来源</th>
              <th style={{ width: 90 }}>文件</th>
              <th style={{ width: 90 }}>操作</th>
            </tr>
          </thead>
          <tbody>
            {loading ? (
              <tr>
                <td colSpan={6}>
                  <Spinner label="加载技能列表" />
                </td>
              </tr>
            ) : null}
            {!loading && items.length === 0 ? (
              <tr>
                <td colSpan={6}>
                  <Empty>还没有技能。点右上角「注册技能」新建一个。</Empty>
                </td>
              </tr>
            ) : null}
            {items.map((item) => (
              <tr key={item.name} className={item.enabled ? '' : 'row-disabled'}>
                <td>
                  <span className="mono strong">{item.name}</span>
                </td>
                <td>
                  <div className="clamp-2" title={item.description}>
                    {item.description}
                  </div>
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
                  <Badge tone={item.source === 'builtin' ? 'info' : 'neutral'}>
                    {item.source ?? 'registered'}
                  </Badge>
                </td>
                <td>
                  <button
                    type="button"
                    className="btn btn-link"
                    onClick={() => setExpanded(expanded === item.name ? null : item.name)}
                  >
                    {item.files?.length ?? 0} 个
                  </button>
                </td>
                <td>
                  <button
                    type="button"
                    className="btn btn-link danger"
                    disabled={busyName === item.name}
                    onClick={() => void remove(item)}
                  >
                    删除
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>

        {expanded ? (
          <div className="files-panel">
            <div className="files-title">
              技能 <Code>{expanded}</Code> 的文件
            </div>
            <ul className="file-list">
              {(items.find((i) => i.name === expanded)?.files ?? []).map((f) => (
                <li key={f} className="mono">
                  {f}
                </li>
              ))}
            </ul>
          </div>
        ) : null}
      </section>

      <Modal
        open={modalOpen}
        title="注册技能"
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
              disabled={Boolean(nameError || descError) || submitting}
              onClick={() => void submit()}
            >
              {submitting ? <Spinner label="提交中" /> : '注册并启用'}
            </button>
          </>
        }
      >
        <Field label="name" hint="小写字母/数字，用 - 连接；≤64 字符" error={form.name ? nameError : null}>
          <input
            className="input mono"
            value={form.name}
            placeholder="weather-query"
            onChange={(e) => setForm({ ...form, name: e.target.value })}
          />
        </Field>
        <Field
          label="description"
          hint="必须说明「何时使用」，这是模型的路由信息；≤1024 字符"
          error={form.description ? descError : null}
        >
          <textarea
            className="input"
            rows={2}
            value={form.description}
            placeholder="查询指定城市当天天气。Use when the user asks about weather."
            onChange={(e) => setForm({ ...form, description: e.target.value })}
          />
        </Field>
        <Field label="SKILL.md 正文（body，不含 frontmatter，后端负责拼装）">
          <textarea
            className="input mono"
            rows={8}
            value={form.body}
            onChange={(e) => setForm({ ...form, body: e.target.value })}
          />
        </Field>

        <div className="field">
          <span className="field-label">附带文件（files[]，可选）</span>
          {form.files.map((f, idx) => (
            <div key={idx} className="file-editor">
              <div className="row gap">
                <input
                  className="input mono"
                  value={f.path}
                  placeholder="scripts/run.sh"
                  onChange={(e) =>
                    setForm({
                      ...form,
                      files: form.files.map((x, i) => (i === idx ? { ...x, path: e.target.value } : x)),
                    })
                  }
                />
                <button
                  type="button"
                  className="btn btn-ghost tiny"
                  onClick={() => setForm({ ...form, files: form.files.filter((_, i) => i !== idx) })}
                >
                  移除
                </button>
              </div>
              <textarea
                className="input mono"
                rows={4}
                value={f.content}
                onChange={(e) =>
                  setForm({
                    ...form,
                    files: form.files.map((x, i) => (i === idx ? { ...x, content: e.target.value } : x)),
                  })
                }
              />
            </div>
          ))}
          <button
            type="button"
            className="btn btn-ghost tiny"
            onClick={() => setForm({ ...form, files: [...form.files, { path: '', content: '' }] })}
          >
            + 添加文件
          </button>
        </div>

        <details className="submit-preview">
          <summary>将提交的 JSON</summary>
          <pre>{pretty({ ...form, files: form.files.filter((f) => f.path.trim()) })}</pre>
        </details>
      </Modal>
    </div>
  );
}
