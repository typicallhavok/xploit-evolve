"""Serve a GGUF model via llama.cpp's OpenAI-compatible llama-server on
Modal. Use this instead of modal_vllm.py for GGUF checkpoints / custom
architectures vLLM doesn't support (the default MODEL_REPO below is a
custom Qwen-based GGUF, not a stock vLLM-supported model).

Setup (one-time):
    pip install modal
    modal token new

Deploy:
    modal deploy deploy/modal_llama_server.py

After it deploys, Modal prints a URL like:
    https://<workspace>--xploit-evolve-llama-server.<region>.modal.direct
Point config.json at it, e.g.:
    "default_model": {
      "base_url": "https://<that-url>/v1",
      "model": "local-model"
    }
"""
import modal

MODEL_REPO = "JonathanColetti/Qwen3.8-27B-Uncensored-GGUF"
MODEL_FILE = "Qwen3.8-27B-Uncensored-Q8_0.gguf"  # ~29GB, fits A100 40GB with headroom
GPU = "A100-40GB"
VLLM_PORT = 8000  # kept name for parity with modal_vllm.py; this is llama-server's port
CTX_SIZE = 32768  # split across N_PARALLEL slots below (8192/slot) — this is a
# reasoning model that spends most of a call's budget on reasoning_content
# before ever emitting `content`; too small a per-slot ctx means every call
# gets truncated mid-thought and returns empty content. Raise further (VRAM
# has room) if 8192/slot still isn't enough for a given task's prompt.
N_PARALLEL = 4  # concurrent request slots, matches this project's bounded_gather fanout
MINUTES = 60  # seconds

llama_image = (
    modal.Image.from_registry("nvidia/cuda:12.4.0-devel-ubuntu22.04", add_python="3.11")
    .apt_install("git", "cmake", "build-essential", "curl")
    .run_commands(
        "git clone --depth 1 https://github.com/ggml-org/llama.cpp /llama.cpp",
        # Build-time containers have no real GPU/driver, only the CUDA
        # toolkit's libcuda.so stub (whose embedded SONAME is "libcuda.so.1").
        # ld only resolves that kind of transitive runtime dependency via
        # -rpath-link (an exact filename match, hence the symlink), not via
        # -L/LIBRARY_PATH — so bake it into CMake's linker flags up front.
        "STUB_DIR=$(dirname $(find /usr/local/cuda* -name libcuda.so 2>/dev/null | head -n1)) && "
        "ln -sf $STUB_DIR/libcuda.so $STUB_DIR/libcuda.so.1 && "
        "cmake -B /llama.cpp/build -S /llama.cpp -DGGML_CUDA=ON -DCMAKE_BUILD_TYPE=Release "
        "-DCMAKE_EXE_LINKER_FLAGS=-Wl,-rpath-link,$STUB_DIR "
        "-DCMAKE_SHARED_LINKER_FLAGS=-Wl,-rpath-link,$STUB_DIR",
        "cmake --build /llama.cpp/build --config Release -j --target llama-server",
    )
    .pip_install("huggingface_hub")
)

model_cache_vol = modal.Volume.from_name("xploit-evolve-gguf-cache", create_if_missing=True)
MODEL_DIR = "/root/.cache/gguf"

app = modal.App("xploit-evolve-llama-server")


@app.server(
    image=llama_image,
    gpu=GPU,
    scaledown_window=15 * MINUTES,
    startup_timeout=15 * MINUTES,  # first boot downloads a ~29GB gguf
    volumes={MODEL_DIR: model_cache_vol},
    port=VLLM_PORT,
    target_concurrency=N_PARALLEL,
    # ponytail: unauthenticated, no allowlist on the client side — fine for a
    # personal dev endpoint, don't leave it exposed like this for others.
    unauthenticated=True,
)
class Server:
    @modal.enter()
    def start(self):
        import subprocess
        from huggingface_hub import hf_hub_download

        model_path = hf_hub_download(
            repo_id=MODEL_REPO,
            filename=MODEL_FILE,
            local_dir=MODEL_DIR,
        )
        model_cache_vol.commit()

        cmd = [
            "/llama.cpp/build/bin/llama-server",
            "-m", model_path,
            "--host", "0.0.0.0",
            "--port", str(VLLM_PORT),
            "-ngl", "99",  # offload every layer to GPU
            "--ctx-size", str(CTX_SIZE),
            "--parallel", str(N_PARALLEL),
        ]
        print(*cmd)
        self.process = subprocess.Popen(cmd)

    @modal.exit()
    def stop(self):
        self.process.terminate()
