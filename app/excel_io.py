"""Excel import / export helpers (openpyxl)."""
import io
import re

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

# (field, header label, accepted header aliases)
COLUMNS = [
    ("name", "Supplier Name", ["name", "supplier"]),
    ("registration_number", "Registration Number", ["regno", "registrationno", "reg"]),
    ("category", "Category", ["businesscategory"]),
    ("location", "Location", ["city"]),
    ("contact_person", "Contact Person", ["contact"]),
    ("email", "Email", ["emailaddress"]),
    ("phone", "Phone", ["phonenumber", "mobile"]),
    ("business_registration_valid", "Business Registration Valid (Yes/No)",
     ["businessregistration", "registrationvalid"]),
    ("gst_submitted", "GST Submitted (Yes/No)", ["gst", "gstregistration"]),
    ("license_submitted", "Licence Submitted (Yes/No)",
     ["licence", "license", "licensesubmitted", "businesslicence"]),
    ("quality_cert_submitted", "Quality Certificate (Yes/No)",
     ["qualitycert", "qualitycertification", "iso9001", "iatf16949"]),
    ("env_cert_submitted", "Environmental Certificate (Yes/No)",
     ["envcert", "environmentalcert", "iso14001"]),
    ("delivery_on_time_pct", "On-Time Delivery %", ["deliveryontimepct", "ontime", "delivery"]),
    ("quality_rating", "Quality Rating (1-5)", ["rating"]),
    ("quality_complaints", "Quality Complaints", ["complaints"]),
    ("financial_stability", "Financial Stability", ["financial"]),
    ("compliance_status", "Compliance Status", ["compliance"]),
]
REQUIRED_HEADERS = ("name", "registration_number")
MAX_ROWS = 2000

HEADER_FILL = PatternFill("solid", fgColor="1F4FD8")
HEADER_FONT = Font(bold=True, color="FFFFFF")


def _norm(text: str) -> str:
    """'Business Registration Valid (Yes/No)' -> 'businessregistrationvalid'"""
    text = str(text or "").split("(")[0]
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _header_lookup() -> dict:
    lookup = {}
    for field, label, aliases in COLUMNS:
        for key in [field, label, *aliases]:
            lookup[_norm(key)] = field
    return lookup


def _put(ws, row, col, value):
    cell = ws.cell(row=row, column=col, value=value)
    # never let user text be evaluated as a formula
    if isinstance(value, str) and value.startswith("="):
        cell.data_type = "s"
    return cell


def _style_header(ws, headers, widths=None):
    for i, h in enumerate(headers, 1):
        c = _put(ws, 1, i, h)
        c.fill, c.font = HEADER_FILL, HEADER_FONT
        c.alignment = Alignment(wrap_text=True, vertical="center")
        ws.column_dimensions[get_column_letter(i)].width = (widths or {}).get(i, 22)
    ws.row_dimensions[1].height = 34
    ws.freeze_panes = "A2"


def _to_bytes(wb: Workbook) -> bytes:
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# --------------------------------------------------------------------------
# template
# --------------------------------------------------------------------------
def build_template(categories, fin_options, compliance_options) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Suppliers"
    headers = [label for _, label, _ in COLUMNS]
    _style_header(ws, headers)

    def add_list(field, options):
        col = get_column_letter([f for f, _, _ in COLUMNS].index(field) + 1)
        dv = DataValidation(type="list", formula1='"' + ",".join(options) + '"', allow_blank=True)
        ws.add_data_validation(dv)
        dv.add(f"{col}2:{col}1000")

    add_list("category", categories)
    for f in ("business_registration_valid", "gst_submitted", "license_submitted",
              "quality_cert_submitted", "env_cert_submitted"):
        add_list(f, ["Yes", "No"])
    add_list("financial_stability", fin_options)
    add_list("compliance_status", compliance_options)

    info = wb.create_sheet("Instructions")
    info.column_dimensions["A"].width = 110
    lines = [
        "HOW TO USE THIS TEMPLATE",
        "",
        "1. Fill one supplier per row on the 'Suppliers' sheet (delete nothing from the header row).",
        "2. Supplier Name and Registration Number are required for every row.",
        "3. If the Registration Number already exists, that supplier is UPDATED; otherwise a new supplier is created.",
        "4. Blank cells never overwrite existing data when updating a supplier.",
        "5. New suppliers also need Category and Location.",
        "6. Assessment columns (On-Time Delivery %, Quality Rating, Quality Complaints, Financial Stability,",
        "   Compliance Status) must ALL be filled to run the risk assessment; leave all five blank to skip it.",
        "7. On-Time Delivery %: enter 95 or 95% (a fraction like 0.95 is also read as 95%).",
        "8. Yes/No columns accept Yes, No, Y, N, True, False, 1, 0.",
        "9. Risk level and approval decisions are calculated/made inside the app, never taken from the sheet.",
        "",
        "Valid categories: " + ", ".join(categories),
        "Financial Stability: " + ", ".join(fin_options),
        "Compliance Status: " + ", ".join(compliance_options),
    ]
    for i, line in enumerate(lines, 1):
        c = info.cell(row=i, column=1, value=line)
        if i == 1:
            c.font = Font(bold=True, size=13)
    return _to_bytes(wb)


