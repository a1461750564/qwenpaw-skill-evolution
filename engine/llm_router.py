# -*- coding: utf-8 -*-
"""LLM Router — unified API for all LLM calls in the evolution engine.

Reads agent.json active_model config and routes to the correct provider.
Supports:
- OpenAI-compatible APIs (most providers)
- DashScope (Alibaba Cloud / Qwen)
- Anthropic
- Local models (Ollama, vLLM)

All callers use this module:
- SemanticJudge._call_llm()
- TraceAnalyzer._call_llm_for_extraction()
- DatasetBuilder._call_llm_for_generation()
- EvolutionEngine.mutate()

Graceful degradation: when API key is missing or provider unavailable,
callers should catch the LLMUnavailable exception and fall back.
"""
from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


@dataclass
class LLMResponse:
    """Normalized LLM response."""
    text: str
    input_tokens: int = 0
    output_tokens: int = 0
    model: str = ""
    latency_ms: float = 0.0


class LLMUnavailable(Exception):
    """Raised when LLM cannot be called (missing key, network error, etc.)."""
    pass


# Provider → API config mapping
PROVIDER_CONFIGS = {
    # DashScope (Alibaba Cloud / Qwen)
    "dashscope": {
        "api_key_env": "DASHSCOPE_API_KEY",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model_prefix": "",
    },
    "aliyun-codingplan": {
        "api_key_env": "DASHSCOPE_API_KEY",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model_prefix": "",
    },
    # OpenAI
    "openai": {
        "api_key_env": "OPENAI_API_KEY",
        "base_url": "https://api.openai.com/v1",
        "model_prefix": "",
    },
    # Anthropic
    "anthropic": {
        "api_key_env": "ANTHROPIC_API_KEY",
        "base_url": "https://api.anthropic.com",
        "model_prefix": "",
    },
    # Ollama (local)
    "ollama": {
        "api_key_env": None,
        "base_url": "http://localhost:11434/v1",
        "model_prefix": "",
    },
    # vLLM (local)
    "vllm": {
        "api_key_env": None,
        "base_url": "http://localhost:8000/v1",
        "model_prefix": "",
    },
    # Zhipu (GLM)
    "zhipu": {
        "api_key_env": "ZHIPUAI_API_KEY",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "model_prefix": "",
    },
    "deepseek": {
        "api_key_env": "DEEPSEEK_API_KEY",
        "base_url": "https://api.deepseek.com/v1",
        "model_prefix": "",
    },
}


