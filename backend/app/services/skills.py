"""技能服务：<runtime>/skills 读写 + skills-disabled 移动 + 同步进会话 agent-dir。

语义（规范 §3.3）：
- 技能 = 目录 + SKILL.md（YAML frontmatter: name / description）
- 启停 = 目录在 skills/ 与 skills-disabled/ 之间移动（Pi 只在启动时扫描，所以必须重启子进程）
- 注册时强校验 name/description，不合规直接 SKILL_INVALID
"""
from __future__ import annotations

import json
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from ..config import Settings
from ..errors import ApiError

NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
NAME_MAX = 64
DESC_MAX = 1024


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def parse_skill_md(path: Path) -> tuple[dict[str, Any], str]:
    """返回 (frontmatter dict, body)。frontmatter 缺失时返回 ({}, 全文)。"""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}, ""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text
    end = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end = idx
            break
    if end is None:
        return {}, text
    raw = "\n".join(lines[1:end])
    body = "\n".join(lines[end + 1 :]).lstrip("\n")
    try:
        meta = yaml.safe_load(raw) or {}
    except yaml.YAMLError:
        meta = {}
    if not isinstance(meta, dict):
        meta = {}
    return meta, body


def render_skill_md(name: str, description: str, body: str) -> str:
    """后端拼装 SKILL.md：frontmatter 由 name/description 生成，body 原样。"""
    description_line = description.replace("\n", " ").strip()
    return f"---\nname: {name}\ndescription: {description_line}\n---\n\n{body.rstrip()}\n"


def validate_skill_fields(name: str, description: str) -> None:
    problems: list[str] = []
    if not NAME_RE.match(name or ""):
        problems.append("name 必须匹配 ^[a-z0-9]+(?:-[a-z0-9]+)*$（小写字母/数字/中划线）")
    if len(name or "") > NAME_MAX:
        problems.append(f"name 长度不能超过 {NAME_MAX}")
    if not (description or "").strip():
        problems.append("description 不能为空，且必须说明「何时使用」")
    if len(description or "") > DESC_MAX:
        problems.append(f"description 长度不能超过 {DESC_MAX}")
    if problems:
        raise ApiError("SKILL_INVALID", "；".join(problems), details={"field_errors": problems})


