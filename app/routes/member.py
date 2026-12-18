from flask import Blueprint, render_template, redirect, url_for, flash, request,session
from flask_login import login_required, current_user
from app.models import Savings, Loan, Notification, Minute, FineFee,LoanRepayment
from app import db
import uuid
from app.utils import send_guarantor_notification
from datetime import datetime, timedelta

member_bp = Blueprint('member', __name__, url_prefix='/member')
@member_bp.route('/dashboard')
@login_required
def dashboard():
    if not current_user.is_active_account:
        flash('Your account is pending activation by the Secretary.', 'warning')
        return redirect(url_for('auth.login'))
    tx_token = issue_savings_token()

    user_savings = Savings.query.filter_by(user_id=current_user.id).order_by(Savings.date_recorded.desc()).all()
    total_savings = sum(s.amount for s in user_savings)
    projected_profit = total_savings * 0.05

    # NEW: Load loans WITH repayments so last payment is available
    from sqlalchemy.orm import joinedload
    user_loans = Loan.query.options(
        joinedload(Loan.repayments)
    ).filter_by(user_id=current_user.id).order_by(Loan.date_applied.desc()).all()

    # NEW: Sync each loan from loan_repayments (source of truth) + attach last payment
    for loan in user_loans:
        # Sync amount_repaid from loan_repayments
        reps = list(loan.repayments or [])
        loan.total_repaid_calc = round(sum(float(r.amount or 0) for r in reps), 2)
        loan.amount_repaid = loan.total_repaid_calc
        if reps:
            # repayments are ordered desc, so [0] = newest = LAST payment
            last = max(reps, key=lambda r: (r.date_paid or datetime.min, r.id))
            loan.last_payment = last
            loan.last_payment_amount = float(last.amount or 0)
            loan.last_payment_date = last.date_paid
            loan.last_payment_method = last.payment_method or "—"
            loan.last_repaid_at = last.date_paid
        else:
            loan.last_payment = None
            loan.last_payment_amount = 0.0
            loan.last_payment_date = None
            loan.last_payment_method = None
        # Balance uses frozen total_due if Fully Paid
        loan.balance_calc = loan.balance_remaining
        loan.total_due_calc = loan.total_due

    # Automatically evaluate statuses
    status_updated = False
    for loan in user_loans:
        old_status = loan.status
        loan.check_and_update_status()
        if loan.status != old_status:
            status_updated = True

    if status_updated:
        db.session.commit()
        # Re-attach after commit (commit can expire objects)
        for loan in user_loans:
            reps = list(loan.repayments or [])
            loan.total_repaid_calc = round(sum(float(r.amount or 0) for r in reps), 2)
            loan.balance_calc = loan.balance_remaining
            loan.total_due_calc = loan.total_due
            if reps:
                last = max(reps, key=lambda r: (r.date_paid or datetime.min, r.id))
                loan.last_payment = last
                loan.last_payment_amount = float(last.amount or 0)
                loan.last_payment_date = last.date_paid
                loan.last_payment_method = last.payment_method or "—"

    notifications = Notification.query.filter(
        (Notification.user_id == current_user.id) | (Notification.user_id == None)
    ).order_by(Notification.created_at.desc()).all()

    recent_minutes = Minute.query.order_by(Minute.created_at.desc()).limit(5).all()
    fines_fees = FineFee.query.filter_by(user_id=current_user.id).all()
    loan_repayments = (
        LoanRepayment.query.filter_by(user_id=current_user.id)
        .order_by(LoanRepayment.date_paid.desc())
        .all()
    )

    # NEW: Overall last payment across ALL loans - for top card
    overall_last_payment = loan_repayments[0] if loan_repayments else None
    total_loan_balance = sum(float(l.balance_calc or 0) for l in user_loans)
    total_loan_due = sum(float(l.total_due_calc or 0) for l in user_loans)
    total_loan_repaid = sum(float(l.total_repaid_calc or 0) for l in user_loans)

    recent_transactions = []
    for s in user_savings:
        recent_transactions.append({
            'date': s.date_recorded,
            'type': f"Savings Deposit ({s.deposit_type or 'Friday'})",
            'amount': s.amount,
            'is_credit': True,
            'badge': 'Savings Ledger',
        })
    for rep in loan_repayments:
        method_label = f" · {rep.payment_method}" if rep.payment_method else ""
        recent_transactions.append({
            'date': rep.date_paid,
            'type': f"Loan Repayment (Loan #{rep.loan_id})",
            'amount': rep.amount,
            'is_credit': False,
            'badge': f"Installment Paid{method_label}",
        })
    for loan in user_loans:
        if loan.status in ('Approved', 'Active', 'Fully Paid', 'Defaulted') and loan.date_approved:
            recent_transactions.append({
                'date': loan.date_approved,
                'type': f"Loan Disbursed (#{loan.id})",
                'amount': loan.amount_requested,
                'is_credit': True,
                'badge': 'Loan Credit',
            })
    for ff in fines_fees:
        recent_transactions.append({
            'date': ff.date_recorded,
            'type': f"Fine/Fee: {ff.fee_type}",
            'amount': ff.amount,
            'is_credit': False,
            'badge': f"Fee · {ff.status or 'Recorded'}",
        })
    recent_transactions.sort(key=lambda x: x['date'] if x['date'] else datetime.min, reverse=True)
    recent_transactions = recent_transactions[:5]

    return render_template(
        'member/dashboard.html',
        savings=user_savings,
        total_savings=total_savings,
        projected_profit=projected_profit,
        loans=user_loans,
        notifications=notifications,
        recent_minutes=recent_minutes,
        recent_transactions=recent_transactions,
        tx_token=tx_token,
        # NEW: For top summary card
        overall_last_payment=overall_last_payment,
        total_loan_balance=total_loan_balance,
        total_loan_due=total_loan_due,
        total_loan_repaid=total_loan_repaid,
    )
    
