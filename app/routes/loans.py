from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from flask import Blueprint, current_app, render_template, request, redirect, url_for, flash
from flask_login import login_required, current_user

# Adjust these imports to match your app layout:
from app import db
from app.models import Loan
from app.utils import send_guarantor_notification

loans_bp = Blueprint("loans", __name__)

ALLOWED_DASHBOARDS = {
    "member": "member.dashboard",
    "secretary": "secretary.dashboard",   # verify exact endpoint names
    "treasurer": "finance.dashboard",
    "chair": "chair.dashboard",
}


def _parse_decimal(raw_value, default: str = "0.00") -> Decimal:
    if raw_value is None:
        return Decimal(default)
    cleaned = str(raw_value).replace(",", "").strip()
    if not cleaned:
        return Decimal(default)
    try:
        return Decimal(cleaned)
    except InvalidOperation:
        return Decimal(default)


def _parse_int(raw_value, default: int = 12) -> int:
    if raw_value is None:
        return default
    try:
        return int(str(raw_value).strip())
    except (TypeError, ValueError):
        return default


def _calculate_month_one_installment(principal: Decimal, monthly_rate_pct: Decimal, months: int) -> Decimal:
    if principal <= 0 or months <= 0:
        return Decimal("0.00")
    monthly_rate = monthly_rate_pct / Decimal("100")
    installment = (principal / Decimal(months)) + (principal * monthly_rate)
    return installment.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


@loans_bp.route("/loans/apply", methods=["GET", "POST"])
@login_required
def apply_loan():
    source = (request.values.get("source") or "member").strip().lower()
    return_endpoint = ALLOWED_DASHBOARDS.get(source, "member.dashboard")

    if request.method == "POST":
        loan_type = (request.form.get("loan_type") or "member").strip().lower()
        if loan_type not in ("member", "non_member"):
            loan_type = "member"

        interest_rate = Decimal("10.00") if loan_type == "member" else Decimal("20.00")

        principal = _parse_decimal(request.form.get("amount_requested"), "0.00")
        tenure_months = max(1, _parse_int(request.form.get("tenure_months"), 12))
        monthly_income = _parse_decimal(request.form.get("monthly_income"), "0.00")
        existing_monthly_debt = _parse_decimal(request.form.get("existing_monthly_debt"), "0.00")

        purpose = (request.form.get("purpose") or "").strip()
        guarantor_name = (request.form.get("guarantor_name") or "").strip()
        guarantor_email = (request.form.get("guarantor_email") or "").strip()
        guarantor_phone = (request.form.get("guarantor_phone") or "").strip()

        if principal <= 0 or monthly_income <= 0:
            flash("Loan amount and monthly income must be greater than zero.", "danger")
            return redirect(url_for(return_endpoint))

        if existing_monthly_debt < 0:
            flash("Existing monthly debt burden cannot be negative.", "danger")
            return redirect(url_for(return_endpoint))

        if not all([purpose, guarantor_name, guarantor_email, guarantor_phone]):
            flash("Please complete loan purpose and all guarantor details (name, email, and phone).", "danger")
            return redirect(url_for(return_endpoint))

        month_one_installment = _calculate_month_one_installment(principal, interest_rate, tenure_months)
        total_monthly_debt = (existing_monthly_debt + month_one_installment).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        dti_ratio = ((total_monthly_debt / monthly_income) * Decimal("100")).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )

        loan = Loan(
            user_id=current_user.id,
            loan_type=loan_type,
            amount_requested=float(principal.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
            tenure_months=tenure_months,
            interest_rate=float(interest_rate),
            monthly_income=float(monthly_income.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
            existing_monthly_debt=float(
                existing_monthly_debt.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            ),
            dti_ratio=float(dti_ratio),
            purpose=purpose,
            guarantor_name=guarantor_name,
            guarantor_email=guarantor_email,
            guarantor_phone=guarantor_phone,
            status="Pending",
        )

        db.session.add(loan)
        db.session.commit()

        # Notify guarantor via email after saving the loan
        try:
            send_guarantor_notification(loan, current_user)
            flash(
                f"Loan application #{loan.id} submitted ({interest_rate}% / month, DTI: {dti_ratio}%) and guarantor notified.",
                "success",
            )
        except Exception as exc:
            current_app.logger.exception("Failed to send guarantor email for loan #%s: %s", loan.id, exc)
            flash(
                f"Loan application #{loan.id} submitted ({interest_rate}% / month, DTI: {dti_ratio}%), "
                "but the guarantor notification email could not be sent.",
                "warning",
            )

        return redirect(url_for(return_endpoint))

    return render_template(
    "loans/apply.html",
    source=source,
    cancel_url=url_for(return_endpoint),
)