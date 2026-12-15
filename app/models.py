import json
from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(50), unique=True, index=True)
    full_name: Mapped[str] = mapped_column(String(100))
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(20))  # "admin" | "manager"
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Supplier(Base):
    __tablename__ = "suppliers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    # --- registration ---
    name: Mapped[str] = mapped_column(String(150), index=True)
    contact_person: Mapped[str] = mapped_column(String(100), default="")
    email: Mapped[str] = mapped_column(String(150), default="")
    phone: Mapped[str] = mapped_column(String(30), default="")
    registration_number: Mapped[str] = mapped_column(String(60), unique=True, index=True)
    category: Mapped[str] = mapped_column(String(60), index=True)
    location: Mapped[str] = mapped_column(String(150), default="")

    # --- document verification ---
    business_registration_valid: Mapped[bool] = mapped_column(Boolean, default=False)
    gst_submitted: Mapped[bool] = mapped_column(Boolean, default=False)
    license_submitted: Mapped[bool] = mapped_column(Boolean, default=False)
    quality_cert_submitted: Mapped[bool] = mapped_column(Boolean, default=False)
    env_cert_submitted: Mapped[bool] = mapped_column(Boolean, default=False)

    # --- assessment ---
    delivery_on_time_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    quality_rating: Mapped[int | None] = mapped_column(Integer, nullable=True)
    quality_complaints: Mapped[int | None] = mapped_column(Integer, nullable=True)
    financial_stability: Mapped[str | None] = mapped_column(String(20), nullable=True)
    compliance_status: Mapped[str | None] = mapped_column(String(30), nullable=True)
    assessment_notes: Mapped[str] = mapped_column(Text, default="")
    assessed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    assessed_by: Mapped[str] = mapped_column(String(100), default="")

    # --- risk engine output ---
    risk_score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    risk_level: Mapped[str] = mapped_column(String(20), default="Not Assessed", index=True)
    risk_explanation: Mapped[str] = mapped_column(Text, default="")

    # --- approval workflow ---
    approval_status: Mapped[str] = mapped_column(String(30), default="Pending", index=True)
    decision_note: Mapped[str] = mapped_column(Text, default="")
    decided_by: Mapped[str] = mapped_column(String(100), default="")
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    created_by: Mapped[str] = mapped_column(String(100), default="")

    logs: Mapped[list["ActivityLog"]] = relationship(
        back_populates="supplier", cascade="all, delete-orphan",
        order_by="ActivityLog.id.desc()",
    )

    @property
    def is_assessed(self) -> bool:
        return self.assessed_at is not None

    @property
    def explanation(self) -> dict:
        try:
            return json.loads(self.risk_explanation) if self.risk_explanation else {}
        except ValueError:
            return {}

    @property
    def docs_missing(self) -> list[str]:
        missing = []
        if not self.business_registration_valid:
            missing.append("Valid business registration")
        if not self.gst_submitted:
            missing.append("GST registration")
        if not self.license_submitted:
            missing.append("Business licence")
        if not self.quality_cert_submitted:
            missing.append("Quality certification (ISO 9001 / IATF 16949)")
        return missing


class ActivityLog(Base):
    __tablename__ = "activity_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    supplier_id: Mapped[int] = mapped_column(ForeignKey("suppliers.id"), index=True)
    user_name: Mapped[str] = mapped_column(String(100))
    action: Mapped[str] = mapped_column(String(60))
    detail: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    supplier: Mapped[Supplier] = relationship(back_populates="logs")
