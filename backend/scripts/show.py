#!/usr/bin/env python3
"""冒烟脚本的格式化助手（避免在 shell 里写脆弱的 f-string）。

用法: python3 show.py skills|mcp <json-file>
"""
from __future__ import annotations

import json
import sys


def show_skills(path: str) -> None:
    data = json.load(open(path, encoding="utf-8"))
    for it in data["items"]:
        print(
            f"  {it['name']:<16} enabled={str(it['enabled']):<5} "
            f"source={it['source']:<10} files={it['files']}"
        )


def show_mcp(path: str) -> None:
    data = json.load(open(path, encoding="utf-8"))
    for it in data["items"]:
        tools = [t["fullName"] for t in it.get("tools") or []]
        print(
            f"  {it['name']:<16} state={str(it.get('state')):<10} "
            f"exposure={it.get('exposure')} tools={tools}"
        )
    print("  errors:", data.get("errors"), " piNote:", data.get("piNote"))


def show_enabled_skills(path: str) -> None:
    data = json.load(open(path, encoding="utf-8"))
    print("  enabled 技能:", [i["name"] for i in data["items"] if i["enabled"]])


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    mode, path = sys.argv[1], sys.argv[2]
    if mode == "skills":
        show_skills(path)
    elif mode == "mcp":
        show_mcp(path)
    elif mode == "enabled":
        show_enabled_skills(path)
    else:
        print(f"未知模式: {mode}")
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
