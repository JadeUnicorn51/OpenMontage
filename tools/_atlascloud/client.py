"""Small synchronous client for Atlas Cloud's asynchronous media API."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class AtlasCloudError(RuntimeError):
    """Raised when Atlas Cloud rejects or fails a media generation request."""


@dataclass(frozen=True)
class AtlasCloudPrediction:
    """Terminal Atlas Cloud prediction returned by the polling endpoint."""

    prediction_id: str
    outputs: tuple[str, ...]
    raw: dict[str, Any]


class AtlasCloudClient:
    """Call Atlas Cloud image/video endpoints using ``ATLASCLOUD_API_KEY``."""

    DEFAULT_BASE_URL = "https://api.atlascloud.ai/api/v1"

    def __init__(self, api_key: str | None = None, base_url: str | None = None) -> None:
        self.api_key = api_key or os.environ.get("ATLASCLOUD_API_KEY", "")
        if not self.api_key:
            raise AtlasCloudError("ATLASCLOUD_API_KEY is not set")
        configured_base = base_url or os.environ.get("ATLASCLOUD_API_BASE_URL")
        self.base_url = (configured_base or self.DEFAULT_BASE_URL).rstrip("/")

    @property
    def headers(self) -> dict[str, str]:
        """Return authentication headers without exposing the API key elsewhere."""
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

    def submit_image(self, payload: dict[str, Any]) -> str:
        """Submit an asynchronous image generation request."""
        return self._submit("generateImage", payload)

    def submit_video(self, payload: dict[str, Any]) -> str:
        """Submit an asynchronous video generation request."""
        return self._submit("generateVideo", payload)

    def _submit(self, operation: str, payload: dict[str, Any]) -> str:
        import requests

        try:
            response = requests.post(
                f"{self.base_url}/model/{operation}",
                headers=self.headers,
                json=payload,
                timeout=60,
            )
            response.raise_for_status()
            body = response.json()
            prediction_id = (body.get("data") or {}).get("id")
            if not prediction_id:
                raise AtlasCloudError("Atlas Cloud response did not contain data.id")
            return str(prediction_id)
        except AtlasCloudError:
            raise
        except Exception as exc:
            raise AtlasCloudError(self.safe_error(exc)) from exc

    def upload_media(self, path: str | Path) -> str:
        """Upload a local media file and return its temporary Atlas Cloud URL."""
        import requests

        media_path = Path(path)
        if not media_path.is_file():
            raise AtlasCloudError(f"Input media does not exist: {media_path}")

        try:
            with media_path.open("rb") as media_file:
                response = requests.post(
                    f"{self.base_url}/model/uploadMedia",
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    files={"file": (media_path.name, media_file)},
                    timeout=120,
                )
            response.raise_for_status()
            body = response.json()
            data = body.get("data") or {}
            media_url = body.get("url") or data.get("url")
            if not media_url:
                raise AtlasCloudError("Atlas Cloud upload response did not contain a URL")
            return str(media_url)
        except AtlasCloudError:
            raise
        except Exception as exc:
            raise AtlasCloudError(self.safe_error(exc)) from exc

    def wait_for_prediction(
        self,
        prediction_id: str,
        *,
        poll_interval_seconds: float,
        timeout_seconds: float,
    ) -> AtlasCloudPrediction:
        """Poll until an Atlas Cloud image/video prediction reaches a terminal state."""
        import requests

        deadline = time.monotonic() + timeout_seconds
        last_status = "submitted"
        while time.monotonic() < deadline:
            try:
                response = requests.get(
                    f"{self.base_url}/model/prediction/{prediction_id}",
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    timeout=30,
                )
                response.raise_for_status()
                body = response.json()
            except Exception as exc:
                raise AtlasCloudError(self.safe_error(exc)) from exc

            data = body.get("data") or {}
            last_status = str(data.get("status") or "unknown").lower()
            if last_status in {"completed", "succeeded", "success"}:
                outputs = tuple(str(url) for url in (data.get("outputs") or []) if url)
                if not outputs:
                    raise AtlasCloudError("Atlas Cloud prediction completed without outputs")
                return AtlasCloudPrediction(prediction_id, outputs, data)
            if last_status in {"failed", "canceled", "cancelled", "expired"}:
                detail = data.get("error") or data.get("message") or last_status
                raise AtlasCloudError(f"Atlas Cloud prediction {last_status}: {detail}")
            time.sleep(poll_interval_seconds)

        raise AtlasCloudError(
            f"Atlas Cloud prediction timed out after {timeout_seconds:g}s "
            f"(last status: {last_status})"
        )

    def download(self, url: str, output_path: str | Path) -> Path:
        """Download one generated output to a durable local project path."""
        import requests

        path = Path(output_path)
        try:
            response = requests.get(url, timeout=300)
            response.raise_for_status()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(response.content)
            return path
        except Exception as exc:
            raise AtlasCloudError(self.safe_error(exc)) from exc

    def safe_error(self, exc: Exception) -> str:
        """Redact the configured credential from an exception message."""
        return str(exc).replace(self.api_key, "[redacted]")
