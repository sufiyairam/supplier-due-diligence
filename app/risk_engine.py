"""
Explainable supplier risk-scoring engine.

Every supplier starts from a neutral BASE score. Each rule adds (risk up) or
subtracts (risk down) points and records *why*. Critical flags (e.g. a missing
mandatory certification) force the supplier into High Risk regardless of score.

    score < 30        -> Low Risk
    30 <= score < 60  -> Medium Risk
    score >= 60       -> High Risk   (or any critical flag)
"""

BASE_SCORE = 20
LOW_MAX = 30
HIGH_MIN = 60

QUALITY_RATING_POINTS = {1: 20, 2: 15, 3: 5, 4: -5, 5: -8}


def _level(score: int) -> str:
    if score >= HIGH_MIN:
        return "High"
    if score >= LOW_MAX:
        return "Medium"
    return "Low"


def evaluate_supplier(s) -> dict:
    """Return {score, level, flags, factors, summary} for a Supplier-like object."""
    if getattr(s, "assessed_at", None) is None:
        return {
            "score": None,
            "level": "Not Assessed",
            "flags": [],
            "factors": [],
            "summary": "This supplier has not been assessed yet. Complete the assessment to "
                       "receive an automated risk classification.",
        }

    factors, flags = [], []

    def add(factor, detail, points):
        factors.append({"factor": factor, "detail": detail, "points": points})

    # ---- Documents -------------------------------------------------------
    if not s.business_registration_valid:
        flags.append("Business registration is not verified as valid")
        add("Business registration", "Registration not verified as valid", 30)
    if not s.quality_cert_submitted:
        flags.append("Mandatory quality certification (ISO 9001 / IATF 16949) is missing")
        add("Mandatory certification", "ISO 9001 / IATF 16949 certificate missing", 40)
    if not s.gst_submitted:
        add("GST registration", "GST registration not submitted", 20)
    if not s.license_submitted:
        add("Business licence", "Business licence not submitted", 15)
    if not s.env_cert_submitted:
        add("Environmental certification", "Optional ISO 14001 not submitted", 3)

    docs_complete = (
        s.business_registration_valid and s.quality_cert_submitted
        and s.gst_submitted and s.license_submitted
    )
    if docs_complete:
        add("Documentation", "All mandatory documents submitted and verified", -5)

    # ---- Quality complaints ---------------------------------------------
    n = s.quality_complaints or 0
    if n == 0:
        add("Quality complaints", "No quality complaints on record", -3)
    elif n == 1:
        add("Quality complaints", "1 quality complaint on record", 5)
    elif n == 2:
        add("Quality complaints", "2 quality complaints on record", 12)
    else:
        pts = 20 + min(10, (n - 3) * 3)
        add("Quality complaints", f"Repeated quality complaints ({n} on record)", pts)

    # ---- Quality rating --------------------------------------------------
    qr = int(s.quality_rating)
    add("Quality rating", f"Rated {qr}/5", QUALITY_RATING_POINTS.get(qr, 0))

    # ---- Delivery performance -------------------------------------------
    d = float(s.delivery_on_time_pct)
    if d < 60:
        pts, label = 30, "Very poor"
    elif d < 70:
        pts, label = 25, "Poor"
    elif d < 85:
        pts, label = 12, "Below target"
    elif d < 95:
        pts, label = 0, "Acceptable"
    else:
        pts, label = -8, "Excellent"
    add("Delivery performance", f"{label}: {d:g}% on-time delivery", pts)

    # ---- Financial stability --------------------------------------------
    fin = {"Weak": 15, "Moderate": 5, "Strong": -5}
    add("Financial stability", f"{s.financial_stability} financial position",
        fin.get(s.financial_stability, 0))

    # ---- Compliance ------------------------------------------------------
    if s.compliance_status == "Non-Compliant":
        flags.append("Does not meet the company's minimum compliance standards")
        add("Compliance", "Non-compliant with minimum standards", 25)
    elif s.compliance_status == "Partially Compliant":
        add("Compliance", "Only partially compliant", 10)
    else:
        add("Compliance", "Fully compliant with minimum standards", -5)

    # ---- Score & level ---------------------------------------------------
    score = BASE_SCORE + sum(f["points"] for f in factors)
    score = max(0, min(100, score))
    if flags:
        score = max(score, HIGH_MIN)
    level = "High" if flags else _level(score)

    # ---- Human-readable explanation -------------------------------------
    parts = [f"Classified as {level} Risk (score {score}/100)."]
    if flags:
        parts.append("Automatically flagged High Risk because: " + "; ".join(flags) + ".")
    ups = sorted((f for f in factors if f["points"] > 0), key=lambda f: -f["points"])[:3]
    downs = sorted((f for f in factors if f["points"] < 0), key=lambda f: f["points"])[:2]
    if ups:
        parts.append("Main risk drivers: " + "; ".join(f["detail"] for f in ups) + ".")
    if downs:
        parts.append("Reducing risk: " + "; ".join(f["detail"] for f in downs) + ".")
    parts.append({
        "Low": "Recommendation: suitable for approval.",
        "Medium": "Recommendation: approve with monitoring, or request clarifications first.",
        "High": "Recommendation: do not approve until the issues above are resolved.",
    }[level])

    return {"score": score, "level": level, "flags": flags, "factors": factors,
            "summary": " ".join(parts)}
