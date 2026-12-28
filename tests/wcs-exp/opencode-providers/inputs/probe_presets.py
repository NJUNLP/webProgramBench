"""Exercise native OpenCode against a loopback fixture, never a real LLM API."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import tempfile
from threading import Thread


def main():
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append({"path": self.path, **{key: body[key] for key in
                ("model", "temperature", "thinking", "reasoning_effort") if key in body}})
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for delta, finish in (({"role": "assistant", "content": "fixture response"}, None), ({}, "stop")):
                chunk = {"id": "fixture", "object": "chat.completion.chunk", "created": 1,
                         "model": body["model"], "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
                self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())
            self.wfile.write(b"data: [DONE]\n\n")

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    try:
        with tempfile.TemporaryDirectory(prefix="wcs-preset-probe-") as directory:
            # Only the endpoint is overridden here. Aliases and request options
            # must come from the production workflow's actual global config.
            Path(directory, "opencode.json").write_text(json.dumps({"providers": {"gateway-a": {
                "settings": {"baseURL": f"http://127.0.0.1:{server.server_port}/v1"},
            }}}))
            for alias in ("deepseek-think", "deepseek-direct"):
                before = len(requests)
                completed = subprocess.run(["opencode", "run", "--standalone", "--format", "json",
                    "--model", "gateway-a/" + alias, "--title", "Preset fixture", "Say fixture response."],
                    cwd=directory, capture_output=True, text=True)
                assert completed.returncode == 0, "Native OpenCode fixture request failed"
                assert "fixture response" in completed.stdout, "Native OpenCode did not consume the fixture response"
                actual = requests[before:]
                assert actual, f"No fixture request for {alias}"
                for request in actual:
                    assert request["path"] == "/v1/chat/completions"
                    assert request["model"] == "internal-deepseek"
                    assert request.get("temperature") == (1 if alias == "deepseek-think" else 0), request
                    assert request["thinking"] == {"type": "enabled" if alias == "deepseek-think" else "disabled"}
                    if alias == "deepseek-think":
                        assert request["reasoning_effort"] == "max"
                    else:
                        assert "reasoning_effort" not in request
                print(json.dumps({"alias": "gateway-a/" + alias, "requests": actual}), flush=True)
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
