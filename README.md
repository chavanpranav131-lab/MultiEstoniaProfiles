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
after changing environment settings. For persistent screenshot storage, set
`CLOUDINARY_CLOUD_NAME`, `CLOUDINARY_API_KEY`, and `CLOUDINARY_API_SECRET` in
Render's Environment settings. Find these values in your Cloudinary console;
keep the API secret private and never commit it. The same variables can be
added to `backend/.env` for local development. Screenshot uploads return a
service error until all three variables are configured.

Open any profile and select **Live logs** to see its current GitHub Actions job
steps and recent runner output. The panel refreshes every four seconds while it
is open; the backend uses the configured GitHub token to retrieve completed-job
logs.

Runs are serialized per profile and coordinated by city and service. At startup,
all active profiles in the same city/service group may make an initial Page 3
check. Once a runner confirms that Page 3 has no dates, the backend elects one
master to keep polling Page 3; followers stay on Page 1 and check the backend
about every two seconds without solving CAPTCHAs while waiting. The master lease
expires after 90 seconds without a heartbeat, allowing another runner to take
over. When a date is found, the master broadcasts a five-minute wake signal so
followers can join the booking attempt. Stopping, booking, or failing the master
releases its lease. The backend creates and additively migrates the city-watch
table on startup. Stopping a profile also prevents its self-chained run from
continuing. Screenshots are sent through Telegram and are not uploaded as GitHub
Actions artifacts.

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
New runner screenshots are uploaded to Cloudinary under
`estonia_visa/profile_<profile_id>`; their delivery URL and Cloudinary public ID
are stored in the `profile_screenshots` database table. The dashboard renders
Cloudinary images directly, while legacy local screenshot URLs remain supported.
Deleting a Cloudinary screenshot removes the remote image and its database
record. The screenshot upload endpoint uses the runner's `API_SECRET`, and
dashboard data and image management require a signed-in session. Cloudinary's
default `upload` delivery URLs are public to anyone who has the URL; avoid
sharing them. One-click profile reports download a private PDF with applicant,
run-replay, recent availability data, and saved screenshots.

The login protects dashboard APIs and private screenshots, but a production
deployment must still use HTTPS, keep credentials private, and restrict access
to the service. Do not commit `.env` or expose the development server publicly.

### Install the dashboard app and enable push alerts

The dashboard is installable as a Progressive Web App (PWA). It requires HTTPS
in production; `http://localhost` is also treated as secure for local testing.
The app shell can show an offline page, but profile data and dashboard actions
still require a live connection and a valid sign-in.

For push alerts, install the new backend dependency and generate a VAPID key
pair from `backend/`:

```powershell
pip install -r requirements.txt
python generate_vapid_keys.py
```

Copy the printed `PUSH_VAPID_PUBLIC_KEY` and `PUSH_VAPID_PRIVATE_KEY` values to
the Render web service's Environment settings, and set
`PUSH_VAPID_SUBJECT` to a contact address such as `mailto:you@example.com`.
Keep the private key secret; do not commit it. Use the same key pair for the
life of the subscriptions. Redeploy Render after setting these values. For
local testing, put the values in `backend/.env` instead. Push alerts are
disabled until all three settings are present.

Open the deployed HTTPS dashboard, sign in, and select **Enable push alerts**
in the notification menu on each device/browser you want to notify. Accept the
browser's permission prompt. This device-specific subscription is stored by the
backend and can be removed with **Disable push alerts**. The app sends push
alerts for slot-detected, booked, and error events, subject to the dashboard's
alert rules and quiet hours. Other alert options remain separate.

To install on Android or desktop, use the dashboard's **How to install** button
or the browser menu's **Install app** / **Add to Home screen** action. On
iPhone/iPad, open the site in Safari, tap **Share**, then **Add to Home Screen**;
after opening the installed app, enable push alerts from its notification menu.
Push is supported on iOS/iPadOS 16.4+ for a Home Screen-installed web app.