def issue_savings_token():
    token = str(uuid.uuid4())
    session["savings_tx_token"] = token
    session.modified = True
    return token


def _redirect_after_savings():
    # If coming from finance dashboard or current_user is finance, keep them where they started if referrer is finance
    ref = request.referrer or ""
    if "/finance" in ref:
        return redirect(ref)
    return redirect(url_for("member.dashboard"))


@member_bp.route("/save-friday", methods=["POST"])
@login_required
def save_friday():
    submitted_token = (request.form.get("tx_token") or "").strip()
    expected_token = session.pop("savings_tx_token", None)
    session.modified = True

    if not expected_token or submitted_token != expected_token:
        # Re-issue a fresh token so the user isn't locked out on the next attempt
        issue_savings_token()
        flash(
            "Transaction is still processing or has already been submitted.",
            "warning",
        )
        return _redirect_after_savings()

    try:
        amount = float(request.form.get("amount", 0))
    except (TypeError, ValueError):
        issue_savings_token()
        flash("Please enter a valid deposit amount.", "danger")
        return _redirect_after_savings()

    saving_period = request.form.get("saving_period", "friday")

    parsed_friday_date = None
    custom_months_str = None
    period_label = "Savings Deposit"

    min_limit = 2000
    max_limit = 25000

    if saving_period == "friday":
        friday_date_str = request.form.get("friday_date")
        if not friday_date_str:
            issue_savings_token()
            flash("Please select a valid Friday date from the calendar.", "danger")
            return _redirect_after_savings()

        try:
            parsed_friday_date = datetime.strptime(friday_date_str, "%Y-%m-%d").date()
            if parsed_friday_date.weekday() != 4:
                issue_savings_token()
                flash("Selected date must be a Friday.", "danger")
                return _redirect_after_savings()
        except ValueError:
            issue_savings_token()
            flash("Invalid date format received.", "danger")
            return _redirect_after_savings()

        period_label = f"Friday Weekly ({parsed_friday_date.strftime('%d %b %Y')})"
        min_limit = 2000
        max_limit = 25000

    elif saving_period == "custom":
        custom_months_list = request.form.getlist("custom_months")
        if not custom_months_list:
            issue_savings_token()
            flash("Please select at least one month for custom savings.", "danger")
            return _redirect_after_savings()

        custom_months_str = ", ".join(custom_months_list)
        month_count = len(custom_months_list)

        min_limit = 8000 * month_count
        max_limit = 125000 * month_count
        period_label = f"Custom Savings ({custom_months_str})"

    if amount < min_limit or amount > max_limit:
        issue_savings_token()
        flash(
            f"Contributions for {period_label.lower()} must be between UGX {min_limit:,.0f} and UGX {max_limit:,.0f}.",
            "danger",
        )
        return _redirect_after_savings()

    try:
        new_savings = Savings(
            user_id=current_user.id,
            amount=amount,
            deposit_type=period_label,
            friday_date=parsed_friday_date,
            custom_months=custom_months_str,
        )
        db.session.add(new_savings)
        db.session.commit()
    except Exception:
        db.session.rollback()
        issue_savings_token()
        flash("Error recording deposit. Please try again.", "danger")
        return _redirect_after_savings()

    flash(
        f"Successfully recorded deposit of UGX {amount:,.2f} ({period_label})!",
        "success",
    )
    return _redirect_after_savings()

