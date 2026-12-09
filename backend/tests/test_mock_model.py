"""Mock 模型服务的确定性逻辑（它是联调链路的"模型"，坏了会伪造答案）。"""
from __future__ import annotations

import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "mock_model_server", Path(__file__).resolve().parents[1] / "tools" / "mock_model_server.py"
)
assert _spec and _spec.loader
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)


def test_tool_outputs_only_current_turn():
    """只取最后一条 user 之后的 tool 结果：历史轮次的工具输出不能串到本轮。"""
    messages = [
        {"role": "user", "content": "北京天气怎么样？"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1"}]},
        {"role": "tool", "content": '{"city": "北京", "temp": 21, "cond": "晴"}'},
        {"role": "assistant", "content": "北京当前 21℃，晴。"},
        {"role": "user", "content": "/skill:calculator 帮我算 3*7+1"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c2"}]},
        {"role": "tool", "content": '{"expr": "3*7+1", "value": 22}'},
    ]
    assert mod.tool_outputs(messages) == ['{"expr": "3*7+1", "value": 22}']


def test_compose_answer_uses_current_turn_output():
    out = mod.Handler._compose_answer("/skill:calculator 3*7+1", ['{"expr": "3*7+1", "value": 22}'])
    assert "22" in out
