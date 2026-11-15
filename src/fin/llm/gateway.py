import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Optional
import jsonschema
import yaml
from openai import OpenAI
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)

CONFIG_PATH = Path("config/fin/llm.yaml")

class LLMGateway:
    def __init__(self, config_path: Path = CONFIG_PATH):
        self.config_path = config_path
        self._load_config()

    def _load_config(self):
        with open(self.config_path, "r", encoding="utf-8") as f:
            self.config = yaml.safe_load(f)

    def _get_client_for_provider(self, provider_name: str) -> tuple[OpenAI, dict]:
        provider_cfg = self.config["providers"].get(provider_name)
        if not provider_cfg:
            raise ValueError(f"Provider '{provider_name}' not defined in {self.config_path}")

        api_key_env = provider_cfg.get("api_key_env")
        api_key = os.environ.get(api_key_env, "dummy_key") if api_key_env else "dummy_key"
        base_url = provider_cfg.get("base_url")
        timeout = provider_cfg.get("timeout_s", 60)

        client = OpenAI(
            base_url=base_url,
            api_key=api_key,
            timeout=timeout,
        )
        return client, provider_cfg

    def complete_structured(
        self,
        task: str,
        messages: list[dict],
        schema: Optional[dict] = None,
        max_retries: int = 1,
    ) -> tuple[dict, str, dict]:
        """
        Executes structured generation using the configured model and task settings.
        Returns: (parsed_json_dict, raw_text_response, metadata)
        """
        task_cfg = self.config["tasks"].get(task)
        if not task_cfg:
            raise ValueError(f"Task '{task}' not defined in {self.config_path}")

        model_name_ref = task_cfg["model"]
        model_cfg = self.config["models"].get(model_name_ref)
        if not model_cfg:
            raise ValueError(f"Model reference '{model_name_ref}' not defined in {self.config_path}")

        provider_name = model_cfg["provider"]
        model_id = model_cfg["model"]
        temperature = task_cfg.get("temperature", 0.0)
        seed = task_cfg.get("seed", 42)
        max_tokens = task_cfg.get("max_tokens", 2000)

        client, _ = self._get_client_for_provider(provider_name)

        # Prepare request payload
        kwargs: dict[str, Any] = {
            "model": model_id,
            "messages": messages,
            "temperature": temperature,
            "seed": seed,
            "max_tokens": max_tokens,
        }

        if schema:
            def _make_strict(d):
                if not isinstance(d, dict):
                    return d
                out = dict(d)
                if out.get("type") == "object":
                    out["additionalProperties"] = False
                    if "properties" in out:
                        out["required"] = list(out["properties"].keys())
                        out["properties"] = {k: _make_strict(v) for k, v in out["properties"].items()}
                elif out.get("type") == "array" and "items" in out:
                    out["items"] = _make_strict(out["items"])
                return out

            strict_schema = _make_strict(schema)
            kwargs["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": f"{task}_schema",
                    "strict": True,
                    "schema": strict_schema,
                },
            }

        start_time = time.time()
        last_error = None
        current_messages = list(messages)

        for attempt in range(max_retries + 1):
            try:
                resp = client.chat.completions.create(**kwargs)
                raw_content = resp.choices[0].message.content or "{}"
                latency_ms = int((time.time() - start_time) * 1000)

                # Parse JSON
                parsed = json.loads(raw_content)

                # Validate against schema if provided
                if schema:
                    jsonschema.validate(instance=parsed, schema=schema)

                meta = {
                    "provider": provider_name,
                    "model": model_id,
                    "task": task,
                    "prompt_version": task_cfg.get("prompt_version"),
                    "latency_ms": latency_ms,
                    "tokens_used": resp.usage.total_tokens if resp.usage else None,
                    "attempt": attempt + 1,
                }
                return parsed, raw_content, meta

            except Exception as e:
                last_error = e
                logger.warning(f"Structured completion failed attempt {attempt + 1}: {e}")
                if attempt < max_retries:
                    # Append error hint for retry
                    current_messages.append({"role": "user", "content": f"Previous response failed validation: {e}. Please correct."})
                    kwargs["messages"] = current_messages

        raise RuntimeError(f"Task '{task}' failed after {max_retries + 1} attempts: {last_error}")
