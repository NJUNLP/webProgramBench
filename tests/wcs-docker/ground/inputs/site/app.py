"""Real tiny website; mail/model routes are explicitly protocol-only fixtures."""

import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def fixture_greeting(name: str) -> str:
    """An actual source symbol queried through the website's Serena."""
    return f"Hello {name} from the fixture website"


class Website(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/":
            content = b'<!doctype html><title>WCS ground fixture</title><h1>Ground browser</h1><script>fetch("/api/data")</script>'
            content_type = "text/html; charset=utf-8"
        else:
            content = json.dumps({
                "fixture": os.environ.get("FIXTURE_NAME", "first"),
                "path": self.path,
                "protocol_fixture": self.path.startswith(("/api/hacker/", "/v1/")),
                "greeting": fixture_greeting("ground"),
            }).encode()
            content_type = "application/json"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8000), Website).serve_forever()
