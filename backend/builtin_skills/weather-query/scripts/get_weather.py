#!/usr/bin/env python3
"""天气查询技能的回退脚本（无网络、固定数据，用于演示技能脚本执行）。

用法：
    python3 scripts/get_weather.py 北京
输出：
    {"city": "北京", "temp": 21, "cond": "晴"}
"""
from __future__ import annotations

import json
import sys

WEATHER = {"北京": (21, "晴"), "上海": (24, "多云"), "深圳": (27, "阵雨")}


def main() -> int:
    city = sys.argv[1] if len(sys.argv) > 1 else "北京"
    temp, cond = WEATHER.get(city, (20, "晴"))
    print(json.dumps({"city": city, "temp": temp, "cond": cond}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
