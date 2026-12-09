"""EventTranslator 单测：严格按规范 §5.4 映射表，含两条硬断言。"""
from __future__ import annotations

import json
from pathlib import Path

from app.pi.translator import EventTranslator, normalize_server_name

MCP_SERVERS = [
    {
        "name": "mock-weather",
        "tools": [
            {"name": "get_weather", "fullName": "mcp__mock_weather__get_weather"},
        ],
    }
]


def make(tmp: Path, message: str = "北京天气怎么样？") -> EventTranslator:
    skills_root = tmp / "skills"
    skills_root.mkdir(parents=True, exist_ok=True)
    tr = EventTranslator(skills_root, MCP_SERVERS, message)
    tr.set_skills([{"name": "weather-query", "description": "查询天气"}])
    return tr


def test_normalize_server_name():
    # 规范 M2：除字母数字下划线外的字符全部变成 _
    assert normalize_server_name("mock-weather") == "mock_weather"
    assert normalize_server_name("my.srv/1") == "my_srv_1"


def test_mcp_chain_and_final_answer(tmp_path: Path):
    tr = make(tmp_path)
    events = []

    events += tr.feed({"type": "agent_start"})
    events += tr.feed(
        {
            "type": "tool_execution_start",
            "toolCallId": "call_1",
            "toolName": "mcp__mock_weather__get_weather",
            "args": {"city": "北京"},
        }
    )
    assert events[-1][0] == "mcp_call_started"
    assert events[-1][1]["server"] == "mock-weather"
    assert events[-1][1]["tool"] == "get_weather"

    payload = {"city": "北京", "temp": 21, "cond": "晴"}
    end_events = tr.feed(
        {
            "type": "tool_execution_end",
            "toolCallId": "call_1",
            "toolName": "mcp__mock_weather__get_weather",
            "isError": False,
            "durationMs": 37,
            "result": {
                "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
                "details": {"server": "mock-weather", "tool": "get_weather"},
                "structuredContent": payload,
            },
        }
    )
    assert end_events[-1][0] == "mcp_call_finished"
    assert end_events[-1][1]["outputText"] == json.dumps(payload, ensure_ascii=False)
    assert end_events[-1][1]["structuredContent"]["temp"] == 21

    # 流式增量
    deltas = []
    for piece in ["北京", "当前", "21℃", "，晴。"]:
        deltas += tr.feed(
            {
                "type": "message_update",
                "assistantMessageEvent": {"type": "text_delta", "delta": piece},
            }
        )
    assert [e[0] for e in deltas] == ["text_delta"] * 4

    final = tr.feed(
        {
            "type": "message_end",
            "message": {
                "role": "assistant",
                "stopReason": "stop",
                "content": [{"type": "text", "text": "北京当前21℃，晴。"}],
                "usage": {"input": 412, "output": 9, "totalTokens": 421},
            },
        }
    )
    assert final[0][0] == "final_answer"
    assert final[0][1]["text"] == "北京当前21℃，晴。"
    assert final[0][1]["usage"]["totalTokens"] == 421

    # 断言 1：final_answer 至多一次
    again = tr.feed(
        {
            "type": "message_end",
            "message": {"role": "assistant", "stopReason": "stop", "content": "再来一次"},
        }
    )
    assert again == []


def test_agent_end_does_not_finish_run(tmp_path: Path):
    """断言 2：agent_end ≠ 结束，只有 agent_settled 才是。"""
    tr = make(tmp_path)
    tr.feed({"type": "agent_start"})
    tr.feed({"type": "agent_end", "messages": [], "willRetry": False})
    assert tr.final_emitted is False
    # agent_end 之后还能有新一轮
    tr.feed(
        {
            "type": "message_update",
            "assistantMessageEvent": {"type": "text_delta", "delta": "继续"},
        }
    )
    tr.feed(
        {
            "type": "message_end",
            "message": {"role": "assistant", "stopReason": "stop", "content": "继续"},
        }
    )
    assert tr.final_emitted is True
    assert tr.feed({"type": "agent_settled", "aborted": False}) == []
    assert tr.stop_reason == "stop"


