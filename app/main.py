import json
import os
import re
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from .database import Base, SessionLocal, engine, get_db
from . import autosave
from .excel_io import build_export, build_template, read_workbook
from .models import ActivityLog, Supplier, User, utcnow
from .risk_engine import evaluate_supplier
from .security import hash_password, verify_password

BASE_DIR = Path(__file__).resolve().parent

CATEGORIES = [
    "Raw Materials", "Spare Parts", "Electronic Components", "Castings & Forgings",
    "Tyres & Rubber", "Packaging", "Logistics", "Other",
]
FINANCIAL_OPTIONS = ["Strong", "Moderate", "Weak"]
COMPLIANCE_OPTIONS = ["Compliant", "Partially Compliant", "Non-Compliant"]
RISK_LEVELS = ["Low", "Medium", "High", "Not Assessed"]
STATUSES = ["Pending", "Documents Requested", "Approved", "Rejected"]

app = FastAPI(title="Supplier Due Diligence & Risk Assessment")
app.add_middleware(
    SessionMiddleware,
    secret_key=os.getenv("SECRET_KEY", "dev-only-change-me-in-production"),
    max_age=60 * 60 * 8,
    same_site="lax",
    https_only=bool(os.getenv("VERCEL")),
)
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
templates = Jinja2Templates(directory=BASE_DIR / "templates")
templates.env.globals.update(
    CATEGORIES=CATEGORIES, FINANCIAL_OPTIONS=FINANCIAL_OPTIONS,
    COMPLIANCE_OPTIONS=COMPLIANCE_OPTIONS, RISK_LEVELS=RISK_LEVELS, STATUSES=STATUSES,
)
templates.env.filters["slug"] = lambda v: re.sub(r"[^a-z]+", "-", (v or "").lower()).strip("-")


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
class AuthRedirect(Exception):
    def __init__(self, url: str):
        self.url = url


@app.exception_handler(AuthRedirect)
async def _auth_redirect(request: Request, exc: AuthRedirect):
    return RedirectResponse(exc.url, status_code=303)


@app.exception_handler(StarletteHTTPException)
async def _http_error(request: Request, exc: StarletteHTTPException):
    if request.url.path.startswith("/api/"):
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
    return templates.TemplateResponse(
        request, "error.html",
        {"user": None, "flashes": [], "code": exc.status_code, "message": exc.detail},
        status_code=exc.status_code,
    )


def flash(request: Request, message: str, category: str = "success"):
    request.session.setdefault("flash", []).append([category, message])


def render(request: Request, name: str, user: User | None = None, status_code: int = 200, **ctx):
    flashes = request.session.pop("flash", [])
    ctx.update(user=user, flashes=flashes)
    return templates.TemplateResponse(request, name, ctx, status_code=status_code)


def current_user(request: Request, db: Session = Depends(get_db)) -> User:
    uid = request.session.get("uid")
    user = db.get(User, uid) if uid else None
    if not user or not user.is_active:
        request.session.clear()
        raise AuthRedirect("/login")
    return user


def require_roles(*roles: str):
    def dependency(user: User = Depends(current_user)) -> User:
        if user.role not in roles:
            raise HTTPException(403, "You do not have permission to do that.")
        return user
    return dependency


def get_supplier_or_404(db: Session, supplier_id: int) -> Supplier:
    supplier = db.get(Supplier, supplier_id)
    if not supplier:
        raise HTTPException(404, "Supplier not found.")
    return supplier


def log(db: Session, supplier: Supplier, user: User, action: str, detail: str = ""):
    db.add(ActivityLog(supplier=supplier, user_name=user.full_name, action=action, detail=detail))


def apply_risk(supplier: Supplier) -> dict:
    result = evaluate_supplier(supplier)
    supplier.risk_score = result["score"]
    supplier.risk_level = result["level"]
    supplier.risk_explanation = json.dumps(result)
    return result


