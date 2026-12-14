"""运行时配置：全部来自环境变量，见 backend/.env.example。

设计要点：
- 纯 dataclass，不依赖 pydantic-settings，方便单测里直接构造。
- 所有路径都相对仓库根目录解析为绝对路径。
- 自带极简 dotenv 加载（不引 python-dotenv）：直接 `uvicorn app.main:create_app`
  也能读到 backend/.env，不再"只有走 backend/scripts/dev.sh 才加载配置"。
  优先级：真实进程环境变量 > backend/.env > backend/.env.example > 内置默认值。
"""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

# backend/app/config.py -> backend/app -> backend -> <repo>
REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = REPO_ROOT / "backend"

# 本机回环地址：这些端点只可能是本地 mock 模型（或本地自建推理服务），不算"真实 LLM 配置"
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "0.0.0.0", "::1", "[::1]"}


def _env(name: str, default: str = "") -> str:
    value = os.environ.get(name)
    if value is None or value == "":
        return default
    return value


# ---------------------------------------------------------------- 极简 dotenv
_dotenv_loaded = False
_dotenv_keys: set[str] = set()


def _parse_env_file(path: Path) -> dict[str, str]:
    """按行解析 KEY=VALUE（跳过注释/空行，剥引号），与 backend/scripts/dev.sh 同语义。"""
    out: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip()
        if not key.isidentifier():
            continue
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
            val = val[1:-1]
        out[key] = val
    return out


def load_dotenv(override: bool = False) -> None:
    """把 backend/.env（缺省时退到 .env.example）灌进 os.environ。

    - 默认不覆盖已存在的环境变量：命令行/容器注入优先，与 backend/scripts/dev.sh 一致。
    - 可用 `PI_LOAD_DOTENV=0` 关闭（测试里用它保证不受本机 .env 影响）。
    - 只加载第一个存在的文件，不做两份叠加 —— 与 dev.sh 的 if/elif 保持同一优先级。
    """
    global _dotenv_loaded
    if _dotenv_loaded:
        return
    _dotenv_loaded = True
    if os.environ.get("PI_LOAD_DOTENV", "1").strip().lower() in {"0", "false", "no", "off"}:
        return
    for path in (BACKEND_ROOT / ".env", BACKEND_ROOT / ".env.example"):
        if not path.is_file():
            continue
        for key, val in _parse_env_file(path).items():
            if key in os.environ and not override:
                continue
            os.environ[key] = val
            _dotenv_keys.add(key)
        return


def _env_source(name: str) -> str:
    """变量来源：env（真实外部环境变量）/ dotenv（来自 .env 文件）/ default（代码默认值）。

    注意 backend/scripts/dev.sh 会把 .env 的内容 export 成进程环境变量，光看 os.environ
    分不清"用户导出的"和"脚本从 .env 读的"。所以用 `PI_CONFIG_ENV_FILE` 标记那种情况：
    值与标记文件里的值一致 → dotenv；不一致（被外层覆盖）→ env。排障时这一行就是答案。
    """
    value = os.environ.get(name)
    if value is None or value == "":
        return "default"
    if name in _dotenv_keys:
        return "dotenv"
    marker = os.environ.get("PI_CONFIG_ENV_FILE", "").strip()
    if marker:
        file_values = _parse_env_file(Path(marker))
        if file_values.get(name) == value:
            return "dotenv"
    return "env"