def test_tool_use_turn_does_not_emit_final(tmp_path: Path):
    tr = make(tmp_path)
    out = tr.feed(
        {
            "type": "message_end",
            "message": {"role": "assistant", "stopReason": "toolUse", "content": []},
        }
    )
    assert out == []
    assert tr.final_emitted is False


def test_skill_invoked_via_read(tmp_path: Path):
    tr = make(tmp_path)
    skill_md = tmp_path / "skills" / "weather-query" / "SKILL.md"
    skill_md.parent.mkdir(parents=True, exist_ok=True)
    skill_md.write_text("---\nname: weather-query\n---\n", encoding="utf-8")
    out = tr.feed(
        {
            "type": "tool_execution_start",
            "toolCallId": "read-1",
            "toolName": "read",
            "args": {"path": str(skill_md)},
        }
    )
    assert out[0][0] == "skill_invoked"
    assert out[0][1]["via"] == "read"
    assert out[0][1]["skill"]["name"] == "weather-query"


def test_read_outside_skills_is_ignored(tmp_path: Path):
    tr = make(tmp_path)
    out = tr.feed(
        {
            "type": "tool_execution_start",
            "toolCallId": "read-2",
            "toolName": "read",
            "args": {"path": "/etc/hosts"},
        }
    )
    assert out == []


def test_skill_invoked_via_command(tmp_path: Path):
    tr = make(tmp_path, "/skill:weather-query 北京天气怎么样？")
    events = tr.initial_events()
    assert events[0][0] == "skill_invoked"
    assert events[0][1]["via"] == "command"
    assert events[0][1]["skill"]["name"] == "weather-query"
    assert events[0][1]["skill"]["description"] == "查询天气"


def test_regular_message_has_no_initial_skill_event(tmp_path: Path):
    tr = make(tmp_path, "你好")
    assert tr.initial_events() == []


def test_long_text_truncated(tmp_path: Path):
    tr = make(tmp_path)
    long_text = "字" * 9000
    out = tr.feed(
        {
            "type": "message_end",
            "message": {"role": "assistant", "stopReason": "stop", "content": long_text},
        }
    )
    assert out[0][1]["truncated"] is True
    assert len(out[0][1]["text"]) == 8000


def test_bash_after_skill_is_logged_not_emitted(tmp_path: Path):
    tr = make(tmp_path, "/skill:calculator 1+2")
    tr.set_skills([{"name": "calculator", "description": "计算器"}])  # 技能必须真的加载
    tr.initial_events()
    out = tr.feed(
        {
            "type": "tool_execution_end",
            "toolCallId": "bash-1",
            "toolName": "bash",
            "isError": False,
            "result": {"content": [{"type": "text", "text": '{"value": 3}'}], "details": {}},
        }
    )
    assert out == []
    assert any("skill script output" in line for line in tr.logs)


def test_disabled_skill_command_emits_no_skill_invoked(tmp_path: Path):
    """停用技能后用户仍手输 /skill:<name>：Pi 不会展开 → 不能谎报 skill_invoked。

    这是联调实测踩到的真问题：技能页停用 weather-query 后，问答链路的轨迹里
    仍出现一张「技能 weather-query（描述为空）」卡片。
    """
    tr = make(tmp_path, "/skill:weather-query 北京天气怎么样？")
    tr.set_skills([{"name": "calculator", "description": "计算器"}])  # weather-query 未加载
    assert tr.initial_events() == []
    assert any("skill_command_ignored weather-query" in line for line in tr.logs)


def test_skill_loaded_falls_back_to_agent_dir(tmp_path: Path):
    """get_commands 查询失败（缓存为空）时，用 agent-dir 里的 SKILL.md 兜底判定。"""
    tr = make(tmp_path, "/skill:weather-query 天气")
    tr.set_skills([])
    (tmp_path / "skills" / "weather-query").mkdir(parents=True)
    (tmp_path / "skills" / "weather-query" / "SKILL.md").write_text("---\nname: weather-query\n---\n", "utf-8")
    events = tr.initial_events()
    assert events[0][0] == "skill_invoked"
