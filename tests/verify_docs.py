"""Reproducible protocol check used by the public developer guides.

Runs entirely against a local mock OpenAI-compatible provider. It does not
contact a paid provider, emulate a Claude Code installation, or edit your files.
Run from the repository root after `pip install -r requirements.txt`:
    python tests/verify_docs.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


class MockProvider(BaseHTTPRequestHandler):
    def log_message(self, *_: object) -> None:
        pass

    def _json(self, data: dict, status: int = 200) -> None:
        body = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path != "/v1/models":
            return self._json({"error": "not found"}, 404)
        self._json({"object": "list", "data": [{"id": "codex-mock", "object": "model"}]})

    def do_POST(self) -> None:
        if self.path != "/v1/chat/completions":
            return self._json({"error": "not found"}, 404)
        if self.headers.get("Authorization") != "Bearer docs-test-key":
            return self._json({"error": "unauthorized"}, 401)
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
        if body.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for text in ["Route ", "OK."]:
                chunk = {"id": "chatcmpl-docs", "object": "chat.completion.chunk", "created": 1, "model": "codex-mock", "choices": [{"index": 0, "delta": {"content": text}, "finish_reason": None}]}
                self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode("utf-8"))
            finish = {"id": "chatcmpl-docs", "object": "chat.completion.chunk", "created": 1, "model": "codex-mock", "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14}}
            self.wfile.write(f"data: {json.dumps(finish)}\n\n".encode("utf-8"))
            self.wfile.write(b"data: [DONE]\n\n")
            return
        if body.get("tools"):
            message = {"role": "assistant", "content": None, "tool_calls": [{"id": "call_file", "type": "function", "function": {"name": "write_file", "arguments": json.dumps({"path": "hello.py", "content": "print('hello')"})}}]}
            finish_reason = "tool_calls"
        else:
            message = {"role": "assistant", "content": "Route OK."}
            finish_reason = "stop"
        self._json({
            "id": "chatcmpl-docs", "object": "chat.completion", "created": 1, "model": "codex-mock",
            "choices": [{"index": 0, "message": message, "finish_reason": finish_reason}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14},
        })


def main() -> None:
    with tempfile.TemporaryDirectory() as data_dir:
        os.environ.update(DATA_DIR=data_dir, DATABASE_URL="", SESSION_SECRET="docs-smoke-test")
        from fastapi.testclient import TestClient
        from app.db import db
        from app.main import app

        provider = ThreadingHTTPServer(("127.0.0.1", 0), MockProvider)
        threading.Thread(target=provider.serve_forever, daemon=True).start()
        base_url = f"http://127.0.0.1:{provider.server_address[1]}/v1"
        try:
            user = db.upsert_google_user(firebase_uid="docs-smoke-user", email="docs@example.test", display_name="Docs Test", photo_url="")
            router = db.create_router(owner_id=user["id"], name="Docs Smoke Test", provider="openai", base_url=base_url, upstream_api_key="docs-test-key", models=["codex-mock"], default_model="codex-mock")
            headers = {"x-api-key": router["router_api_key"], "anthropic-version": "2023-06-01", "content-type": "application/json"}
            with TestClient(app) as client:
                response = client.get("/v1/models", headers=headers)
                assert response.status_code == 200 and response.json()["data"][0]["id"] == "codex-mock"
                print(f"GET /v1/models -> {response.status_code}")

                response = client.post("/v1/messages", headers=headers, json={"model": "codex-mock", "max_tokens": 64, "messages": [{"role": "user", "content": "Reply with Route OK."}]})
                data = response.json()
                assert response.status_code == 200 and data["type"] == "message"
                text = "".join(block.get("text", "") for block in data["content"] if block.get("type") == "text")
                assert text == "Route OK."
                print(f"POST /v1/messages (text) -> {response.status_code}")
                print(f"Assistant text: {text}")

                response = client.post("/v1/messages", headers=headers, json={
                    "model": "codex-mock", "max_tokens": 256,
                    "messages": [{"role": "user", "content": "Create hello.py with a hello print."}],
                    "tools": [{"name": "write_file", "description": "Write a file", "input_schema": {"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}}, "required": ["path", "content"]}}],
                })
                data = response.json()
                tool = next(block for block in data.get("content", []) if block.get("type") == "tool_use")
                assert response.status_code == 200 and tool["name"] == "write_file" and tool["input"]["path"] == "hello.py"
                print(f"POST /v1/messages (file tool) -> {response.status_code}")
                print(f"Tool request: {tool['name']}(path={tool['input']['path']})")

                response = client.post("/v1/responses", headers=headers, json={"model": "codex-mock", "input": "Reply with Route OK."})
                assert response.status_code == 200 and "Route OK." in json.dumps(response.json())
                print(f"POST /v1/responses -> {response.status_code}")

                response = client.post("/v1/messages", headers=headers, json={"model": "codex-mock", "max_tokens": 64, "stream": True, "messages": [{"role": "user", "content": "Reply with Route OK."}]})
                assert response.status_code == 200 and "text_delta" in response.text
                print("Streaming messages -> verified")
        finally:
            provider.shutdown()
            provider.server_close()
    print("PASS: Mock provider request flow, tools, Responses API, and streaming verified.")


if __name__ == "__main__":
    main()
