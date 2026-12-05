from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field, model_validator


ProfileStatus = Literal["STOPPED", "RUNNING", "BOOKED", "ERROR"]


class ProfileCreateUpdate(BaseModel):
    id: str = Field(..., min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")
    first_name: str = Field(..., min_length=1)
    surname: str = Field(..., min_length=1)
    dob: str = Field(..., min_length=10, max_length=10)
    phone: str = Field(..., min_length=5)
    email: str = Field(..., min_length=5)
    visa_app_no: str = Field(..., min_length=1)
    city: str = "New Delhi"
    service_match: str = "Long-stay"
    note_text: str = Field(default="Long-stay visa (D-visa) application", max_length=250)


class ProfileResponse(BaseModel):
    id: str
    first_name: str
    surname: str
    dob: str
    phone: str
    email: str
    visa_app_no: str
    city: str
    service_match: str
    note_text: str
    status: str
    active_run_id: Optional[str] = None
    current_stage: str = "IDLE"
    captcha_armed: bool = False
    poll_ms: Optional[int] = None
    last_heartbeat_at: Optional[datetime] = None

    model_config = {"from_attributes": True}


class ProfileScreenshotResponse(BaseModel):
    id: int
    stage: str
    caption: Optional[str] = None
    image_url: str
    created_at: datetime

    model_config = {"from_attributes": True}


class ReadinessCheck(BaseModel):
    key: str
    label: str
    passed: bool
    message: str


class ReadinessResponse(BaseModel):
    score: int
    ready: bool
    checks: list[ReadinessCheck]


class ProfileDetailResponse(ProfileResponse):
    screenshots: list[ProfileScreenshotResponse] = Field(default_factory=list)
    readiness: ReadinessResponse
    monitor_role: Optional[Literal["MASTER", "FOLLOWER"]] = None


class DashboardProfileResponse(ProfileResponse):
    readiness: ReadinessResponse
    last_activity_at: Optional[datetime] = None
    monitor_role: Optional[Literal["MASTER", "FOLLOWER"]] = None


class CityWatchCoordinationState(BaseModel):
    city: str
    service_match: str
    master_profile_id: Optional[str] = None
    master_heartbeat_at: Optional[datetime] = None
    empty_confirmed_at: Optional[datetime] = None

    model_config = {"from_attributes": True}


class RunnerProfileResponse(BaseModel):
    enabled: bool
    profile: Optional[ProfileResponse] = None
    role: Literal["MASTER", "FOLLOWER"] = "FOLLOWER"
    dates_open: bool = False


class CityDatesOpenRequest(BaseModel):
    city: str = Field(..., min_length=1, max_length=100)
    service_match: str = Field(..., min_length=1, max_length=100)
    profile_id: str = Field(..., min_length=1, max_length=100)


class StatusUpdateRequest(BaseModel):
    id: str
    status: Literal["BOOKED", "ERROR", "RUNNING", "STOPPED"]
    active_run_id: Optional[str] = None
    live_logs: Optional[str] = Field(default=None, max_length=8000)
    current_stage: Optional[str] = Field(default=None, max_length=60)
    captcha_armed: Optional[bool] = None
    poll_ms: Optional[int] = Field(default=None, ge=0, le=60000)
    error_message: Optional[str] = None
    event_type: Optional[
        Literal[
            "SLOT_DETECTED",
            "SLOT_TAKEN",
            "NO_DATES_YET",
            "SESSION_EXPIRED",
            "CAPTCHA_SOLVED",
            "CAPTCHA_RETRY",
            "BOOKED",
            "ERROR",
            "BOT_STARTED",
            "BOT_STOPPED",
        ]
    ] = None
    message: Optional[str] = Field(default=None, max_length=500)
    availability_checked: bool = False
    city: Optional[str] = Field(default=None, max_length=100)
    available_services: list[str] = Field(default_factory=list, max_length=50)


class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=100)
    password: str = Field(..., min_length=1, max_length=200)


class AlertPreferenceResponse(BaseModel):
    slot_detected: bool
    booked: bool
    error: bool
    quiet_start: Optional[str] = None
    quiet_end: Optional[str] = None
    timezone: str

    model_config = {"from_attributes": True}


class AlertPreferenceUpdate(BaseModel):
    slot_detected: bool = True
    booked: bool = True
    error: bool = True
    quiet_start: Optional[str] = Field(default=None, pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    quiet_end: Optional[str] = Field(default=None, pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    timezone: str = Field(default="local", min_length=1, max_length=100)

    @model_validator(mode="after")
    def quiet_hours_are_paired(self):
        if (self.quiet_start is None) != (self.quiet_end is None):
            raise ValueError("Both quiet-hours times must be provided together")
        return self


class PushSubscriptionKeys(BaseModel):
    p256dh: str = Field(..., min_length=1, max_length=255)
    auth: str = Field(..., min_length=1, max_length=255)


class PushSubscriptionCreate(BaseModel):
    endpoint: str = Field(..., min_length=1, max_length=2048, pattern=r"^https://")
    expirationTime: Optional[float] = None
    keys: PushSubscriptionKeys


class PushSubscriptionDelete(BaseModel):
    endpoint: str = Field(..., min_length=1, max_length=2048, pattern=r"^https://")


class PushSubscriptionStored(BaseModel):
    id: int
    endpoint: str
    p256dh: str
    auth: str

    model_config = {"from_attributes": True}


class ProfileRunEventResponse(BaseModel):
    id: int
    event_type: str
    message: str
    created_at: datetime

    model_config = {"from_attributes": True}


class ProfileRunResponse(BaseModel):
    run_id: str
    status: str
    mode: str
    started_at: datetime
    finished_at: Optional[datetime] = None
    events: list[ProfileRunEventResponse] = Field(default_factory=list)

    model_config = {"from_attributes": True}


class ProfileNotificationResponse(BaseModel):
    id: int
    profile_id: str
    event_type: str
    message: str
    created_at: datetime

    model_config = {"from_attributes": True}