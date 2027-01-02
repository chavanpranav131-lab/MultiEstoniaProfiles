import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import shutil
import time
import uuid
import zipfile
from collections import deque
from datetime import datetime, timedelta, timezone
from email.utils import parseaddr
from io import BytesIO
from pathlib import Path
from typing import BinaryIO, Optional
from urllib.parse import quote, unquote, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import cloudinary
import cloudinary.exceptions
import cloudinary.uploader
import httpx
from dotenv import load_dotenv
from fastapi import BackgroundTasks, Depends, FastAPI, File, Form, Header, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pywebpush import WebPushException, webpush
from sqlalchemy import func, inspect, text
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from dashboard_auth import (
    PASSWORD_HASH_ENV,
    SESSION_COOKIE,
    SESSION_HOURS,
    is_configured,
    require_dashboard_session,
    require_same_origin,
    verify_password,
)
from database import Base, SessionLocal, engine, get_db
from models import (
    AlertPreference,
    CityWatch,
    DashboardSession,
    Profile,
    ProfileNotification,
    ProfileRun,
    ProfileRunEvent,
    ProfileScreenshot,
    PushSubscription,
)
from schemas import (
    AlertPreferenceResponse,
    AlertPreferenceUpdate,
    CityWatchCoordinationState,
    CityDatesOpenRequest,
    ProfileCreateUpdate,
    ProfileDetailResponse,
    LoginRequest,
    DashboardProfileResponse,
    ProfileNotificationResponse,
    ProfileResponse,
    ProfileRunResponse,
    PushSubscriptionCreate,
    PushSubscriptionDelete,
    PushSubscriptionStored,
    RunnerProfileResponse,
    StatusUpdateRequest,
)


load_dotenv()

Base.metadata.create_all(bind=engine)


def migrate_screenshot_storage_column() -> None:
    columns = {
        column["name"]
        for column in inspect(engine).get_columns("profile_screenshots")
    }
    if "cloudinary_public_id" not in columns:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "ALTER TABLE profile_screenshots "
                    "ADD COLUMN cloudinary_public_id VARCHAR(255)"
                )
            )


migrate_screenshot_storage_column()


def migrate_profile_live_logs_column() -> None:
    columns = {
        column["name"] for column in inspect(engine).get_columns("profiles")
    }
    if "live_logs" not in columns:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "ALTER TABLE profiles "
                    "ADD COLUMN live_logs VARCHAR(8000) NOT NULL DEFAULT ''"
                )
            )


migrate_profile_live_logs_column()


def migrate_city_watch_empty_confirmed_column() -> None:
    columns = {
        column["name"] for column in inspect(engine).get_columns("city_watches")
    }
    if "empty_confirmed_at" not in columns:
        column_type = (
            "TIMESTAMP WITH TIME ZONE"
            if engine.dialect.name == "postgresql"
            else "DATETIME"
        )
        with engine.begin() as connection:
            connection.execute(
                text(
                    "ALTER TABLE city_watches "
                    f"ADD COLUMN empty_confirmed_at {column_type}"
                )
            )


migrate_city_watch_empty_confirmed_column()


def migrate_profile_telemetry_columns() -> None:
    columns = {
        column["name"] for column in inspect(engine).get_columns("profiles")
    }
    ts_type = (
        "TIMESTAMP WITH TIME ZONE"
        if engine.dialect.name == "postgresql"
        else "DATETIME"
    )
    alterations = [
        ("current_stage", "VARCHAR(60) NOT NULL DEFAULT 'IDLE'"),
        ("captcha_armed", "BOOLEAN NOT NULL DEFAULT FALSE"),
        ("poll_ms", "INTEGER"),
        ("last_heartbeat_at", ts_type),
    ]
    with engine.begin() as connection:
        for col_name, col_def in alterations:
            if col_name not in columns:
                connection.execute(
                    text(f"ALTER TABLE profiles ADD COLUMN {col_name} {col_def}")
                )


migrate_profile_telemetry_columns()


def drop_legacy_availability_table() -> None:
    with engine.begin() as connection:
        connection.execute(text("DROP TABLE IF EXISTS availability_observations"))


drop_legacy_availability_table()

app = FastAPI(
    title="Visa Slot Automation Backend",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

SSE_SUBSCRIBERS: set[asyncio.Queue] = set()
MAIN_EVENT_LOOP: Optional[asyncio.AbstractEventLoop] = None
WATCHDOG_TASK: Optional[asyncio.Task] = None


@app.on_event("startup")
async def capture_event_loop() -> None:
    global MAIN_EVENT_LOOP, WATCHDOG_TASK
    MAIN_EVENT_LOOP = asyncio.get_running_loop()
    WATCHDOG_TASK = asyncio.create_task(runner_watchdog_loop())


@app.on_event("shutdown")
async def stop_watchdog() -> None:
    if WATCHDOG_TASK and not WATCHDOG_TASK.done():
        WATCHDOG_TASK.cancel()
        try:
            await WATCHDOG_TASK
        except asyncio.CancelledError:
            pass


def broadcast_sse(event_name: str, payload: dict) -> None:
    if not SSE_SUBSCRIBERS or MAIN_EVENT_LOOP is None:
        return
    message = f"event: {event_name}\ndata: {json.dumps(payload)}\n\n"

    def _push() -> None:
        dead = []
        for queue in SSE_SUBSCRIBERS:
            try:
                queue.put_nowait(message)
            except asyncio.QueueFull:
                dead.append(queue)
        for queue in dead:
            SSE_SUBSCRIBERS.discard(queue)

    MAIN_EVENT_LOOP.call_soon_threadsafe(_push)


UPLOAD_DIR = Path(__file__).parent / "uploads"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
MAX_SCREENSHOT_BYTES = 10 * 1024 * 1024
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

STATIC_DIR = Path(__file__).parent / "static"
LOGIN_PAGE = STATIC_DIR / "login.html"


@app.middleware("http")
async def apply_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' https://res.cloudinary.com; script-src 'self'; "
        "style-src 'self' 'unsafe-inline'; connect-src 'self'; object-src 'none'; "
        "base-uri 'self'; frame-ancestors 'none'; form-action 'self'"
    )
    if request.url.scheme == "https":
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    if request.url.path.startswith("/api/") or request.url.path.startswith("/uploads/"):
        response.headers["Cache-Control"] = "private, no-store"
    return response


dashboard_username = os.getenv("DASHBOARD_USERNAME", "")
dashboard_password_hash = os.getenv(PASSWORD_HASH_ENV, "")
API_SECRET = os.getenv("API_SECRET", "")
GH_PAT = os.getenv("GH_PAT") or os.getenv("GH_TOKEN", "")
GH_OWNER = os.getenv("GH_OWNER", "")
GH_REPO = os.getenv("GH_REPO", "")
GH_WORKFLOW_FILE = os.getenv("GH_WORKFLOW_FILE", "check.yml")
GH_REF = os.getenv("GH_REF", "main")
GH_WEBHOOK_SECRET = os.getenv("GH_WEBHOOK_SECRET", "").strip()
WATCHDOG_STALE_SECONDS = int(os.getenv("WATCHDOG_STALE_SECONDS", "150"))
RECOVERY_COOLDOWN_SECONDS = 120.0
RECOVERY_MAX_PER_WINDOW = 4
RECOVERY_WINDOW_SECONDS = 1200.0  # 20 minutes

RECOVERY_LOCKS: dict[str, asyncio.Lock] = {}
LAST_AUTO_DISPATCH: dict[str, float] = {}
AUTO_RESTART_HISTORY: dict[str, deque] = {}
LAST_RATE_LIMIT_ALERT: dict[str, float] = {}
PUSH_VAPID_PUBLIC_KEY = os.getenv("PUSH_VAPID_PUBLIC_KEY", "").strip()
PUSH_VAPID_PRIVATE_KEY = os.getenv("PUSH_VAPID_PRIVATE_KEY", "").strip()
PUSH_VAPID_SUBJECT = os.getenv("PUSH_VAPID_SUBJECT", "").strip()
logger = logging.getLogger(__name__)


def verify_bearer_token(authorization: Optional[str] = Header(default=None)):
    if not API_SECRET:
        raise HTTPException(status_code=500, detail="Server API_SECRET is not configured")
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing or invalid Authorization header")
    token = authorization.removeprefix("Bearer ").strip()
    if token != API_SECRET:
        raise HTTPException(status_code=403, detail="Invalid API secret")


