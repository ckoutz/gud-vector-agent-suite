from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from gvas.infrastructure.models import Base


class PilotFamilyRecord(Base):
    """A pilot family: its one-time signup code, then the key its setup page holds."""

    __tablename__ = "pilot_families"

    business_id: Mapped[UUID] = mapped_column(
        ForeignKey("businesses.id", ondelete="CASCADE"), primary_key=True
    )
    code_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    code_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    setup_key_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    joined_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: paid, unpaid or cancelled, from Stripe's events; None until the first.
    payment_status: Mapped[str | None] = mapped_column(String(16))
    stripe_customer_id: Mapped[str | None] = mapped_column(String(255))
    stripe_subscription_id: Mapped[str | None] = mapped_column(String(255), index=True)
    #: When Stripe made the event behind payment_status; older events are ignored.
    payment_event_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
