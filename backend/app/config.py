"""运行时配置：全部来自环境变量，见 backend/.env.example。

设计要点：
- 纯 dataclass，不依赖 pydantic-settings，方便单测里直接构造。
- 所有路径都相对仓库根目录解析为绝对路径。
"""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path

# backend/app/config.py -> backend/app -> backend -> <repo>
REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = REPO_ROOT / "backend"


def _env(name: str, default: str = "") -> str:
    value = os.environ.get(name)
    if value is None or value == "":
        return default
    return value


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

    # 工具白名单：技能要跑脚本必须有 bash；read 用于读 SKILL.md。
    # 注意（实测）：一旦给了 --tools，MCP 工具也会被白名单卡掉，必须显式带 mcp__*
    tools: str = "read,bash,mcp__*"

    run_timeout_sec: int = 180
    idle_timeout_sec: int = 900
    mcp_probe_timeout_sec: int = 60
    heartbeat_sec: int = 15

    # 子进程 cwd（技能脚本的相对路径基准）；默认 agent-dir
    session_cwd: str = ""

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

    @property
    def mcp_servers_dir(self) -> Path:
        return BACKEND_ROOT / "mcp_servers"

    def ensure_dirs(self) -> None:
        for d in (
            self.runtime_dir,
            self.skills_dir,
            self.skills_disabled_dir,
            self.agents_dir,
            self.logs_dir,
            self.probe_agent_dir,
        ):
            d.mkdir(parents=True, exist_ok=True)

    @classmethod
    def from_env(cls) -> "Settings":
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
            tools=_env("PI_TOOLS", "read,bash,mcp__*"),
            run_timeout_sec=_env_int("PI_TIMEOUT_SEC", 180),
            idle_timeout_sec=_env_int("PI_IDLE_TIMEOUT_SEC", 900),
            mcp_probe_timeout_sec=_env_int("PI_MCP_PROBE_TIMEOUT_SEC", 60),
            heartbeat_sec=_env_int("PI_HEARTBEAT_SEC", 15),
            session_cwd=_env("PI_SESSION_CWD", ""),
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
