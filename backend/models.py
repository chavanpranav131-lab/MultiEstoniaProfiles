from sqlalchemy import Column, DateTime, String, func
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