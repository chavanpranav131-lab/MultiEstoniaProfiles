# MultiEstoniaProfiles

## Backend and dashboard

The FastAPI backend serves the profile dashboard at `/` and its API under `/api`.
For local development, the example config uses SQLite so no separate database
server is needed. From the repository root, run:

```powershell
cd backend
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
notepad .env
uvicorn main:app --host 127.0.0.1 --port 8000 --reload
```

Replace the example `API_SECRET` with a strong random value before using runner
endpoints. Set `DASHBOARD_USERNAME`, then from `backend/` run
`python dashboard_auth.py` and paste its output into `DASHBOARD_PASSWORD_HASH`.
Use a unique password of at least 12 characters. The SQLite database is created
as `backend/visa_bot.db`.

Open `http://127.0.0.1:8000`. The dashboard supports creating, editing, starting,
stopping, and deleting profiles. Sign in with the configured single administrator
account. Sessions are stored server-side, expire after 12 hours, and use an
HttpOnly, SameSite=Strict cookie. Production HTTPS is required so the cookie is
marked Secure. Keep `API_SECRET` separate from the dashboard password hash.
Running profiles must be stopped before deletion.

The GitHub Actions runner also needs a `BACKEND_URL` it can reach, plus an
`API_SECRET` matching the backend. Configure these as repository secrets along
with `TG_TOKEN`, `TG_CHAT_ID`, `TWOCAPTCHA_API_KEY`, and `AUTOFILL` as required.
`BACKEND_URL` cannot be `localhost` for a GitHub-hosted runner. Dispatch a
workflow from the dashboard to monitor an individual profile.

For a Render deployment, set `DASHBOARD_USERNAME`, `DASHBOARD_PASSWORD_HASH`,
`API_SECRET`, `GH_PAT` (or `GH_TOKEN`), `GH_OWNER`, and `GH_REPO` in the web
service's Environment settings. The GitHub token must have Actions read/write
access to that repository. `GH_WORKFLOW_FILE` and `GH_REF` are optional; they
default to `check.yml` and `main`. Set the same `API_SECRET` and a publicly
reachable HTTPS `BACKEND_URL` in the GitHub Actions repository secrets. Redeploy
after changing environment settings.

Runs are serialized per profile and can run concurrently across different
profiles. Each runner checks the backend at startup and about once per minute;
stopping a profile also prevents the self-chained run from continuing. Screenshots
are sent through Telegram and are not uploaded as GitHub Actions artifacts.

The dashboard links each profile to a detail page with copyable applicant data,
a booking-readiness checklist, run replay, and a timestamped activity timeline.
Run replay supports variable playback speed, event stepping, timeline seeking,
and CSV export. Individual screenshots can be removed from a profile, and
profile PDF reports include saved screenshots when their files are available.
Availability history includes timestamped observations with applicant, embassy,
available services, and run ID; filter by applicant, city, and local date/time
range, then load older records as needed. The live operations board refreshes
profile state every 10 seconds. Smart alerts can be filtered by event type and
quiet hours; browser desktop alerts and sound are opt-in. Availability checks
are recorded roughly once per minute while each runner is active and shown as a
daily history chart.
Runner screenshots are stored under `<UPLOAD_DIR>/<profile_id>/`, with
metadata in the `profile_screenshots` database table, and displayed on the
profile detail page. The screenshot upload endpoint uses the runner's
`API_SECRET`; viewing screenshot files also requires a signed-in dashboard
session. One-click profile reports download a private PDF with applicant,
run-replay, recent availability data, and saved screenshots. Locally,
`UPLOAD_DIR` defaults to `backend/uploads`. On Render, local files disappear
when an instance is replaced unless a persistent disk is mounted. Create/attach
a persistent disk to the web service (for example, mounted at `/var/data`) and
set the service environment variable `UPLOAD_DIR=/var/data/uploads`, then
redeploy. The directory is created automatically inside that mounted disk.
Existing image records whose files were already lost cannot be restored by a
redeploy; those screenshots must be captured/uploaded again after persistent
storage is configured.

The login protects dashboard APIs and private screenshots, but a production
deployment must still use HTTPS, keep credentials private, and restrict access
to the service. Do not commit `.env` or expose the development server publicly.
