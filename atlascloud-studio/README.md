# AtlasCloud Studio

A single-user generation UI for OpenMontage. Quick mode calls Atlas Cloud
directly for provider testing. Full Production delegates a complete canonical
OpenMontage pipeline to a configured server-side AI agent. Both modes create a
project under `projects/`, so Backlot can observe the same output.

## Run in WSL

From the repository root:

```bash
source .venv-wsl/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env  # only if .env does not already exist
```

Set at least:

```dotenv
ATLASCLOUD_API_KEY=apikey-your-key
```

Then start Studio and Backlot together:

```bash
bash atlascloud-studio/server.sh start
bash atlascloud-studio/server.sh status
```

Open:

- Studio: <http://localhost:4760>
- Backlot: <http://localhost:4750>

Process controls:

```bash
bash atlascloud-studio/server.sh restart
bash atlascloud-studio/server.sh logs
bash atlascloud-studio/server.sh stop
```

## Modes

### Quick

- Text input -> AtlasCloud text-to-video
- Image upload -> AtlasCloud image-to-video
- Video upload -> AtlasCloud video-to-video (requires an exact model ID)
- Final file -> `projects/<id>/renders/final.mp4`

Quick is a provider playground. It intentionally does not claim to have run the
full OpenMontage editorial pipeline.

### Full Production

Full Production invokes an AI agent, which follows `AGENT_GUIDE.md`, a real
pipeline manifest, stage director skills, artifacts, checkpoints, reviews, and
composition. Configure the command in `.env`; the Studio sends the production
request on stdin and expands `{repo}` and `{project_id}` placeholders.

Example for a dedicated, isolated Linux demo account with Codex installed and
authenticated:

```dotenv
OPENMONTAGE_AGENT_COMMAND=codex exec -s danger-full-access -C {repo} -
```

The `danger-full-access` example is appropriate only for a dedicated demo
account or container. Use a stricter Codex sandbox when your provider/network
setup supports it. Do not expose this single-user Studio directly to the public
internet without authentication, rate limiting, and upload isolation.

## Optional configuration

```dotenv
ATLASCLOUD_VIDEO_MODEL=bytedance/seedance-2.0/text-to-video
ATLASCLOUD_IMAGE_TO_VIDEO_MODEL=bytedance/seedance-2.0-fast/image-to-video
ATLASCLOUD_VIDEO_TO_VIDEO_MODEL=
STUDIO_MAX_UPLOAD_MB=200
BACKLOT_PUBLIC_URL=http://localhost:4750
```

Process-manager settings are shell variables rather than `.env` application
settings. For example:

```bash
STUDIO_PORT=8760 bash atlascloud-studio/server.sh restart
```