def _env_int(name: str, default: int) -> int:
    raw = _env(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_bool(name: str, default: bool) -> bool:
    raw = _env(name).lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


def _resolve_pi_bin(configured: str) -> str | None:
    """按 PI_BIN -> 仓库 node_modules/.bin/pi -> PATH 的顺序找 pi 可执行文件。"""
    if configured:
        p = Path(configured)
        if p.is_absolute() and p.exists():
            return str(p)
        found = shutil.which(configured)
        if found:
            return found
        # 显式配置了但找不到，仍然返回配置值，让 spawn 失败时报错更明确
        return configured
    candidate = REPO_ROOT / "node_modules" / ".bin" / "pi"
    if candidate.exists():
        return str(candidate)
    return shutil.which("pi")


@dataclass
class Settings:
    """服务配置。测试里直接构造本对象即可，不需要环境变量。"""

    # live: 必须真起 pi 子进程；mock: 不起进程，用内置 MockPiDriver；
    # auto: 先试 live，spawn/模型不可用时自动降级到 mock
    driver: str = "auto"
    runtime_dir: Path = field(default_factory=lambda: REPO_ROOT / "runtime")
    pi_bin: str | None = field(default_factory=lambda: _resolve_pi_bin(""))

    # 模型（写入 <agent-dir>/models.json）
    model_provider: str = "mock"
    model_id: str = "mock-model"
    model_name: str = "Mock Model"
    model_base_url: str = "http://127.0.0.1:8899/v1"
    model_api: str = "openai-completions"
    model_context_window: int = 32000
    model_max_tokens: int = 4096
    # models.json 里只写 ${PI_API_KEY} 变量名，不落明文
    api_key_env: str = "PI_API_KEY"
    api_key_value: str = "mock-key"

    # 端点来源：env / dotenv / default（排障用：一眼看出"配了但没生效"）
    model_base_url_source: str = "default"
    # pi 起不来时是否允许降级到内置 Mock 驱动（默认不允许。
    # 有真实 LLM 配置时静默降级 = 用户看到"答非所问但 status=ready"，绝不接受）
    allow_degrade: bool = False

    # 工具白名单（--tools 是整体替换语义）：本项目只做问答 + MCP 调用，
    # 因此只声明 MCP 工具，不下发 read/bash/edit/write 等任何内置工具。
    # 实测：mcp__* → 请求里 tools 只有 mcp__<server>__<tool>，模型无本地执行能力。
    # 注意：写成 read,bash,mcp__* 就会把本地读写执行能力交回模型。
    tools: str = "mcp__*"

    run_timeout_sec: int = 180
    idle_timeout_sec: int = 900
    mcp_probe_timeout_sec: int = 60
    heartbeat_sec: int = 15

    # 子进程 cwd（技能脚本的相对路径基准）；默认 agent-dir
    session_cwd: str = ""

    # 用户与会话历史库（PostgreSQL）。DSN 里带口令，只放 .env，不提交
    pg_dsn: str = ""
    pg_schema: str = "agent_demo"
    # 管理员用户名（逗号分隔）：只有他们能改全局 MCP / 技能配置。
    # 全局配置是共享的，写入等于给所有会话换工具，不能让任意注册用户动。
    admin_usernames: tuple[str, ...] = ()

    def is_admin(self, username: str | None) -> bool:
        return bool(username) and username.strip().lower() in self.admin_usernames

    @property
    def skills_dir(self) -> Path:
        return self.runtime_dir / "skills"

    @property
    def skills_disabled_dir(self) -> Path:
        return self.runtime_dir / "skills-disabled"

    @property
    def registry_path(self) -> Path:
        return self.runtime_dir / "skills.registry.json"

    @property
    def agents_dir(self) -> Path:
        return self.runtime_dir / "agents"

    @property
    def logs_dir(self) -> Path:
        return self.runtime_dir / "logs"

    @property
    def pi_sessions_dir(self) -> Path:
        # pi 原生会话文件（--session-dir）；重启后靠它恢复上下文
        return self.runtime_dir / "pi-sessions"

    @property
    def mcp_config_path(self) -> Path:
        # 全局 MCP 配置（McpService 唯一事实源），会话启动时复制进各自 agent-dir
        return self.runtime_dir / "mcp.json"

    @property
    def probe_agent_dir(self) -> Path:
        # 用于 `pi mcp list --json` 的探针 agent-dir（无会话时也能查状态）
        return self.agents_dir / "_mcp_probe"

    @property
    def builtin_skills_dir(self) -> Path:
        return BACKEND_ROOT / "builtin_skills"

    # ---------------------------------------------------------------- 模型端点
    @staticmethod
    def is_mock_endpoint(url: str) -> bool:
        """空端点 / 回环地址 / URL 里带 mock 的，都算 mock 端点（= 没有真实 LLM 配置）。"""
        if not url:
            return True
        low = url.strip().lower()
        if "mock" in low:
            return True
        try:
            host = (urlparse(low).hostname or "").strip()
        except ValueError:
            return False
        return host in _LOCAL_HOSTS

    @property
    def real_model_configured(self) -> bool:
        """是否真的配了可用的真实模型（端点非 mock + provider 非 mock）。

        这个判断决定「能不能降到 mock」：一旦成立，mock 一律不许出现。
        """
        if self.is_mock_endpoint(self.model_base_url):
            return False
        return (self.model_provider or "").strip().lower() not in {"", "mock"}

    def ensure_dirs(self) -> None:
        for d in (
            self.runtime_dir,
            self.skills_dir,
            self.skills_disabled_dir,
            self.agents_dir,
            self.logs_dir,
            self.probe_agent_dir,
            self.pi_sessions_dir,
        ):
            d.mkdir(parents=True, exist_ok=True)

    @classmethod
    def from_env(cls) -> "Settings":
        # 先加载 .env（不覆盖真实环境变量）：直接起 uvicorn 也能拿到配置
        load_dotenv()
        base_url = _env("PI_MODEL_BASE_URL", "http://127.0.0.1:8899/v1")
        return cls(
            driver=_env("PI_DRIVER", "auto").strip().lower() or "auto",
            runtime_dir=Path(_env("PI_RUNTIME_DIR", str(REPO_ROOT / "runtime"))).expanduser(),
            pi_bin=_resolve_pi_bin(_env("PI_BIN", "")),
            model_provider=_env("PI_MODEL_PROVIDER", "mock"),
            model_id=_env("PI_MODEL_ID", "mock-model"),
            model_name=_env("PI_MODEL_NAME", "Mock Model"),
            model_base_url=base_url,
            model_api=_env("PI_MODEL_API", "openai-completions"),
            model_context_window=_env_int("PI_MODEL_CONTEXT_WINDOW", 32000),
            model_max_tokens=_env_int("PI_MODEL_MAX_TOKENS", 4096),
            api_key_env=_env("PI_API_KEY_ENV", "PI_API_KEY"),
            api_key_value=_env("PI_API_KEY", "mock-key"),
            model_base_url_source=_env_source("PI_MODEL_BASE_URL"),
            allow_degrade=_env_bool("PI_ALLOW_DEGRADE", False),
            tools=_env("PI_TOOLS", "mcp__*"),
            run_timeout_sec=_env_int("PI_TIMEOUT_SEC", 180),
            idle_timeout_sec=_env_int("PI_IDLE_TIMEOUT_SEC", 900),
            mcp_probe_timeout_sec=_env_int("PI_MCP_PROBE_TIMEOUT_SEC", 60),
            heartbeat_sec=_env_int("PI_HEARTBEAT_SEC", 15),
            session_cwd=_env("PI_SESSION_CWD", ""),
            pg_dsn=_env("PG_DSN", ""),
            pg_schema=_env("PG_SCHEMA", "agent_demo"),
            admin_usernames=tuple(
                u.strip().lower() for u in _env("ADMIN_USERNAMES", "").split(",") if u.strip()
            ),
        )


_settings: Settings | None = None


def get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = Settings.from_env()
    return _settings


def set_settings(settings: Settings | None) -> None:
    """测试用：替换/清空全局配置。"""
    global _settings
    _settings = settings
