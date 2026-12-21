from collections import defaultdict
from datetime import datetime, timedelta
import uuid

from flask import Blueprint, flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required
from sqlalchemy import extract, func
from sqlalchemy.orm import joinedload

from app import db
from app.models import Expense, FineFee, Loan, LoanRepayment, Savings, User

finance_bp = Blueprint("finance", __name__, url_prefix="/finance")

def _can_manage_finance():
    return (
        getattr(current_user, "role", None) in ["finance", "treasurer", "chair"]
        or bool(getattr(current_user, "is_finance", False))
    )

@finance_bp.app_template_filter("compact_num")
def compact_num(value):
    if value is None:
        val = 0.0
    elif isinstance(value, (int, float)):
        val = float(value)
    else:
        try:
            cleaned = str(value).replace(",", "").strip()
            val = float(cleaned) if cleaned else 0.0
        except (ValueError, TypeError):
            val = 0.0
    if val >= 1_000_000_000:
        return f"{val / 1_000_000_000:.4f}".rstrip("0").rstrip(".") + "B"
    if val >= 1_000_000:
        return f"{val / 1_000_000:.4f}".rstrip("0").rstrip(".") + "M"
    if val >= 1_000:
        return f"{val / 1_000:.2f}".rstrip("0").rstrip(".") + "K"
    return f"{val:,.0f}"

def issue_savings_token():
    token = str(uuid.uuid4())
    session["savings_tx_token"] = token
    session.modified = True
    return token

# ===== NEW: Single source of truth = loan_repayments =====
def sync_loan_from_repayments(loan):
    """Recompute loans.amount_repaid / last_repaid_at / date_fully_paid from loan_repayments."""
    reps = list(loan.repayments or [])
    total = sum(float(r.amount or 0) for r in reps)
    loan.amount_repaid = round(total, 2)
    if reps:
        # repayments are ordered desc by date_paid, so [0] is latest, [-1] is earliest
        # Use MAX to be safe
        loan.last_repaid_at = max(r.date_paid for r in reps if r.date_paid)
    else:
        loan.last_repaid_at = None
    return total

def sync_all_loans_from_repayments(loans):
    """Bulk sync using one query - fast for dashboard."""
    sums = dict(
        db.session.query(
            LoanRepayment.loan_id,
            func.coalesce(func.sum(LoanRepayment.amount), 0.0)
        ).group_by(LoanRepayment.loan_id).all()
    )
    lasts = dict(
        db.session.query(
            LoanRepayment.loan_id,
            func.max(LoanRepayment.date_paid)
        ).group_by(LoanRepayment.loan_id).all()
    )
    changed = False
    for loan in loans:
        total = round(float(sums.get(loan.id, 0.0)), 2)
        last = lasts.get(loan.id)
        if float(loan.amount_repaid or 0) != total or loan.last_repaid_at != last:
            loan.amount_repaid = total
            loan.last_repaid_at = last
            changed = True
        # Attach for template - template uses this, not stale column
        loan.total_repaid_calc = total
        loan.last_repayment_date_calc = last
    return changed

