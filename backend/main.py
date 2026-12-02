import asyncio
import os
import re
import shutil
import time
import uuid
from pathlib import Path
from typing import Optional
from urllib.parse import quote

import httpx
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func
from sqlalchemy.orm import Session

from database import Base, engine, get_db
from models import Profile, ProfileNotification, ProfileScreenshot
from schemas import (
    ProfileCreateUpdate,
    ProfileDetailResponse,
    ProfileNotificationResponse,
    ProfileResponse,
    RunnerProfileResponse,
    StatusUpdateRequest,
)


load_dotenv()

Base.metadata.create_all(bind=engine)

app = FastAPI(title="Visa Slot Automation Backend")

UPLOAD_DIR = Path(__file__).parent / "uploads"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
MAX_SCREENSHOT_BYTES = 10 * 1024 * 1024
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
STATIC_DIR = Path(__file__).parent / "static"
app.mount("/uploads", StaticFiles(directory=UPLOAD_DIR), name="uploads")

API_SECRET = os.getenv("API_SECRET", "")
GH_PAT = os.getenv("GH_PAT") or os.getenv("GH_TOKEN", "")
GH_OWNER = os.getenv("GH_OWNER", "")
GH_REPO = os.getenv("GH_REPO", "")
GH_WORKFLOW_FILE = os.getenv("GH_WORKFLOW_FILE", "check.yml")
GH_REF = os.getenv("GH_REF", "main")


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


def add_notification(db: Session, profile_id: str, event_type: str, message: str):
    db.add(
        ProfileNotification(
            profile_id=profile_id,
            event_type=event_type,
            message=message[:500],
        )
    )


