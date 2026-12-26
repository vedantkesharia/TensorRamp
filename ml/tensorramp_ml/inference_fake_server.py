"""Scripted loopback server with a vLLM-compatible chat stream. It runs no model."""
import argparse
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import time
from typing import Dict, List

from .inference_benchmark import MARKER, MARKER_HEADER

DISCONNECT = object()
MAX_BODY_BYTES = 1024 * 1024


@dataclass
class FakeResponse:
    """Steps are bytes to write, seconds to sleep, callables to run, or DISCONNECT."""
    steps: List = field(default_factory=list)
    status: int = 200
    content_type: str = "text/event-stream; charset=utf-8"
    marked: bool = True


def event(value):
    return b"data: " + (value if isinstance(value, bytes) else json.dumps(value).encode()) + b"\n\n"


def chunk(content=None, *, finish_reason=None, **delta):
    if content is not None:
        delta["content"] = content
    return event({"id": "chatcmpl-fake", "object": "chat.completion.chunk", "created": 0, "model": "fake",
                  "choices": [{"index": 0, "delta": delta, "logprobs": None, "finish_reason": finish_reason}]})


def usage(prompt_tokens, completion_tokens):
    return event({"id": "chatcmpl-fake", "object": "chat.completion.chunk", "created": 0, "model": "fake",
                  "choices": [], "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
                                           "total_tokens": prompt_tokens + completion_tokens}})


DONE = event(b"[DONE]")


def stream(contents, *, tokens=None, first_delay=0, gap=0):
    """A complete response. `tokens` is the scripted usage count; None omits usage."""
    steps = [chunk("", role="assistant"), first_delay]
    for position, content in enumerate(contents):
        steps += ([gap] if position else []) + [chunk(content)]
    steps.append(chunk("", finish_reason="length"))
    if tokens is not None:
        steps.append(usage(8, tokens))
    return FakeResponse(steps + [DONE])


def scripted(tokens=16, first_delay=.01, gap=.002):
    def responder(_, body):
        count = min(body["max_tokens"], tokens)
        return stream([f"tok{position} " for position in range(count)], tokens=count, first_delay=first_delay, gap=gap)
    return responder


default_responder = scripted()


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True

    def log_message(self, *_):
        pass

    def _start(self, status, headers: Dict[str, str], marked=True):
        self.send_response(status)
        if marked:
            self.send_header(MARKER_HEADER, MARKER)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Connection", "close")
        self.end_headers()

    def do_GET(self):
        found = self.path == "/v1/models"
        body = json.dumps({"object": "list", "data": [{"id": name, "object": "model"} for name in self.server.models]}
                          if found else {"error": "not found"}).encode()
        self._start(200 if found else 404, {"Content-Type": "application/json", "Content-Length": str(len(body))})
        self.wfile.write(body)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        if self.path != "/v1/chat/completions" or not 0 < length <= MAX_BODY_BYTES:
            return self._start(404, {"Content-Length": "0"})
        body = json.loads(self.rfile.read(length))
        with self.server.lock:
            index = len(self.server.bodies)
            self.server.bodies.append(body)
            self.server.active += 1
            self.server.peak_active = max(self.server.peak_active, self.server.active)
        left = threading.Event()

        def leave():
            # Called before the final bytes too: the client may start another request on seeing them.
            if not left.is_set():
                left.set()
                with self.server.lock:
                    self.server.active -= 1
        try:
            self._respond(self.server.responder(index, body), leave)
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            leave()
            self.close_connection = True

    def _respond(self, response, leave):
        self._start(response.status, {"Content-Type": response.content_type, "Transfer-Encoding": "chunked"},
                    response.marked)
        for position, step in enumerate(response.steps):
            if step is DISCONNECT:
                return
            if callable(step):
                step()
            elif isinstance(step, bytes):
                if position == len(response.steps) - 1:
                    leave()
                self.wfile.write(b"%x\r\n%s\r\n" % (len(step), step))
            elif step:
                time.sleep(step)
        self.wfile.write(b"0\r\n\r\n")


class FakeServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128

    def __init__(self, model, responder=default_responder, port=0):
        super().__init__(("127.0.0.1", port), _Handler)
        self.models, self.responder = (model,) if isinstance(model, str) else tuple(model), responder
        self.lock, self.bodies, self.active, self.peak_active = threading.Lock(), [], 0, 0

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server_address[1]}"


@contextmanager
def serve(model, responder=default_responder):
    server = FakeServer(model, responder)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .02}, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def main():
    """Serve in a separate process, so client CPU time excludes the server. Stop it with a signal."""
    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument("--model", action="append", required=True)
    parser.add_argument("--tokens", type=int, default=16)
    parser.add_argument("--first-delay", type=float, default=.01)
    parser.add_argument("--gap", type=float, default=.002)
    args = parser.parse_args()
    server = FakeServer(args.model, scripted(args.tokens, args.first_delay, args.gap))
    print(server.url, flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
