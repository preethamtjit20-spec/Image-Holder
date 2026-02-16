# Image-Holder

A tiny Flask app to upload and serve images. This repository was empty — I scaffolded a minimal app so the workspace can be built, run and tested.

## Quick start (developer)

1. Create a virtual environment and install dependencies:

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

2. Run locally (development server):

```bash
make run
# then open http://localhost:5000
```

Note: the web UI supports selecting and uploading multiple images at once (use the file chooser's multiple-select).

New: client-side upload queue + drag-and-drop

- You can drag & drop images or click **Browse** to add files into an in-memory queue.
- Files show stacked previews with name/size and can be removed before uploading.
- Click **Upload all** to send the queued files (AJAX). The page reloads after successful upload.
3. Docker (production-like):

```bash
make docker-build
make docker-run
# then open http://localhost:8000
```

4. Run tests:

```bash
make test
```

## Deploy — low friction (recommended)

Option A — Render (minimal setup)

- Render is the easiest way to get an always‑on, shareable URL with very little configuration.
- Steps:
  1. Create a (free) Render account and connect your GitHub repo.
  2. Create a **Web Service** and point it to the `main` branch.
  3. Use the repository's `Dockerfile` (or Python environment). Set the start command to:
     `gunicorn app:app -b 0.0.0.0:8000`
  4. Set environment variables in Render's dashboard:
     - `PORT=8000`
     - `STORAGE_BACKEND=local` (default; no extra accounts needed)
  5. (Important) Enable **Persistent Disk** for the service (Settings → Persistent Disk) so `uploads/` survives restarts.

     - Optional: this repository includes a `render.yaml` blueprint that defines
       a `Persistent Disk` mounted to `/app/uploads`. You can import the
       blueprint in Render (Dashboard → Blueprints → Import) or create the
       disk via the dashboard; the blueprint is provided to make enabling the
       disk quick and repeatable.

- After that you'll have a public always‑on URL — consumers do not need to sign in.

Option B — Use S3 for durable storage (optional)

- Use S3 (or S3‑compatible) if you want durable, scalable storage independent of the host.
- Minimal steps:
  1. Create an S3 bucket.
  2. Create an IAM user with programmatic access and give it PutObject/GetObject permissions for the bucket.
  3. In your Render service set these environment variables:
     - `STORAGE_BACKEND=s3`
     - `S3_BUCKET=your-bucket-name`
     - `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_DEFAULT_REGION` (if applicable)
- The app will list images from S3 and serve them via presigned URLs (no extra proxy required).

## Environment variables

- `STORAGE_BACKEND` — `local` (default) or `s3`
- `S3_BUCKET` — required when `STORAGE_BACKEND=s3`
- `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_DEFAULT_REGION` — for S3
- `STAGING_MODE` — `disk` (default) or `memory`. When `memory`, staged files are kept in server RAM (ephemeral).
- `STAGING_MEMORY_LIMIT` — max bytes allowed in a session staging queue when `STAGING_MODE=memory` (default: `536870912` = 512 MiB)
- `DATABASE_URL` — optional. If set, the app will store image metadata to this database (SQLAlchemy). Example: `postgres://...` or `sqlite:///data.db`.
- `SECRET_KEY` — change this in production
- `PORT` — server port (default 5000 locally)

Notes:
- When `DATABASE_URL` is provided the app creates a simple `images` table (columns: `id`, `filename`, `url`, `uploaded_at`) and inserts a row for each committed upload.
- The gallery thumbnails now include an **Add** button so you can add existing uploaded images into your session staging queue (server‑side) and then commit them as a batch.
- For Render, add the managed Postgres service and set `DATABASE_URL` in your Web Service environment variables.

## CI / optional automated deploy

- Tests run automatically on push via `.github/workflows/ci.yml`.

### Automatic deploy to Render (optional, low friction)

I added a GitHub Actions workflow `.github/workflows/deploy-render.yml` that can trigger a Render deploy when you push to `main`. The workflow is safe — it does nothing unless you provide the two required repository secrets.

Required repository secrets (add at Settings → Secrets → Actions):

- `RENDER_API_KEY` — create from Render Dashboard → Account → API Keys.
- `RENDER_SERVICE_ID` — the service identifier for your Render Web Service (Dashboard → Service → Settings → Service ID).

How it works:
1. Push to `main`.
2. GitHub Actions runs tests (always).
3. If `RENDER_API_KEY` and `RENDER_SERVICE_ID` are set, the deploy workflow triggers a new deploy via the Render API.

Optional: get `RENDER_SERVICE_ID` with the API (example):

```bash
curl -H "Authorization: Bearer $RENDER_API_KEY" https://api.render.com/v1/services
```

The deploy workflow now triggers a Render deploy *and waits for it to complete*. The GitHub Action will fail if the Render deploy fails or if it times out (timeout configurable via the `RENDER_DEPLOY_TIMEOUT` secret — default 900s).

> The workflow will skip deploy when secrets are not configured, so it is safe to keep in the repo even if you don't use Render immediately.

## Files added

- `app.py` — Flask application (upload + listing) with optional S3 support
- `templates/index.html` — UI (auto-detects local vs S3)
- `requirements.txt`, `Makefile`, `Dockerfile`
- `tests/` — pytest tests
- `.github/workflows/ci.yml` (tests) and optional `deploy-render.yml`

> Note: `uploads/` is gitignored (runtime-only).
