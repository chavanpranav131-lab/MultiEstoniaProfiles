from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, JSON, String, func
from sqlalchemy.orm import relationship
from database import Base


class Profile(Base):
    __tablename__ = "profiles"

    id = Column(String, primary_key=True, index=True)  # e.g., "applicant_1"
    first_name = Column(String, nullable=False)
    surname = Column(String, nullable=False)
    dob = Column(String(10), nullable=False)  # DD.MM.YYYY
    phone = Column(String(30), nullable=False)  # e.g., +91...
    email = Column(String(150), nullable=False)
    visa_app_no = Column(String(100), nullable=False)

    city = Column(String(100), nullable=False, default="New Delhi")
    service_match = Column(String(100), nullable=False, default="Long-stay")
    note_text = Column(String(250), nullable=False, default="Long-stay visa (D-visa) application")

    status = Column(String(20), nullable=False, default="STOPPED")  # STOPPED | RUNNING | BOOKED | ERROR
    active_run_id = Column(String(100), nullable=True)
    live_logs = Column(String(8000), nullable=False, default="")
    current_stage = Column(String(60), nullable=False, default="IDLE")
    captcha_armed = Column(Boolean, nullable=False, default=False)
    poll_ms = Column(Integer, nullable=True)
    last_heartbeat_at = Column(DateTime(timezone=True), nullable=True)

    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    screenshots = relationship(
        "ProfileScreenshot",
        back_populates="profile",
        cascade="all, delete-orphan",
        order_by="ProfileScreenshot.created_at.desc()",
    )
    runs = relationship(
        "ProfileRun",
        back_populates="profile",
        cascade="all, delete-orphan",
        order_by="ProfileRun.started_at.desc()",
    )
    availability_observations = relationship(
        "AvailabilityObservation",
        back_populates="profile",
        cascade="all, delete-orphan",
        order_by="AvailabilityObservation.observed_at.desc()",
    )


class ProfileNotification(Base):
    __tablename__ = "profile_notifications"
    __table_args__ = {"sqlite_autoincrement": True}

    id = Column(Integer, primary_key=True, index=True)
    profile_id = Column(String, ForeignKey("profiles.id"), nullable=False, index=True)
    event_type = Column(String(40), nullable=False)
    message = Column(String(500), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class CityWatch(Base):
    __tablename__ = "city_watches"

    city = Column(String(100), primary_key=True)
    service_match = Column(String(100), primary_key=True)
    master_profile_id = Column(String(100), nullable=True, index=True)
    master_heartbeat_at = Column(DateTime(timezone=True), nullable=True)
    dates_open_until = Column(DateTime(timezone=True), nullable=True)
    empty_confirmed_at = Column(DateTime(timezone=True), nullable=True)


class ProfileScreenshot(Base):
    __tablename__ = "profile_screenshots"

    id = Column(Integer, primary_key=True, index=True)
    profile_id = Column(
        String,
        ForeignKey("profiles.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    stage = Column(String(40), nullable=False, default="general")
    caption = Column(String(250), nullable=True)
    image_url = Column(String(500), nullable=False)
    cloudinary_public_id = Column(String(255), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    profile = relationship("Profile", back_populates="screenshots")


class DashboardSession(Base):
    __tablename__ = "dashboard_sessions"

    token_hash = Column(String(64), primary_key=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    expires_at = Column(DateTime(timezone=True), nullable=False, index=True)


class ProfileRun(Base):
    __tablename__ = "profile_runs"

    run_id = Column(String(100), primary_key=True)
    profile_id = Column(String, ForeignKey("profiles.id"), nullable=False, index=True)
    status = Column(String(20), nullable=False, default="RUNNING")
    mode = Column(String(20), nullable=False, default="live")
    started_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    finished_at = Column(DateTime(timezone=True), nullable=True)

    profile = relationship("Profile", back_populates="runs")
    events = relationship(
        "ProfileRunEvent",
        back_populates="run",
        cascade="all, delete-orphan",
        order_by="ProfileRunEvent.created_at",
    )


class ProfileRunEvent(Base):
    __tablename__ = "profile_run_events"

    id = Column(Integer, primary_key=True, index=True)
    run_id = Column(String(100), ForeignKey("profile_runs.run_id"), nullable=False, index=True)
    event_type = Column(String(40), nullable=False)
    message = Column(String(500), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    run = relationship("ProfileRun", back_populates="events")


class AvailabilityObservation(Base):
    __tablename__ = "availability_observations"

    id = Column(Integer, primary_key=True, index=True)
    profile_id = Column(String, ForeignKey("profiles.id"), nullable=False, index=True)
    run_id = Column(String(100), ForeignKey("profile_runs.run_id"), nullable=True, index=True)
    city = Column(String(100), nullable=False)
    available_services = Column(JSON, nullable=False, default=list)
    observed_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), index=True)

    profile = relationship("Profile", back_populates="availability_observations")


class AlertPreference(Base):
    __tablename__ = "alert_preferences"

    id = Column(Integer, primary_key=True)
    slot_detected = Column(Boolean, nullable=False, default=True)
    booked = Column(Boolean, nullable=False, default=True)
    error = Column(Boolean, nullable=False, default=True)
    quiet_start = Column(String(5), nullable=True)
    quiet_end = Column(String(5), nullable=True)
    timezone = Column(String(100), nullable=False, default="local")


class PushSubscription(Base):
    __tablename__ = "push_subscriptions"

    id = Column(Integer, primary_key=True)
    endpoint = Column(String(2048), nullable=False, unique=True, index=True)
    p256dh = Column(String(255), nullable=False)
    auth = Column(String(255), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())