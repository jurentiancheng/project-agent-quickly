"""OpenAI 兼容的 mock 模型服务：第一轮返回 MCP 工具调用，第二轮返回最终文本。

用途：在没有真实模型 key 的情况下打通 pi 的完整事件链（tool_execution_* → message_end）。
"""
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8899
TOOL_NAME = sys.argv[2] if len(sys.argv) > 2 else "mcp__mock-weather__get_weather"


def sse(obj):
    return "data: " + json.dumps(obj, ensure_ascii=False) + "\n\n"


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *a):
        sys.stderr.write("MOCK %s\n" % (fmt % a))

    def do_POST(self):
        if not self.path.rstrip("/").endswith("chat/completions"):
            self.send_error(404)
            return
        n = int(self.headers.get("content-length", 0))
        body = json.loads(self.rfile.read(n) or b"{}")
        msgs = body.get("messages", [])
        has_tool_result = any(m.get("role") == "tool" for m in msgs)
        sys.stderr.write("MOCK req: %s msgs=%d has_tool_result=%s\n"
                         % (self.path, len(msgs), has_tool_result))

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()

        def write(s):
            data = s.encode()
            self.wfile.write(b"%x\r\n" % len(data) + data + b"\r\n")
            self.wfile.flush()

        cid = "chatcmpl-mock"
        base = {"id": cid, "object": "chat.completion.chunk", "model": body.get("model", "mock-model")}

        if not has_tool_result:
            write(sse({**base, "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}]}))
            write(sse({**base, "choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "id": "call_mock_1", "type": "function", "function": {"name": TOOL_NAME, "arguments": ""}}]}, "finish_reason": None}]}))
            write(sse({**base, "choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "function": {"arguments": "{\"city\":\"北京\"}"}}]}, "finish_reason": None}]}))
            write(sse({**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]}))
        else:
            for piece in ["北京", "当前", "21℃", "，晴。"]:
                write(sse({**base, "choices": [{"index": 0, "delta": {"content": piece}, "finish_reason": None}]}))
            write(sse({**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}))
        write("data: [DONE]\n\n")
        self.wfile.write(b"0\r\n\r\n")
        self.wfile.flush()


if __name__ == "__main__":
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), H)
    sys.stderr.write("mock model on %d, tool=%s\n" % (PORT, TOOL_NAME))
    srv.serve_forever()
