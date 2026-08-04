"""Contract tests for the Atlas Cloud image/video bridge."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from tools.base_tool import ToolStatus
from tools.graphics.atlascloud_image import AtlasCloudImage
from tools.video.atlascloud_video import AtlasCloudVideo


class _Response:
    def __init__(self, body: dict[str, Any] | None = None, content: bytes = b"") -> None:
        self._body = body or {}
        self.content = content

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        return self._body


def test_atlascloud_tools_follow_environment_status(monkeypatch) -> None:
    monkeypatch.delenv("ATLASCLOUD_API_KEY", raising=False)
    assert AtlasCloudImage().get_status() == ToolStatus.UNAVAILABLE
    assert AtlasCloudVideo().get_status() == ToolStatus.UNAVAILABLE

    monkeypatch.setenv("ATLASCLOUD_API_KEY", "apikey-test")
    assert AtlasCloudImage().get_status() == ToolStatus.AVAILABLE
    assert AtlasCloudVideo().get_status() == ToolStatus.AVAILABLE


def test_atlascloud_image_submits_polls_and_downloads(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("ATLASCLOUD_API_KEY", "apikey-test")
    submitted: dict[str, Any] = {}

    def fake_post(url: str, **kwargs: Any) -> _Response:
        submitted["url"] = url
        submitted["json"] = kwargs["json"]
        return _Response({"data": {"id": "image-prediction"}})

    def fake_get(url: str, **kwargs: Any) -> _Response:
        if "/prediction/" in url:
            return _Response(
                {
                    "data": {
                        "status": "completed",
                        "outputs": ["https://cdn.test/result.png"],
                    }
                }
            )
        return _Response(content=b"png-data")

    monkeypatch.setattr("requests.post", fake_post)
    monkeypatch.setattr("requests.get", fake_get)

    output = tmp_path / "generated.png"
    result = AtlasCloudImage().execute(
        {
            "prompt": "A luminous product pedestal",
            "model": "google/nano-banana-2/text-to-image",
            "output_path": str(output),
        }
    )

    assert result.success is True
    assert output.read_bytes() == b"png-data"
    assert submitted["url"].endswith("/model/generateImage")
    assert submitted["json"]["model"] == "google/nano-banana-2/text-to-image"
    assert result.data["prediction_id"] == "image-prediction"


def test_atlascloud_video_uploads_local_reference(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("ATLASCLOUD_API_KEY", "apikey-test")
    reference = tmp_path / "reference.png"
    reference.write_bytes(b"reference")
    submitted: dict[str, Any] = {}

    def fake_post(url: str, **kwargs: Any) -> _Response:
        if url.endswith("/model/uploadMedia"):
            assert "files" in kwargs
            return _Response({"data": {"url": "https://cdn.test/reference.png"}})
        submitted["json"] = kwargs["json"]
        return _Response({"data": {"id": "video-prediction"}})

    def fake_get(url: str, **kwargs: Any) -> _Response:
        if "/prediction/" in url:
            return _Response(
                {
                    "data": {
                        "status": "completed",
                        "outputs": ["https://cdn.test/result.mp4"],
                    }
                }
            )
        return _Response(content=b"video-data")

    monkeypatch.setattr("requests.post", fake_post)
    monkeypatch.setattr("requests.get", fake_get)

    output = tmp_path / "generated.mp4"
    result = AtlasCloudVideo().execute(
        {
            "prompt": "Slow cinematic push-in",
            "operation": "image_to_video",
            "image_path": str(reference),
            "duration": "5",
            "output_path": str(output),
        }
    )

    assert result.success is True
    assert output.read_bytes() == b"video-data"
    assert submitted["json"]["image_url"] == "https://cdn.test/reference.png"
    assert submitted["json"]["duration"] == 5
    assert submitted["json"]["model"] == AtlasCloudVideo.DEFAULT_IMAGE_MODEL
    assert result.data["prediction_id"] == "video-prediction"


def test_atlascloud_video_requires_reference_for_image_to_video(monkeypatch) -> None:
    monkeypatch.setenv("ATLASCLOUD_API_KEY", "apikey-test")
    result = AtlasCloudVideo().execute(
        {"prompt": "Animate this", "operation": "image_to_video"}
    )
    assert result.success is False
    assert "requires an image URL or local image path" in result.error


def test_atlascloud_video_to_video_requires_explicit_model(monkeypatch) -> None:
    monkeypatch.setenv("ATLASCLOUD_API_KEY", "apikey-test")
    monkeypatch.delenv("ATLASCLOUD_VIDEO_TO_VIDEO_MODEL", raising=False)
    result = AtlasCloudVideo().execute(
        {
            "prompt": "Restyle this clip",
            "operation": "video_to_video",
            "video_url": "https://cdn.test/source.mp4",
        }
    )
    assert result.success is False
    assert "video_to_video requires model" in result.error