@finance_bp.route("/dashboard")
@login_required
def dashboard():
    if not _can_manage_finance():
        flash("Access restricted to Finance & Treasury Officers.", "danger")
        return redirect(url_for("auth.login"))

    tx_token = issue_savings_token()

    # 0. Load loans + repayments
    raw_loans = (
        Loan.query.options(
            joinedload(Loan.user),
            joinedload(Loan.repayments),
        )
        .order_by(Loan.date_applied.desc(), Loan.id.desc())
        .all()
    )

    # NEW: Sync loans.amount_repaid from loan_repayments FIRST, before any calc
    status_updated = sync_all_loans_from_repayments(raw_loans)

    for loan in raw_loans:
        old_status = loan.status
        # Backfill date_fully_paid from last repayment in loan_repayments
        if loan.status == "Fully Paid" and not loan.date_fully_paid:
            loan.date_fully_paid = loan.last_repayment_date_calc or loan.last_repaid_at or loan.date_applied
            status_updated = True
        loan.check_and_update_status()
        if loan.status != old_status:
            status_updated = True

    if status_updated:
        db.session.commit()
        # Re-sync after status change (check_and_update_status may have changed date_fully_paid)
        sync_all_loans_from_repayments(raw_loans)

    # Group all loans belonging to the same person together
    loans_by_borrower = defaultdict(list)
    for loan in raw_loans:
        borrower_key = loan.user_id if loan.user_id is not None else f"loan_{loan.id}"
        loans_by_borrower[borrower_key].append(loan)

    sorted_borrower_groups = sorted(
        loans_by_borrower.values(),
        key=lambda grp: grp[0].date_applied or datetime.min,
        reverse=True,
    )
    all_loans = [loan for grp in sorted_borrower_groups for loan in grp]

    # 1. Core Capital Pools & Fee Breakdowns
    total_savings = db.session.query(func.sum(Savings.amount)).scalar() or 0.0

    membership_fees = (
        db.session.query(func.sum(FineFee.amount))
        .filter(func.lower(FineFee.fee_type).like("%membership%"))
        .scalar()
        or 0.0
    )

    top_savers = (
        db.session.query(
            User,
            func.coalesce(func.sum(Savings.amount), 0.0).label("total_savings"),
        )
        .outerjoin(Savings, User.id == Savings.user_id)
        .group_by(User.id)
        .order_by(func.sum(Savings.amount).desc())
        .all()
    )

    total_fines_fees = (
        db.session.query(func.sum(FineFee.amount))
        .filter(~func.lower(FineFee.fee_type).like("%membership%"))
        .scalar()
        or 0.0
    )

    # 2. Loan Calculations & Profits - BASED ON loan_repayments SUM
    unpaid_loans = 0.0
    loan_profits = 0.0
    total_repaid_all = 0.0  # NEW: for dashboard header if you want it

    for loan in all_loans:
        # Use synced value, NOT loan.amount_repaid directly
        repaid = float(getattr(loan, "total_repaid_calc", loan.amount_repaid or 0))
        loan.total_repaid_calc = repaid
        loan.balance_calc = loan.balance_remaining  # model now uses total_repaid from repayments
        loan.last_repayment_date_calc = loan.last_repayment_date

        total_repaid_all += repaid

        if loan.status in ["Approved", "Active", "Fully Paid", "Defaulted"]:
            # For Fully Paid, total_due == repaid (frozen), so profit = repaid - principal
            accrued_interest = max(
                0.0, float(loan.total_due or 0.0) - float(loan.amount_requested or 0.0)
            )
            loan_profits += accrued_interest

        if loan.status in ["Approved", "Active", "Defaulted"]:
            unpaid_loans += float(loan.balance_calc or 0.0)

    # 3. Financial Year Cashflow Chart Data (Starting November 06)
    now = datetime.utcnow()
    if now.month > 11 or (now.month == 11 and now.day >= 6):
        fy_start_year = now.year
    else:
        fy_start_year = now.year - 1

    fy_start_date = datetime(fy_start_year, 11, 6)

    fy_labels = []
    fy_disbursements = []
    fy_repayments = []

    disbursement_date_col = func.coalesce(Loan.date_approved, Loan.date_applied)

    curr = datetime(fy_start_date.year, fy_start_date.month, 1)
    while curr <= datetime(now.year, now.month, 1):
        fy_labels.append(curr.strftime("%b %Y"))

        m_disbursements = (
            db.session.query(func.coalesce(func.sum(Loan.amount_requested), 0.0))
            .filter(
                Loan.status.in_(["Approved", "Active", "Fully Paid", "Defaulted"]),
                extract("year", disbursement_date_col) == curr.year,
                extract("month", disbursement_date_col) == curr.month,
                disbursement_date_col >= fy_start_date,
            )
            .scalar()
        )

        # NEW: Repayments chart now comes from loan_repayments table (correct)
        m_repayments = (
            db.session.query(func.coalesce(func.sum(LoanRepayment.amount), 0.0))
            .filter(
                extract("year", LoanRepayment.date_paid) == curr.year,
                extract("month", LoanRepayment.date_paid) == curr.month,
                LoanRepayment.date_paid >= fy_start_date,
            )
            .scalar()
        )

        fy_disbursements.append(float(m_disbursements or 0.0))
        fy_repayments.append(float(m_repayments or 0.0))

        if curr.month == 12:
            curr = datetime(curr.year + 1, 1, 1)
        else:
            curr = datetime(curr.year, curr.month + 1, 1)

    # 4. Risk & Status Breakdown Counts
    performing_count = Loan.query.filter(
        Loan.status.in_(["Approved", "Active"])
    ).count()
    fully_paid_count = Loan.query.filter_by(status="Fully Paid").count()
    default_count = Loan.query.filter_by(status="Defaulted").count()

    # 5. Personal Member Data for Logged-In Officer (Wallet Modal)
    personal_savings = (
        Savings.query.filter_by(user_id=current_user.id)
        .order_by(Savings.date_recorded.desc())
        .all()
    )
    current_user_savings = sum(s.amount for s in personal_savings)

    # 6. All Global Transactions - Repayments from loan_repayments
    all_savings_transactions = (
        db.session.query(Savings, User)
        .join(User, Savings.user_id == User.id)
        .order_by(User.fname.asc(), Savings.date_recorded.desc())
        .all()
    )

    all_repayment_transactions = (
        db.session.query(LoanRepayment, Loan, User)
        .join(Loan, LoanRepayment.loan_id == Loan.id)
        .join(User, LoanRepayment.user_id == User.id)
        .order_by(LoanRepayment.date_paid.desc())
        .all()
    )

    all_members = User.query.order_by(User.fname.asc()).all()

    all_fines_transactions = (
        db.session.query(FineFee, User)
        .join(User, FineFee.user_id == User.id)
        .order_by(User.fname.asc(), FineFee.date_recorded.desc())
        .all()
    )

    all_expenses = (
        Expense.query.options(joinedload(Expense.user))
        .order_by(Expense.date_recorded.desc())
        .all()
    )

    return render_template(
        "finance/dashboard.html",
        total_savings=total_savings,
        unpaid_loans=unpaid_loans,
        membership_fees=membership_fees,
        total_fines_fees=total_fines_fees,
        loan_profits=loan_profits,
        total_repaid_all=total_repaid_all,
        performing_count=performing_count,
        fully_paid_count=fully_paid_count,
        default_count=default_count,
        top_savers=top_savers,
        all_loans=all_loans,
        savings=personal_savings,
        current_user_savings=current_user_savings,
        all_savings_transactions=all_savings_transactions,
        all_repayment_transactions=all_repayment_transactions,
        all_fines_transactions=all_fines_transactions,
        all_expenses=all_expenses,
        all_members=all_members,
        fy_labels=fy_labels,
        fy_disbursements=fy_disbursements,
        fy_repayments=fy_repayments,
        tx_token=tx_token,
        timedelta=timedelta,
    )

