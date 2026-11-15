import logging
import os
from pathlib import Path
from typing import Optional
import yaml
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)

CONFIG_PATH = Path("config/fin/embedding.yaml")

class EmbeddingGateway:
    def __init__(self, config_path: Path = CONFIG_PATH):
        self.config_path = config_path
        self._load_config()

    def _load_config(self):
        with open(self.config_path, "r", encoding="utf-8") as f:
            self.config = yaml.safe_load(f)

    def embed(self, texts: list[str], task: str = "embed_passage") -> list[list[float]]:
        """
        Generates vector embeddings for a list of texts using the active configured provider.
        task can be: 'embed_passage' (for document chunks) or 'embed_query' (for search queries).
        """
        if not texts:
            return []

        active_provider = self.config.get("active_provider", "modal_jina")
        provider_cfg = self.config["providers"].get(active_provider)
        if not provider_cfg:
            raise ValueError(f"Active provider '{active_provider}' not found in {self.config_path}")

        expected_dims = provider_cfg.get("dims", 1024)

        if active_provider == "modal_jina":
            vectors = self._embed_modal_jina(texts, task, provider_cfg)
        elif active_provider == "openai":
            vectors = self._embed_openai(texts, provider_cfg)
        else:
            raise NotImplementedError(f"Embedding provider '{active_provider}' is not implemented.")

        # Dimensionality validation
        for i, vec in enumerate(vectors):
            if len(vec) != expected_dims:
                raise ValueError(
                    f"Vector {i} dimension mismatch: expected {expected_dims}, got {len(vec)}"
                )

        return vectors

    def _embed_modal_jina(self, texts: list[str], task: str, cfg: dict) -> list[list[float]]:
        import concurrent.futures
        import modal

        app_name = cfg.get("app_name", "fin-embedder")
        task_cfg = self.config["tasks"].get(task, {})
        task_adapter = task_cfg.get("task_adapter", "retrieval.passage")
        timeout_seconds = cfg.get("timeout_seconds", 120)

        try:
            EmbedderService = modal.Cls.from_name(app_name, "JinaEmbeddingService")
            service = EmbedderService()
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(service.embed.remote, texts, task_adapter=task_adapter)
                return future.result(timeout=timeout_seconds)
        except Exception as e:
            logger.error(f"Failed to call modal_jina service '{app_name}': {e}")
            raise

    def _embed_openai(self, texts: list[str], cfg: dict) -> list[list[float]]:
        from openai import OpenAI

        client = OpenAI(api_key=os.environ.get("OPENAI_API_KEY"))
        model = cfg.get("model", "text-embedding-3-small")
        dims = cfg.get("dims", 1536)

        resp = client.embeddings.create(
            model=model,
            input=texts,
            dimensions=dims,
        )
        return [item.embedding for item in resp.data]