def parse_supplier_form(form) -> dict:
    g = lambda k: (form.get(k) or "").strip()
    return {
        "name": g("name"), "contact_person": g("contact_person"), "email": g("email"),
        "phone": g("phone"), "registration_number": g("registration_number").upper(),
        "category": g("category"), "location": g("location"),
        "business_registration_valid": form.get("business_registration_valid") == "on",
        "gst_submitted": form.get("gst_submitted") == "on",
        "license_submitted": form.get("license_submitted") == "on",
        "quality_cert_submitted": form.get("quality_cert_submitted") == "on",
        "env_cert_submitted": form.get("env_cert_submitted") == "on",
    }


def validate_supplier(db: Session, data: dict, exclude_id: int | None = None) -> list[str]:
    errors = []
    if not data["name"]:
        errors.append("Supplier name is required.")
    if not data["registration_number"]:
        errors.append("Registration number is required.")
    if data["category"] not in CATEGORIES:
        errors.append("Please choose a business category.")
    if not data["location"]:
        errors.append("Location is required.")
    if data["email"] and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", data["email"]):
        errors.append("Email address looks invalid.")
    if data["phone"] and not re.match(r"^[+\d][\d\s\-()]{6,}$", data["phone"]):
        errors.append("Phone number looks invalid.")
    if data["registration_number"]:
        q = select(Supplier).where(Supplier.registration_number == data["registration_number"])
        existing = db.scalars(q).first()
        if existing and existing.id != exclude_id:
            errors.append("A supplier with this registration number already exists.")
    return errors


# --------------------------------------------------------------------------
# auth
# --------------------------------------------------------------------------
@app.get("/")
def index(request: Request):
    return RedirectResponse("/dashboard" if request.session.get("uid") else "/login", status_code=303)


@app.get("/login")
def login_page(request: Request):
    if request.session.get("uid"):
        return RedirectResponse("/dashboard", status_code=303)
    return render(request, "login.html")


