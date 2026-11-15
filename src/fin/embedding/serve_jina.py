"""
serve_jina.py

Modal service providing self-hosted Jina Embeddings v3 (Jina AI, Berlin, Germany).
Model: jinaai/jina-embeddings-v3
Dimensions: 1024
Context window: 8192 tokens

Deployment:
  uv run modal deploy src/fin/embedding/serve_jina.py
"""

import modal

MODEL_NAME = "jinaai/jina-embeddings-v3"

image = (
    modal.Image.debian_slim(python_version="3.12")
    .pip_install(
        "torch>=2.2.0",
        "transformers==4.45.2",
        "einops>=0.7.0",
        "sentencepiece>=0.2.0",
        "fastapi[standard]>=0.110.0",
    )
)

app = modal.App("fin-embedder", image=image)

# Cache weights in volume to avoid downloading on every cold start
volume = modal.Volume.from_name("fin-models-volume", create_if_missing=True)

@app.cls(
    gpu=["T4", "A10G", "L4"],
    timeout=300,
    scaledown_window=600,
    secrets=[modal.Secret.from_name("huggingface-secret")],
    volumes={"/root/.cache/huggingface": volume},
)
class JinaEmbeddingService:
    @modal.enter()
    def setup(self):
        import torch
        from transformers import AutoModel

        print(f"Loading {MODEL_NAME} on GPU...")
        self.device = "cuda" if torch.cuda.is_available() else "cpu"
        dtype = torch.float32
        if self.device == "cuda":
            dtype = torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16
        self.model = AutoModel.from_pretrained(
            MODEL_NAME,
            trust_remote_code=True,
            torch_dtype=dtype,
        ).to(self.device)
        self.model.eval()
        print(f"JinaEmbedder ready on {self.device}.")

    @modal.method()
    def embed(self, texts: list[str], task_adapter: str = "retrieval.passage") -> list[list[float]]:
        """
        Embeds a list of texts using Jina v3 with task adapter.
        Supported adapters:
          - 'retrieval.passage' (for document chunks)
          - 'retrieval.query' (for search queries)
          - 'text-matching'
          - 'classification'
        """
        if not texts:
            return []

        import torch
        with torch.no_grad():
            embeddings = self.model.encode(
                texts,
                task=task_adapter,
                max_length=8192,
                normalize_embeddings=True,
            )
            # embeddings is numpy array or torch tensor
            if hasattr(embeddings, "tolist"):
                return embeddings.tolist()
            return [list(map(float, vec)) for vec in embeddings]


# Optional FastAPI wrapper for HTTP clients
from fastapi import FastAPI, Query
from pydantic import BaseModel

web_app = FastAPI(title="Fin Jina Embedding API", version="1.0.0")

class EmbedRequest(BaseModel):
    texts: list[str]
    task: str = "retrieval.passage"

@web_app.post("/embed")
def embed_http(req: EmbedRequest):
    svc = JinaEmbeddingService()
    vectors = svc.embed.remote(req.texts, req.task)
    return {"vectors": vectors, "dims": len(vectors[0]) if vectors else 0}

@web_app.get("/health")
def health():
    return {"status": "ok", "model": MODEL_NAME}

@app.function()
@modal.asgi_app()
def fastapi_app():
    return web_app
