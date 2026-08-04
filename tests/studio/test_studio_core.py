"""Unit tests for AtlasCloud Studio persistence and worker behavior."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tools.base_tool import ToolResult


STUDIO_DIR = Path(__file__).resolve().parents[2] / "atlascloud-studio"
if str(STUDIO_DIR) not in sys.path:
    sys.path.insert(0, str(STUDIO_DIR))

from studio_core import JobStore, StudioRunner, make_project_id, validate_project_id


def request_data(**overrides):
    data = {
        "title": "Neon Camera",
        "mode": "quick",
        "input_type": "text",
        "prompt": "A premium camera rotating under cinematic light",
        "model": "",
        "duration": 5,
        "aspect_ratio": "16:9",
        "resolution": "720p",
        "render_runtime": "remotion",
        "composition_mode": "templated",
    }
    data.update(overrides)
    return data


def test_project_ids_are_safe_and_readable() -> None:
    project_id = make_project_id("Neon Camera / Product Film")
    assert project_id.startswith("neon-camera-product-film-")
    assert validate_project_id(project_id) == project_id
    with pytest.raises(ValueError):
        validate_project_id("../escape")


def test_job_store_creates_backlot_visible_project(tmp_path: Path) -> None:
    store = JobStore(tmp_path)
    job = store.create(request_data())
    project_dir = tmp_path / job["project_id"]

    assert (project_dir / "project.json").is_file()
    assert (project_dir / "studio_job.json").is_file()
    assert (project_dir / "renders").is_dir()
    assert store.get(job["project_id"])["status"] == "queued"
    assert store.list()[0]["project_id"] == job["project_id"]


def test_quick_runner_writes_final_result(monkeypatch, tmp_path: Path) -> None:
    store = JobStore(tmp_path)
    job = store.create(request_data())

    class FakeAtlasCloudVideo:
        def execute(self, inputs):
            output_path = Path(inputs["output_path"])
            output_path.write_bytes(b"fake-video")
            return ToolResult(
                success=True,
                data={"output": str(output_path)},
                artifacts=[str(output_path)],
                model="test/video-model",
                cost_usd=0.12,
            )

    monkeypatch.setattr("studio_core.AtlasCloudVideo", FakeAtlasCloudVideo)
    runner = StudioRunner(store)
    runner._run_quick(job["project_id"])
    result = store.get(job["project_id"])
    runner.close()

    assert result["status"] == "completed"
    assert result["progress"] == 100
    assert Path(result["result_path"]).read_bytes() == b"fake-video"
    assert result["provider_model"] == "test/video-model"


def test_full_runner_fails_clearly_without_agent_command(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.delenv("OPENMONTAGE_AGENT_COMMAND", raising=False)
    store = JobStore(tmp_path)
    job = store.create(request_data(mode="full"))
    runner = StudioRunner(store)
    runner._run_full(job["project_id"])
    result = store.get(job["project_id"])
    runner.close()

    assert result["status"] == "failed"
    assert result["stage"] == "agent_unavailable"
    assert "OPENMONTAGE_AGENT_COMMAND" in result["error"]


def test_agent_prompt_locks_atlascloud_and_render_choices() -> None:
    prompt = StudioRunner._agent_prompt(
        {
            **request_data(mode="full"),
            "project_id": "studio-test-project",
            "source_path": None,
        }
    )
    assert "Preferred media provider: `atlascloud`" in prompt
    assert "Approved render runtime: `remotion`" in prompt
    assert "approval_policy" in prompt


def test_app_module_can_load() -> None:
    spec = importlib.util.spec_from_file_location("atlascloud_studio_app", STUDIO_DIR / "app.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.app.title == "AtlasCloud Studio"
    assert module.health()["ok"] is True


def test_studio_api_accepts_image_job(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("ATLASCLOUD_API_KEY", "apikey-test")
    spec = importlib.util.spec_from_file_location(
        "atlascloud_studio_api_test", STUDIO_DIR / "app.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.store = JobStore(tmp_path)

    submitted: list[str] = []

    class FakeRunner:
        def submit(self, project_id: str) -> None:
            submitted.append(project_id)

        def close(self) -> None:
            return None

    module.runner = FakeRunner()
    with TestClient(module.app) as client:
        response = client.post(
            "/api/jobs",
            data={
                "prompt": "Animate the product with a slow camera push",
                "title": "Product Reveal",
                "mode": "quick",
                "duration": "5",
                "aspect_ratio": "16:9",
                "resolution": "720p",
            },
            files={"media": ("source.png", b"png-data", "image/png")},
        )

    assert response.status_code == 202
    job = response.json()
    assert job["input_type"] == "image"
    assert submitted == [job["project_id"]]
    assert (tmp_path / job["project_id"] / "uploads" / "source.png").read_bytes() == b"png-data"
