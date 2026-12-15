"""
Automatic Excel snapshot.

Whenever suppliers, users or activity logs change and the transaction commits,
the workbook at EXCEL_AUTOSAVE_PATH (default: data/suppliers_live.xlsx) is
rewritten with the latest data. No export click needed.

Disabled on Vercel (read-only / temporary filesystem) or with EXCEL_AUTOSAVE=0.
"""
import logging
import os
import threading

from sqlalchemy import event, select

from .database import SessionLocal
from .excel_io import build_export

logger = logging.getLogger("autosave")
_lock = threading.Lock()
RISK_LEVELS = ["Low", "Medium", "High", "Not Assessed"]


def enabled() -> bool:
    return os.getenv("EXCEL_AUTOSAVE", "1") != "0" and not os.getenv("VERCEL")


def target_path() -> str:
    return os.path.abspath(os.getenv("EXCEL_AUTOSAVE_PATH", os.path.join("data", "suppliers_live.xlsx")))


def _snapshot_bytes() -> bytes:
    from .models import Supplier, User

    db = SessionLocal()
    try:
        suppliers = db.scalars(select(Supplier).order_by(Supplier.created_at.desc())).all()
        users = db.scalars(select(User).order_by(User.id)).all()
        stats = {
            "total": len(suppliers),
            "approved": sum(s.approval_status == "Approved" for s in suppliers),
            "pending": sum(s.approval_status in ("Pending", "Documents Requested") for s in suppliers),
            "rejected": sum(s.approval_status == "Rejected" for s in suppliers),
            "high_risk": sum(s.risk_level == "High" for s in suppliers),
        }
        distribution = {lvl: sum(s.risk_level == lvl for s in suppliers) for lvl in RISK_LEVELS}
        return build_export(suppliers, stats, distribution, users)
    finally:
        db.close()


def sync_now() -> bool:
    """Rewrite the workbook. Never raises: a failed save must not break the web request."""
    if not enabled():
        return False
    with _lock:
        path = target_path()
        tmp = path + ".tmp"
        try:
            data = _snapshot_bytes()
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(tmp, "wb") as fh:
                fh.write(data)
            os.replace(tmp, path)  # atomic: readers never see a half-written file
            return True
        except PermissionError:
            logger.warning("Excel autosave skipped: %s is open in Excel. Close it (or open a copy); "
                           "it refreshes on the next change.", path)
        except Exception:  # noqa: BLE001
            logger.exception("Excel autosave failed")
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        return False


def install():
    """Hook SQLAlchemy so any committed change to suppliers/users/logs triggers a snapshot."""
    from .models import ActivityLog, Supplier, User

    tracked = (Supplier, User, ActivityLog)

    @event.listens_for(SessionLocal, "after_flush")
    def _mark(session, flush_context):
        if any(isinstance(o, tracked) for o in (*session.new, *session.dirty, *session.deleted)):
            session.info["excel_dirty"] = True

    @event.listens_for(SessionLocal, "after_commit")
    def _sync(session):
        if session.info.pop("excel_dirty", False):
            sync_now()

    @event.listens_for(SessionLocal, "after_rollback")
    def _clear(session):
        session.info.pop("excel_dirty", None)