# ================= ADMIN / TREASURER ACTION ROUTES =================

@finance_bp.route("/admin/record-loan", methods=["POST"])
@login_required
def admin_record_loan():
    if not _can_manage_finance():
        flash("Unauthorized action.", "danger")
        return redirect(url_for("finance.dashboard"))
    try:
        user_id = request.form.get("user_id", type=int)
        raw_loan_type = (request.form.get("loan_type") or "member").strip().lower()
        amount_requested = float(request.form.get("amount_requested", 0))
        tenure_months = int(request.form.get("tenure_months", 3))
        status = (request.form.get("status") or "Active").strip()
        if not user_id or amount_requested <= 0:
            flash("Please select a valid member and enter a positive loan amount.", "warning")
            return redirect(url_for("finance.dashboard"))
        if raw_loan_type in ("non_member", "non-member", "external"):
            loan_type = "non_member"
            default_rate = 20.0
        else:
            loan_type = "member"
            default_rate = 10.0
        raw_rate = request.form.get("interest_rate")
        interest_rate = float(str(raw_rate).replace("%", "").strip()) if raw_rate and str(raw_rate).strip() != "" else default_rate
        monthly_income = float(request.form.get("monthly_income", 0.0) or 0.0)
        existing_monthly_debt = float(request.form.get("existing_monthly_debt", 0.0) or 0.0)
        initial_repaid = float(request.form.get("amount_repaid", 0.0) or 0.0)
        purpose = (request.form.get("purpose") or "Historical / Pre-Deployment Loan Record").strip()
        date_applied_str = request.form.get("date_applied")
        loan_date = datetime.strptime(date_applied_str, "%Y-%m-%dT%H:%M") if date_applied_str else datetime.utcnow()
        is_disbursed = status in ("Approved", "Active", "Fully Paid", "Defaulted")
        new_loan = Loan(
            user_id=user_id, loan_type=loan_type, amount_requested=amount_requested,
            tenure_months=max(1, tenure_months), interest_rate=interest_rate, status=status,
            monthly_income=monthly_income, existing_monthly_debt=existing_monthly_debt, dti_ratio=0.0,
            purpose=purpose,
            guarantor_name=(request.form.get("guarantor_name") or "Pre-Deployment Record").strip(),
            guarantor_email=(request.form.get("guarantor_email") or "N/A").strip(),
            guarantor_phone=(request.form.get("guarantor_phone") or "N/A").strip(),
            date_applied=loan_date,
            date_approved=loan_date if is_disbursed else None,
            date_reviewed=loan_date if is_disbursed else None,
            chair_recommendation="Historical Record" if is_disbursed else None,
        )
        if status == "Fully Paid":
            new_loan.date_fully_paid = loan_date
        new_loan.dti_ratio = new_loan.calculate_dti()
        db.session.add(new_loan)
        db.session.flush()
        if initial_repaid > 0:
            # NEW: This creates a row in loan_repayments AND syncs loans.amount_repaid
            new_loan.record_repayment(
                amount=initial_repaid, paid_by_user_id=user_id,
                payment_method="Historical / Pre-Deployment",
                notes=f"Initial repayment logged by {current_user.fname} {current_user.lname}",
                paid_at=loan_date,
            )
        else:
            new_loan.check_and_update_status(now=datetime.utcnow())
        db.session.commit()
        flash("Historical loan successfully recorded with custom issuance date.", "success")
    except (ValueError, TypeError):
        db.session.rollback()
        flash("Invalid numeric or date format provided for loan record.", "danger")
    except Exception as e:
        db.session.rollback()
        flash(f"Error recording loan: {str(e)}", "danger")
    return redirect(url_for("finance.dashboard"))