def github_headers() -> dict:
    missing = []
    if not GH_PAT:
        missing.append("GH_PAT (or GH_TOKEN)")
    if not GH_OWNER:
        missing.append("GH_OWNER")
    if not GH_REPO:
        missing.append("GH_REPO")
    if missing:
        raise HTTPException(
            status_code=500,
            detail=f"Missing GitHub configuration: {', '.join(missing)}",
        )
    return {
        "Authorization": f"Bearer {GH_PAT}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def github_log_text(response: httpx.Response) -> Optional[str]:
    content = response.content
    if not content:
        return None

    log_text = ""
    try:
        with zipfile.ZipFile(BytesIO(content)) as archive:
            text_files = [
                name for name in archive.namelist()
                if not name.endswith("/")
            ]
            log_text = "\n".join(
                archive.read(name).decode("utf-8", errors="replace")
                for name in text_files
            )
    except zipfile.BadZipFile:
        log_text = response.text

    if not log_text.strip():
        return None
    return "\n".join(log_text.splitlines()[-250:])[-20000:]


def add_notification(
    db: Session,
    profile_id: str,
    event_type: str,
    message: str,
) -> ProfileNotification:
    notification = ProfileNotification(
        profile_id=profile_id,
        event_type=event_type,
        message=message[:500],
    )
    db.add(notification)
    return notification


PUSH_ALERT_PREFERENCES = {
    "SLOT_DETECTED": "slot_detected",
    "SLOT_TAKEN": "slot_detected",
    "BOOKED": "booked",
    "ERROR": "error",
    "BOT_STARTED": None,
    "BOT_STOPPED": None,
}


def push_is_enabled(
    event_type: str,
    preferences: Optional[AlertPreferenceResponse],
) -> bool:
    if event_type not in PUSH_ALERT_PREFERENCES:
        return False
    event_preference = PUSH_ALERT_PREFERENCES[event_type]
    if event_preference and preferences and not getattr(preferences, event_preference):
        return False
    if not preferences or not preferences.quiet_start or not preferences.quiet_end:
        return True

    tz_name = (preferences.timezone or "UTC").strip()
    if tz_name.lower() == "local":
        tz_name = "UTC"
    try:
        current_time = datetime.now(ZoneInfo(tz_name)).strftime("%H:%M")
    except (ValueError, ZoneInfoNotFoundError):
        logger.warning(
            "Invalid alert-preference timezone %r; falling back to UTC for push check",
            preferences.timezone,
        )
        current_time = datetime.now(ZoneInfo("UTC")).strftime("%H:%M")
    start = preferences.quiet_start
    end = preferences.quiet_end
    if start == end:
        return True
    if start < end:
        return not start <= current_time < end
    return not (current_time >= start or current_time < end)


def send_push_for_notification(notification_id: int) -> None:
    if not (
        PUSH_VAPID_PUBLIC_KEY
        and PUSH_VAPID_PRIVATE_KEY
        and PUSH_VAPID_SUBJECT
    ):
        return

    with SessionLocal() as db:
        notification_record = (
            db.query(ProfileNotification)
            .filter(ProfileNotification.id == notification_id)
            .first()
        )
        if not notification_record:
            return
        notification = ProfileNotificationResponse.model_validate(notification_record)
        preference_record = db.query(AlertPreference).filter(AlertPreference.id == 1).first()
        preferences = (
            AlertPreferenceResponse.model_validate(preference_record)
            if preference_record
            else None
        )
        if not push_is_enabled(notification.event_type, preferences):
            return

        payload = json.dumps(
            {
                "title": notification.event_type.replace("_", " "),
                "body": notification.message,
                "url": f"/profile/{quote(notification.profile_id, safe='')}",
                "tag": f"profile-event-{notification.id}",
            }
        )
        subscription_records = db.query(PushSubscription).all()
        if not subscription_records:
            logger.warning("No push subscriptions saved in DB; skipping notification %s.", notification_id)
            return
        for subscription_record in subscription_records:
            subscription = PushSubscriptionStored.model_validate(subscription_record)
            try:
                webpush(
                    subscription_info={
                        "endpoint": subscription.endpoint,
                        "keys": {
                            "p256dh": subscription.p256dh,
                            "auth": subscription.auth,
                        },
                    },
                    data=payload,
                    vapid_private_key=PUSH_VAPID_PRIVATE_KEY,
                    vapid_claims={"sub": PUSH_VAPID_SUBJECT},
                    ttl=3600,
                )
            except WebPushException as exc:
                if exc.response and exc.response.status_code in (404, 410):
                    db.delete(subscription_record)
                    db.commit()
                    continue
                logger.warning(
                    "Web push delivery failed for subscription %s: %s",
                    subscription.id,
                    exc,
                )
            except Exception:
                logger.exception(
                    "Unexpected web push delivery failure for subscription %s",
                    subscription.id,
                )


def add_run_event(
    db: Session,
    profile: Profile,
    run_id: Optional[str],
    event_type: str,
    message: str,
) -> None:
    if not run_id:
        return
    run = db.query(ProfileRun).filter(ProfileRun.run_id == run_id).first()
    if not run:
        run = ProfileRun(
            run_id=run_id,
            profile_id=profile.id,
            status="RUNNING",
            mode="live",
        )
        db.add(run)
        db.flush()
    if run.profile_id != profile.id:
        raise HTTPException(status_code=409, detail="Run does not belong to this profile")
    db.add(ProfileRunEvent(run_id=run_id, event_type=event_type, message=message[:500]))


def finish_run(db: Session, run_id: Optional[str], status: str) -> None:
    if not run_id:
        return
    run = db.query(ProfileRun).filter(ProfileRun.run_id == run_id).first()
    if run:
        run.status = status
        run.finished_at = datetime.utcnow()


def alert_preferences(db: Session) -> AlertPreference:
    preferences = db.query(AlertPreference).filter(AlertPreference.id == 1).first()
    if not preferences:
        preferences = AlertPreference(id=1)
        db.add(preferences)
        db.commit()
        db.refresh(preferences)
    return preferences


def readiness_for(profile: Profile) -> dict:
    phone = profile.phone.strip()
    checks = [
        ("name", "Applicant name", bool(profile.first_name.strip() and profile.surname.strip()),
         "Both first name and surname are required."),
        ("date_of_birth", "Date of birth", False, "Enter a valid date in DD.MM.YYYY format."),
        ("phone", "Phone number", bool(re.fullmatch(r"\+[0-9]{7,20}", phone)),
         "Must start with '+' followed by 7-20 digits with no spaces (e.g. +919876543210)."),
        ("email", "Email address", parseaddr(profile.email.strip())[1] == profile.email.strip() and
         bool(re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", profile.email.strip())),
         "Enter a valid email address."),
        ("application_number", "Visa application number", bool(profile.visa_app_no.strip()),
         "Visa application number is required."),
        ("city", "City / embassy", bool(profile.city.strip()), "Choose a city or embassy."),
        ("service", "Service match", bool(profile.service_match.strip()), "Choose the service to monitor."),
        ("note", "Note length", len(profile.note_text or "") <= 250,
         "The note must not exceed 250 characters."),
    ]
    try:
        parsed_dob = datetime.strptime(profile.dob, "%d.%m.%Y").date()
        dob_valid = parsed_dob <= datetime.utcnow().date()
    except (TypeError, ValueError):
        dob_valid = False
    checks[1] = (
        "date_of_birth",
        "Date of birth",
        dob_valid,
        "Date is valid." if dob_valid else "Enter a valid past date in DD.MM.YYYY format.",
    )
    serialized = [
        {"key": key, "label": label, "passed": passed,
         "message": "Ready." if passed else message}
        for key, label, passed, message in checks
    ]
    score = round(100 * sum(item["passed"] for item in serialized) / len(serialized))
    return {"score": score, "ready": score == 100, "checks": serialized}


def require_dashboard(request: Request, db: Session = Depends(get_db)):
    return require_dashboard_session(request, db)


def profile_upload_dir(profile_id: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", profile_id):
        raise HTTPException(status_code=400, detail="Invalid profile ID")
    upload_dir = UPLOAD_DIR.resolve()
    profile_dir = (upload_dir / profile_id).resolve()
    if profile_dir.parent != upload_dir:
        raise HTTPException(status_code=400, detail="Invalid profile upload path")
    return profile_dir


def screenshot_file_path(profile_id: str, image_url: str) -> Path:
    profile_dir = profile_upload_dir(profile_id)
    expected_prefix = f"/uploads/{quote(profile_id, safe='')}/"
    image_path = urlsplit(image_url).path
    if not image_path.startswith(expected_prefix):
        raise HTTPException(status_code=500, detail="Screenshot path is invalid")
    filename = unquote(image_path[len(expected_prefix):])
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,180}", filename):
        raise HTTPException(status_code=500, detail="Screenshot path is invalid")
    file_path = (profile_dir / filename).resolve()
    if file_path.parent != profile_dir:
        raise HTTPException(status_code=500, detail="Screenshot path is invalid")
    return file_path


def configure_cloudinary() -> None:
    required = {
        "cloud_name": os.getenv("CLOUDINARY_CLOUD_NAME", "").strip(),
        "api_key": os.getenv("CLOUDINARY_API_KEY", "").strip(),
        "api_secret": os.getenv("CLOUDINARY_API_SECRET", "").strip(),
    }
    missing = [
        f"CLOUDINARY_{key.upper()}"
        for key, value in required.items()
        if not value
    ]
    if missing:
        raise HTTPException(
            status_code=503,
            detail=f"Cloudinary is not configured; set {', '.join(missing)}.",
        )
    cloudinary.config(
        cloud_name=required["cloud_name"],
        api_key=required["api_key"],
        api_secret=required["api_secret"],
        secure=True,
    )


def cloudinary_upload(file_obj: BinaryIO, profile_id: str, stage: str) -> dict:
    configure_cloudinary()
    result = cloudinary.uploader.upload(
        file_obj,
        folder=f"estonia_visa/profile_{profile_id}",
        public_id=f"{stage}_{int(time.time())}_{uuid.uuid4().hex[:12]}",
        resource_type="image",
        overwrite=False,
        unique_filename=False,
    )
    secure_url = result.get("secure_url")
    public_id = result.get("public_id")
    parsed_url = urlsplit(secure_url or "")
    if (
        not secure_url
        or parsed_url.scheme != "https"
        or parsed_url.hostname != "res.cloudinary.com"
        or not public_id
    ):
        raise RuntimeError("Cloudinary upload response did not include a valid secure URL and public ID")
    return result


def cloudinary_destroy(public_id: str) -> None:
    configure_cloudinary()
    result = cloudinary.uploader.destroy(
        public_id,
        resource_type="image",
        invalidate=True,
    )
    if result.get("result") not in {"ok", "not found"}:
        raise RuntimeError(
            f"Cloudinary image deletion failed: {result.get('result', 'unknown result')}"
        )


def screenshot_image_for_report(screenshot: ProfileScreenshot) -> Optional[bytes]:
    if screenshot.cloudinary_public_id:
        parsed_url = urlsplit(screenshot.image_url)
        if (
            parsed_url.scheme != "https"
            or parsed_url.hostname != "res.cloudinary.com"
            or parsed_url.username is not None
            or parsed_url.password is not None
        ):
            raise HTTPException(
                status_code=500,
                detail="Stored Cloudinary screenshot URL is invalid",
            )
        try:
            with httpx.stream("GET", screenshot.image_url, timeout=30.0) as response:
                response.raise_for_status()
                content_length = response.headers.get("content-length")
                if content_length:
                    try:
                        if int(content_length) > MAX_SCREENSHOT_BYTES:
                            raise HTTPException(
                                status_code=413,
                                detail="Stored screenshot exceeds the report image size limit",
                            )
                    except ValueError as exc:
                        raise HTTPException(
                            status_code=502,
                            detail="Cloudinary returned an invalid screenshot size.",
                        ) from exc
                chunks = []
                total_bytes = 0
                for chunk in response.iter_bytes():
                    total_bytes += len(chunk)
                    if total_bytes > MAX_SCREENSHOT_BYTES:
                        raise HTTPException(
                            status_code=413,
                            detail="Stored screenshot exceeds the report image size limit",
                        )
                    chunks.append(chunk)
                return b"".join(chunks)
        except httpx.HTTPError as exc:
            logger.exception(
                "Could not retrieve Cloudinary screenshot %s for PDF report",
                screenshot.id,
            )
            raise HTTPException(
                status_code=502,
                detail="A Cloudinary screenshot could not be downloaded for the PDF report.",
            ) from exc

    file_path = screenshot_file_path(screenshot.profile_id, screenshot.image_url)
    if not file_path.is_file():
        return None
    content = file_path.read_bytes()
    if len(content) > MAX_SCREENSHOT_BYTES:
        raise HTTPException(
            status_code=413,
            detail="Stored screenshot exceeds the report image size limit",
        )
    return content


def utc_datetime(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def get_or_create_city_watch(
    db: Session,
    city: str,
    service_match: str,
    lock: bool = False,
) -> CityWatch:
    query = db.query(CityWatch).filter(
        CityWatch.city == city,
        CityWatch.service_match == service_match,
    )
    if lock:
        query = query.with_for_update()
    watch = query.first()
    if watch:
        return watch

    values = {"city": city, "service_match": service_match}
    dialect = db.get_bind().dialect.name
    if dialect == "postgresql":
        statement = postgresql_insert(CityWatch).values(**values).on_conflict_do_nothing(
            index_elements=[CityWatch.city, CityWatch.service_match]
        )
    elif dialect == "sqlite":
        statement = sqlite_insert(CityWatch).values(**values).on_conflict_do_nothing(
            index_elements=[CityWatch.city, CityWatch.service_match]
        )
    else:
        watch = CityWatch(**values)
        db.add(watch)
        db.flush()
        return watch
    db.execute(statement)
    query = db.query(CityWatch).filter(
        CityWatch.city == city,
        CityWatch.service_match == service_match,
    )
    if lock:
        query = query.with_for_update()
    return query.one()


def city_watch_master_is_active(db: Session, watch: CityWatch, now: datetime) -> bool:
    if not watch.master_profile_id or not watch.master_heartbeat_at:
        return False
    heartbeat = utc_datetime(watch.master_heartbeat_at)
    if now - heartbeat > timedelta(seconds=90):
        return False
    master = db.query(Profile.status).filter(Profile.id == watch.master_profile_id).scalar()
    return master == "RUNNING"


def release_city_watch_leases(db: Session, profile_id: str) -> None:
    watches = (
        db.query(CityWatch)
        .filter(CityWatch.master_profile_id == profile_id)
        .with_for_update()
        .all()
    )
    for watch in watches:
        watch.master_profile_id = None
        watch.master_heartbeat_at = None
        watch.empty_confirmed_at = None


def empty_confirmation_is_recent(watch: CityWatch, now: datetime) -> bool:
    return bool(
        watch.empty_confirmed_at
        and now - utc_datetime(watch.empty_confirmed_at) < timedelta(hours=6)
    )


def elect_city_watch_role(
    db: Session,
    profile: Profile,
    watch: CityWatch,
    now: datetime,
) -> str:
    active_master = city_watch_master_is_active(db, watch, now)
    if not active_master or watch.master_profile_id == profile.id:
        watch.master_profile_id = profile.id
        watch.master_heartbeat_at = now
        return "MASTER"
    if not empty_confirmation_is_recent(watch, now):
        return "MASTER"
    return "FOLLOWER"


def dashboard_coordination_roles(
    db: Session,
    profiles: list[ProfileResponse],
    now: datetime,
) -> dict[str, str]:
    running_groups: dict[tuple[str, str], list[ProfileResponse]] = {}
    for profile in profiles:
        if profile.status != "RUNNING":
            continue
        key = (profile.city or "New Delhi", profile.service_match)
        running_groups.setdefault(key, []).append(profile)

    watches = {
        (watch.city, watch.service_match): watch
        for watch in (
            CityWatchCoordinationState.model_validate(record)
            for record in db.query(CityWatch).all()
        )
    }
    roles: dict[str, str] = {}
    for key, group_profiles in running_groups.items():
        watch = watches.get(key)
        group_profile_ids = {profile.id for profile in group_profiles}
        active_master = bool(
            watch
            and watch.master_profile_id in group_profile_ids
            and watch.master_heartbeat_at
            and now - utc_datetime(watch.master_heartbeat_at) <= timedelta(seconds=90)
        )
        empty_confirmed_at = watch.empty_confirmed_at if watch else None
        recent_empty_confirmation = bool(
            empty_confirmed_at
            and now - utc_datetime(empty_confirmed_at) < timedelta(hours=6)
        )
        coordinated = bool(active_master and recent_empty_confirmation)
        master_profile_id = (
            watch.master_profile_id if coordinated and watch else None
        )
        for profile in group_profiles:
            roles[profile.id] = (
                "MASTER"
                if not coordinated or profile.id == master_profile_id
                else "FOLLOWER"
            )
    return roles


@app.get("/api/events/stream")
async def stream_dashboard_events(
    request: Request,
    _: DashboardSession = Depends(require_dashboard),
):
    queue: asyncio.Queue = asyncio.Queue(maxsize=100)
    SSE_SUBSCRIBERS.add(queue)

    async def event_generator():
        try:
            yield "event: connected\ndata: {}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    msg = await asyncio.wait_for(queue.get(), timeout=20.0)
                    yield msg
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
        finally:
            SSE_SUBSCRIBERS.discard(queue)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/login", include_in_schema=False)
def login_page():
    return FileResponse(LOGIN_PAGE, headers={"Cache-Control": "no-store"})


@app.get("/manifest.webmanifest", include_in_schema=False)
def pwa_manifest():
    return FileResponse(
        STATIC_DIR / "manifest.webmanifest",
        media_type="application/manifest+json",
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/api/auth/me")
def auth_state(request: Request, db: Session = Depends(get_db)):
    if not is_configured():
        return {"configured": False, "authenticated": False}
    try:
        require_dashboard_session(request, db)
    except HTTPException as exc:
        if exc.status_code == 401:
            return {"configured": True, "authenticated": False}
        raise
    return {"configured": True, "authenticated": True, "username": dashboard_username}


@app.post("/api/auth/login")
def login(payload: LoginRequest, request: Request, response: Response, db: Session = Depends(get_db)):
    require_same_origin(request)
    if not is_configured():
        raise HTTPException(
            status_code=503,
            detail=f"Set DASHBOARD_USERNAME and {PASSWORD_HASH_ENV} to configure login.",
        )
    username_matches = hmac.compare_digest(payload.username, dashboard_username)
    password_matches = verify_password(payload.password, dashboard_password_hash)
    if not (username_matches and password_matches):
        raise HTTPException(status_code=401, detail="Invalid username or password")

    raw_token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
    now = datetime.utcnow()
    db.query(DashboardSession).filter(DashboardSession.expires_at <= now).delete(
        synchronize_session=False
    )
    existing_cookie = request.cookies.get(SESSION_COOKIE)
    if existing_cookie:
        db.query(DashboardSession).filter(
            DashboardSession.token_hash == hashlib.sha256(existing_cookie.encode()).hexdigest()
        ).delete(synchronize_session=False)
    db.add(
        DashboardSession(
            token_hash=token_hash,
            expires_at=now + timedelta(hours=SESSION_HOURS),
        )
    )
    db.commit()
    response.set_cookie(
        SESSION_COOKIE,
        raw_token,
        max_age=SESSION_HOURS * 60 * 60,
        httponly=True,
        secure=request.url.scheme == "https",
        samesite="strict",
        path="/",
    )
    return {"authenticated": True, "username": dashboard_username}


@app.post("/api/auth/logout")
def logout(
    request: Request,
    response: Response,
    session: DashboardSession = Depends(require_dashboard),
    db: Session = Depends(get_db),
):
    db.delete(session)
    db.commit()
    response.delete_cookie(SESSION_COOKIE, path="/", httponly=True, samesite="strict")
    return {"authenticated": False}


@app.post("/api/profiles", response_model=ProfileResponse)
def upsert_profile(
    payload: ProfileCreateUpdate,
    _: DashboardSession = Depends(require_dashboard),
    db: Session = Depends(get_db),
):
    profile = db.query(Profile).filter(Profile.id == payload.id).first()
    if not profile:
        profile = Profile(id=payload.id, status="STOPPED")
        db.add(profile)

    profile.first_name = payload.first_name
    profile.surname = payload.surname
    profile.dob = payload.dob
    profile.phone = payload.phone
    profile.email = payload.email
    profile.visa_app_no = payload.visa_app_no
    profile.city = payload.city
    profile.service_match = payload.service_match
    profile.note_text = payload.note_text[:250]

    db.commit()
    db.refresh(profile)
    broadcast_sse("profile_update", {"id": profile.id, "status": profile.status})
    return profile


@app.get("/api/profiles", response_model=list[DashboardProfileResponse])
def list_profiles(
    _: DashboardSession = Depends(require_dashboard),
    db: Session = Depends(get_db),
):
    profiles = db.query(Profile).order_by(Profile.id).all()
    profile_responses = [ProfileResponse.model_validate(profile) for profile in profiles]
    monitor_roles = dashboard_coordination_roles(
        db, profile_responses, datetime.now(timezone.utc)
    )
    return [
        {
            **profile_response.model_dump(),
            "readiness": readiness_for(profile),
            "monitor_role": monitor_roles.get(profile_response.id),
            "last_activity_at": db.query(func.max(ProfileNotification.created_at))
            .filter(ProfileNotification.profile_id == profile.id)
            .scalar(),
        }
        for profile, profile_response in zip(profiles, profile_responses)
    ]


@app.get("/api/profiles/{profile_id}", response_model=ProfileDetailResponse)
def get_profile(
    profile_id: str,
    _: DashboardSession = Depends(require_dashboard),
    db: Session = Depends(get_db),
):
    profile = db.query(Profile).filter(Profile.id == profile_id).first()
    if not profile:
        raise HTTPException(status_code=404, detail="Profile not found")
    profile_response = ProfileResponse.model_validate(profile)
    running_group = db.query(Profile).filter(
        Profile.status == "RUNNING",
        Profile.city == (profile_response.city or "New Delhi"),
        Profile.service_match == profile_response.service_match,
    ).all()
    running_group_responses = [
        ProfileResponse.model_validate(running_profile)
        for running_profile in running_group
    ]
    monitor_roles = dashboard_coordination_roles(
        db, running_group_responses, datetime.now(timezone.utc)
    )
    return {
        **profile_response.model_dump(),
        "readiness": readiness_for(profile),
        "screenshots": profile.screenshots,
        "monitor_role": monitor_roles.get(profile_response.id),
    }


@app.post("/api/profile/screenshot")
async def upload_profile_screenshot(
    profile_id: str = Form(..., max_length=100),
    stage: str = Form(default="general", max_length=100),
    caption: str = Form(default="", max_length=250),
    photo: UploadFile = File(...),
    _: None = Depends(verify_bearer_token),
    db: Session = Depends(get_db),
):
    profile = db.query(Profile).filter(Profile.id == profile_id).first()
    if not profile:
        await photo.close()
        raise HTTPException(status_code=404, detail="Profile not found")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", profile.id):
        await photo.close()
        raise HTTPException(status_code=400, detail="Invalid profile ID")
    if photo.content_type != "image/png":
        await photo.close()
        raise HTTPException(status_code=415, detail="Only PNG screenshots are accepted")

    try:
        if photo.size is not None and photo.size > MAX_SCREENSHOT_BYTES:
            raise HTTPException(status_code=413, detail="Screenshot exceeds the 10 MB limit")
        if photo.size is None:
            photo.file.seek(0, os.SEEK_END)
            file_size = photo.file.tell()
            await photo.seek(0)
            if file_size > MAX_SCREENSHOT_BYTES:
                raise HTTPException(status_code=413, detail="Screenshot exceeds the 10 MB limit")

        content_prefix = await photo.read(len(PNG_SIGNATURE))
        if not content_prefix.startswith(PNG_SIGNATURE):
            raise HTTPException(status_code=415, detail="Uploaded file is not a valid PNG")
        await photo.seek(0)

        safe_stage = re.sub(r"[^A-Za-z0-9_-]", "", stage)[:40] or "general"
        upload_result = await run_in_threadpool(
            cloudinary_upload,
            photo.file,
            profile.id,
            safe_stage,
        )
    except HTTPException:
        raise
    except (cloudinary.exceptions.Error, RuntimeError) as exc:
        logger.exception("Cloudinary rejected screenshot upload for profile %s", profile.id)
        raise HTTPException(
            status_code=502,
            detail="Screenshot upload to Cloudinary failed. Check Cloudinary configuration and retry.",
        ) from exc
    finally:
        await photo.close()

    screenshot = ProfileScreenshot(
        profile_id=profile.id,
        stage=safe_stage,
        caption=caption,
        image_url=upload_result["secure_url"],
        cloudinary_public_id=upload_result["public_id"],
    )
    try:
        db.add(screenshot)
        db.commit()
        db.refresh(screenshot)
    except Exception:
        db.rollback()
        try:
            await run_in_threadpool(cloudinary_destroy, upload_result["public_id"])
        except (cloudinary.exceptions.Error, RuntimeError) as cleanup_exc:
            logger.exception(
                "Could not remove Cloudinary image %s after its database insert failed",
                upload_result["public_id"],
            )
            raise HTTPException(
                status_code=500,
                detail=(
                    "Screenshot metadata could not be saved and the uploaded "
                    "Cloudinary image could not be cleaned up."
                ),
            ) from cleanup_exc
        raise

    broadcast_sse("profile_update", {"id": profile.id, "screenshot_added": True})
    return {
        "ok": True,
        "id": screenshot.id,
        "image_url": screenshot.image_url,
    }


@app.get("/uploads/{profile_id}/{filename}", include_in_schema=False)
def get_profile_screenshot(
    profile_id: str,
    filename: str,
    _: DashboardSession = Depends(require_dashboard),
):
    profile_dir = profile_upload_dir(profile_id)
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,180}", filename):
        raise HTTPException(status_code=404, detail="Screenshot not found")
    file_path = (profile_dir / filename).resolve()
    if file_path.parent != profile_dir or not file_path.is_file():
        raise HTTPException(status_code=404, detail="Screenshot not found")
    return FileResponse(
        file_path,
        media_type="image/png",
        headers={"Cache-Control": "private, no-store"},
    )


@app.delete(
    "/api/profiles/{profile_id}/screenshots/{screenshot_id}",
    status_code=204,
)
async def delete_profile_screenshot(
    profile_id: str,
    screenshot_id: int,
    _: DashboardSession = Depends(require_dashboard),
    db: Session = Depends(get_db),
):
    screenshot = (
        db.query(ProfileScreenshot)
        .filter(
            ProfileScreenshot.id == screenshot_id,
            ProfileScreenshot.profile_id == profile_id,
        )
        .first()
    )
    if not screenshot:
        raise HTTPException(status_code=404, detail="Screenshot not found")

    if screenshot.cloudinary_public_id:
        try:
            await run_in_threadpool(
                cloudinary_destroy,
                screenshot.cloudinary_public_id,
            )
        except HTTPException:
            raise
        except (cloudinary.exceptions.Error, RuntimeError) as exc:
            logger.exception("Cloudinary deletion failed for screenshot %s", screenshot_id)
            raise HTTPException(
                status_code=502,
                detail=(
                    "Cloudinary could not delete this image. "
                    "The screenshot record was kept; retry later."
                ),
            ) from exc
        db.delete(screenshot)
        db.commit()
        return Response(status_code=204)

    profile_dir = profile_upload_dir(profile_id)
    file_path = screenshot_file_path(profile_id, screenshot.image_url)
    staged_path = None
    if file_path.is_file():
        staged_path = profile_dir / f".{uuid.uuid4().hex}.deleting"
        file_path.replace(staged_path)
    try:
        db.delete(screenshot)
        db.commit()
    except Exception:
        db.rollback()
        if staged_path and staged_path.exists():
            try:
                staged_path.replace(file_path)
            except OSError as exc:
                raise HTTPException(
                    status_code=500,
                    detail="Screenshot deletion failed and its image could not be restored",
                ) from exc
        raise

    if staged_path:
        try:
            staged_path.unlink()
        except OSError as exc:
            raise HTTPException(
                status_code=500,
                detail="Screenshot record was deleted, but its image file could not be removed",
            ) from exc
    return Response(status_code=204)


@app.get(
    "/api/profiles/{profile_id}/notifications",
    response_model=list[ProfileNotificationResponse],
)
def list_profile_notifications(
    profile_id: str,
    after_id: int = Query(default=0, ge=0),
    _: DashboardSession = Depends(require_dashboard),
    db: Session = Depends(get_db),
):
    profile_exists = db.query(Profile.id).filter(Profile.id == profile_id).first()
    if not profile_exists:
        raise HTTPException(status_code=404, detail="Profile not found")
    query = db.query(ProfileNotification).filter(
        ProfileNotification.profile_id == profile_id
    )
    if after_id:
        return (
            query.filter(ProfileNotification.id > after_id)
            .order_by(ProfileNotification.id)
            .limit(100)
            .all()
        )
    events = query.order_by(ProfileNotification.id.desc()).limit(100).all()
    return list(reversed(events))


@app.delete("/api/profiles/{profile_id}/notifications")
def clear_profile_notifications(
    profile_id: str,
    _: DashboardSession = Depends(require_dashboard),
    db: Session = Depends(get_db),
):
    profile_exists = db.query(Profile.id).filter(Profile.id == profile_id).first()
    if not profile_exists:
        raise HTTPException(status_code=404, detail="Profile not found")

    deleted_count = (
        db.query(ProfileNotification)
        .filter(ProfileNotification.profile_id == profile_id)
        .delete(synchronize_session=False)
    )
    db.commit()
    return {"deleted_count": deleted_count}


@app.delete("/api/profiles/{profile_id}/runs")
def clear_profile_runs(
    profile_id: str,
    _: DashboardSession = Depends(require_dashboard),
    db: Session = Depends(get_db),
):
    profile_exists = db.query(Profile.id).filter(Profile.id == profile_id).first()
    if not profile_exists:
        raise HTTPException(status_code=404, detail="Profile not found")

    run_ids = [
        row[0]
        for row in db.query(ProfileRun.run_id)
        .filter(ProfileRun.profile_id == profile_id)
        .all()
    ]
    if not run_ids:
        return {"deleted_run_count": 0, "deleted_event_count": 0}

    deleted_event_count = (
        db.query(ProfileRunEvent)
        .filter(ProfileRunEvent.run_id.in_(run_ids))
        .delete(synchronize_session=False)
    )
    deleted_run_count = (
        db.query(ProfileRun)
        .filter(ProfileRun.run_id.in_(run_ids))
        .delete(synchronize_session=False)
    )
    db.commit()
    return {
        "deleted_run_count": deleted_run_count,
        "deleted_event_count": deleted_event_count,
    }


@app.delete("/api/profiles/{profile_id}/screenshots")
async def clear_profile_screenshots(
    profile_id: str,
    _: DashboardSession = Depends(require_dashboard),
    db: Session = Depends(get_db),
):
    profile = db.query(Profile).filter(Profile.id == profile_id).first()
    if not profile:
        raise HTTPException(status_code=404, detail="Profile not found")

    screenshots = (
        db.query(ProfileScreenshot)
        .filter(ProfileScreenshot.profile_id == profile_id)
        .all()
    )
    for screenshot in screenshots:
        if not screenshot.cloudinary_public_id:
            continue
        try:
            await run_in_threadpool(
                cloudinary_destroy,
                screenshot.cloudinary_public_id,
            )
        except HTTPException:
            raise
        except (cloudinary.exceptions.Error, RuntimeError) as exc:
            logger.exception(
                "Cloudinary deletion failed while clearing screenshots for profile %s",
                profile_id,
            )
            raise HTTPException(
                status_code=502,
                detail="A Cloudinary screenshot could not be deleted; no screenshot records were cleared. Retry later.",
            ) from exc

    deleted_count = (
        db.query(ProfileScreenshot)
        .filter(ProfileScreenshot.profile_id == profile_id)
        .delete(synchronize_session=False)
    )
    db.commit()

    screenshot_dir = profile_upload_dir(profile_id)
    try:
        shutil.rmtree(screenshot_dir)
    except FileNotFoundError:
        pass
    except OSError as exc:
        logger.exception(
            "Local screenshot directory deletion failed for profile %s",
            profile_id,
        )
        raise HTTPException(
            status_code=500,
            detail=(
                "Screenshot records were cleared, but local image files "
                "could not all be removed."
            ),
        ) from exc
    return {"deleted_count": deleted_count}


@app.get("/api/notifications", response_model=list[ProfileNotificationResponse])
def list_notifications(
    after_id: int = Query(default=0, ge=0),
    _: DashboardSession = Depends(require_dashboard),
    db: Session = Depends(get_db),
):
    return (
        db.query(ProfileNotification)
        .filter(ProfileNotification.id > after_id)
        .order_by(ProfileNotification.id)
        .limit(100)
        .all()
    )


@app.get("/api/notifications/recent", response_model=list[ProfileNotificationResponse])
def recent_notifications(
    limit: int = Query(default=30, ge=1, le=100),
    _: DashboardSession = Depends(require_dashboard),
    db: Session = Depends(get_db),
):
    events = (
        db.query(ProfileNotification)
        .order_by(ProfileNotification.id.desc())
        .limit(limit)
        .all()
    )
    return list(reversed(events))


@app.get("/api/notifications/latest-id")
def latest_notification_id(
    _: DashboardSession = Depends(require_dashboard),
    db: Session = Depends(get_db),
):
    latest_id = db.query(func.max(ProfileNotification.id)).scalar()
    return {"id": latest_id or 0}


@app.get("/api/alerts/preferences", response_model=AlertPreferenceResponse)
def get_alert_preferences(
    _: DashboardSession = Depends(require_dashboard),
    db: Session = Depends(get_db),
):
    return alert_preferences(db)


@app.put("/api/alerts/preferences", response_model=AlertPreferenceResponse)
def save_alert_preferences(
    payload: AlertPreferenceUpdate,
    _: DashboardSession = Depends(require_dashboard),
    db: Session = Depends(get_db),
):
    preferences = alert_preferences(db)
    for key, value in payload.model_dump().items():
        setattr(preferences, key, value)
    db.commit()
    db.refresh(preferences)
    return preferences


@app.get("/api/push/config")
def push_configuration(
    _: DashboardSession = Depends(require_dashboard),
):
    configured = bool(
        PUSH_VAPID_PUBLIC_KEY
        and PUSH_VAPID_PRIVATE_KEY
        and PUSH_VAPID_SUBJECT
    )
    return {
        "enabled": configured,
        "public_key": PUSH_VAPID_PUBLIC_KEY if configured else None,
    }


@app.post("/api/push/subscriptions")
def save_push_subscription(
    payload: PushSubscriptionCreate,
    request: Request,
    _: DashboardSession = Depends(require_dashboard),
    db: Session = Depends(get_db),
):
    require_same_origin(request)
    if not (
        PUSH_VAPID_PUBLIC_KEY
        and PUSH_VAPID_PRIVATE_KEY
        and PUSH_VAPID_SUBJECT
    ):
        raise HTTPException(
            status_code=503,
            detail="Web push is not configured on the server.",
        )

    subscription = (
        db.query(PushSubscription)
        .filter(PushSubscription.endpoint == payload.endpoint)
        .first()
    )
    if not subscription:
        subscription = PushSubscription(endpoint=payload.endpoint)
        db.add(subscription)
    subscription.p256dh = payload.keys.p256dh
    subscription.auth = payload.keys.auth
    db.commit()
    return {"enabled": True}


@app.delete("/api/push/subscriptions")
def remove_push_subscription(
    payload: PushSubscriptionDelete,
    request: Request,
    _: DashboardSession = Depends(require_dashboard),
    db: Session = Depends(get_db),
):
    require_same_origin(request)
    db.query(PushSubscription).filter(
        PushSubscription.endpoint == payload.endpoint
    ).delete(synchronize_session=False)
    db.commit()
    return {"enabled": False}


@app.get("/api/profiles/{profile_id}/runs", response_model=list[ProfileRunResponse])
def profile_runs(
    profile_id: str,
    limit: int = Query(default=25, ge=1, le=100),
    _: DashboardSession = Depends(require_dashboard),
    db: Session = Depends(get_db),
):
    profile_exists = db.query(Profile.id).filter(Profile.id == profile_id).first()
    if not profile_exists:
        raise HTTPException(status_code=404, detail="Profile not found")
    return (
        db.query(ProfileRun)
        .filter(ProfileRun.profile_id == profile_id)
        .order_by(ProfileRun.started_at.desc())
        .limit(limit)
        .all()
    )


@app.get("/api/profiles/{profile_id}/github-logs")
async def get_profile_github_logs(
    profile_id: str,
    _: DashboardSession = Depends(require_dashboard),
    db: Session = Depends(get_db),
):
    profile = db.query(Profile).filter(Profile.id == profile_id).first()
    if not profile:
        raise HTTPException(status_code=404, detail="Profile not found")

    run_id = profile.active_run_id
    if not run_id:
        latest_run = (
            db.query(ProfileRun)
            .filter(ProfileRun.profile_id == profile_id)
            .order_by(ProfileRun.started_at.desc())
            .first()
        )
        run_id = latest_run.run_id if latest_run else None
    if not run_id:
        raise HTTPException(status_code=404, detail="No workflow run found for this profile")
    if not re.fullmatch(r"\d{1,30}", run_id):
        raise HTTPException(status_code=409, detail="The stored run ID is not a GitHub Actions run ID")

    repository_url = f"https://api.github.com/repos/{GH_OWNER}/{GH_REPO}"
    jobs_url = f"{repository_url}/actions/runs/{run_id}/jobs"
    headers = github_headers()
    async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
        jobs_response = await client.get(jobs_url, headers=headers)
        if jobs_response.status_code != 200:
            logger.warning(
                "GitHub jobs API returned %s for profile %s run %s",
                jobs_response.status_code,
                profile_id,
                run_id,
            )
            raise HTTPException(
                status_code=502,
                detail=f"GitHub could not return job status (HTTP {jobs_response.status_code}).",
            )

        jobs = jobs_response.json().get("jobs", [])
        if not jobs:
            return {
                "run_id": run_id,
                "job_id": None,
                "html_url": f"https://github.com/{GH_OWNER}/{GH_REPO}/actions/runs/{run_id}",
                "status": "queued",
                "conclusion": None,
                "steps": [],
                "logs": profile.live_logs or "Waiting for GitHub runner to start...",
                "logs_available": False,
            }

        job = jobs[0]
        steps = [
            {
                "name": step.get("name", "Unnamed step"),
                "status": step.get("status", "unknown"),
                "conclusion": step.get("conclusion"),
                "number": step.get("number"),
            }
            for step in job.get("steps", [])
        ]
        log_text = None
        if job.get("status") == "completed":
            logs_url = f"{repository_url}/actions/jobs/{job['id']}/logs"
            logs_response = await client.get(logs_url, headers=headers)
            if logs_response.status_code == 200:
                log_text = github_log_text(logs_response)
            elif logs_response.status_code not in (202, 404):
                logger.warning(
                    "GitHub logs API returned %s for profile %s job %s",
                    logs_response.status_code,
                    profile_id,
                    job["id"],
                )

    return {
        "run_id": run_id,
        "job_id": job.get("id"),
        "html_url": job.get("html_url")
        or f"https://github.com/{GH_OWNER}/{GH_REPO}/actions/runs/{run_id}",
        "status": job.get("status"),
        "conclusion": job.get("conclusion"),
        "steps": steps,
        "logs": log_text or profile.live_logs or "No console output has been reported yet.",
        "logs_available": bool(log_text),
    }


@app.get("/api/profiles/{profile_id}/report")
def profile_report(
    profile_id: str,
    _: DashboardSession = Depends(require_dashboard),
    db: Session = Depends(get_db),
):
    profile = db.query(Profile).filter(Profile.id == profile_id).first()
    if not profile:
        raise HTTPException(status_code=404, detail="Profile not found")

    try:
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import getSampleStyleSheet
        from reportlab.lib.units import mm
        from reportlab.lib.utils import ImageReader
        from reportlab.platypus import (
            Image as ReportImage,
            KeepTogether,
            Paragraph,
            SimpleDocTemplate,
            Spacer,
            Table,
            TableStyle,
        )
    except ImportError as exc:
        raise HTTPException(status_code=503, detail="PDF report support is not installed") from exc

    from xml.sax.saxutils import escape

    buffer = BytesIO()
    document = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        rightMargin=18 * mm,
        leftMargin=18 * mm,
        topMargin=16 * mm,
        bottomMargin=16 * mm,
    )
    styles = getSampleStyleSheet()
    story = [
        Paragraph("Applicant activity report", styles["Title"]),
        Paragraph(
            f"{escape(profile.first_name)} {escape(profile.surname)} · {escape(profile.id)}",
            styles["Heading2"],
        ),
        Paragraph(f"Generated {datetime.utcnow().strftime('%Y-%m-%d %H:%M UTC')}", styles["Normal"]),
        Spacer(1, 8 * mm),
    ]
    applicant_data = [
        ["Field", "Value"],
        ["Status", profile.status],
        ["City / embassy", profile.city],
        ["Date of birth", profile.dob],
        ["Phone", profile.phone],
        ["Email", profile.email],
        ["Application number", profile.visa_app_no],
        ["Service match", profile.service_match],
        ["Readiness score", f"{readiness_for(profile)['score']}%"],
        ["Note", profile.note_text],
    ]
    table = Table(applicant_data, colWidths=[42 * mm, 130 * mm], repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#4059db")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#dce1ec")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 7),
        ("RIGHTPADDING", (0, 0), (-1, -1), 7),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    story.extend([table, Spacer(1, 8 * mm), Paragraph("Run replay", styles["Heading2"])])

    runs = (
        db.query(ProfileRun)
        .filter(ProfileRun.profile_id == profile_id)
        .order_by(ProfileRun.started_at.desc())
        .limit(25)
        .all()
    )
    if not runs:
        story.append(Paragraph("No run history has been recorded.", styles["BodyText"]))
    for run in runs:
        story.append(Paragraph(
            f"{escape(run.status)} · {escape(run.mode)} · "
            f"{run.started_at.strftime('%Y-%m-%d %H:%M UTC')} · run {escape(run.run_id)}",
            styles["Heading3"],
        ))
        for event in run.events:
            story.append(Paragraph(
                f"{event.created_at.strftime('%H:%M:%S')} · "
                f"{escape(event.event_type.replace('_', ' '))}: {escape(event.message)}",
                styles["BodyText"],
            ))
        story.append(Spacer(1, 3 * mm))

    story.extend([
        Spacer(1, 8 * mm),
        Paragraph("Bot screenshots", styles["Heading2"]),
    ])
    screenshots = profile.screenshots
    if not screenshots:
        story.append(Paragraph("No screenshots have been saved for this profile.", styles["BodyText"]))
    for screenshot in screenshots:
        image_content = screenshot_image_for_report(screenshot)
        heading = Paragraph(
            escape(screenshot.stage.replace("_", " ").title()),
            styles["Heading3"],
        )
        caption = Paragraph(
            f"{escape(screenshot.caption or 'No caption')} · "
            f"{screenshot.created_at.strftime('%Y-%m-%d %H:%M:%S UTC')}",
            styles["BodyText"],
        )
        if image_content is None:
            story.append(KeepTogether([
                heading,
                caption,
                Paragraph("The image file is unavailable in backend storage.", styles["Italic"]),
                Spacer(1, 4 * mm),
            ]))
            continue
        try:
            image_buffer = BytesIO(image_content)
            image_width, image_height = ImageReader(image_buffer).getSize()
        except (OSError, ValueError) as exc:
            raise HTTPException(
                status_code=500,
                detail="A stored screenshot could not be read while generating the report.",
            ) from exc
        scale = min(document.width / image_width, 145 * mm / image_height)
        image = ReportImage(
            BytesIO(image_content),
            width=image_width * scale,
            height=image_height * scale,
        )
        story.append(KeepTogether([
            heading,
            caption,
            Spacer(1, 2 * mm),
            image,
            Spacer(1, 6 * mm),
        ]))

    document.build(story)
    safe_profile_id = re.sub(r"[^A-Za-z0-9_-]", "_", profile.id)
    filename = f"profile-{safe_profile_id}-report.pdf"
    return Response(
        content=buffer.getvalue(),
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "private, no-store",
        },
    )


@app.delete("/api/profiles/{profile_id}")
def delete_profile(
    profile_id: str,
    _: DashboardSession = Depends(require_dashboard),
    db: Session = Depends(get_db),
):
    profile = db.query(Profile).filter(Profile.id == profile_id).first()
    if not profile:
        raise HTTPException(status_code=404, detail="Profile not found")
    if profile.status == "RUNNING" or profile.active_run_id is not None:
        raise HTTPException(
            status_code=409,
            detail="Stop the profile before deleting it",
        )

    for screenshot in profile.screenshots:
        if not screenshot.cloudinary_public_id:
            continue
        try:
            cloudinary_destroy(screenshot.cloudinary_public_id)
        except HTTPException:
            raise
        except (cloudinary.exceptions.Error, RuntimeError) as exc:
            logger.exception(
                "Could not delete Cloudinary screenshot %s while deleting profile %s",
                screenshot.id,
                profile_id,
            )
            raise HTTPException(
                status_code=502,
                detail="A Cloudinary screenshot could not be deleted; the profile was kept.",
            ) from exc

    screenshot_dir = profile_upload_dir(profile.id)
    run_ids = [
        row[0] for row in db.query(ProfileRun.run_id).filter(
            ProfileRun.profile_id == profile_id
        ).all()
    ]
    if run_ids:
        db.query(ProfileRunEvent).filter(ProfileRunEvent.run_id.in_(run_ids)).delete(
            synchronize_session=False
        )
        db.query(ProfileRun).filter(ProfileRun.run_id.in_(run_ids)).delete(
            synchronize_session=False
        )
    db.query(ProfileNotification).filter(
        ProfileNotification.profile_id == profile_id
    ).delete(synchronize_session=False)
    release_city_watch_leases(db, profile_id)
    db.delete(profile)
    db.commit()
    try:
        shutil.rmtree(screenshot_dir)
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise HTTPException(
            status_code=500,
            detail="Profile was deleted, but its screenshot files could not be removed",
        ) from exc
    broadcast_sse("profile_update", {"id": profile_id, "deleted": True})
    return {"message": "Profile deleted", "profile_id": profile_id}


@app.get("/api/profile", response_model=RunnerProfileResponse)
def get_runner_profile(
    id: str = Query(..., description="Applicant profile ID"),
    _: None = Depends(verify_bearer_token),
    db: Session = Depends(get_db),
):
    profile = db.query(Profile).filter(Profile.id == id).first()
    if not profile:
        return RunnerProfileResponse(enabled=False, profile=None)

    enabled = profile.status == "RUNNING"
    role = "FOLLOWER"
    dates_open = False
    if enabled:
        now = datetime.now(timezone.utc)
        watch = get_or_create_city_watch(
            db,
            profile.city or "New Delhi",
            profile.service_match,
            lock=True,
        )
        role = elect_city_watch_role(db, profile, watch, now)
        dates_open = bool(
            watch.dates_open_until
            and now < utc_datetime(watch.dates_open_until)
        )
        db.commit()
    return RunnerProfileResponse(
        enabled=enabled,
        profile=ProfileResponse.model_validate(profile),
        role=role,
        dates_open=dates_open,
    )


@app.post("/api/city/dates-open")
def broadcast_city_dates_open(
    payload: CityDatesOpenRequest,
    _: None = Depends(verify_bearer_token),
    db: Session = Depends(get_db),
):
    profile = db.query(Profile).filter(Profile.id == payload.profile_id).first()
    if not profile or profile.status != "RUNNING":
        raise HTTPException(status_code=409, detail="Only a running profile may signal dates")
    if profile.city != payload.city or profile.service_match != payload.service_match:
        raise HTTPException(status_code=409, detail="Signal scope does not match the profile")

    watch = get_or_create_city_watch(db, payload.city, payload.service_match, lock=True)
    now = datetime.now(timezone.utc)
    current_master = (
        watch.master_profile_id == profile.id
        and city_watch_master_is_active(db, watch, now)
    )
    active_signal = bool(
        watch.dates_open_until and now < utc_datetime(watch.dates_open_until)
    )
    if not current_master and empty_confirmation_is_recent(watch, now) and not active_signal:
        raise HTTPException(status_code=409, detail="Only the active master may signal dates")

    watch.dates_open_until = now + timedelta(minutes=5)
    watch.empty_confirmed_at = None
    if watch.master_profile_id == profile.id:
        watch.master_profile_id = None
        watch.master_heartbeat_at = None
    db.commit()
    return {
        "ok": True,
        "dates_open_until": watch.dates_open_until.isoformat(),
    }


@app.post("/api/city/empty-confirmed")
def confirm_city_empty_calendar(
    payload: CityDatesOpenRequest,
    _: None = Depends(verify_bearer_token),
    db: Session = Depends(get_db),
):
    profile = db.query(Profile).filter(Profile.id == payload.profile_id).first()
    if not profile or profile.status != "RUNNING":
        raise HTTPException(status_code=409, detail="Only a running profile may confirm an empty calendar")
    if profile.city != payload.city or profile.service_match != payload.service_match:
        raise HTTPException(status_code=409, detail="Confirmation scope does not match the profile")

    watch = get_or_create_city_watch(db, payload.city, payload.service_match, lock=True)
    now = datetime.now(timezone.utc)
    watch.empty_confirmed_at = now
    if not city_watch_master_is_active(db, watch, now):
        watch.master_profile_id = profile.id
        watch.master_heartbeat_at = now
    db.commit()
    return {"ok": True, "empty_confirmed_at": now.isoformat()}


@app.get("/api/city/status")
def get_city_watch_status(
    city: str = Query(..., min_length=1, max_length=100),
    service_match: str = Query(..., min_length=1, max_length=100),
    profile_id: str = Query(..., min_length=1, max_length=100),
    _: None = Depends(verify_bearer_token),
    db: Session = Depends(get_db),
):
    profile = db.query(Profile).filter(Profile.id == profile_id).first()
    if not profile or profile.status != "RUNNING":
        raise HTTPException(status_code=409, detail="Only a running profile may check city status")
    if profile.city != city or profile.service_match != service_match:
        raise HTTPException(status_code=409, detail="Status scope does not match the profile")

    now = datetime.now(timezone.utc)
    watch = get_or_create_city_watch(db, city, service_match, lock=True)
    role = elect_city_watch_role(db, profile, watch, now)
    dates_open = bool(
        watch.dates_open_until
        and now < utc_datetime(watch.dates_open_until)
    )
    has_active_master = city_watch_master_is_active(db, watch, now)
    db.commit()
    return {
        "dates_open": dates_open,
        "has_active_master": has_active_master,
        "role": role,
    }


@app.post("/api/profile/status", response_model=ProfileResponse)
def update_profile_status(
    payload: StatusUpdateRequest,
    background_tasks: BackgroundTasks,
    _: None = Depends(verify_bearer_token),
    db: Session = Depends(get_db),
):
    profile = db.query(Profile).filter(Profile.id == payload.id).first()
    if not profile:
        raise HTTPException(status_code=404, detail="Profile not found")

    if payload.status == "RUNNING" and profile.status != "RUNNING":
        raise HTTPException(status_code=409, detail="Profile is no longer RUNNING")

    if payload.live_logs is not None:
        profile.live_logs = payload.live_logs[-8000:]
    if payload.current_stage is not None:
        profile.current_stage = payload.current_stage
    if payload.captcha_armed is not None:
        profile.captcha_armed = payload.captcha_armed
    if payload.poll_ms is not None:
        profile.poll_ms = payload.poll_ms
    profile.last_heartbeat_at = datetime.now(timezone.utc)

    run_id = payload.active_run_id or profile.active_run_id
    if run_id:
        run_exists = db.query(ProfileRun.run_id).filter(ProfileRun.run_id == run_id).first()
        if payload.event_type:
            add_run_event(
                db,
                profile,
                run_id,
                payload.event_type,
                payload.message or payload.event_type.replace("_", " ").title(),
            )
        elif not run_exists and payload.status == "RUNNING":
            add_run_event(db, profile, run_id, "BOT_STARTED", "Runner started.")
        elif run_exists and payload.status in ("BOOKED", "STOPPED", "ERROR"):
            add_run_event(
                db,
                profile,
                run_id,
                payload.status,
                payload.error_message or payload.status.replace("_", " ").title(),
            )

    profile.status = payload.status
    if payload.active_run_id is not None:
        profile.active_run_id = payload.active_run_id
    if payload.status in ("BOOKED", "STOPPED", "ERROR"):
        profile.active_run_id = None
        profile.captcha_armed = False
        profile.poll_ms = None
        profile.current_stage = payload.status
        finish_run(db, run_id, payload.status)
        release_city_watch_leases(db, profile.id)

    event_type = payload.event_type
    event_message = payload.message
    notification = None
    if event_type is None and payload.status == "BOOKED":
        event_type = "BOOKED"
        event_message = event_message or "Appointment booking confirmed."
    elif event_type is None and payload.status == "ERROR":
        event_type = "ERROR"
        event_message = event_message or payload.error_message or "The runner reported an error."
    if event_type:
        event_message = event_message or event_type.replace("_", " ").title()
        notification = add_notification(
            db,
            profile.id,
            event_type,
            event_message,
        )

    db.commit()
    if notification:
        notification_response = ProfileNotificationResponse.model_validate(notification)
        if notification_response.event_type in PUSH_ALERT_PREFERENCES:
            background_tasks.add_task(
                send_push_for_notification,
                notification_response.id,
            )
    db.refresh(profile)
    broadcast_sse(
        "profile_update",
        {
            "id": profile.id,
            "status": profile.status,
            "current_stage": profile.current_stage,
            "captcha_armed": profile.captcha_armed,
            "poll_ms": profile.poll_ms,
            "event_type": event_type,
            "has_logs": payload.live_logs is not None,
        },
    )
    return profile


@app.post("/api/start/{profile_id}")
async def start_profile_monitor(
    profile_id: str,
    background_tasks: BackgroundTasks,
    _: DashboardSession = Depends(require_dashboard),
    db: Session = Depends(get_db),
):
    profile = db.query(Profile).filter(Profile.id == profile_id).first()
    if not profile:
        raise HTTPException(status_code=404, detail="Profile not found")
    if profile.status == "RUNNING" or profile.active_run_id is not None:
        raise HTTPException(status_code=409, detail="Stop the existing run before starting again")
    if profile.status == "BOOKED":
        raise HTTPException(status_code=409, detail="A BOOKED profile cannot be started")
    readiness = readiness_for(profile)
    if not readiness["ready"]:
        issues = [check["label"] for check in readiness["checks"] if not check["passed"]]
        raise HTTPException(
            status_code=409,
            detail=f"Resolve booking readiness checks before starting: {', '.join(issues)}",
        )

    dispatch_url = (
        f"https://api.github.com/repos/{GH_OWNER}/{GH_REPO}"
        f"/actions/workflows/{GH_WORKFLOW_FILE}/dispatches"
    )
    runs_url = (
        f"https://api.github.com/repos/{GH_OWNER}/{GH_REPO}"
        f"/actions/workflows/{GH_WORKFLOW_FILE}/runs"
    )
    headers = github_headers()
    previous_status = profile.status
    previous_run_id = profile.active_run_id
    profile.status = "RUNNING"
    profile.active_run_id = None
    profile.current_stage = "STARTING"
    profile.captcha_armed = False
    profile.poll_ms = None
    profile.last_heartbeat_at = datetime.now(timezone.utc)
    LAST_AUTO_DISPATCH[profile_id] = time.monotonic()
    db.commit()

    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            previous_ids = set()
            previous_runs = await client.get(
                runs_url,
                headers=headers,
                params={"event": "workflow_dispatch", "branch": GH_REF, "per_page": 100},
            )
            if previous_runs.status_code == 200:
                previous_ids = {
                    str(run["id"])
                    for run in previous_runs.json().get("workflow_runs", [])
                    if "id" in run
                }

            resp = await client.post(
                dispatch_url,
                headers=headers,
                json={"ref": GH_REF, "inputs": {"profile_id": profile_id}},
            )
            if resp.status_code not in (200, 201, 204):
                raise HTTPException(
                    status_code=502,
                    detail=f"GitHub workflow dispatch failed ({resp.status_code}): {resp.text}",
                )

            run_id: Optional[str] = None
            for _ in range(10):
                runs_resp = await client.get(
                    runs_url,
                    headers=headers,
                    params={"event": "workflow_dispatch", "branch": GH_REF, "per_page": 100},
                )
                if runs_resp.status_code == 200:
                    matching_run = next(
                        (
                            run for run in runs_resp.json().get("workflow_runs", [])
                            if run.get("display_title") == f"Profile {profile_id}"
                            and str(run.get("id")) not in previous_ids
                        ),
                        None,
                    )
                    if matching_run:
                        run_id = str(matching_run["id"])
                        break
                await asyncio.sleep(1)
    except Exception:
        db.refresh(profile)
        if profile.status == "RUNNING":
            profile.status = previous_status
            profile.active_run_id = previous_run_id
            profile.current_stage = "IDLE"
            db.commit()
        raise

    db.refresh(profile)
    if profile.status == "RUNNING" and run_id:
        profile.active_run_id = run_id
        add_run_event(db, profile, run_id, "BOT_STARTED", "Workflow dispatched; runner starting.")
    notification = add_notification(
        db,
        profile.id,
        "BOT_STARTED",
        "Workflow dispatched; monitoring is starting.",
    )
    db.commit()
    notification_response = ProfileNotificationResponse.model_validate(notification)
    if notification_response.event_type in PUSH_ALERT_PREFERENCES:
        background_tasks.add_task(
            send_push_for_notification,
            notification_response.id,
        )
    db.refresh(profile)
    broadcast_sse("profile_update", {"id": profile.id, "status": profile.status, "current_stage": profile.current_stage})

    return {
        "message": "Workflow dispatched",
        "profile_id": profile.id,
        "status": profile.status,
        "active_run_id": profile.active_run_id,
    }


@app.post("/api/stop/{profile_id}")
async def stop_profile_monitor(
    profile_id: str,
    background_tasks: BackgroundTasks,
    _: DashboardSession = Depends(require_dashboard),
    db: Session = Depends(get_db),
):
    profile = db.query(Profile).filter(Profile.id == profile_id).first()
    if not profile:
        raise HTTPException(status_code=404, detail="Profile not found")

    run_id_to_cancel = profile.active_run_id
    profile.status = "STOPPED"
    profile.active_run_id = None
    profile.current_stage = "STOPPED"
    profile.captcha_armed = False
    profile.poll_ms = None
    release_city_watch_leases(db, profile.id)
    add_run_event(
        db,
        profile,
        run_id_to_cancel,
        "BOT_STOPPED",
        "Stop requested from the dashboard.",
    )
    finish_run(db, run_id_to_cancel, "STOPPED")
    notification = add_notification(
        db,
        profile.id,
        "BOT_STOPPED",
        "Stop requested from the dashboard.",
    )
    db.commit()
    notification_response = ProfileNotificationResponse.model_validate(notification)
    if notification_response.event_type in PUSH_ALERT_PREFERENCES:
        background_tasks.add_task(
            send_push_for_notification,
            notification_response.id,
        )
    db.refresh(profile)
    broadcast_sse("profile_update", {"id": profile.id, "status": profile.status, "current_stage": profile.current_stage})

    cancel_result = None
    if run_id_to_cancel:
        cancel_url = (
            f"https://api.github.com/repos/{GH_OWNER}/{GH_REPO}"
            f"/actions/runs/{run_id_to_cancel}/cancel"
        )
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(cancel_url, headers=github_headers())
            if resp.status_code not in (202, 409):
                raise HTTPException(
                    status_code=502,
                    detail=f"GitHub run cancellation failed ({resp.status_code}): {resp.text}",
                )
            cancel_result = {"run_id": run_id_to_cancel, "status_code": resp.status_code}

    return {
        "message": "Profile stopped",
        "profile_id": profile.id,
        "status": profile.status,
        "cancel_result": cancel_result,
    }


ACTIVE_GH_STATUSES = {"queued", "in_progress", "waiting", "pending", "requested"}


async def list_active_github_profile_ids(client: httpx.AsyncClient) -> Optional[set[str]]:
    """Returns profile IDs that currently have an active GitHub Actions run, or None on API failure."""
    runs_url = (
        f"https://api.github.com/repos/{GH_OWNER}/{GH_REPO}"
        f"/actions/workflows/{GH_WORKFLOW_FILE}/runs"
    )
    try:
        resp = await client.get(
            runs_url,
            headers=github_headers(),
            params={"branch": GH_REF, "per_page": 50},
        )
        if resp.status_code != 200:
            logger.warning("GitHub active-runs check returned HTTP %s", resp.status_code)
            return None
        active_ids: set[str] = set()
        for run in resp.json().get("workflow_runs", []):
            if run.get("status") in ACTIVE_GH_STATUSES:
                title = (run.get("display_title") or "").strip()
                if title.startswith("Profile "):
                    active_ids.add(title.removeprefix("Profile ").strip())
        return active_ids
    except Exception as exc:
        logger.warning("GitHub active-runs check failed: %s", exc)
        return None


async def auto_recover_profile(
    profile_id: str,
    reason: str,
    delay_seconds: float = 0.0,
) -> None:
    if not (GH_PAT and GH_OWNER and GH_REPO):
        return

    lock = RECOVERY_LOCKS.setdefault(profile_id, asyncio.Lock())
    async with lock:
        if delay_seconds > 0:
            await asyncio.sleep(delay_seconds)

        now_mono = time.monotonic()
        if now_mono - LAST_AUTO_DISPATCH.get(profile_id, 0.0) < RECOVERY_COOLDOWN_SECONDS:
            return

        history = AUTO_RESTART_HISTORY.setdefault(profile_id, deque())
        while history and now_mono - history[0] > RECOVERY_WINDOW_SECONDS:
            history.popleft()
        if len(history) >= RECOVERY_MAX_PER_WINDOW:
            if now_mono - LAST_RATE_LIMIT_ALERT.get(profile_id, 0.0) >= RECOVERY_WINDOW_SECONDS:
                LAST_RATE_LIMIT_ALERT[profile_id] = now_mono
                msg = (
                    f"Auto-recovery paused for profile {profile_id}: restarted "
                    f"{RECOVERY_MAX_PER_WINDOW} times in {int(RECOVERY_WINDOW_SECONDS // 60)}m "
                    f"({reason}). Check GitHub Actions status or billing."
                )
                logger.error(msg)
                with SessionLocal() as db:
                    note = add_notification(db, profile_id, "ERROR", msg)
                    db.commit()
                    note_id = note.id
                await run_in_threadpool(send_push_for_notification, note_id)
            return

        with SessionLocal() as db:
            profile = db.query(Profile).filter(Profile.id == profile_id).first()
            if not profile or profile.status != "RUNNING":
                return

        dispatch_url = (
            f"https://api.github.com/repos/{GH_OWNER}/{GH_REPO}"
            f"/actions/workflows/{GH_WORKFLOW_FILE}/dispatches"
        )
        async with httpx.AsyncClient(timeout=20.0) as client:
            active_ids = await list_active_github_profile_ids(client)
            if active_ids is None:
                return  # GitHub API unreachable; never blind-dispatch
            if profile_id in active_ids:
                return  # Replacement run is already queued or running

            # Re-verify profile wasn't stopped while querying GitHub
            with SessionLocal() as db:
                profile = db.query(Profile).filter(Profile.id == profile_id).first()
                if not profile or profile.status != "RUNNING":
                    return

            resp = await client.post(
                dispatch_url,
                headers=github_headers(),
                json={"ref": GH_REF, "inputs": {"profile_id": profile_id}},
            )
            if resp.status_code not in (200, 201, 204):
                logger.error(
                    "Auto-recovery dispatch failed for profile %s (HTTP %s): %s",
                    profile_id,
                    resp.status_code,
                    resp.text[:300],
                )
                return

        now_mono = time.monotonic()
        LAST_AUTO_DISPATCH[profile_id] = now_mono
        history.append(now_mono)
        msg = f"Auto-recovered runner ({reason}); fresh workflow dispatched."
        logger.warning("Profile %s: %s", profile_id, msg)

        note_id = None
        with SessionLocal() as db:
            profile = db.query(Profile).filter(Profile.id == profile_id).first()
            if profile and profile.status == "RUNNING":
                profile.active_run_id = None
                profile.current_stage = "RECOVERING"
                profile.last_heartbeat_at = datetime.now(timezone.utc)
                note = add_notification(db, profile_id, "BOT_STARTED", msg)
                db.commit()
                note_id = note.id
                broadcast_sse(
                    "profile_update",
                    {"id": profile.id, "status": profile.status, "current_stage": profile.current_stage},
                )
        if note_id:
            await run_in_threadpool(send_push_for_notification, note_id)


async def runner_watchdog_loop() -> None:
    """Layer 3 supervisor: checks every 30s for RUNNING profiles whose runner vanished."""
    await asyncio.sleep(45)
    while True:
        try:
            if GH_PAT and GH_OWNER and GH_REPO:
                now = datetime.now(timezone.utc)
                now_mono = time.monotonic()
                stale_ids: list[str] = []

                with SessionLocal() as db:
                    running = db.query(Profile).filter(Profile.status == "RUNNING").all()
                    for p in running:
                        if now_mono - LAST_AUTO_DISPATCH.get(p.id, 0.0) < WATCHDOG_STALE_SECONDS:
                            continue
                        if p.last_heartbeat_at is not None:
                            age = (now - utc_datetime(p.last_heartbeat_at)).total_seconds()
                            if age > WATCHDOG_STALE_SECONDS:
                                stale_ids.append(p.id)
                        elif p.updated_at is not None:
                            age = (now - utc_datetime(p.updated_at)).total_seconds()
                            if age > WATCHDOG_STALE_SECONDS + 30:
                                stale_ids.append(p.id)

                if stale_ids:
                    async with httpx.AsyncClient(timeout=20.0) as client:
                        active_ids = await list_active_github_profile_ids(client)
                    if active_ids is not None:
                        for pid in stale_ids:
                            if pid not in active_ids:
                                await auto_recover_profile(
                                    pid,
                                    f"no heartbeat >{WATCHDOG_STALE_SECONDS}s and no active GitHub run",
                                    delay_seconds=0.0,
                                )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Runner watchdog cycle failed")

        await asyncio.sleep(30)


@app.get("/health", include_in_schema=False)
def health_check():
    return {"ok": True}


@app.post("/api/github/webhook", include_in_schema=False)
async def github_workflow_webhook(
    request: Request,
    x_github_event: Optional[str] = Header(default=None),
    x_hub_signature_256: Optional[str] = Header(default=None),
):
    if not GH_WEBHOOK_SECRET:
        raise HTTPException(status_code=503, detail="GH_WEBHOOK_SECRET is not configured")

    body = await request.body()
    expected_sig = "sha256=" + hmac.new(
        GH_WEBHOOK_SECRET.encode("utf-8"),
        body,
        hashlib.sha256,
    ).hexdigest()
    if not x_hub_signature_256 or not hmac.compare_digest(expected_sig, x_hub_signature_256):
        raise HTTPException(status_code=401, detail="Invalid webhook signature")

    if x_github_event == "ping":
        return {"ok": True, "event": "ping"}
    if x_github_event != "workflow_run":
        return {"ok": True, "ignored": x_github_event}

    try:
        payload = json.loads(body.decode("utf-8"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid JSON payload") from exc

    if payload.get("action") != "completed":
        return {"ok": True, "ignored_action": payload.get("action")}

    wf_run = payload.get("workflow_run") or {}
    wf_path = (wf_run.get("path") or "").strip()
    wf_name = (wf_run.get("name") or "").strip()
    if wf_name != "check-slots" and not wf_path.endswith(f"/{GH_WORKFLOW_FILE}"):
        return {"ok": True, "ignored_workflow": wf_name or wf_path}

    run_id = str(wf_run.get("id") or "")
    conclusion = (wf_run.get("conclusion") or "unknown").strip()
    title = (wf_run.get("display_title") or "").strip()

    profile_id: Optional[str] = None
    with SessionLocal() as db:
        if run_id:
            by_run = db.query(Profile.id).filter(Profile.active_run_id == run_id).first()
            if by_run:
                profile_id = by_run[0]
        if not profile_id and title.startswith("Profile "):
            candidate = title.removeprefix("Profile ").strip()
            exists = db.query(Profile.id).filter(Profile.id == candidate).first()
            if exists:
                profile_id = exists[0]

    if not profile_id:
        return {"ok": True, "matched": False}

    # Wait briefly so check.yml's own self-chain can queue first; if not queued, Render dispatches immediately
    delay = 12.0 if conclusion == "success" else 5.0
    asyncio.create_task(
        auto_recover_profile(
            profile_id,
            f"GitHub run {run_id} ended ({conclusion})",
            delay_seconds=delay,
        )
    )
    return {"ok": True, "matched": True, "profile_id": profile_id, "conclusion": conclusion}


@app.get("/profile/{profile_id}", include_in_schema=False)
def profile_page(profile_id: str):
    return FileResponse(STATIC_DIR / "profile.html", headers={"Cache-Control": "no-store"})


@app.get("/", include_in_schema=False)
def dashboard_page():
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-store"})


app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="dashboard")