@app.post("/login")
async def login(request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    username = (form.get("username") or "").strip().lower()
    password = form.get("password") or ""
    user = db.scalars(select(User).where(User.username == username)).first()
    if not user or not user.is_active or not verify_password(password, user.password_hash):
        return render(request, "login.html", status_code=401, error="Invalid username or password.",
                      username=username)
    request.session.clear()
    request.session["uid"] = user.id
    return RedirectResponse("/dashboard", status_code=303)


@app.get("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


# --------------------------------------------------------------------------
# dashboard
# --------------------------------------------------------------------------
@app.get("/dashboard")
def dashboard(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    count = lambda *conds: db.scalar(select(func.count(Supplier.id)).where(*conds)) or 0
    stats = {
        "total": count(),
        "approved": count(Supplier.approval_status == "Approved"),
        "pending": count(Supplier.approval_status.in_(["Pending", "Documents Requested"])),
        "rejected": count(Supplier.approval_status == "Rejected"),
        "high_risk": count(Supplier.risk_level == "High"),
    }
    distribution = {lvl: count(Supplier.risk_level == lvl) for lvl in RISK_LEVELS}
    by_category = db.execute(
        select(Supplier.category, func.count(Supplier.id)).group_by(Supplier.category)
        .order_by(func.count(Supplier.id).desc())
    ).all()
    needs_attention = db.scalars(
        select(Supplier)
        .where(Supplier.approval_status.in_(["Pending", "Documents Requested"]))
        .order_by(Supplier.created_at.desc()).limit(6)
    ).all()
    return render(request, "dashboard.html", user, stats=stats, distribution=distribution,
                  by_category=by_category, needs_attention=needs_attention)


# --------------------------------------------------------------------------
# suppliers: list / filter
# --------------------------------------------------------------------------
def filtered_suppliers(db: Session, q: str = "", category: str = "", risk: str = "",
                       status: str = "") -> list[Supplier]:
    stmt = select(Supplier)
    if q.strip():
        like = f"%{q.strip()}%"
        stmt = stmt.where(or_(Supplier.name.ilike(like), Supplier.registration_number.ilike(like),
                              Supplier.location.ilike(like), Supplier.contact_person.ilike(like)))
    if category:
        stmt = stmt.where(Supplier.category == category)
    if risk:
        stmt = stmt.where(Supplier.risk_level == risk)
    if status:
        stmt = stmt.where(Supplier.approval_status == status)
    return db.scalars(stmt.order_by(Supplier.created_at.desc())).all()


@app.get("/suppliers")
def supplier_list(request: Request, q: str = "", category: str = "", risk: str = "",
                  status: str = "", db: Session = Depends(get_db),
                  user: User = Depends(current_user)):
    suppliers = filtered_suppliers(db, q, category, risk, status)
    return render(request, "suppliers.html", user, suppliers=suppliers,
                  filters={"q": q, "category": category, "risk": risk, "status": status})


# --------------------------------------------------------------------------
# supplier registration + document verification
# --------------------------------------------------------------------------
@app.get("/suppliers/new")
def supplier_new(request: Request, user: User = Depends(current_user)):
    return render(request, "supplier_form.html", user, supplier=None, data={}, errors=[])


@app.post("/suppliers/new")
async def supplier_create(request: Request, db: Session = Depends(get_db),
                          user: User = Depends(current_user)):
    data = parse_supplier_form(await request.form())
    errors = validate_supplier(db, data)
    if errors:
        return render(request, "supplier_form.html", user, status_code=422,
                      supplier=None, data=data, errors=errors)
    supplier = Supplier(**data, created_by=user.full_name)
    db.add(supplier)
    db.flush()
    log(db, supplier, user, "Registered", f"Supplier registered under {data['category']}.")
    db.commit()
    flash(request, "Supplier registered. Next, complete the assessment to get a risk rating.")
    return RedirectResponse(f"/suppliers/{supplier.id}/assess", status_code=303)


@app.get("/suppliers/{supplier_id}/edit")
def supplier_edit(supplier_id: int, request: Request, db: Session = Depends(get_db),
                  user: User = Depends(current_user)):
    supplier = get_supplier_or_404(db, supplier_id)
    return render(request, "supplier_form.html", user, supplier=supplier, data={}, errors=[])


@app.post("/suppliers/{supplier_id}/edit")
async def supplier_update(supplier_id: int, request: Request, db: Session = Depends(get_db),
                          user: User = Depends(current_user)):
    supplier = get_supplier_or_404(db, supplier_id)
    data = parse_supplier_form(await request.form())
    errors = validate_supplier(db, data, exclude_id=supplier.id)
    if errors:
        return render(request, "supplier_form.html", user, status_code=422,
                      supplier=supplier, data=data, errors=errors)
    for key, value in data.items():
        setattr(supplier, key, value)
    old_level = supplier.risk_level
    apply_risk(supplier)
    detail = "Registration details / documents updated."
    if supplier.is_assessed and supplier.risk_level != old_level:
        detail += f" Risk changed {old_level} → {supplier.risk_level}."
    log(db, supplier, user, "Updated", detail)
    db.commit()
    flash(request, "Supplier updated." + (" Risk classification recalculated." if supplier.is_assessed else ""))
    return RedirectResponse(f"/suppliers/{supplier.id}", status_code=303)


# --------------------------------------------------------------------------
# assessment + risk engine
# --------------------------------------------------------------------------
@app.get("/suppliers/{supplier_id}/assess")
def assess_page(supplier_id: int, request: Request, db: Session = Depends(get_db),
                user: User = Depends(current_user)):
    supplier = get_supplier_or_404(db, supplier_id)
    return render(request, "assess.html", user, supplier=supplier, data={}, errors=[])


@app.post("/suppliers/{supplier_id}/assess")
async def assess_submit(supplier_id: int, request: Request, db: Session = Depends(get_db),
                        user: User = Depends(current_user)):
    supplier = get_supplier_or_404(db, supplier_id)
    form = await request.form()
    data = {k: (form.get(k) or "").strip() for k in (
        "delivery_on_time_pct", "quality_rating", "quality_complaints",
        "financial_stability", "compliance_status", "assessment_notes")}
    errors = []
    try:
        delivery = float(data["delivery_on_time_pct"])
        if not 0 <= delivery <= 100:
            raise ValueError
    except ValueError:
        errors.append("On-time delivery must be a number between 0 and 100.")
    try:
        rating = int(data["quality_rating"])
        if not 1 <= rating <= 5:
            raise ValueError
    except ValueError:
        errors.append("Quality rating must be between 1 and 5.")
    try:
        complaints = int(data["quality_complaints"])
        if complaints < 0:
            raise ValueError
    except ValueError:
        errors.append("Quality complaints must be 0 or more.")
    if data["financial_stability"] not in FINANCIAL_OPTIONS:
        errors.append("Choose a financial stability level.")
    if data["compliance_status"] not in COMPLIANCE_OPTIONS:
        errors.append("Choose a compliance status.")
    if errors:
        return render(request, "assess.html", user, status_code=422,
                      supplier=supplier, data=data, errors=errors)

    old_level, was_decided = supplier.risk_level, supplier.approval_status in ("Approved", "Rejected")
    supplier.delivery_on_time_pct = delivery
    supplier.quality_rating = rating
    supplier.quality_complaints = complaints
    supplier.financial_stability = data["financial_stability"]
    supplier.compliance_status = data["compliance_status"]
    supplier.assessment_notes = data["assessment_notes"]
    supplier.assessed_at = utcnow()
    supplier.assessed_by = user.full_name
    result = apply_risk(supplier)

    detail = f"Risk classified as {result['level']} (score {result['score']}/100)."
    if was_decided and old_level != supplier.risk_level:
        supplier.approval_status = "Pending"
        detail += f" Risk changed from {old_level}; sent back for manager re-review."
    log(db, supplier, user, "Assessed", detail)
    db.commit()
    flash(request, f"Assessment saved — {result['level']} Risk (score {result['score']}/100).")
    return RedirectResponse(f"/suppliers/{supplier.id}", status_code=303)


# --------------------------------------------------------------------------
# detail + approval workflow
# --------------------------------------------------------------------------
@app.get("/suppliers/{supplier_id}")
def supplier_detail(supplier_id: int, request: Request, db: Session = Depends(get_db),
                    user: User = Depends(current_user)):
    supplier = get_supplier_or_404(db, supplier_id)
    return render(request, "supplier_detail.html", user, s=supplier, exp=supplier.explanation)


@app.post("/suppliers/{supplier_id}/decision")
async def supplier_decision(supplier_id: int, request: Request, db: Session = Depends(get_db),
                            user: User = Depends(require_roles("manager"))):
    supplier = get_supplier_or_404(db, supplier_id)
    form = await request.form()
    action = form.get("action")
    note = (form.get("note") or "").strip()

    if action == "approve":
        if not supplier.is_assessed:
            flash(request, "Complete the assessment before approving this supplier.", "error")
            return RedirectResponse(f"/suppliers/{supplier.id}", status_code=303)
        if supplier.risk_level == "High" and not note:
            flash(request, "This supplier is High Risk — enter a justification to approve it.", "error")
            return RedirectResponse(f"/suppliers/{supplier.id}", status_code=303)
        new_status, label = "Approved", "Approved"
    elif action == "reject":
        if not note:
            flash(request, "Please enter a reason for rejecting this supplier.", "error")
            return RedirectResponse(f"/suppliers/{supplier.id}", status_code=303)
        new_status, label = "Rejected", "Rejected"
    elif action == "request_docs":
        if not note:
            flash(request, "Please list the additional documents required.", "error")
            return RedirectResponse(f"/suppliers/{supplier.id}", status_code=303)
        new_status, label = "Documents Requested", "Requested additional documents"
    else:
        raise HTTPException(400, "Unknown action.")

    supplier.approval_status = new_status
    supplier.decision_note = note
    supplier.decided_by = user.full_name
    supplier.decided_at = utcnow()
    log(db, supplier, user, label, note)
    db.commit()
    flash(request, f"Supplier status: {new_status}.")
    return RedirectResponse(f"/suppliers/{supplier.id}", status_code=303)


@app.post("/suppliers/{supplier_id}/delete")
def supplier_delete(supplier_id: int, request: Request, db: Session = Depends(get_db),
                    user: User = Depends(require_roles("admin"))):
    supplier = get_supplier_or_404(db, supplier_id)
    db.delete(supplier)
    db.commit()
    flash(request, "Supplier deleted.")
    return RedirectResponse("/suppliers", status_code=303)


# --------------------------------------------------------------------------
# user management (administrators only)
# --------------------------------------------------------------------------
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MAX_UPLOAD_BYTES = 2 * 1024 * 1024
BLANK = (None, "")
EMAIL_RE = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"
PHONE_RE = r"^[+\d][\d\s\-()]{6,}$"
BOOL_FIELDS = ("business_registration_valid", "gst_submitted", "license_submitted",
               "quality_cert_submitted", "env_cert_submitted")
TEXT_FIELDS = ("contact_person", "email", "phone")
ASSESS_FIELDS = ("delivery_on_time_pct", "quality_rating", "quality_complaints",
                 "financial_stability", "compliance_status")


def _cell_text(v) -> str:
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).strip() if v not in BLANK else ""


def _parse_yes_no(v):
    if v in BLANK or _cell_text(v) == "":
        return None
    t = _cell_text(v).lower()
    if t in ("yes", "y", "true", "1", "x", "✔", "submitted", "valid"):
        return True
    if t in ("no", "n", "false", "0", "missing", "not submitted", "invalid"):
        return False
    raise ValueError(f"'{_cell_text(v)}' is not Yes/No")


def _parse_assessment(r: dict, errs: list[str]):
    """Return dict of assessment values, or None when the row has no assessment data."""
    provided = [f for f in ASSESS_FIELDS if _cell_text(r.get(f)) != ""]
    if not provided:
        return None
    if len(provided) < len(ASSESS_FIELDS):
        missing = [f.replace("_", " ") for f in ASSESS_FIELDS if f not in provided]
        errs.append("Assessment is incomplete — also fill: " + ", ".join(missing))
        return None
    out = {}
    try:
        raw = r["delivery_on_time_pct"]
        if isinstance(raw, str):
            raw = float(raw.replace("%", "").strip())
        raw = float(raw)
        if 0 < raw <= 1:      # Excel percentage cell (0.95 == 95%)
            raw *= 100
        if not 0 <= raw <= 100:
            raise ValueError
        out["delivery_on_time_pct"] = round(raw, 2)
    except (ValueError, TypeError):
        errs.append("On-time delivery must be a number between 0 and 100")
    for field, lo, hi, label in (("quality_rating", 1, 5, "Quality rating must be a whole number 1–5"),
                                 ("quality_complaints", 0, 10_000, "Quality complaints must be a whole number ≥ 0")):
        try:
            val = float(_cell_text(r[field]))
            if val != int(val) or not lo <= val <= hi:
                raise ValueError
            out[field] = int(val)
        except (ValueError, TypeError):
            errs.append(label)
    fin = {o.lower(): o for o in FINANCIAL_OPTIONS}.get(_cell_text(r["financial_stability"]).lower())
    comp = {o.lower(): o for o in COMPLIANCE_OPTIONS}.get(_cell_text(r["compliance_status"]).lower())
    if fin is None:
        errs.append("Financial stability must be one of: " + ", ".join(FINANCIAL_OPTIONS))
    if comp is None:
        errs.append("Compliance status must be one of: " + ", ".join(COMPLIANCE_OPTIONS))
    out["financial_stability"], out["compliance_status"] = fin, comp
    return out


def import_rows(db: Session, user: User, rows: list) -> dict:
    cat_map = {c.lower(): c for c in CATEGORIES}
    created = updated = assessed = 0
    errors = []
    for row_no, r in rows:
        errs: list[str] = []
        name = _cell_text(r.get("name"))
        reg = _cell_text(r.get("registration_number")).upper()
        if not name:
            errs.append("Supplier name is required")
        if not reg:
            errs.append("Registration number is required")
        supplier = db.scalars(select(Supplier).where(Supplier.registration_number == reg)).first() if reg else None
        is_new = supplier is None

        category = _cell_text(r.get("category"))
        if category:
            category = cat_map.get(category.lower())
            if category is None:
                errs.append(f"Unknown category '{_cell_text(r.get('category'))}'")
        elif is_new:
            errs.append("Category is required for new suppliers")
        location = _cell_text(r.get("location"))
        if not location and is_new:
            errs.append("Location is required for new suppliers")
        email, phone = _cell_text(r.get("email")), _cell_text(r.get("phone"))
        if email and not re.match(EMAIL_RE, email):
            errs.append("Email looks invalid")
        if phone and not re.match(PHONE_RE, phone):
            errs.append("Phone looks invalid")

        bools = {}
        for f in BOOL_FIELDS:
            try:
                bools[f] = _parse_yes_no(r.get(f))
            except ValueError as exc:
                errs.append(f"{f.replace('_', ' ')}: {exc}")
        assessment = _parse_assessment(r, errs)

        if errs:
            errors.append({"row": row_no, "name": name or reg or "—", "message": "; ".join(errs)})
            continue

        if is_new:
            supplier = Supplier(name=name, registration_number=reg, category=category, location=location,
                                created_by=user.full_name)
            db.add(supplier)
        else:
            supplier.name = name
            if category:
                supplier.category = category
            if location:
                supplier.location = location
        for f in TEXT_FIELDS:
            val = _cell_text(r.get(f))
            if val:
                setattr(supplier, f, val)
        for f, val in bools.items():
            if val is not None:
                setattr(supplier, f, val)
            elif is_new:
                setattr(supplier, f, False)

        old_level = supplier.risk_level
        was_decided = supplier.approval_status in ("Approved", "Rejected")
        if assessment:
            for k, v in assessment.items():
                setattr(supplier, k, v)
            supplier.assessed_at, supplier.assessed_by = utcnow(), f"{user.full_name} (Excel import)"
            assessed += 1
        apply_risk(supplier)
        detail = "Created from Excel upload." if is_new else "Updated from Excel upload."
        if supplier.is_assessed:
            detail += f" Risk: {supplier.risk_level}"
            if supplier.risk_score is not None:
                detail += f" ({supplier.risk_score}/100)"
            detail += "."
        if not is_new and was_decided and old_level != supplier.risk_level:
            supplier.approval_status = "Pending"
            detail += f" Risk changed from {old_level}; sent back for manager re-review."
        db.flush()
        log(db, supplier, user, "Excel import", detail)
        created += is_new
        updated += not is_new
    db.commit()
    return {"created": created, "updated": updated, "assessed": assessed,
            "errors": errors, "total": len(rows)}


@app.get("/import")
def import_page(request: Request, user: User = Depends(current_user)):
    return render(request, "import.html", user, result=None, error=None, info=None)


@app.get("/import/template")
def import_template(user: User = Depends(current_user)):
    return Response(build_template(CATEGORIES, FINANCIAL_OPTIONS, COMPLIANCE_OPTIONS), media_type=XLSX_MIME,
                    headers={"Content-Disposition": 'attachment; filename="supplier_import_template.xlsx"'})


@app.post("/import")
async def import_submit(request: Request, db: Session = Depends(get_db),
                        user: User = Depends(current_user)):
    form = await request.form()
    upload = form.get("file")
    error = None
    if upload is None or not hasattr(upload, "read") or not getattr(upload, "filename", ""):
        error = "Choose an .xlsx file to upload."
    elif not upload.filename.lower().endswith(".xlsx"):
        error = "Only .xlsx files are supported. In Excel use File → Save As → Excel Workbook (.xlsx)."
    if error:
        return render(request, "import.html", user, status_code=422, result=None, error=error, info=None)
    content = await upload.read()
    if len(content) > MAX_UPLOAD_BYTES:
        return render(request, "import.html", user, status_code=422, result=None, info=None,
                      error="File is too large (limit 2 MB).")
    try:
        rows, info = read_workbook(content)
    except ValueError as exc:
        return render(request, "import.html", user, status_code=422, result=None, info=None, error=str(exc))
    if not rows:
        return render(request, "import.html", user, status_code=422, result=None, info=info,
                      error="No supplier rows found below the header.")
    result = import_rows(db, user, rows)
    return render(request, "import.html", user, result=result, error=None, info=info)


@app.get("/export")
def export_excel(q: str = "", category: str = "", risk: str = "", status: str = "",
                 db: Session = Depends(get_db), user: User = Depends(current_user)):
    count = lambda *conds: db.scalar(select(func.count(Supplier.id)).where(*conds)) or 0
    stats = {
        "total": count(), "approved": count(Supplier.approval_status == "Approved"),
        "pending": count(Supplier.approval_status.in_(["Pending", "Documents Requested"])),
        "rejected": count(Supplier.approval_status == "Rejected"),
        "high_risk": count(Supplier.risk_level == "High"),
    }
    distribution = {lvl: count(Supplier.risk_level == lvl) for lvl in RISK_LEVELS}
    users = db.scalars(select(User).order_by(User.id)).all() if user.role == "admin" else None
    data = build_export(filtered_suppliers(db, q, category, risk, status), stats, distribution, users)
    stamp = utcnow().strftime("%Y%m%d_%H%M")
    return Response(data, media_type=XLSX_MIME,
                    headers={"Content-Disposition": f'attachment; filename="suppliers_{stamp}.xlsx"'})


@app.get("/users")
def users_page(request: Request, db: Session = Depends(get_db),
               user: User = Depends(require_roles("admin"))):
    users = db.scalars(select(User).order_by(User.id)).all()
    return render(request, "users.html", user, users=users, errors=[], data={})


@app.post("/users")
async def users_create(request: Request, db: Session = Depends(get_db),
                       user: User = Depends(require_roles("admin"))):
    form = await request.form()
    data = {k: (form.get(k) or "").strip() for k in ("username", "full_name", "role")}
    data["username"] = data["username"].lower()
    password = form.get("password") or ""
    errors = []
    if not re.match(r"^[a-z0-9_.-]{3,30}$", data["username"]):
        errors.append("Username must be 3–30 characters (letters, numbers, . _ -).")
    if not data["full_name"]:
        errors.append("Full name is required.")
    if data["role"] not in ("admin", "manager"):
        errors.append("Choose a role.")
    if len(password) < 8:
        errors.append("Password must be at least 8 characters.")
    if db.scalars(select(User).where(User.username == data["username"])).first():
        errors.append("That username is already taken.")
    if errors:
        users = db.scalars(select(User).order_by(User.id)).all()
        return render(request, "users.html", user, status_code=422, users=users,
                      errors=errors, data=data)
    db.add(User(username=data["username"], full_name=data["full_name"], role=data["role"],
                password_hash=hash_password(password)))
    db.commit()
    flash(request, f"User '{data['username']}' created.")
    return RedirectResponse("/users", status_code=303)


@app.post("/users/{user_id}/toggle")
def users_toggle(user_id: int, request: Request, db: Session = Depends(get_db),
                 user: User = Depends(require_roles("admin"))):
    target = db.get(User, user_id)
    if not target:
        raise HTTPException(404, "User not found.")
    if target.id == user.id:
        flash(request, "You cannot deactivate your own account.", "error")
    else:
        target.is_active = not target.is_active
        db.commit()
        flash(request, f"{target.username} is now {'active' if target.is_active else 'deactivated'}.")
    return RedirectResponse("/users", status_code=303)


@app.get("/health")
def health():
    return {"status": "ok"}


# --------------------------------------------------------------------------
# database bootstrap + demo data
# --------------------------------------------------------------------------
DEMO_SUPPLIERS = [
    dict(name="Precision Auto Components Pvt Ltd", contact_person="Ramesh Iyer", email="ramesh@precisionauto.in",
         phone="+91 98450 11122", registration_number="U29300KA2011PTC058812", category="Spare Parts",
         location="Peenya, Bengaluru", docs=(1, 1, 1, 1, 1), assess=(97, 5, 0, "Strong", "Compliant")),
    dict(name="Shakti Steel & Alloys", contact_person="Anil Deshmukh", email="anil@shaktisteel.in",
         phone="+91 98220 55671", registration_number="U27100MH2005PTC154301", category="Raw Materials",
         location="Pune, Maharashtra", docs=(1, 1, 1, 1, 0), assess=(80, 3, 1, "Moderate", "Partially Compliant")),
    dict(name="VoltEdge Electronics", contact_person="Priya Nair", email="priya@voltedge.com",
         phone="+91 99001 23456", registration_number="U32109TN2016PTC108877", category="Electronic Components",
         location="Chennai, Tamil Nadu", docs=(1, 1, 1, 1, 1), assess=(91, 4, 2, "Strong", "Compliant")),
    dict(name="QuickMove Logistics", contact_person="Imran Shaikh", email="imran@quickmove.in",
         phone="+91 97311 88990", registration_number="U60230GJ2014PTC079920", category="Logistics",
         location="Ahmedabad, Gujarat", docs=(1, 1, 0, 1, 0), assess=(72, 3, 3, "Moderate", "Partially Compliant")),
    dict(name="BlueStar Rubber Works", contact_person="Suresh Menon", email="suresh@bluestarrubber.in",
         phone="+91 94470 67788", registration_number="U25119KL2009PTC024410", category="Tyres & Rubber",
         location="Kochi, Kerala", docs=(1, 0, 1, 0, 0), assess=(79, 3, 1, "Moderate", "Partially Compliant")),
    dict(name="Ghatkesar Castings", contact_person="Venkat Rao", email="venkat@ghatkesarcastings.in",
         phone="+91 98490 34567", registration_number="U27320TG2002PTC038118", category="Castings & Forgings",
         location="Hyderabad, Telangana", docs=(1, 1, 1, 1, 0), assess=(64, 2, 5, "Weak", "Non-Compliant")),
    dict(name="NewLeaf Packaging", contact_person="Meera Joshi", email="meera@newleafpack.in",
         phone="+91 98860 90909", registration_number="U21020KA2023PTC171205", category="Packaging",
         location="Hosur, Tamil Nadu", docs=(1, 1, 0, 0, 0), assess=None),
]


def init_db():
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        if not db.scalars(select(User)).first():
            db.add_all([
                User(username="admin", full_name="System Administrator", role="admin",
                     password_hash=hash_password(os.getenv("ADMIN_PASSWORD", "admin123"))),
                User(username="manager", full_name="Priya Procurement", role="manager",
                     password_hash=hash_password(os.getenv("MANAGER_PASSWORD", "manager123"))),
            ])
            db.commit()
        if os.getenv("SEED_DEMO", "1") == "1" and not db.scalars(select(Supplier)).first():
            for d in DEMO_SUPPLIERS:
                reg, gst, lic, qual, env = d["docs"]
                s = Supplier(
                    name=d["name"], contact_person=d["contact_person"], email=d["email"], phone=d["phone"],
                    registration_number=d["registration_number"], category=d["category"], location=d["location"],
                    business_registration_valid=bool(reg), gst_submitted=bool(gst), license_submitted=bool(lic),
                    quality_cert_submitted=bool(qual), env_cert_submitted=bool(env), created_by="Seed data",
                )
                if d["assess"]:
                    (s.delivery_on_time_pct, s.quality_rating, s.quality_complaints,
                     s.financial_stability, s.compliance_status) = d["assess"]
                    s.assessed_at, s.assessed_by = utcnow(), "Seed data"
                apply_risk(s)
                db.add(s)
                db.flush()
                db.add(ActivityLog(supplier=s, user_name="Seed data", action="Registered",
                                   detail="Demo supplier loaded."))
                if s.risk_level == "Low":
                    s.approval_status, s.decided_by, s.decided_at = "Approved", "Priya Procurement", utcnow()
                    s.decision_note = "Strong track record."
            db.commit()
    finally:
        db.close()


autosave.install()
init_db()
autosave.sync_now()