@finance_bp.route("/admin/make-expense", methods=["POST"])
@login_required
def admin_make_expense():
    if not _can_manage_finance():
        flash("Unauthorized action.", "danger")
        return redirect(url_for("finance.dashboard"))
    try:
        title = (request.form.get("title") or "").strip()
        amount = float(request.form.get("amount", 0))
        category = (request.form.get("category") or "Administrative").strip()
        if not title or amount <= 0:
            flash("Please provide a valid expense title and positive amount.", "warning")
            return redirect(url_for("finance.dashboard"))
        date_str = request.form.get("date_recorded")
        date_recorded = datetime.strptime(date_str, "%Y-%m-%d") if date_str else datetime.utcnow()
        new_expense = Expense(title=title, amount=amount, category=category, recorded_by=current_user.id, date_recorded=date_recorded)
        db.session.add(new_expense)
        db.session.commit()
        flash("Operational expense logged successfully.", "success")
    except Exception as e:
        db.session.rollback()
        flash(f"Error logging expense: {str(e)}", "danger")
    return redirect(url_for("finance.dashboard"))

@finance_bp.route("/admin/record-fine", methods=["POST"])
@login_required
def admin_record_fine():
    if not _can_manage_finance():
        flash("Unauthorized action.", "danger")
        return redirect(url_for("finance.dashboard"))
    try:
        user_id = request.form.get("user_id", type=int)
        fee_type = (request.form.get("fee_type") or "Penalty").strip()
        amount = float(request.form.get("amount", 0))
        if not user_id or amount <= 0:
            flash("Please select a valid member and positive amount.", "warning")
            return redirect(url_for("finance.dashboard"))
        date_str = request.form.get("date_recorded")
        date_recorded = datetime.strptime(date_str, "%Y-%m-%d") if date_str else datetime.utcnow()
        new_fine = FineFee(user_id=user_id, fee_type=fee_type, amount=amount, status="Unpaid", date_recorded=date_recorded)
        db.session.add(new_fine)
        db.session.commit()
        flash("Fine or fee recorded successfully.", "success")
    except Exception as e:
        db.session.rollback()
        flash(f"Error recording fine: {str(e)}", "danger")
    return redirect(url_for("finance.dashboard"))