class LLMRouter:
    """Unified LLM router with provider auto-detection.

    Reads config from agent.json's active_model field.
    Uses OpenAI-compatible API format for all providers.
    """

    def __init__(
        self,
        workspace: Path | None = None,
        timeout: int = 30,
        max_retries: int = 2,
    ):
        """Initialize router.

        Args:
            workspace: Agent workspace path.
            timeout: HTTP request timeout in seconds.
            max_retries: Retry count on transient errors.
        """
        self.workspace = workspace
        self.timeout = timeout
        self.max_retries = max_retries
        self._config: dict | None = None
        self._client: Any = None

    # ---- Config loading ----

    def load_config(self) -> dict:
        """Load provider config from agent.json.

        Priority:
        1. SKILL_EVAL_LLM_PROVIDER env var
        2. agent.json active_model
        3. Default to dashscope

        Returns:
            Dict with provider_id, model, api_key, base_url.
        """
        if self._config is not None:
            return self._config

        # Env override
        env_provider = os.environ.get("SKILL_EVAL_LLM_PROVIDER")
        env_model = os.environ.get("SKILL_EVAL_LLM_MODEL")
        if env_provider:
            self._config = {
                "provider_id": env_provider,
                "model": env_model or "qwen-plus",
                "api_key": os.environ.get("SKILL_EVAL_LLM_API_KEY", ""),
            }
            return self._config

        # agent.json
        workspace = self._resolve_workspace()
        agent_json = workspace / "agent.json"

        if agent_json.exists():
            try:
                agent_config = json.loads(agent_json.read_text(encoding="utf-8"))
                active = agent_config.get("active_model", {})
                provider_id = active.get("provider_id", "")
                model = active.get("model", "")

                if provider_id and model:
                    # Resolve API key
                    provider_cfg = PROVIDER_CONFIGS.get(provider_id, {})
                    api_key_env = provider_cfg.get("api_key_env")
                    api_key = ""
                    if api_key_env:
                        api_key = os.environ.get(api_key_env, "")

                    self._config = {
                        "provider_id": provider_id,
                        "model": model,
                        "api_key": api_key,
                    }
                    return self._config
            except Exception as e:
                logger.warning(f"Failed to load agent.json LLM config: {e}")

        # Default fallback
        self._config = {
            "provider_id": "dashscope",
            "model": "qwen-plus",
            "api_key": os.environ.get("DASHSCOPE_API_KEY", ""),
        }
        return self._config

    # ---- Main call interface ----

    def call(
        self,
        prompt: str,
        system: str = "你是一个技能评估专家。",
        temperature: float = 0.3,
        max_tokens: int = 4096,
    ) -> LLMResponse:
        """Call the LLM with the given prompt.

        Args:
            prompt: User prompt.
            system: System prompt.
            temperature: Sampling temperature.
            max_tokens: Max response tokens.

        Returns:
            LLMResponse with text and token usage.

        Raises:
            LLMUnavailable: If the LLM cannot be called.
        """
        config = self.load_config()

        if not config.get("api_key"):
            raise LLMUnavailable(
                f"No API key found for provider {config['provider_id']}. "
                f"Set the appropriate env var or agent.json active_model."
            )

        # Build client
        client = self._get_client(config)

        # Build messages
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": prompt},
        ]

        # Call with retries
        last_error = None
        for attempt in range(self.max_retries + 1):
            try:
                return self._do_call(
                    client, config, messages, temperature, max_tokens,
                )
            except Exception as e:
                last_error = e
                if attempt < self.max_retries:
                    wait = 2 ** attempt
                    logger.warning(
                        f"LLM call failed (attempt {attempt + 1}), "
                        f"retrying in {wait}s: {e}"
                    )
                    time.sleep(wait)

        raise LLMUnavailable(f"LLM call failed after {self.max_retries + 1} retries: {last_error}")

    # ---- Internal methods ----

    def _resolve_workspace(self) -> Path:
        """Resolve workspace path."""
        if self.workspace:
            return self.workspace
        try:
            from lib.env_adapter import EnvAdapter
            return EnvAdapter.resolve_workspace()
        except Exception:
            # Fallback
            home = Path.home()
            return home / ".qwenpaw" / "workspaces" / "default"

    def _get_client(self, config: dict) -> Any:
        """Get or create API client."""
        if self._client is not None:
            return self._client

        try:
            from openai import OpenAI

            provider_cfg = PROVIDER_CONFIGS.get(config["provider_id"], {})
            base_url = provider_cfg.get("base_url", "")

            if not base_url:
                # Unknown provider — try OpenAI default
                base_url = "https://api.openai.com/v1"

            self._client = OpenAI(
                api_key=config["api_key"],
                base_url=base_url,
                timeout=self.timeout,
            )
            return self._client

        except ImportError:
            raise LLMUnavailable(
                "openai package not installed. "
                "Run: pip install openai>=1.0"
            )

    def _do_call(
        self,
        client: Any,
        config: dict,
        messages: list[dict],
        temperature: float,
        max_tokens: int,
    ) -> LLMResponse:
        """Execute the actual API call."""
        start = time.time()

        response = client.chat.completions.create(
            model=config["model"],
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        latency = (time.time() - start) * 1000

        text = ""
        input_tokens = 0
        output_tokens = 0

        if hasattr(response, "choices") and response.choices:
            text = response.choices[0].message.content or ""

        if hasattr(response, "usage") and response.usage:
            input_tokens = response.usage.prompt_tokens or 0
            output_tokens = response.usage.completion_tokens or 0

        return LLMResponse(
            text=text,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            model=config["model"],
            latency_ms=latency,
        )

    # ---- Convenience methods ----

    def is_available(self) -> bool:
        """Check if LLM is available (has API key and client)."""
        try:
            config = self.load_config()
            if not config.get("api_key"):
                return False
            self._get_client(config)
            return True
        except Exception:
            return False

    def get_model_info(self) -> dict:
        """Get current model info without making a call."""
        config = self.load_config()
        return {
            "provider_id": config.get("provider_id", ""),
            "model": config.get("model", ""),
            "has_api_key": bool(config.get("api_key")),
            "available": self.is_available(),
        }
