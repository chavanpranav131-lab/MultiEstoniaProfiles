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
endpoints. The SQLite database is created as `backend/visa_bot.db`.

Open `http://127.0.0.1:8000`. The dashboard supports creating, editing, starting,
stopping, and deleting profiles. Running profiles must be stopped before deletion.
Applicant data and workflow controls are not protected by an in-app login; keep
the dashboard on a trusted private network. Do not expose it directly to the
public internet. If remote access is needed, place it behind an authenticated
proxy and restrict network access.

The GitHub Actions runner also needs a `BACKEND_URL` it can reach, plus an
`API_SECRET` matching the backend. Configure these as repository secrets along
with `TG_TOKEN`, `TG_CHAT_ID`, `TWOCAPTCHA_API_KEY`, and `AUTOFILL` as required.
`BACKEND_URL` cannot be `localhost` for a GitHub-hosted runner. Dispatch a
workflow from the dashboard to monitor an individual profile.

For a Render deployment, set `GH_PAT` (or `GH_TOKEN`), `GH_OWNER`, and `GH_REPO`
in the web service's Environment settings. The token must have Actions read/write
access to that repository. `GH_WORKFLOW_FILE` and `GH_REF` are optional; they
default to `check.yml` and `main`. Redeploy after changing environment settings.

Runs are serialized per profile and can run concurrently across different
profiles. Each runner checks the backend at startup and about once per minute;
stopping a profile also prevents the self-chained run from continuing. Screenshots
are sent through Telegram and are not uploaded as GitHub Actions artifacts.
The dashboard's **Rehearse** action fills the appointment form and captures
screenshots, but stops before the final CAPTCHA and never submits a booking.
The rehearsal marks the profile STOPPED when it finishes.

The dashboard links each profile to a detail page with copyable applicant data
and a timestamped activity timeline. Activity notifications are stored with the
profile and removed when that profile is deleted. The dashboard polls for new
alerts; desktop notifications and sound are opt-in from the notification menu.
Runner screenshots are stored under `backend/uploads/<profile_id>/`, with
metadata in the `profile_screenshots` database table, and displayed on the
profile detail page. Uploads require the runner's `API_SECRET`; the `/uploads`
image URLs themselves are not authenticated, so keep them behind the same
trusted private network or authenticated proxy as the dashboard. Add a persistent
disk mounted at `backend/uploads` when deploying on a host with ephemeral storage.