@finance_bp.route("/admin/pay-fine/<int:fine_id>", methods=["POST"])
@login_required
def admin_pay_fine(fine_id):
    if not _can_manage_finance():
        flash("Unauthorized action.", "danger")
        return redirect(url_for("finance.dashboard"))
    fine = FineFee.query.get_or_404(fine_id)
    try:
        fine.status = "Paid"
        db.session.commit()
        flash(f"Fine #{fine.id} marked as Paid successfully.", "success")
    except Exception as e:
        db.session.rollback()
        flash(f"Error updating fine: {str(e)}", "danger")
    return redirect(url_for("finance.dashboard"))

@finance_bp.route("/savings/edit/<int:id>", methods=["POST"])
@login_required
def edit_savings(id):
    if not _can_manage_finance():
        flash("Unauthorized access.", "danger")
        return redirect(url_for("finance.dashboard"))
    saving = Savings.query.get_or_404(id)
    new_deposit_type = (request.form.get("deposit_type") or "").strip()
    new_amount = request.form.get("amount")
    try:
        amount_val = float(new_amount)
        if not new_deposit_type or amount_val <= 0:
            flash("Deposit type and a positive amount are required.", "warning")
            return redirect(url_for("finance.dashboard"))
        saving.deposit_type = new_deposit_type
        saving.amount = amount_val
        db.session.commit()
        flash("Savings record updated successfully!", "success")
    except Exception as e:
        db.session.rollback()
        flash(f"Error updating record: {e}", "danger")
    return redirect(url_for("finance.dashboard"))

@finance_bp.route("/savings/delete/<int:id>", methods=["POST"])
@login_required
def delete_savings(id):
    if not _can_manage_finance():
        flash("Unauthorized access.", "danger")
        return redirect(url_for("finance.dashboard"))
    saving = Savings.query.get_or_404(id)
    try:
        db.session.delete(saving)
        db.session.commit()
        flash("Savings record deleted successfully.", "success")
    except Exception as e:
        db.session.rollback()
        flash(f"Error deleting record: {e}", "danger")
    return redirect(url_for("finance.dashboard"))

# ================= LOAN REPAYMENT EDIT & DELETE =================

@finance_bp.route("/repayment/edit/<int:id>", methods=["POST"])
@login_required
def edit_loan_repayment(id):
    if not _can_manage_finance():
        flash("Unauthorized access.", "danger")
        return redirect(url_for("finance.dashboard"))
    repayment = LoanRepayment.query.options(joinedload(LoanRepayment.loan)).get_or_404(id)
    raw_amount = request.form.get("amount") or request.form.get("amount_repaid")
    payment_method = request.form.get("payment_method")
    reference = request.form.get("reference")
    try:
        new_amount = float(raw_amount)
        if new_amount <= 0:
            flash("Repayment amount must be greater than zero.", "warning")
            return redirect(url_for("finance.dashboard"))
        repayment.amount = new_amount
        if payment_method is not None and payment_method.strip() != "":
            repayment.payment_method = payment_method.strip()
        if reference is not None:
            repayment.reference = reference.strip() or None
        if repayment.loan:
            # NEW: Re-sync total from loan_repayments after edit
            db.session.flush()
            sync_loan_from_repayments(repayment.loan)
            # If loan was Fully Paid but repaid now < due, re-open it
            if repayment.loan.status == "Fully Paid":
                # total_due for Fully Paid == repaid, so check frozen due instead:
                # If user reduced a repayment, loan is no longer fully paid - handled by check below
                pass
            repayment.loan.check_and_update_status()
            # If balance > 0 after edit, it should not stay Fully Paid
            if repayment.loan.status == "Fully Paid" and float(repayment.loan.amount_repaid or 0) <= 0:
                repayment.loan.status = "Active"
                repayment.loan.date_fully_paid = None
        db.session.commit()
        flash("Loan repayment record updated successfully!", "success")
    except (ValueError, TypeError):
        db.session.rollback()
        flash("Invalid repayment amount provided.", "danger")
    except Exception as e:
        db.session.rollback()
        flash(f"Error updating repayment: {e}", "danger")
    return redirect(url_for("finance.dashboard"))

