from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, func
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

    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    screenshots = relationship(
        "ProfileScreenshot",
        back_populates="profile",
        cascade="all, delete-orphan",
        order_by="ProfileScreenshot.created_at.desc()",
    )


class ProfileNotification(Base):
    __tablename__ = "profile_notifications"
    __table_args__ = {"sqlite_autoincrement": True}

    id = Column(Integer, primary_key=True, index=True)
    profile_id = Column(String, ForeignKey("profiles.id"), nullable=False, index=True)
    event_type = Column(String(40), nullable=False)
    message = Column(String(500), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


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
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    profile = relationship("Profile", back_populates="screenshots")