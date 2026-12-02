from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field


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

    model_config = {"from_attributes": True}


class ProfileScreenshotResponse(BaseModel):
    id: int
    stage: str
    caption: Optional[str] = None
    image_url: str
    created_at: datetime

    model_config = {"from_attributes": True}


class ProfileDetailResponse(ProfileResponse):
    screenshots: list[ProfileScreenshotResponse] = Field(default_factory=list)


class RunnerProfileResponse(BaseModel):
    enabled: bool
    profile: Optional[ProfileResponse] = None


class StatusUpdateRequest(BaseModel):
    id: str
    status: Literal["BOOKED", "ERROR", "RUNNING", "STOPPED"]
    active_run_id: Optional[str] = None
    error_message: Optional[str] = None
    event_type: Optional[
        Literal[
            "SLOT_DETECTED",
            "CAPTCHA_SOLVED",
            "CAPTCHA_RETRY",
            "BOOKED",
            "ERROR",
            "BOT_STARTED",
            "BOT_STOPPED",
        ]
    ] = None
    message: Optional[str] = Field(default=None, max_length=500)


class ProfileNotificationResponse(BaseModel):
    id: int
    profile_id: str
    event_type: str
    message: str
    created_at: datetime

    model_config = {"from_attributes": True}