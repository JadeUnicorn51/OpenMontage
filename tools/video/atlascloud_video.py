"""Atlas Cloud video generation provider for OpenMontage."""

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


class AtlasCloudVideo(BaseTool):
    """Generate text, image, or video-conditioned clips through Atlas Cloud."""

    name = "atlascloud_video"
    version = "0.1.0"
    tier = ToolTier.GENERATE
    capability = "video_generation"
    provider = "atlascloud"
    stability = ToolStability.EXPERIMENTAL
    execution_mode = ExecutionMode.SYNC
    determinism = Determinism.STOCHASTIC
    runtime = ToolRuntime.API

    dependencies = ["env:ATLASCLOUD_API_KEY"]
    install_instructions = (
        "Set ATLASCLOUD_API_KEY to a standard Atlas Cloud API key with media model access."
    )
    fallback_tools = ["grok_video", "seedance_video", "kling_video", "runway_video"]
    agent_skills = ["ai-video-gen", "seedance-2-0"]

    capabilities = [
        "text_to_video",
        "image_to_video",
        "video_to_video",
        "multi_model_gateway",
    ]
    supports = {
        "text_to_video": True,
        "image_to_video": True,
        "video_to_video": True,
        "reference_image": True,
        "native_audio": True,
        "multiple_models": True,
    }
    best_for = [
        "testing Atlas Cloud video model access with one API key",
        "switching between Seedance, Kling, Hailuo, Veo, and other hosted models",
        "short motion-led advertising demos",
    ]
    not_good_for = ["offline generation", "predictable cross-model pricing estimates"]

    input_schema = {
        "type": "object",
        "required": ["prompt"],
        "properties": {
            "prompt": {"type": "string"},
            "operation": {
                "type": "string",
                "enum": ["text_to_video", "image_to_video", "video_to_video"],
                "default": "text_to_video",
            },
            "model": {"type": "string", "description": "Exact Atlas Cloud model ID."},
            "model_name": {"type": "string", "description": "Alias for model."},
            "duration": {"type": ["integer", "string"]},
            "resolution": {"type": "string"},
            "aspect_ratio": {"type": "string"},
            "sound": {"type": ["boolean", "string"]},
            "image_url": {"type": "string"},
            "image_path": {"type": "string"},
            "reference_image_url": {"type": "string"},
            "reference_image_path": {"type": "string"},
            "video_url": {"type": "string"},
            "video_path": {"type": "string"},
            "reference_video_url": {"type": "string"},
            "reference_video_path": {"type": "string"},
            "extra_params": {
                "type": "object",
                "description": "Exact model-specific fields from the Atlas Cloud model schema.",
            },
            "estimated_cost_usd": {"type": "number", "minimum": 0},
            "output_path": {"type": "string"},
            "poll_interval_seconds": {"type": "number", "minimum": 0.1, "default": 5},
            "timeout_seconds": {"type": "number", "minimum": 30, "default": 900},
        },
    }

    resource_profile = ResourceProfile(
        cpu_cores=1, ram_mb=512, vram_mb=0, disk_mb=1000, network_required=True
    )
    retry_policy = RetryPolicy(max_retries=2, retryable_errors=["rate_limit", "timeout"])
    idempotency_key_fields = ["prompt", "operation", "model", "duration", "resolution"]
    side_effects = ["writes video file to output_path", "calls Atlas Cloud media API"]
    user_visible_verification = ["Watch generated clip for motion quality and prompt fidelity"]

    DEFAULT_TEXT_MODEL = "bytedance/seedance-2.0/text-to-video"
    DEFAULT_IMAGE_MODEL = "bytedance/seedance-2.0-fast/image-to-video"

    def get_status(self) -> ToolStatus:
        return (
            ToolStatus.AVAILABLE
            if os.environ.get("ATLASCLOUD_API_KEY")
            else ToolStatus.UNAVAILABLE
        )

    def estimate_cost(self, inputs: dict[str, Any]) -> float:
        return float(inputs.get("estimated_cost_usd", 0.0))

    def estimate_runtime(self, inputs: dict[str, Any]) -> float:
        return 180.0

    def _build_payload(self, inputs: dict[str, Any], client: AtlasCloudClient) -> dict[str, Any]:
        operation = inputs.get("operation", "text_to_video")
        if operation == "image_to_video":
            default_model = self.DEFAULT_IMAGE_MODEL
            model_env = "ATLASCLOUD_IMAGE_TO_VIDEO_MODEL"
        elif operation == "video_to_video":
            default_model = ""
            model_env = "ATLASCLOUD_VIDEO_TO_VIDEO_MODEL"
        else:
            default_model = self.DEFAULT_TEXT_MODEL
            model_env = "ATLASCLOUD_VIDEO_MODEL"
        model = (
            inputs.get("model")
            or inputs.get("model_name")
            or os.environ.get(model_env)
            or default_model
        )
        if not model:
            raise ValueError(
                "video_to_video requires model or ATLASCLOUD_VIDEO_TO_VIDEO_MODEL"
            )
        payload: dict[str, Any] = {"model": model, "prompt": inputs["prompt"]}
        for key in ("duration", "resolution", "aspect_ratio", "sound"):
            if inputs.get(key) is not None:
                value = inputs[key]
                if key == "duration" and isinstance(value, str) and value.isdigit():
                    value = int(value)
                payload[key] = value

        if operation == "image_to_video":
            image_url = inputs.get("image_url") or inputs.get("reference_image_url")
            image_path = inputs.get("image_path") or inputs.get("reference_image_path")
            if not image_url and image_path:
                image_url = client.upload_media(str(image_path))
            if not image_url:
                raise ValueError("image_to_video requires an image URL or local image path")
            payload["image_url"] = image_url
        elif operation == "video_to_video":
            video_url = inputs.get("video_url") or inputs.get("reference_video_url")
            video_path = inputs.get("video_path") or inputs.get("reference_video_path")
            if not video_url and video_path:
                video_url = client.upload_media(str(video_path))
            if not video_url:
                raise ValueError("video_to_video requires a video URL or local video path")
            payload["video_url"] = video_url

        payload.update(inputs.get("extra_params") or {})
        return payload

    def execute(self, inputs: dict[str, Any]) -> ToolResult:
        if not os.environ.get("ATLASCLOUD_API_KEY"):
            return ToolResult(success=False, error=self.install_instructions)

        started = time.time()
        try:
            client = AtlasCloudClient()
            payload = self._build_payload(inputs, client)
            prediction_id = client.submit_video(payload)
            prediction = client.wait_for_prediction(
                prediction_id,
                poll_interval_seconds=float(inputs.get("poll_interval_seconds", 5)),
                timeout_seconds=float(inputs.get("timeout_seconds", 900)),
            )
            output_path = client.download(
                prediction.outputs[0], Path(inputs.get("output_path", "atlascloud_video.mp4"))
            )
        except (AtlasCloudError, ValueError, TypeError) as exc:
            return ToolResult(success=False, error=f"Atlas Cloud video generation failed: {exc}")

        from tools.video._shared import probe_output

        return ToolResult(
            success=True,
            data={
                "provider": self.provider,
                "model": payload["model"],
                "prompt": inputs["prompt"],
                "operation": inputs.get("operation", "text_to_video"),
                "prediction_id": prediction_id,
                "output": str(output_path),
                "output_path": str(output_path),
                "format": output_path.suffix.lstrip(".") or "mp4",
                "cost_estimate_note": "Atlas Cloud pricing is model-dependent",
                **probe_output(output_path),
            },
            artifacts=[str(output_path)],
            cost_usd=self.estimate_cost(inputs),
            duration_seconds=round(time.time() - started, 2),
            model=str(payload["model"]),
        )