# --------------------------------------------------------------------------
# read an uploaded workbook
# --------------------------------------------------------------------------
def read_workbook(content: bytes):
    """Return (rows, info). rows = [(excel_row_number, {field: raw_value})]."""
    try:
        wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    except Exception:
        raise ValueError("Could not read this file. Please upload a valid .xlsx workbook.")
    ws = wb["Suppliers"] if "Suppliers" in wb.sheetnames else wb.worksheets[0]

    lookup = _header_lookup()
    col_map, ignored, header_row = {}, [], None
    iterator = ws.iter_rows(values_only=True)
    for idx, row in enumerate(iterator, 1):
        if any(c not in (None, "") for c in row):
            for ci, h in enumerate(row):
                if h in (None, ""):
                    continue
                field = lookup.get(_norm(h))
                if field and field not in col_map.values():
                    col_map[ci] = field
                else:
                    ignored.append(str(h))
            header_row = idx
            break
    if header_row is None:
        raise ValueError("The sheet is empty.")
    missing = [lbl for f, lbl, _ in COLUMNS if f in REQUIRED_HEADERS and f not in col_map.values()]
    if missing:
        raise ValueError("Missing required column(s): " + ", ".join(missing)
                         + ". Download the template to see the expected headers.")

    rows = []
    for idx, row in enumerate(iterator, header_row + 1):
        if all(c in (None, "") for c in row):
            continue
        rows.append((idx, {field: (row[ci] if ci < len(row) else None) for ci, field in col_map.items()}))
        if len(rows) > MAX_ROWS:
            raise ValueError(f"Too many rows — the limit is {MAX_ROWS} suppliers per upload.")
    wb.close()
    return rows, {"recognised": len(col_map), "ignored": ignored}


# --------------------------------------------------------------------------
# export
# --------------------------------------------------------------------------
def _fmt_dt(v):
    return v.strftime("%Y-%m-%d %H:%M") if v else ""


def build_export(suppliers, stats: dict, distribution: dict, users=None) -> bytes:
    """Sheets: Suppliers (all stored data) | Dashboard | Activity Log | Users (admins only)."""
    wb = Workbook()

    # ---- Suppliers (first sheet, so it is what opens) --------------------
    ws = wb.active
    ws.title = "Suppliers"
    extra = ["Risk Score", "Risk Level", "Approval Status", "Decision Note", "Decided By", "Decided At",
             "Assessment Notes", "Assessed By", "Assessed At", "Registered By", "Registered On",
             "Risk Explanation"]
    headers = [label for _, label, _ in COLUMNS] + extra
    widths = {1: 34, 2: 24, 4: 22, len(headers): 90, len(headers) - 5: 40, len(headers) - 8: 40}
    _style_header(ws, headers, widths)

    yes_no = lambda v: "Yes" if v else "No"
    bool_fields = {"business_registration_valid", "gst_submitted", "license_submitted",
                   "quality_cert_submitted", "env_cert_submitted"}
    for r, s in enumerate(suppliers, 2):
        for c, (field, _, _) in enumerate(COLUMNS, 1):
            v = getattr(s, field)
            _put(ws, r, c, yes_no(v) if field in bool_fields else v)
        vals = [s.risk_score, s.risk_level, s.approval_status, s.decision_note, s.decided_by,
                _fmt_dt(s.decided_at), s.assessment_notes, s.assessed_by, _fmt_dt(s.assessed_at),
                s.created_by, _fmt_dt(s.created_at), s.explanation.get("summary", "")]
        for i, v in enumerate(vals, len(COLUMNS) + 1):
            _put(ws, r, i, v)
    ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{max(len(suppliers) + 1, 2)}"

    # ---- Dashboard summary ----------------------------------------------
    summary = wb.create_sheet("Dashboard")
    summary.column_dimensions["A"].width = 46
    summary.column_dimensions["B"].width = 12
    _put(summary, 1, 1, "Supplier dashboard summary").font = Font(bold=True, size=14)
    rows = [
        ("Total suppliers", stats["total"]), ("Approved suppliers", stats["approved"]),
        ("Pending suppliers (incl. documents requested)", stats["pending"]),
        ("Rejected suppliers", stats["rejected"]), ("High-risk suppliers", stats["high_risk"]),
        (None, None), ("Risk distribution", None),
    ] + [(lvl, n) for lvl, n in distribution.items()]
    for i, (k, v) in enumerate(rows, 3):
        a = _put(summary, i, 1, k)
        if v is not None:
            _put(summary, i, 2, v)
        if k == "Risk distribution":
            a.font = Font(bold=True)

    # ---- Activity log ----------------------------------------------------
    log_ws = wb.create_sheet("Activity Log")
    _style_header(log_ws, ["Supplier", "Registration Number", "Action", "By", "When", "Detail"],
                  {1: 34, 2: 24, 3: 26, 4: 24, 5: 18, 6: 90})
    r = 2
    for s in suppliers:
        for entry in reversed(s.logs):  # oldest first
            for c, v in enumerate([s.name, s.registration_number, entry.action, entry.user_name,
                                   _fmt_dt(entry.created_at), entry.detail], 1):
                _put(log_ws, r, c, v)
            r += 1

    # ---- Users (administrators only; never includes passwords) ---------
    if users is not None:
        uws = wb.create_sheet("Users")
        _style_header(uws, ["Full Name", "Username", "Role", "Status", "Created"],
                      {1: 30, 2: 22, 3: 14, 4: 14, 5: 18})
        for r, u in enumerate(users, 2):
            for c, v in enumerate([u.full_name, u.username, u.role.capitalize(),
                                   "Active" if u.is_active else "Deactivated", _fmt_dt(u.created_at)], 1):
                _put(uws, r, c, v)

    return _to_bytes(wb)