# Handle Loan Application Request with Guarantor and Loan Type Support
@member_bp.route('/apply-loan', methods=['POST'])
@login_required
def apply_loan():
    loan_type = request.form.get('loan_type', 'general')
    amount_requested = float(request.form.get('amount_requested', 0))
    tenure_months = int(request.form.get('tenure_months', 1))
    
    guarantor_name = request.form.get('guarantor_name', '').strip()
    guarantor_email = request.form.get('guarantor_email', '').strip()
    guarantor_phone = request.form.get('guarantor_phone', '').strip()

    # Basic validations
    if not all([guarantor_name, guarantor_email, guarantor_phone]):
        flash("All guarantor fields are required.", "danger")
        return redirect(url_for('member.dashboard'))

    if amount_requested < 50000:
        flash("Minimum loan amount is UGX 50,000.", "warning")
        return redirect(url_for('member.dashboard'))

    # Business Rule Adjustments
    if loan_type == 'emergency':
        interest_rate = 7.0
        tenure_months = 1  # Force 1 month for emergency loans
    else:
        interest_rate = 10.0
        if tenure_months > 3:
            tenure_months = 3  # Max 3 months for general loans

    try:
        new_loan = Loan(
            user_id=current_user.id,
            loan_type=loan_type,
            amount_requested=amount_requested,
            tenure_months=tenure_months,
            interest_rate=interest_rate,
            guarantor_name=guarantor_name,
            guarantor_email=guarantor_email,
            guarantor_phone=guarantor_phone,
            status='Pending'
        )
        
        db.session.add(new_loan)
        db.session.commit()

        # Send email to guarantor
        try:
            send_guarantor_notification(new_loan, current_user)
            flash("Loan application submitted successfully. Guarantor notified via email.", "success")
        except Exception as mail_err:
            flash("Loan application submitted, but failed to send guarantor email notification.", "warning")

    except Exception as e:
        db.session.rollback()
        flash("An error occurred while submitting your application. Please try again.", "danger")

    return redirect(url_for('member.dashboard'))

@member_bp.route('/repay-loan', methods=['POST'])
@login_required
def repay_loan():
    loan_id = request.form.get('loan_id', type=int)
    try:
        repayment_amount = float(request.form.get('repayment_amount', 0))
    except (TypeError, ValueError):
        repayment_amount = 0.0

    if not loan_id or repayment_amount <= 0:
        flash("Invalid repayment details provided.", "danger")
        return redirect(request.referrer or url_for('member.dashboard'))

    loan = Loan.query.filter_by(id=loan_id).first()
    if not loan:
        flash("Loan record not found.", "danger")
        return redirect(request.referrer or url_for('member.dashboard'))

    is_officer = getattr(current_user, 'role', '') in ('finance', 'treasurer', 'chair')
    if loan.user_id != current_user.id and not is_officer:
        flash("You are not authorized to record a repayment for this loan.", "danger")
        return redirect(request.referrer or url_for('member.dashboard'))

    if loan.status not in ['Approved', 'Active', 'Defaulted']:
        flash("Repayments can only be made against active, approved, or defaulted loans.", "warning")
        return redirect(request.referrer or url_for('member.dashboard'))

    payment_method = (request.form.get('payment_method') or '').strip() or None
    reference = (request.form.get('reference') or '').strip() or None
    notes = (
        f"Recorded by {current_user.fname} {current_user.lname}"
        if loan.user_id != current_user.id
        else None
    )

    try:
        loan.record_repayment(
            amount=repayment_amount,
            paid_by_user_id=loan.user_id,  # Attributes the repayment to the borrower's ledger
            payment_method=payment_method,
            reference=reference,
            notes=notes,
        )
        db.session.commit()

        if loan.status == 'Fully Paid':
            flash(
                f"Repayment of UGX {repayment_amount:,.2f} recorded! Loan #{loan.id} is now fully settled.",
                "success",
            )
        else:
            flash(
                f"Repayment of UGX {repayment_amount:,.2f} recorded. Remaining balance: UGX {loan.balance_remaining:,.2f}.",
                "success",
            )
    except Exception as e:
        db.session.rollback()
        flash(f"An error occurred while processing your repayment: {str(e)}", "danger")

    return redirect(request.referrer or url_for('member.dashboard'))