class SkillService:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    # ------------------------------------------------------------------ 元数据
    def _registry(self) -> dict[str, dict[str, Any]]:
        path = self.settings.registry_path
        if not path.exists():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    def _save_registry(self, data: dict[str, dict[str, Any]]) -> None:
        path = self.settings.registry_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def _touch_registry(self, name: str, source: str) -> None:
        reg = self._registry()
        entry = reg.get(name) or {}
        entry.setdefault("registeredAt", _now_iso())
        entry["source"] = source
        entry["updatedAt"] = _now_iso()
        reg[name] = entry
        self._save_registry(reg)

    # -------------------------------------------------------------------- 播种
    def ensure_builtins(self) -> None:
        """把 backend/builtin_skills/* 复制进 runtime/skills（已存在则跳过）。"""
        src_root = self.settings.builtin_skills_dir
        if not src_root.exists():
            return
        for src in sorted(src_root.iterdir()):
            if not src.is_dir() or not (src / "SKILL.md").exists():
                continue
            name = src.name
            if self._locate(name) is not None:
                continue
            dst = self.settings.skills_dir / name
            shutil.copytree(src, dst)
            self._touch_registry(name, "builtin")

    def _locate(self, name: str) -> tuple[Path, bool] | None:
        """返回 (dir, enabled) 或 None。"""
        enabled = self.settings.skills_dir / name
        if enabled.is_dir():
            return enabled, True
        disabled = self.settings.skills_disabled_dir / name
        if disabled.is_dir():
            return disabled, False
        return None

    # -------------------------------------------------------------------- 读取
    def _item(self, directory: Path, enabled: bool) -> dict[str, Any]:
        name = directory.name
        meta, _body = parse_skill_md(directory / "SKILL.md")
        reg = self._registry().get(name) or {}
        files = sorted(
            str(p.relative_to(directory))
            for p in directory.rglob("*")
            if p.is_file()
            and not p.name.startswith(".")
            and "__pycache__" not in p.parts
            and p.suffix != ".pyc"
        )
        return {
            "name": name,
            "description": str(meta.get("description") or ""),
            "enabled": enabled,
            "source": reg.get("source", "registered"),
            "files": files,
            "registeredAt": reg.get("registeredAt"),
            "path": str(directory),
        }

    def list_items(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for path in sorted(self.settings.skills_dir.iterdir() if self.settings.skills_dir.exists() else []):
            if path.is_dir():
                items.append(self._item(path, True))
        for path in sorted(
            self.settings.skills_disabled_dir.iterdir()
            if self.settings.skills_disabled_dir.exists()
            else []
        ):
            if path.is_dir():
                items.append(self._item(path, False))
        items.sort(key=lambda i: (not i["enabled"], i["name"]))
        return items

    def names(self) -> dict[str, list[str]]:
        enabled = [i["name"] for i in self.list_items() if i["enabled"]]
        disabled = [i["name"] for i in self.list_items() if not i["enabled"]]
        return {"enabled": enabled, "disabled": disabled}

    def get(self, name: str) -> dict[str, Any]:
        located = self._locate(name)
        if located is None:
            raise ApiError("SKILL_NOT_FOUND", f"技能不存在：{name}")
        directory, enabled = located
        return self._item(directory, enabled)

    # -------------------------------------------------------------------- 写入
    def create(
        self,
        name: str,
        description: str,
        body: str = "",
        files: list[dict[str, str]] | None = None,
    ) -> dict[str, Any]:
        validate_skill_fields(name, description)
        if self._locate(name) is not None:
            raise ApiError("SKILL_EXISTS", f"同名技能已存在：{name}")
        target = self.settings.skills_dir / name
        target.mkdir(parents=True, exist_ok=True)
        (target / "SKILL.md").write_text(
            render_skill_md(name, description, body), encoding="utf-8"
        )
        for item in files or []:
            rel = str(item.get("path") or "").strip()
            if not rel or rel.startswith("/") or ".." in Path(rel).parts:
                shutil.rmtree(target, ignore_errors=True)
                raise ApiError("SKILL_INVALID", f"非法附件路径：{rel!r}")
            dest = target / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(str(item.get("content") or ""), encoding="utf-8")
        self._touch_registry(name, "registered")
        return self._item(target, True)

    def set_enabled(self, name: str, enabled: bool) -> dict[str, Any]:
        located = self._locate(name)
        if located is None:
            raise ApiError("SKILL_NOT_FOUND", f"技能不存在：{name}")
        directory, current = located
        if current != enabled:
            dest_root = self.settings.skills_dir if enabled else self.settings.skills_disabled_dir
            dest_root.mkdir(parents=True, exist_ok=True)
            shutil.move(str(directory), str(dest_root / name))
            self._touch_registry(name, self._registry().get(name, {}).get("source", "registered"))
        return self.get(name)

    def delete(self, name: str) -> None:
        located = self._locate(name)
        if located is None:
            raise ApiError("SKILL_NOT_FOUND", f"技能不存在：{name}")
        directory, _enabled = located
        shutil.rmtree(directory, ignore_errors=True)
        reg = self._registry()
        reg.pop(name, None)
        self._save_registry(reg)

    # ---------------------------------------------------------------- 同步会话
    def sync_to(self, agent_dir: Path) -> list[str]:
        """把已启用技能复制进 <agent-dir>/skills（Pi 启动时递归发现 SKILL.md）。"""
        dst_root = agent_dir / "skills"
        if dst_root.exists():
            shutil.rmtree(dst_root)
        dst_root.mkdir(parents=True, exist_ok=True)
        copied: list[str] = []
        if self.settings.skills_dir.exists():
            for src in sorted(self.settings.skills_dir.iterdir()):
                if src.is_dir() and (src / "SKILL.md").exists():
                    shutil.copytree(src, dst_root / src.name)
                    copied.append(src.name)
        return copied
