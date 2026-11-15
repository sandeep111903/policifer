"""
serve_vllm.py

Modal service running vLLM server with Mistral-Small-3.2-24B-Instruct-2506.
Exposes an OpenAI-compatible /v1/chat/completions endpoint on port 8000.

Deployment:
  uv run modal deploy src/fin/llm/serve_vllm.py
"""

import modal

MODEL_NAME = "mistralai/Mistral-Small-3.2-24B-Instruct-2506"

image = (
    modal.Image.debian_slim(python_version="3.12")
    .pip_install(
        "vllm>=0.6.3",
        "huggingface_hub>=0.25.0",
        "xgrammar>=0.1.6",
    )
)

app = modal.App("fin-llm", image=image)

volume = modal.Volume.from_name("fin-models-volume", create_if_missing=True)

@app.function(
    image=image,
    gpu="A100-80GB",
    timeout=7200,
    scaledown_window=600,
    volumes={"/root/.cache/huggingface": volume},
    secrets=[modal.Secret.from_name("huggingface-secret")] if "huggingface-secret" in modal.Secret.__dict__ else [],
)
@modal.web_server(port=8000, startup_timeout=300)
def serve():
    import subprocess

    cmd = [
        "vllm",
        "serve",
        MODEL_NAME,
        "--host",
        "0.0.0.0",
        "--port",
        "8000",
        "--served-model-name",
        MODEL_NAME,
        "--guided-decoding-backend",
        "xgrammar",
        "--max-model-len",
        "32768",
        "--dtype",
        "bfloat16",
    ]
    print(f"Starting vLLM server: {' '.join(cmd)}")
    subprocess.Popen(cmd)
