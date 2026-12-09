---
name: weather-query
description: 查询指定城市当前天气与空气质量。Use when the user asks about weather, temperature, 天气, 气温, 下雨.
---

# weather-query

查询城市天气时按下面优先级执行，**不要凭记忆编造温度**：

1. 首选调用 MCP 工具 `get_weather`（服务 `mock-weather`），参数 `{"city": "<城市名>"}`。
2. 需要空气质量时再调 `get_air_quality`，参数同上。
3. 如果 MCP 工具不可用，回退到本地脚本（不需要网络）：

```bash
python3 scripts/get_weather.py <city>
```

## 输出要求

- 用一句中文回答，包含城市、温度（℃）与天气现象。
- 例：`北京当前 21℃，晴。`
- 查询失败时明确说明失败原因，不要编造数据。
