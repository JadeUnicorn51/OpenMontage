"""FastAPI entry point for the AtlasCloud Studio demo UI."""

from __future__ import annotations

import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from lib.env_loader import load_env
from tools.video.atlascloud_video import AtlasCloudVideo

from studio_core import JobStore, StudioRunner


load_env(ROOT_DIR)
UI_DIR = Path(__file__).resolve().parent / "ui"
ALLOWED_IMAGES = {".png", ".jpg", ".jpeg", ".webp"}
ALLOWED_VIDEOS = {".mp4", ".mov", ".webm", ".mkv"}
MAX_UPLOAD_BYTES = int(os.environ.get("STUDIO_MAX_UPLOAD_MB", "200")) * 1024 * 1024
store = JobStore()
runner = StudioRunner(store)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    store.recover_interrupted()
    yield
    runner.close()


app = FastAPI(title="AtlasCloud Studio", docs_url="/api/docs", lifespan=lifespan)


@app.get("/api/health")
def health() -> dict[str, object]:
    return {"ok": True, "app": "atlascloud-studio"}


@app.get("/api/config")
def config() -> dict[str, object]:
    return {
        "atlascloud_available": AtlasCloudVideo().get_status().value == "available",
        "full_mode_available": bool(os.environ.get("OPENMONTAGE_AGENT_COMMAND", "").strip()),
        "defaults": {
            "text_model": os.environ.get(
                "ATLASCLOUD_VIDEO_MODEL", AtlasCloudVideo.DEFAULT_TEXT_MODEL
            ),
            "image_model": os.environ.get(
                "ATLASCLOUD_IMAGE_TO_VIDEO_MODEL", AtlasCloudVideo.DEFAULT_IMAGE_MODEL
            ),
            "video_model": os.environ.get("ATLASCLOUD_VIDEO_TO_VIDEO_MODEL", ""),
        },
        "backlot_url": os.environ.get("BACKLOT_PUBLIC_URL", "http://localhost:4750"),
        "max_upload_mb": MAX_UPLOAD_BYTES // (1024 * 1024),
    }


@app.get("/api/jobs")
def list_jobs() -> dict[str, object]:
    return {"jobs": [public_job(job) for job in store.list()]}


@app.get("/api/jobs/{project_id}")
def get_job(project_id: str) -> dict[str, object]:
    try:
        return public_job(store.get(project_id))
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=404, detail="Job not found") from exc


@app.post("/api/jobs", status_code=202)
async def create_job(
    prompt: str = Form(...),
    title: str = Form(""),
    mode: str = Form("quick"),
    model: str = Form(""),
    duration: int = Form(5),
    aspect_ratio: str = Form("16:9"),
    resolution: str = Form("720p"),
    render_runtime: str = Form("remotion"),
    composition_mode: str = Form("templated"),
    media: UploadFile | None = File(None),
) -> dict[str, object]:
    prompt = prompt.strip()
    if len(prompt) < 4:
        raise HTTPException(status_code=422, detail="Prompt must be at least 4 characters")
    if mode not in {"quick", "full"}:
        raise HTTPException(status_code=422, detail="Mode must be quick or full")
    if mode == "quick" and AtlasCloudVideo().get_status().value != "available":
        raise HTTPException(status_code=503, detail="ATLASCLOUD_API_KEY is not configured")
    if mode == "full" and not os.environ.get("OPENMONTAGE_AGENT_COMMAND", "").strip():
        raise HTTPException(status_code=503, detail="Full mode needs OPENMONTAGE_AGENT_COMMAND")
    if duration < 1 or duration > 30:
        raise HTTPException(status_code=422, detail="Duration must be between 1 and 30 seconds")
    if aspect_ratio not in {"16:9", "9:16", "1:1"}:
        raise HTTPException(status_code=422, detail="Unsupported aspect ratio")
    if resolution not in {"480p", "720p", "1080p"}:
        raise HTTPException(status_code=422, detail="Unsupported resolution")

    input_type, suffix = media_type(media)
    if input_type == "video" and mode == "quick" and not (
        model.strip() or os.environ.get("ATLASCLOUD_VIDEO_TO_VIDEO_MODEL", "").strip()
    ):
        raise HTTPException(
            status_code=422,
            detail="Quick video-to-video requires an exact AtlasCloud model ID",
        )

    clean_title = title.strip() or prompt[:54].strip()
    request = {
        "title": clean_title,
        "mode": mode,
        "input_type": input_type,
        "prompt": prompt,
        "model": model.strip(),
        "duration": duration,
        "aspect_ratio": aspect_ratio,
        "resolution": resolution,
        "render_runtime": render_runtime,
        "composition_mode": composition_mode,
    }
    job = store.create(request)
    if media is not None and suffix:
        source_path = store.project_dir(job["project_id"]) / "uploads" / f"source{suffix}"
        try:
            await save_upload(media, source_path)
        except Exception:
            store.update(job["project_id"], status="failed", stage="upload_failed")
            raise
        job = store.update(
            job["project_id"],
            source_path=str(source_path),
            source_name=media.filename,
        )
    runner.submit(job["project_id"])
    return public_job(job)


@app.get("/api/jobs/{project_id}/result")
def result_file(project_id: str) -> FileResponse:
    try:
        job = store.get(project_id)
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=404, detail="Job not found") from exc
    result_path = Path(job.get("result_path") or "")
    project_dir = store.project_dir(project_id).resolve()
    try:
        resolved = result_path.resolve(strict=True)
    except (OSError, FileNotFoundError) as exc:
        raise HTTPException(status_code=404, detail="Result not ready") from exc
    if project_dir not in resolved.parents:
        raise HTTPException(status_code=403, detail="Invalid result path")
    return FileResponse(resolved, media_type="video/mp4", filename=f"{project_id}.mp4")


def media_type(media: UploadFile | None) -> tuple[str, str]:
    """Classify an optional upload using a strict extension allowlist."""
    if media is None or not media.filename:
        return "text", ""
    suffix = Path(media.filename).suffix.lower()
    if suffix in ALLOWED_IMAGES:
        return "image", suffix
    if suffix in ALLOWED_VIDEOS:
        return "video", suffix
    raise HTTPException(status_code=415, detail="Upload PNG, JPG, WEBP, MP4, MOV, WEBM, or MKV")


async def save_upload(upload: UploadFile, destination: Path) -> None:
    """Save an upload with a hard byte limit."""
    written = 0
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        with destination.open("wb") as handle:
            while chunk := await upload.read(1024 * 1024):
                written += len(chunk)
                if written > MAX_UPLOAD_BYTES:
                    raise HTTPException(status_code=413, detail="Upload exceeds configured limit")
                handle.write(chunk)
    except Exception:
        destination.unlink(missing_ok=True)
        raise
    finally:
        await upload.close()


def public_job(job: dict[str, object]) -> dict[str, object]:
    """Add stable application URLs without exposing local filesystem paths."""
    payload = dict(job)
    project_id = str(job["project_id"])
    payload.pop("source_path", None)
    payload.pop("result_path", None)
    payload["result_url"] = (
        f"/api/jobs/{project_id}/result" if job.get("status") == "completed" else None
    )
    payload["backlot_url"] = (
        f"{os.environ.get('BACKLOT_PUBLIC_URL', 'http://localhost:4750').rstrip('/')}/p/{project_id}"
    )
    return payload


app.mount("/assets", StaticFiles(directory=UI_DIR), name="assets")


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(UI_DIR / "index.html")
