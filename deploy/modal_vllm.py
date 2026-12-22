"""Serve an OpenAI-compatible vLLM endpoint on Modal, for use as an
agent backend in config.json (default_model / agents.*.base_url).

Setup (one-time):
    pip install modal
    modal token new

Deploy:
    modal deploy deploy/modal_vllm.py

After it deploys, Modal prints a URL like:
    https://<workspace>--xploit-evolve-llm-server.<region>.modal.direct
Point config.json at it, e.g.:
    "default_model": {
      "base_url": "https://<that-url>/v1",
      "model": "Qwen/Qwen2.5-Coder-7B-Instruct"
    }

Swap MODEL_NAME/GPU below for whatever you actually need to serve; the
default is a small code-capable model that fits on one L40S.
"""
import json
import subprocess

import modal

MODEL_NAME = "Qwen/Qwen2.5-Coder-7B-Instruct"
GPU = "L40S:1"
VLLM_PORT = 8000
MINUTES = 60  # seconds

vllm_image = (
    modal.Image.debian_slim(python_version="3.12")
    .pip_install("vllm==0.21.0")
)

hf_cache_vol = modal.Volume.from_name("xploit-evolve-hf-cache", create_if_missing=True)
vllm_cache_vol = modal.Volume.from_name("xploit-evolve-vllm-cache", create_if_missing=True)

app = modal.App("xploit-evolve-llm")


@app.server(
    image=vllm_image,
    gpu=GPU,
    scaledown_window=15 * MINUTES,
    startup_timeout=10 * MINUTES,
    volumes={
        "/root/.cache/huggingface": hf_cache_vol,
        "/root/.cache/vllm": vllm_cache_vol,
    },
    port=VLLM_PORT,
    target_concurrency=10,
    # ponytail: unauthenticated, no allowlist on the client side — fine for a
    # personal dev endpoint, add modal auth/IP checks before leaving it up
    # for others to hit.
    unauthenticated=True,
)
class Server:
    @modal.enter()
    def start(self):
        cmd = [
            "vllm", "serve", MODEL_NAME,
            "--served-model-name", MODEL_NAME,
            "--host", "0.0.0.0",
            "--port", str(VLLM_PORT),
            "--limit-mm-per-prompt", json.dumps({"image": 0, "video": 0, "audio": 0}),
        ]
        print(*cmd)
        self.process = subprocess.Popen(cmd)

    @modal.exit()
    def stop(self):
        self.process.terminate()
