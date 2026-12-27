"""Test stand-in for `vllm serve`: same arguments, routes and startup log lines, scripted answers, no model."""
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "ml")]
from tensorramp_ml import inference_fake_server as fake


def prompt_tokens(text):
    return 450 + len(text) % 60


def main():
    arguments = sys.argv[1:]
    mode = os.environ.get("FAKE_VLLM_MODE", "")
    print("WARNING: mixed output {not json", file=sys.stderr, flush=True)
    int(os.environ["CUDA_VISIBLE_DEVICES"])         # vLLM 0.23.0 rejects a UUID here
    if mode == "crash":
        raise SystemExit("CUDA error while loading")
    lora = [arguments[arguments.index("--lora-modules") + 1].split("=")[0]] if "--enable-lora" in arguments else []
    print("Using AttentionBackendEnum.TRITON_ATTN backend.\nLoading weights took 1.50 seconds\n"
          f"Model loading took {0.98 if lora else 0.93} GiB memory and 2.250000 seconds\n"
          f"Available KV cache memory: 10.5 GiB\nGPU KV cache size: {290_000 if lora else 300_000:,} tokens\n"
          "init engine (profile, create kv cache, warmup model) took 30.25 s (compilation: 12.50 s)", flush=True)
    if lora:
        print("Loaded new LoRA adapter: name 'x', path 'y'", flush=True)

    def respond(index, body):
        text = "".join(message["content"] for message in body["messages"])
        if mode == "slow-adapter" and body["model"] in lora:
            time.sleep(.1)
        steps = [fake.chunk("", role="assistant"), fake.chunk(body["model"]), .001, fake.chunk(" more"), .001, fake.chunk(" end"),
                 fake.chunk("", finish_reason="length")]
        if mode != "no-usage":
            steps.append(fake.usage(prompt_tokens(text), body["max_tokens"]))
        return fake.FakeResponse(steps + [fake.DONE])

    start, get = fake._Handler._start, fake._Handler.do_GET

    def do_get(self):
        routes = {"/version": json.dumps({"version": "0.23.0"}), "/health": "", "/metrics": (
            '# HELP vllm:num_requests_running x\nvllm:num_requests_running{engine="0"} 3.0\n'
            'vllm:num_requests_waiting{engine="0"} 0.0\nvllm:kv_cache_usage_perc{engine="0"} 0.01\n'
            'vllm:num_preemptions_total{engine="0"} 0.0\n')}
        if self.path not in routes:
            return get(self)
        content = routes[self.path].encode()
        self._start(200, {"Content-Type": "text/plain", "Content-Length": str(len(content))})
        self.wfile.write(content)
    fake._Handler._start = lambda self, status, headers, marked=True: start(self, status, headers, marked=False)
    fake._Handler.do_GET = do_get
    port = int(arguments[arguments.index("--port") + 1])
    fake.FakeServer((arguments[0], *lora), respond, port).serve_forever()


if __name__ == "__main__":
    main()