def profile_upload_dir(profile_id: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", profile_id):
        raise HTTPException(status_code=400, detail="Invalid profile ID")
    upload_dir = UPLOAD_DIR.resolve()
    profile_dir = (upload_dir / profile_id).resolve()
    if profile_dir.parent != upload_dir:
        raise HTTPException(status_code=400, detail="Invalid profile upload path")
    return profile_dir


@app.post("/api/profiles", response_model=ProfileResponse)
def upsert_profile(payload: ProfileCreateUpdate, db: Session = Depends(get_db)):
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
    return profile


@app.get("/api/profiles", response_model=list[ProfileResponse])
def list_profiles(db: Session = Depends(get_db)):
    return db.query(Profile).order_by(Profile.id).all()


@app.get("/api/profiles/{profile_id}", response_model=ProfileDetailResponse)
def get_profile(profile_id: str, db: Session = Depends(get_db)):
    profile = db.query(Profile).filter(Profile.id == profile_id).first()
    if not profile:
        raise HTTPException(status_code=404, detail="Profile not found")
    return profile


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
        raise HTTPException(status_code=404, detail="Profile not found")
    if photo.content_type != "image/png":
        raise HTTPException(status_code=415, detail="Only PNG screenshots are accepted")

    content = await photo.read(MAX_SCREENSHOT_BYTES + 1)
    await photo.close()
    if len(content) > MAX_SCREENSHOT_BYTES:
        raise HTTPException(status_code=413, detail="Screenshot exceeds the 10 MB limit")
    if not content.startswith(PNG_SIGNATURE):
        raise HTTPException(status_code=415, detail="Uploaded file is not a valid PNG")

    safe_stage = re.sub(r"[^A-Za-z0-9_-]", "", stage)[:40] or "general"
    profile_dir = profile_upload_dir(profile.id)
    filename = f"{int(time.time())}_{safe_stage}_{uuid.uuid4().hex}.png"
    file_path = profile_dir / filename

    try:
        profile_dir.mkdir(parents=True, exist_ok=True)
        with file_path.open("xb") as screenshot_file:
            screenshot_file.write(content)

        screenshot = ProfileScreenshot(
            profile_id=profile.id,
            stage=safe_stage,
            caption=caption,
            image_url=f"/uploads/{quote(profile.id, safe='')}/{filename}",
        )
        db.add(screenshot)
        db.commit()
        db.refresh(screenshot)
    except Exception:
        db.rollback()
        if file_path.exists():
            file_path.unlink()
        raise

    return {
        "ok": True,
        "id": screenshot.id,
        "image_url": screenshot.image_url,
    }


@app.get(
    "/api/profiles/{profile_id}/notifications",
    response_model=list[ProfileNotificationResponse],
)
def list_profile_notifications(
    profile_id: str,
    after_id: int = Query(default=0, ge=0),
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


@app.get("/api/notifications", response_model=list[ProfileNotificationResponse])
def list_notifications(
    after_id: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
):
    return (
        db.query(ProfileNotification)
        .filter(ProfileNotification.id > after_id)
        .order_by(ProfileNotification.id)
        .limit(100)
        .all()
    )


@app.get("/api/notifications/latest-id")
def latest_notification_id(db: Session = Depends(get_db)):
    latest_id = db.query(func.max(ProfileNotification.id)).scalar()
    return {"id": latest_id or 0}


@app.delete("/api/profiles/{profile_id}")
def delete_profile(profile_id: str, db: Session = Depends(get_db)):
    profile = db.query(Profile).filter(Profile.id == profile_id).first()
    if not profile:
        raise HTTPException(status_code=404, detail="Profile not found")
    if profile.status == "RUNNING" or profile.active_run_id is not None:
        raise HTTPException(
            status_code=409,
            detail="Stop the profile before deleting it",
        )

    screenshot_dir = profile_upload_dir(profile.id)
    db.query(ProfileNotification).filter(
        ProfileNotification.profile_id == profile_id
    ).delete(synchronize_session=False)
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
    return RunnerProfileResponse(
        enabled=enabled,
        profile=ProfileResponse.model_validate(profile),
    )


@app.post("/api/profile/status", response_model=ProfileResponse)
def update_profile_status(
    payload: StatusUpdateRequest,
    _: None = Depends(verify_bearer_token),
    db: Session = Depends(get_db),
):
    profile = db.query(Profile).filter(Profile.id == payload.id).first()
    if not profile:
        raise HTTPException(status_code=404, detail="Profile not found")

    if payload.status == "RUNNING" and profile.status != "RUNNING":
        raise HTTPException(status_code=409, detail="Profile is no longer RUNNING")

    profile.status = payload.status
    if payload.active_run_id is not None:
        profile.active_run_id = payload.active_run_id
    if payload.status in ("BOOKED", "STOPPED"):
        profile.active_run_id = None

    event_type = payload.event_type
    event_message = payload.message
    if event_type is None and payload.status == "BOOKED":
        event_type = "BOOKED"
        event_message = event_message or "Appointment booking confirmed."
    elif event_type is None and payload.status == "ERROR":
        event_type = "ERROR"
        event_message = event_message or payload.error_message or "The runner reported an error."
    if event_type:
        add_notification(
            db,
            profile.id,
            event_type,
            event_message or event_type.replace("_", " ").title(),
        )

    db.commit()
    db.refresh(profile)
    return profile


@app.post("/api/start/{profile_id}")
async def start_profile_monitor(
    profile_id: str,
    rehearsal: bool = Query(default=False),
    db: Session = Depends(get_db),
):
    profile = db.query(Profile).filter(Profile.id == profile_id).first()
    if not profile:
        raise HTTPException(status_code=404, detail="Profile not found")
    if profile.status == "RUNNING" or profile.active_run_id is not None:
        raise HTTPException(status_code=409, detail="Stop the existing run before starting again")
    if profile.status == "BOOKED":
        raise HTTPException(status_code=409, detail="A BOOKED profile cannot be started")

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
                json={
                    "ref": GH_REF,
                    "inputs": {
                        "profile_id": profile_id,
                        "rehearsal": "1" if rehearsal else "0",
                    },
                },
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
            db.commit()
        raise

    db.refresh(profile)
    if profile.status == "RUNNING" and run_id:
        profile.active_run_id = run_id
    add_notification(
        db,
        profile.id,
        "BOT_STARTED",
        "Rehearsal dispatched; no appointment will be submitted."
        if rehearsal
        else "Workflow dispatched; monitoring is starting.",
    )
    db.commit()
    db.refresh(profile)

    return {
        "message": "Workflow dispatched",
        "profile_id": profile.id,
        "status": profile.status,
        "active_run_id": profile.active_run_id,
        "rehearsal": rehearsal,
    }


@app.post("/api/stop/{profile_id}")
async def stop_profile_monitor(profile_id: str, db: Session = Depends(get_db)):
    profile = db.query(Profile).filter(Profile.id == profile_id).first()
    if not profile:
        raise HTTPException(status_code=404, detail="Profile not found")

    run_id_to_cancel = profile.active_run_id
    profile.status = "STOPPED"
    profile.active_run_id = None
    add_notification(db, profile.id, "BOT_STOPPED", "Stop requested from the dashboard.")
    db.commit()
    db.refresh(profile)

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


@app.get("/profile/{profile_id}", include_in_schema=False)
def profile_page(profile_id: str):
    return FileResponse(STATIC_DIR / "profile.html")


app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="dashboard")