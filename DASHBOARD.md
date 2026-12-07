# AquaDome Operations Dashboard

One web app for the maritime-domain-awareness loop: **upload → detect → track → review → train → report**,
with live drone/camera feeds, and separate logins for your team, agency clients and data partners.

It runs in the same process as the existing pipeline API (`aquadome.api.main`) or standalone
(`aquadome-dashboard serve`). No build step, no CDN: the UI is plain ES modules served by the API, so it
also works on an air-gapped machine.

## Quick start

```bash
# lean install (no torch/paddle): dashboard + synthetic demo model
pip install -r requirements-dashboard.txt && pip install --no-deps -e .

export AQUADOME_BOOTSTRAP_ADMIN_PASSWORD='choose-a-12+-char-passphrase'   # or omit: one is generated and printed once
aquadome-dashboard serve            # http://127.0.0.1:8000  (sign in as "admin")
```

Real detection needs a model: `pip install rfdetr` (Apache-2.0; PyTorch, GPU strongly recommended). The
**COCO-pretrained RF-DETR** entries then become usable. They only map COCO `boat` to `Vessel` (everything else,
including people, is dropped), which makes them a *bootstrap*: pre-label footage, correct it in the review
tool, fine-tune on your waters (see [Training loop](#training-loop)).

Without `rfdetr` the app runs on a **synthetic demo model** (dev only). Its boxes are fake, flagged `DEMO`
everywhere, and are excluded from evidence reports and training. A banner says so on every page.

Docker: `docker compose -f docker/docker-compose.yml up dashboard` (set `AQUADOME_API_SECRET_KEY` and
`AQUADOME_BOOTSTRAP_ADMIN_PASSWORD`; put TLS in front of it, see [Deployment notes](#deployment-notes)).
`--profile live` adds a MediaMTX relay for drone video.

## What each page does

| Page | For | What it does |
|---|---|---|
| Overview / Workspace | everyone (scoped) | Task trend, input mix, status, latest records. Admin also sees user counts. |
| Detect | staff, partners | Drag in photos, videos or whole folders (e.g. a drone SD card). A `DJI_0001.SRT` next to `DJI_0001.MP4` is paired automatically. Files are hashed (SHA-256) on arrival. Per-upload model, thresholds, video stride, small-object tiling, tenant, hardware tier, pilot cert, device and capture time. |
| Records | everyone (scoped) | Search/filter, thumbnails, status, re-run with another model, delete. |
| Record viewer | everyone (scoped) | Frame-accurate viewer with class filters, confidence filter, track trails, playback, track table, exports (CSV/JSON/GeoJSON), printable evidence report, optional AI summary. |
| Review (in viewer) | staff | Verify a frame: fix classes, move/resize/delete boxes, draw missed ones, save. Saved frames are ground truth for training. |
| Live feeds | staff manage, clients view | RTSP / RTMP / HTTP-MJPEG-HLS streams, a local camera, or a looped uploaded video (simulated feed). Annotated live video, fps/latency, per-class counts, unique tracks, new-track log, snapshot-to-record. |
| Models | everyone view, admin manage | Catalog with license status, mAP (only from real validation), defaults, same-image multi-model comparison. |
| Training | staff | Build a leakage-safe COCO dataset from reviewed frames; fine-tune RF-DETR; watch loss/mAP; candidate model is registered for comparison. |
| Reports | everyone (scoped) | Detection summary by period/tenant, with provenance and limitations. Print to PDF. |
| Users / Audit log / System | admin | Accounts, role matrix, append-only audit trail, diagnostics, retention purge, legal hold. |
| Resources | everyone (role-filtered) | Links to the capture-pipeline guide, City-X.ai site draft, Esri/ArcGIS, DataHub; integration status (configured or not). Edit with `AQUADOME_RESOURCE_LINKS_JSON`. |

## Login modes

| Role | Intended for | Tenant scope | Can do |
|---|---|---|---|
| `admin` | You | all | everything: users, models, defaults, training, system, audit |
| `analyst` | Your staff | all | upload, detect, review, train, feeds, reports, AI summaries |
| `partner` | Drone pilots, FIU, data contributors | own tenant, **own records only** | upload, run detection, own reports |
| `client` | Marine Patrol, FWC, DERM | own tenant, read-only | view records, live feeds, reports |

The permission matrix lives in one place (`dashboard/core/security.py`, `ROLE_PERMISSIONS`) and is shown in the
admin Users page. Create accounts in the UI or with `aquadome-dashboard create-user`. New accounts get a temporary
password and must change it at first sign-in. Disabling a user or changing their role/tenant ends their sessions
immediately. Clients/partners need their own tenant slug (e.g. `miami-marine-patrol`).

## Training loop

1. **Review** frames in the record viewer (aim for 300+ frames across several flights before expecting much).
2. **Build dataset** (Training page): reviewed frames of non-demo, non-purged media are exported as COCO
   (`train/valid/test`, `_annotations.coco.json`). Splits are by **source video**, not frame, so near-duplicate
   adjacent frames cannot leak into validation. With fewer than 3 source media a chronological split is used and
   the dataset is flagged.
3. **Train** on a GPU machine: `pip install "rfdetr[train,loggers]"`. The run is a subprocess; progress is read from
   RF-DETR's `metrics.csv`. A *dry run* backend validates the export without training and reports no metrics.
4. **Promote**: the result registers as a `candidate` model with metrics from the validation split of *your* data
   (labelled as such). Compare it on the Models page; set it as default when it wins.

The SeaDronesSee numbers in the reference screenshots (e.g. 75.76% mAP50) are for that public dataset, not
AquaDome. This app never shows metrics it did not measure; untested models say "Not evaluated".

## Live feeds from a drone

Most drones/RC apps push RTMP, not RTSP. Use the bundled MediaMTX relay (`docker compose --profile live up`):
set the drone app's live-stream target to `rtmp://<server>:1935/live/drone1`, then add a feed
`rtsp://mediamtx:8554/live/drone1`. Processing runs at `AQUADOME_FEED_TARGET_FPS` (default 5). Streams are analyzed
live but **not recorded**; "Save snapshot" stores one frame as a reviewable record.

## Licensing posture (verified, with consequences)

| Item | License | Treatment |
|---|---|---|
| Ultralytics YOLOv8 / YOLO11 / YOLO26 | AGPL-3.0 | Listed, **blocked**, never loadable. (The reference screenshots use these.) |
| RF-DETR Nano / Small / Medium / Large | Apache-2.0 | Allowed. |
| RF-DETR XLarge / 2XLarge | Roboflow PML-1.0 | Listed, **blocked**. Note: `detection/rfdetr.py` (older code) mentions 2XL. |
| BoxMOT (`boxmot`) | **AGPL-3.0** | Not used by the dashboard. The older `tracking/tracker.py` imports it, and `pyproject.toml` labels it Apache-2.0. That label is wrong; replace it (e.g. the Apache-2.0 `trackers` package) before shipping the served core. |
| Dashboard tracker | own code (numpy + scipy) | ByteTrack-style, no camera-motion compensation. |
| SeaDronesSee dataset | unverified | Roboflow mirrors say CC BY 4.0; the original terms were not found. Confirm before any commercial use. |
| opencv-python-headless | Apache-2.0 | Wheels bundle a dynamically linked LGPL FFmpeg (binary note). |
| MediaMTX | MIT | Optional relay. |

The gate is enforced at use time (upload, feed, compare, default, training base), not just in the UI.

## Security model

* **Auth**: scrypt password hashes; HttpOnly SameSite=Lax session cookie (HS256 JWT) or `Authorization: Bearer`;
  login throttling (5 failures → 5 min lock); no default credentials; generic login errors; session revocation via
  token version. In production the app refuses to start without a 32+ character `AQUADOME_API_SECRET_KEY`.
* **CSRF**: cookie-authenticated unsafe requests must echo a token bound inside the JWT (`X-CSRF-Token`).
* **Tenancy**: every query is scoped by role; out-of-scope records return 404, not 403. The legacy `/flights`,
  `/entities`, `/reports` endpoints now require login and enforce tenant access (they previously trusted a
  client-supplied `tenant_id`).
* **Uploads**: type verified from magic bytes and by decoding; size limits; server-generated storage names;
  temp files removed on failure; served with `nosniff`.
* **XSS/headers**: UI built with DOM APIs (no `innerHTML` with data); strict CSP (`script-src 'self'`);
  HTML reports escape everything and carry their own locked-down CSP.
* **CJIS posture**: a tripwire rejects obvious CJI (SSN patterns, NCIC/FCIC, field names like `arrest`, `warrant`)
  in free-text fields. It is a safety net, not a control; the real boundary is architectural (flags and evidence
  packages go out, CJI never comes in).
* **Retention** (Fourth Amendment minimization): imagery is purged `AQUADOME_RETENTION_DAYS` (default 90) after
  upload unless on legal hold; detections and aggregate metrics stay. No person class exists in the ontology and
  the COCO bootstrap models drop people.
* **Sunshine Law**: model weights are never serialized to non-admins or included in reports/exports.
* **SSRF**: feed URLs are staff-only, scheme-checked, and link-local/metadata addresses are refused.
* **Audit**: sign-ins, uploads, reviews, exports, model/user/feed changes are recorded append-only.
* **AI summaries**: Claude receives only numbers and enumerations (no file names or notes), inside data tags, with no
  tools, and is instructed not to infer violations. If the API is unavailable a deterministic template is used.
  Set `ANTHROPIC_API_KEY`; model via `AQUADOME_REPORT_LLM_MODEL` (default `claude-opus-5-5`).

## Provenance caveats

* The SHA-256 of the media file and of the telemetry sidecar are stored and printed in the report.
* DJI `.SRT` wall-clock times are the drone's **local clock with no timezone**; they are stored verbatim and never
  shown as UTC. `captured_at` is a user-asserted, timezone-aware time.
* Where telemetry exists, detections carry the **drone's position** at that frame, not the object's ground
  position. GeoJSON exports say so.

## Deployment notes

* Put TLS in front (Caddy/nginx/ALB). Cookies are `Secure` in production, so plain-http login only works on localhost.
* Set the proxy's body limit above your largest video (the app also caps `AQUADOME_MAX_VIDEO_MB`, default 4096).
* Login throttling is per process and uses the connecting IP; behind a proxy, rate-limit at the proxy as well.
* SQLite is the default (`data/dashboard/dashboard.db`). For several users set
  `AQUADOME_DASHBOARD_DATABASE_URL=postgresql+psycopg://...` (install `psycopg`). Tables are created on startup;
  there are no migrations yet (add Alembic before you change the schema in production).
* Back up `AQUADOME_DATA_DIR` (database, media, datasets, weights).

## Configuration

All variables are prefixed `AQUADOME_` (see `dashboard/settings.py`): `ENVIRONMENT`, `DATA_DIR`, `API_SECRET_KEY`,
`BOOTSTRAP_ADMIN_USERNAME/PASSWORD`, `ACCESS_TOKEN_TTL_MINUTES`, `RETENTION_DAYS`, `MAX_IMAGE_MB`, `MAX_VIDEO_MB`,
`JOB_WORKERS`, `ALLOW_DEMO_DETECTOR`, `FEED_TARGET_FPS`, `FEED_MAX_ACTIVE`, `FEED_ALLOW_LOCAL_DEVICES`,
`REPORT_LLM_ENABLED`, `REPORT_LLM_MODEL`, `CORS_ORIGINS`, `RESOURCE_LINKS_JSON`, and integration keys
(`AGOL_CLIENT_ID/SECRET`, `CESIUM_API_KEY`, `DCLIMATE_API_KEY`, `SUSTAINACITIES_API_KEY`,
`MIAMIVERSE_WEBHOOK_URL`, `PINATA_JWT`).

## Code map

```
src/aquadome/dashboard/
  app.py            assembly, middleware, lifecycle        cli.py        serve / create-user / reset-password / purge / check
  settings.py       environment configuration              bootstrap.py  first admin, startup tasks
  core/             db, orm, security (auth/RBAC/scope), guards (CJIS, uploads), audit
  services/         registry (license gate), detectors, tracker, tiling, inference (jobs), feeds, storage,
                    telemetry, datasets, training, reports, narrative, resources, diagnostics
  routers/          auth, users, records, models, feeds, training, reports, admin
  training/runner.py  subprocess entry point for fine-tuning
  web/              index.html, css/app.css, js/ (ES modules; pages/ one file per screen)
tests/dashboard/    48+ tests: auth/CSRF/RBAC/tenancy, pipeline, tracking, exports, retention, review→dataset→dry run,
                    reports, narrative request shape, feeds (incl. WebSocket), legacy API
```

## What is and isn't verified

Verified in this repo: API behaviour and security rules (pytest), the full UI in headless Chromium (login, upload,
viewer, annotator, live feed over MJPEG/WebSocket, models, training form, reports, user creation, client login,
dark mode, 400px layout), lint, format and strict mypy for the dashboard.

**Not exercised here (no GPU, no model downloads):** real RF-DETR inference and a real training run. The adapter
and runner were written against RF-DETR 1.13's published source (class-id mapping via `prediction_labels`,
`from_checkpoint`, PyTorch-Lightning `metrics.csv`, `checkpoint_best_*.pth`), and the surrounding logic is tested
with fakes, but the first run on a GPU machine is the real test. Start with `aquadome-dashboard check`, then a
small image, then a dry-run training run.

Not built yet: statute verdicts (HB 481 dwell time, FWC at-risk, DERM) in the UI, which need cross-flight entity
resolution feeding the existing rule engines; camera-motion-compensated tracking (BoT-SORT); pixel-to-ground
projection; SSO/MFA; Alembic migrations; per-user API keys; ArcGIS/Cesium publish buttons (status only today).
