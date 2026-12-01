# MultiEstoniaProfiles

## Backend and dashboard

The FastAPI backend serves the profile dashboard at `/` and its API under `/api`.
For local development, create `backend/.env` from `backend/.env.example`, set
`DATABASE_URL` and a strong `API_SECRET`, then run:

```powershell
cd backend
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
uvicorn main:app --host 127.0.0.1 --port 8000 --reload
```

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

Runs are serialized per profile and can run concurrently across different
profiles. Each runner checks the backend at startup and about once per minute;
stopping a profile also prevents the self-chained run from continuing. Screenshots
are sent through Telegram and are not uploaded as GitHub Actions artifacts.