@finance_bp.route("/repayment/delete/<int:id>", methods=["POST"])
@login_required
def delete_loan_repayment(id):
    if not _can_manage_finance():
        flash("Unauthorized access.", "danger")
        return redirect(url_for("finance.dashboard"))
    repayment = LoanRepayment.query.options(joinedload(LoanRepayment.loan)).get_or_404(id)
    loan = repayment.loan
    try:
        db.session.delete(repayment)
        db.session.flush()
        if loan:
            # NEW: After delete, total_repaid drops - sync + re-evaluate status
            # Need to expire repayments so sync sees the deletion
            db.session.expire(loan, ["repayments"])
            # Reload repayments
            loan.repayments = LoanRepayment.query.filter_by(loan_id=loan.id).order_by(LoanRepayment.date_paid.desc()).all()
            sync_loan_from_repayments(loan)
            # If we deleted the final payment, loan is no longer Fully Paid
            if loan.status == "Fully Paid" and loan.repayments:
                # Re-open if there are still repayments but loan was marked paid by mistake?
                # Keep Fully Paid only if admin explicitly wants it - otherwise recalc:
                # For safety, if deleted repayment was the one that completed it, re-open:
                loan.status = "Active"
                loan.date_fully_paid = None
                loan.check_and_update_status()
            elif loan.status == "Fully Paid" and not loan.repayments:
                loan.status = "Active"
                loan.date_fully_paid = None
        db.session.commit()
        flash("Loan repayment record deleted successfully.", "success")
    except Exception as e:
        db.session.rollback()
        flash(f"Error deleting repayment: {e}", "danger")
    return redirect(url_for("finance.dashboard"))

# ================= FINES & FEES =================

@finance_bp.route("/fine/edit/<int:id>", methods=["POST"])
@login_required
def edit_fine(id):
    if not _can_manage_finance():
        flash("Unauthorized access.", "danger")
        return redirect(url_for("finance.dashboard"))
    fine = FineFee.query.get_or_404(id)
    new_fee_type = (request.form.get("fee_type") or "").strip()
    new_amount = request.form.get("amount")
    new_status = (request.form.get("status") or "").strip()
    try:
        amount_val = float(new_amount)
        if not new_fee_type or amount_val <= 0:
            flash("Fee type and a positive amount are required.", "warning")
            return redirect(url_for("finance.dashboard"))
        fine.fee_type = new_fee_type
        fine.amount = amount_val
        if new_status:
            fine.status = new_status
        db.session.commit()
        flash("Fine or fee record updated successfully!", "success")
    except Exception as e:
        db.session.rollback()
        flash(f"Error updating fine/fee: {e}", "danger")
    return redirect(url_for("finance.dashboard"))

@finance_bp.route("/fine/delete/<int:id>", methods=["POST"])
@login_required
def delete_fine(id):
    if not _can_manage_finance():
        flash("Unauthorized access.", "danger")
        return redirect(url_for("finance.dashboard"))
    fine = FineFee.query.get_or_404(id)
    try:
        db.session.delete(fine)
        db.session.commit()
        flash("Fine or fee record deleted successfully.", "success")
    except Exception as e:
        db.session.rollback()
        flash(f"Error deleting fine/fee: {e}", "danger")
    return redirect(url_for("finance.dashboard"))

# ================= LOAN PORTFOLIO EDIT & DELETE =================

