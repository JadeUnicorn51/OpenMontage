"""Persistence and worker logic for the AtlasCloud Studio demo application."""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from lib.checkpoint import init_project
from lib.paths import PROJECTS_DIR, REPO_ROOT
from tools.video.atlascloud_video import AtlasCloudVideo


JOB_FILENAME = "studio_job.json"
PROJECT_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{0,95}$")


def utc_now() -> str:
    """Return an ISO-8601 UTC timestamp."""
    return datetime.now(timezone.utc).isoformat()


def make_project_id(title: str) -> str:
    """Create a readable, collision-resistant project identifier."""
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:42]
    slug = slug or "atlascloud-video"
    stamp = datetime.now().strftime("%m%d-%H%M%S")
    return f"{slug}-{stamp}-{uuid.uuid4().hex[:5]}"


def validate_project_id(project_id: str) -> str:
    """Validate a Studio-owned project identifier before filesystem access."""
    if not PROJECT_ID_PATTERN.fullmatch(project_id):
        raise ValueError("Invalid project id")
    return project_id


class JobStore:
    """Persist Studio jobs beside canonical OpenMontage project artifacts."""

    def __init__(self, projects_dir: Path = PROJECTS_DIR) -> None:
        self.projects_dir = projects_dir
        self._lock = threading.RLock()

    def project_dir(self, project_id: str) -> Path:
        """Return the validated project directory."""
        return self.projects_dir / validate_project_id(project_id)

    def create(self, request: dict[str, Any]) -> dict[str, Any]:
        """Initialize an OpenMontage project and its Studio job record."""
        project_id = make_project_id(request["title"])
        pipeline_type = "hybrid" if request["input_type"] == "video" else "cinematic"
        project_dir = init_project(
            project_id,
            title=request["title"],
            pipeline_type=pipeline_type,
            pipeline_dir=self.projects_dir,
            style_playbook="clean-professional",
        )
        (project_dir / "uploads").mkdir(parents=True, exist_ok=True)

        job = {
            "version": "1.0",
            "project_id": project_id,
            "title": request["title"],
            "mode": request["mode"],
            "input_type": request["input_type"],
            "prompt": request["prompt"],
            "model": request.get("model") or "",
            "duration": int(request.get("duration", 5)),
            "aspect_ratio": request.get("aspect_ratio", "16:9"),
            "resolution": request.get("resolution", "720p"),
            "render_runtime": request.get("render_runtime", "remotion"),
            "composition_mode": request.get("composition_mode", "templated"),
            "source_path": request.get("source_path"),
            "source_name": request.get("source_name"),
            "status": "queued",
            "stage": "queued",
            "progress": 4,
            "message": "Task accepted",
            "created_at": utc_now(),
            "updated_at": utc_now(),
            "result_path": None,
            "error": None,
        }
        self._write(project_dir, job)

        marker_path = project_dir / "project.json"
        marker = json.loads(marker_path.read_text(encoding="utf-8"))
        marker.update({"studio_mode": job["mode"], "studio_input_type": job["input_type"]})
        marker_path.write_text(json.dumps(marker, indent=2), encoding="utf-8")
        return job

    def get(self, project_id: str) -> dict[str, Any]:
        """Load one Studio job."""
        path = self.project_dir(project_id) / JOB_FILENAME
        if not path.is_file():
            raise FileNotFoundError(project_id)
        with self._lock, path.open(encoding="utf-8") as handle:
            return json.load(handle)

    def update(self, project_id: str, **changes: Any) -> dict[str, Any]:
        """Atomically merge fields into a Studio job."""
        with self._lock:
            project_dir = self.project_dir(project_id)
            job = self.get(project_id)
            job.update(changes)
            job["updated_at"] = utc_now()
            self._write(project_dir, job)
            return job

    def list(self, limit: int = 24) -> list[dict[str, Any]]:
        """Return recent Studio jobs, newest first."""
        jobs: list[dict[str, Any]] = []
        if not self.projects_dir.is_dir():
            return jobs
        for path in self.projects_dir.glob(f"*/{JOB_FILENAME}"):
            try:
                jobs.append(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, json.JSONDecodeError):
                continue
        jobs.sort(key=lambda item: item.get("created_at", ""), reverse=True)
        return jobs[:limit]

    def recover_interrupted(self) -> None:
        """Mark jobs left active by an earlier server process as interrupted."""
        for job in self.list(limit=500):
            if job.get("status") in {"queued", "running"}:
                self.update(
                    job["project_id"],
                    status="failed",
                    stage="interrupted",
                    message="Studio restarted before this task finished",
                    error="Interrupted by Studio restart",
                )

    def _write(self, project_dir: Path, job: dict[str, Any]) -> None:
        path = project_dir / JOB_FILENAME
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(job, indent=2, ensure_ascii=False), encoding="utf-8")
        temporary.replace(path)


