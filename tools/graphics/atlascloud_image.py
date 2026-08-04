"""Atlas Cloud image generation provider for OpenMontage."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

from tools._atlascloud.client import AtlasCloudClient, AtlasCloudError
from tools.base_tool import (
    BaseTool,
    Determinism,
    ExecutionMode,
    ResourceProfile,
    RetryPolicy,
    ToolResult,
    ToolRuntime,
    ToolStability,
    ToolStatus,
    ToolTier,
)


class AtlasCloudImage(BaseTool):
    """Generate images through Atlas Cloud's unified model gateway."""

    name = "atlascloud_image"
    version = "0.1.0"
    tier = ToolTier.GENERATE
    capability = "image_generation"
    provider = "atlascloud"
    stability = ToolStability.EXPERIMENTAL
    execution_mode = ExecutionMode.SYNC
    determinism = Determinism.STOCHASTIC
    runtime = ToolRuntime.API

    dependencies = ["env:ATLASCLOUD_API_KEY"]
    install_instructions = (
        "Set ATLASCLOUD_API_KEY to a standard Atlas Cloud API key with media model access."
    )
    fallback_tools = ["openai_image", "grok_image", "flux_image", "dashscope_image"]
    agent_skills = ["flux-best-practices"]

    capabilities = ["generate_image", "text_to_image", "multi_model_gateway"]
    supports = {
        "multiple_models": True,
        "multiple_outputs": True,
        "aspect_ratio": True,
        "negative_prompt": True,
        "seed": True,
    }
    best_for = [
        "testing Atlas Cloud image model access with one API key",
        "switching between Seedream, Nano Banana, GPT Image, and other hosted models",
        "marketing stills and source frames for video generation",
    ]
    not_good_for = ["offline generation", "predictable cross-model pricing estimates"]

    input_schema = {
        "type": "object",
        "required": ["prompt"],
        "properties": {
            "prompt": {"type": "string"},
            "model": {
                "type": "string",
                "description": "Exact Atlas Cloud model ID.",
            },
            "model_name": {"type": "string", "description": "Alias for model."},
            "negative_prompt": {"type": "string"},
            "aspect_ratio": {"type": "string"},
            "size": {"type": "string"},
            "width": {"type": "integer"},
            "height": {"type": "integer"},
            "seed": {"type": "integer"},
            "n": {"type": "integer", "minimum": 1, "default": 1},
            "watermark": {"type": "boolean"},
            "extra_params": {
                "type": "object",
                "description": "Exact model-specific fields from the Atlas Cloud model schema.",
            },
            "estimated_cost_usd": {
                "type": "number",
                "minimum": 0,
                "description": "Optional model-specific estimate supplied by the production plan.",
            },
            "output_path": {"type": "string"},
            "poll_interval_seconds": {"type": "number", "minimum": 0.1, "default": 2},
            "timeout_seconds": {"type": "number", "minimum": 10, "default": 300},
        },
    }

    resource_profile = ResourceProfile(
        cpu_cores=1, ram_mb=512, vram_mb=0, disk_mb=200, network_required=True
    )
    retry_policy = RetryPolicy(max_retries=2, retryable_errors=["rate_limit", "timeout"])
    idempotency_key_fields = ["prompt", "model", "seed", "aspect_ratio", "size"]
    side_effects = ["writes image files to output_path", "calls Atlas Cloud media API"]
    user_visible_verification = ["Inspect generated images for prompt fidelity and artifacts"]

    DEFAULT_MODEL = "google/nano-banana-2/text-to-image"

    def get_status(self) -> ToolStatus:
        return (
            ToolStatus.AVAILABLE
            if os.environ.get("ATLASCLOUD_API_KEY")
            else ToolStatus.UNAVAILABLE
        )

    def estimate_cost(self, inputs: dict[str, Any]) -> float:
        return float(inputs.get("estimated_cost_usd", 0.0))

    def _build_payload(self, inputs: dict[str, Any]) -> dict[str, Any]:
        model = (
            inputs.get("model")
            or inputs.get("model_name")
            or os.environ.get("ATLASCLOUD_IMAGE_MODEL")
            or self.DEFAULT_MODEL
        )
        payload: dict[str, Any] = {"model": model, "prompt": inputs["prompt"]}
        for key in (
            "negative_prompt",
            "aspect_ratio",
            "size",
            "width",
            "height",
            "seed",
            "n",
            "watermark",
        ):
            if inputs.get(key) is not None:
                payload[key] = inputs[key]
        payload.update(inputs.get("extra_params") or {})
        return payload

    def execute(self, inputs: dict[str, Any]) -> ToolResult:
        if not os.environ.get("ATLASCLOUD_API_KEY"):
            return ToolResult(success=False, error=self.install_instructions)

        started = time.time()
        try:
            client = AtlasCloudClient()
            payload = self._build_payload(inputs)
            prediction_id = client.submit_image(payload)
            prediction = client.wait_for_prediction(
                prediction_id,
                poll_interval_seconds=float(inputs.get("poll_interval_seconds", 2)),
                timeout_seconds=float(inputs.get("timeout_seconds", 300)),
            )
            output_paths = self._output_paths(
                inputs.get("output_path", "atlascloud_image.png"), len(prediction.outputs)
            )
            downloaded = [
                client.download(url, path)
                for url, path in zip(prediction.outputs, output_paths)
            ]
        except (AtlasCloudError, ValueError, TypeError) as exc:
            return ToolResult(success=False, error=f"Atlas Cloud image generation failed: {exc}")

        return ToolResult(
            success=True,
            data={
                "provider": self.provider,
                "model": payload["model"],
                "prompt": inputs["prompt"],
                "prediction_id": prediction_id,
                "output": str(downloaded[0]),
                "output_path": str(downloaded[0]),
                "outputs": [str(path) for path in downloaded],
                "images_generated": len(downloaded),
                "cost_estimate_note": "Atlas Cloud pricing is model-dependent",
            },
            artifacts=[str(path) for path in downloaded],
            cost_usd=self.estimate_cost(inputs),
            duration_seconds=round(time.time() - started, 2),
            model=str(payload["model"]),
        )

    @staticmethod
    def _output_paths(base: str, count: int) -> list[Path]:
        path = Path(base)
        if count <= 1:
            return [path]
        return [path.with_name(f"{path.stem}_{index}{path.suffix}") for index in range(1, count + 1)]
