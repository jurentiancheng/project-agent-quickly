/** 展示层小工具：时间、截断、错误码引导文案 */

export function timeStr(ts: number = Date.now()): string {
  const d = new Date(ts);
  const p = (n: number) => String(n).padStart(2, '0');
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

export function truncate(text: string, max = 240): string {
  if (text.length <= max) return text;
  return `${text.slice(0, max)}…（${text.length} 字符）`;
}

export function pretty(value: unknown): string {
  if (value === undefined || value === null) return '';
  if (typeof value === 'string') return value;
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

/** 独立错误提示文案（§4 错误码 + §7 风险表） */
export function errorHint(code: string): string {
  switch (code) {
    case 'SESSION_BUSY':
      return '该会话正在执行上一轮，请等待结束或点「停止」后再发送。';
    case 'SESSION_NOT_FOUND':
      return '会话已失效（后端重启或会话被清理），点「重建会话」后重试。';
    case 'MODEL_UNAVAILABLE':
      return '模型不可用：后端没有可用的模型凭证。请让后端以 PI_DRIVER=mock 启动，或配置 PI_API_KEY 后重启后端。';
    case 'PI_UNAVAILABLE':
      return 'Pi 子进程起不来（503）。查看后端日志 stderr，或改用 PI_DRIVER=mock。';
    case 'PI_PROTOCOL_ERROR':
      return 'Pi 协议解析失败或子进程异常退出（502）。查看后端 runtime/logs 里的 JSONL 流水。';
    case 'SKILL_INVALID':
      return '技能校验未通过：name 需匹配 ^[a-z0-9]+(?:-[a-z0-9]+)*$ 且 ≤64 字符，description ≤1024 字符且写明「何时用」。';
    case 'SKILL_EXISTS':
      return '同名技能已存在，可直接启用或删除后重建（后端不会自动改名）。';
    case 'MCP_INVALID':
      return 'MCP 配置非法：stdio 需要 command，http 需要 url，名称只允许字母/数字/下划线/连字符。';
    case 'MCP_NOT_FOUND':
      return '该 MCP Server 已不存在，刷新列表后重试。';
    case 'NETWORK_ERROR':
      return '连不上后端。检查后端是否在 127.0.0.1:8000 启动，或修正 VITE_PROXY_TARGET / VITE_API_BASE。';
    default:
      if (code.startsWith('HTTP_5')) {
        return `后端或 dev 代理返回 ${code.slice(5)}：多半是后端未启动。先启动后端（Mock 可用 npm run mock），再点重试。`;
      }
      if (code.startsWith('HTTP_4')) {
        return `请求被后端拒绝（${code.slice(5)}）：检查请求参数，或看后端日志里的具体 code。`;
      }
      return '可重试一次；若持续失败请查看后端日志。';
  }
}

export function stopReasonText(reason: unknown): string {
  switch (reason) {
    case 'stop':
      return '正常结束';
    case 'aborted':
      return '已中断';
    case 'error':
      return '出错结束';
    default:
      return String(reason ?? '未知');
  }
}