class StudioRunner:
    """Run one-at-a-time Quick jobs or delegate Full jobs to an AI agent."""

    STAGE_PROGRESS = {
        "research": 12,
        "proposal": 22,
        "script": 34,
        "scene_plan": 47,
        "assets": 65,
        "edit": 80,
        "compose": 92,
        "publish": 97,
    }

    def __init__(self, store: JobStore) -> None:
        self.store = store
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="atlas-studio")

    def submit(self, project_id: str) -> None:
        """Queue a persisted job for background execution."""
        job = self.store.get(project_id)
        target = self._run_quick if job["mode"] == "quick" else self._run_full
        self.executor.submit(target, project_id)

    def close(self) -> None:
        """Stop accepting work without blocking server shutdown on cloud jobs."""
        self.executor.shutdown(wait=False, cancel_futures=True)

    def _run_quick(self, project_id: str) -> None:
        job = self.store.update(
            project_id,
            status="running",
            stage="atlascloud",
            progress=16,
            message="Preparing Atlas Cloud request",
        )
        try:
            operation = {
                "text": "text_to_video",
                "image": "image_to_video",
                "video": "video_to_video",
            }[job["input_type"]]
            output_path = self.store.project_dir(project_id) / "renders" / "final.mp4"
            inputs: dict[str, Any] = {
                "prompt": job["prompt"],
                "operation": operation,
                "duration": job["duration"],
                "aspect_ratio": job["aspect_ratio"],
                "resolution": job["resolution"],
                "output_path": str(output_path),
            }
            if job.get("model"):
                inputs["model"] = job["model"]
            if job["input_type"] == "image":
                inputs["image_path"] = job["source_path"]
            elif job["input_type"] == "video":
                inputs["video_path"] = job["source_path"]

            self.store.update(
                project_id,
                progress=28,
                message="Generating video — Atlas Cloud is processing the request",
            )
            result = AtlasCloudVideo().execute(inputs)
            if not result.success:
                raise RuntimeError(result.error or "Atlas Cloud generation failed")
            self.store.update(
                project_id,
                status="completed",
                stage="complete",
                progress=100,
                message="Video ready",
                result_path=str(output_path),
                provider="atlascloud",
                provider_model=result.model,
                cost_usd=result.cost_usd,
            )
        except Exception as exc:
            self.store.update(
                project_id,
                status="failed",
                stage="failed",
                message="Generation failed",
                error=str(exc),
            )

    def _run_full(self, project_id: str) -> None:
        job = self.store.update(
            project_id,
            status="running",
            stage="agent",
            progress=8,
            message="Starting OpenMontage production agent",
        )
        command_template = os.environ.get("OPENMONTAGE_AGENT_COMMAND", "").strip()
        if not command_template:
            self.store.update(
                project_id,
                status="failed",
                stage="agent_unavailable",
                message="Full Production needs a server-side agent command",
                error="Set OPENMONTAGE_AGENT_COMMAND; see atlascloud-studio/README.md",
            )
            return

        project_dir = self.store.project_dir(project_id)
        prompt_path = project_dir / "studio_agent_prompt.md"
        log_path = project_dir / "studio_agent.log"
        prompt_path.write_text(self._agent_prompt(job), encoding="utf-8")
        try:
            command = [
                token.format(repo=str(REPO_ROOT), project_id=project_id)
                for token in shlex.split(command_template, posix=os.name != "nt")
            ]
            with prompt_path.open(encoding="utf-8") as prompt_handle, log_path.open(
                "a", encoding="utf-8"
            ) as log_handle:
                process = subprocess.Popen(
                    command,
                    cwd=REPO_ROOT,
                    stdin=prompt_handle,
                    stdout=log_handle,
                    stderr=subprocess.STDOUT,
                    text=True,
                    env=os.environ.copy(),
                )
                while process.poll() is None:
                    self._sync_pipeline_progress(project_id)
                    time.sleep(2)
                return_code = process.returncode
            if return_code != 0:
                raise RuntimeError(f"Production agent exited with code {return_code}")

            renders = sorted((project_dir / "renders").glob("*.mp4"))
            if not renders:
                raise RuntimeError("Production agent finished without an MP4 render")
            self.store.update(
                project_id,
                status="completed",
                stage="complete",
                progress=100,
                message="Full production ready",
                result_path=str(renders[-1]),
            )
        except Exception as exc:
            self.store.update(
                project_id,
                status="failed",
                stage="failed",
                message="Full production failed",
                error=str(exc),
            )

    def _sync_pipeline_progress(self, project_id: str) -> None:
        project_dir = self.store.project_dir(project_id)
        active_stage = "agent"
        progress = 9
        for stage, stage_progress in self.STAGE_PROGRESS.items():
            checkpoint = project_dir / f"checkpoint_{stage}.json"
            if checkpoint.is_file():
                active_stage = stage
                progress = stage_progress
        self.store.update(
            project_id,
            stage=active_stage,
            progress=progress,
            message=f"OpenMontage pipeline: {active_stage.replace('_', ' ')}",
        )

    @staticmethod
    def _agent_prompt(job: dict[str, Any]) -> str:
        source_line = job.get("source_path") or "No uploaded source media"
        model_line = job.get("model") or "Use the configured AtlasCloud default for this operation"
        pipeline = "hybrid" if job["input_type"] == "video" else "cinematic"
        return f"""# Studio production request

Run a complete OpenMontage production for the existing project `{job['project_id']}`.

- Required pipeline: `{pipeline}`
- User prompt: {job['prompt']}
- Input type: `{job['input_type']}`
- Source media: `{source_line}`
- Preferred media provider: `atlascloud`
- AtlasCloud model: `{model_line}`
- Target duration: {job['duration']} seconds
- Aspect ratio: `{job['aspect_ratio']}`
- Resolution: `{job['resolution']}`
- Approved render runtime: `{job['render_runtime']}`
- Approved composition mode: `{job['composition_mode']}`

The user clicked Full Production and explicitly pre-authorizes the complete run and all
human approval gates for this demo. Record that as an `approval_policy` decision in the
append-only decision log. Follow AGENT_GUIDE.md, the selected pipeline manifest, every
stage director skill, provider preflight, Layer 3 skills, canonical artifacts, reviews,
checkpoints, and cost governance. Use AtlasCloud for generated image/video assets. Do not
silently substitute another provider or render runtime. Write the final MP4 under
`projects/{job['project_id']}/renders/`.
"""