@finance_bp.route("/loans/<int:loan_id>/edit", methods=["POST"])
@login_required
def edit_loan(loan_id):
    if not _can_manage_finance():
        flash("Unauthorized access to loan records.", "danger")
        return redirect(url_for("finance.dashboard"))
    loan = Loan.query.options(joinedload(Loan.repayments)).get_or_404(loan_id)
    try:
        loan_type = (request.form.get("loan_type") or loan.loan_type).strip()
        amount_requested = float(request.form.get("amount_requested", loan.amount_requested))
        tenure_months = int(request.form.get("tenure_months", loan.tenure_months))
        # NEW: target_repaid is compared to SUM(loan_repayments), not stale column
        current_repaid = round(sum(float(r.amount or 0) for r in (loan.repayments or [])), 2)
        target_repaid = float(request.form.get("amount_repaid", current_repaid))
        status = (request.form.get("status") or loan.status).strip()
        raw_rate = request.form.get("interest_rate")
        interest_rate = float(str(raw_rate).replace("%", "").strip()) if raw_rate and str(raw_rate).strip() != "" else (7.0 if loan_type.lower() == "emergency" else 10.0)
        if amount_requested <= 0:
            flash("Principal loan amount must be greater than zero.", "warning")
            return redirect(url_for("finance.dashboard"))
        if target_repaid < 0:
            flash("Repaid amount cannot be negative.", "warning")
            return redirect(url_for("finance.dashboard"))

        repaid_delta = round(target_repaid - current_repaid, 2)

        loan.loan_type = loan_type
        loan.amount_requested = amount_requested
        loan.tenure_months = tenure_months
        loan.interest_rate = interest_rate
        loan.status = status

        if status == "Fully Paid" and not loan.date_fully_paid:
            loan.date_fully_paid = datetime.utcnow()
        if status in ("Approved", "Active", "Defaulted") and loan.date_fully_paid:
            loan.date_fully_paid = None

        if repaid_delta > 0:
            # NEW: Creates a row in loan_repayments - easy tracking
            loan.record_repayment(
                amount=repaid_delta,
                paid_by_user_id=loan.user_id,
                payment_method="Finance Adjustment",
                notes=f"Recorded via Finance edit by {current_user.fname} {current_user.lname}",
            )
        elif repaid_delta < 0:
            excess = abs(repaid_delta)
            ordered_reps = sorted(
                list(loan.repayments or []),
                key=lambda r: (getattr(r, "date_paid", None) or datetime.min, r.id),
                reverse=True,
            )
            for rep in ordered_reps:
                if excess <= 0:
                    break
                rep_amt = float(rep.amount or 0.0)
                if rep_amt <= excess:
                    excess = round(excess - rep_amt, 2)
                    db.session.delete(rep)
                else:
                    rep.amount = round(rep_amt - excess, 2)
                    excess = 0.0
            db.session.flush()
            db.session.expire(loan, ["repayments"])
            # Re-sync after trimming repayments
            loan.repayments = LoanRepayment.query.filter_by(loan_id=loan.id).order_by(LoanRepayment.date_paid.desc()).all()
            sync_loan_from_repayments(loan)

        loan.check_and_update_status()
        db.session.commit()
        flash(f"Loan #{loan.id} updated successfully.", "success")
    except (ValueError, TypeError):
        db.session.rollback()
        flash("Invalid numeric values submitted for loan update.", "danger")
    except Exception as e:
        db.session.rollback()
        flash(f"Could not update loan record: {str(e)}", "danger")
    return redirect(url_for("finance.dashboard"))

@finance_bp.route("/loans/<int:loan_id>/delete", methods=["POST"])
@login_required
def delete_loan(loan_id):
    if not _can_manage_finance():
        flash("Unauthorized access to loan records.", "danger")
        return redirect(url_for("finance.dashboard"))
    loan = Loan.query.get_or_404(loan_id)
    try:
        borrower_label = f"{loan.user.fname} {loan.user.lname}" if loan.user else f"Loan #{loan.id}"
        db.session.delete(loan)  # cascade deletes loan_repayments
        db.session.commit()
        flash(f"Deleted loan record #{loan_id} ({borrower_label}).", "success")
    except Exception as e:
        db.session.rollback()
        flash(f"Could not delete loan record: {str(e)}", "danger")
    return redirect(url_for("finance.dashboard"))