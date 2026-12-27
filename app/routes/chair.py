from flask import Blueprint, render_template, redirect, url_for, flash, request, session, current_app
from flask_login import login_required, current_user
from app.models import User, Loan, Minute, Notification, Savings
from datetime import datetime
from app import db
import uuid
from sqlalchemy import or_

chair_bp = Blueprint('chair', __name__, url_prefix='/chair')

@chair_bp.route('/dashboard')
@login_required
def dashboard():
    tx_token = issue_savings_token()
    if current_user.role != 'chair':
        flash('Access restricted to the Chairman.', 'danger')
        return redirect(url_for('auth.login'))

    total_members = User.query.count()
    pending_loans = Loan.query.filter_by(status='Pending').all()
    approved_loans = Loan.query.filter(Loan.status.in_(['Approved', 'Active'])).all()
    pending_activations = User.query.filter_by(is_active_account=False).count()
    active_defaulters = Loan.query.filter(Loan.status.in_(['Approved', 'Active', 'Defaulted'])).all()
    recent_minutes = Minute.query.order_by(Minute.meeting_date.desc()).all()
    all_members = User.query.order_by(User.fname.asc()).all()

    personal_savings = Savings.query.filter_by(user_id=current_user.id).order_by(Savings.date_recorded.desc()).all()
    personal_loans = Loan.query.filter_by(user_id=current_user.id).order_by(Loan.date_applied.desc()).all()
    current_user_savings = sum(s.amount for s in personal_savings)

    return render_template(
        'chair/dashboard.html',
        total_members=total_members,
        pending_loans=pending_loans,
        approved_loans=approved_loans,
        pending_activations=pending_activations,
        active_defaulters=active_defaulters,
        recent_minutes=recent_minutes,
        all_members=all_members,
        savings=personal_savings,
        loans=personal_loans,
        current_user_savings=current_user_savings,
        tx_token=tx_token
    )

@chair_bp.route('/member/update-role', methods=['POST'])
@login_required
def update_member_role():
    if current_user.role != 'chair':
        flash('Unauthorized action. Restricted to the Chairman.', 'danger')
        return redirect(url_for('auth.login'))
    user_id = request.form.get('user_id')
    new_role = request.form.get('new_role')
    valid_roles = ['member', 'secretary', 'treasurer', 'finance', 'chair']
    if new_role not in valid_roles:
        flash('Invalid role specified.', 'warning')
        return redirect(url_for('chair.dashboard'))
    target_user = User.query.get_or_404(user_id)
    if target_user.id == current_user.id:
        flash('You cannot alter your own Chairman status directly from this panel.', 'warning')
        return redirect(url_for('chair.dashboard'))
    try:
        old_role = target_user.role
        target_user.role = new_role
        notif = Notification(
            user_id=target_user.id,
            title="System Role Updated",
            message=f"Your SACCO role has been updated from {old_role.capitalize()} to {new_role.capitalize()} by the Chairman.",
            category="governance"
        )
        db.session.add(notif)
        db.session.commit()
        flash(f'Successfully updated {target_user.fname} {target_user.lname} to {new_role.capitalize()}.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Error updating role: {str(e)}', 'danger')
    return redirect(url_for('chair.dashboard'))

def issue_savings_token():
    token = str(uuid.uuid4())
    session["savings_tx_token"] = token
    session.modified = True
    return token

def _require_chair():
    if not current_user.is_authenticated or current_user.role != "chair":
        flash("Unauthorized action.", "danger")
        return redirect(url_for("auth.login"))
    return None

@chair_bp.route("/loan/review/<int:loan_id>", methods=["GET"])
@login_required
def review_loan(loan_id):
    unauthorized = _require_chair()
    if unauthorized:
        return unauthorized
    loan = Loan.query.get_or_404(loan_id)
    return render_template("chair/review_loan.html", loan=loan)

# ===== NEW: CHAIR RECOMMENDS ONLY — DOES NOT APPROVE / REJECT =====
def _apply_recommendation(loan: Loan, recommendation: str, chair_notes: str):
    now = datetime.utcnow()
    loan.chair_recommendation = recommendation
    loan.chair_notes = chair_notes or None
    loan.date_reviewed = now
    # CRITICAL: Status stays Pending. Finance decides final approval.
    # loan.status = "Pending"  # do not change
    # loan.date_approved = None  # do not set

    # Notify member that Chair has reviewed (not approved)
    notif = Notification(
        user_id=loan.user_id,
        title="Loan Reviewed by Chairman",
        message=(
            f"Your loan request of UGX {loan.amount_requested:,.2f} has been reviewed by the Chairman. "
            f"Chair Recommendation: {recommendation}. "
            + (f"Chair Notes: {chair_notes}" if chair_notes else "")
            + " Awaiting final Finance approval."
        ),
        category="loan",
    )
    db.session.add(notif)
    db.session.commit()

@chair_bp.route("/loan/recommend/<int:loan_id>", methods=["POST"])
@login_required
def recommend_loan(loan_id):
    unauthorized = _require_chair()
    if unauthorized:
        return unauthorized
    loan = Loan.query.get_or_404(loan_id)
    if loan.status != 'Pending':
        flash(f'Loan #{loan.id} is already {loan.status}. Only Pending loans can be recommended.', 'warning')
        return redirect(url_for('chair.dashboard'))

    recommendation = (request.form.get("recommendation") or "").strip()
    chair_notes = (request.form.get("chair_notes") or "").strip()

    valid = ['Approve as Requested', 'Approve with Reduced Amount', 'Approve with Conditions', 'Decline Due to DTI / Risk', 'Defer - Needs More Review']
    if recommendation not in valid:
        flash('Please select a valid recommendation.', 'danger')
        return redirect(url_for('chair.dashboard'))
    if not chair_notes:
        flash('Chair notes / reason are required for Finance to make a guided decision.', 'danger')
        return redirect(url_for('chair.dashboard'))

    try:
        _apply_recommendation(loan, recommendation, chair_notes)
        flash(f'Recommendation saved for Loan #{loan.id}: {recommendation}. Status remains Pending for Finance.', 'success')
    except Exception as exc:
        db.session.rollback()
        current_app.logger.exception("Error saving recommendation %s: %s", loan_id, exc)
        flash(f'Failed to save recommendation: {exc}', 'danger')
        return redirect(url_for("chair.review_loan", loan_id=loan_id))
    return redirect(url_for('chair.dashboard'))

# ===== DEPRECATED: Keep old URLs but make them recommend-only (so old buttons don't break) =====
@chair_bp.route("/loan/approve/<int:loan_id>", methods=["POST"])
@login_required
def approve_loan(loan_id):
    # Old approve button now = Recommend Approve, NOT final approve
    unauthorized = _require_chair()
    if unauthorized:
        return unauthorized
    loan = Loan.query.get_or_404(loan_id)
    recommendation = (request.form.get("recommendation") or "Approve as Requested").strip()
    chair_notes = (request.form.get("chair_notes") or "").strip() or "Recommended for approval by Chair."
    try:
        _apply_recommendation(loan, recommendation, chair_notes)
        flash(f'Chair recommendation saved: {recommendation}. Finance will now decide final approval.', 'success')
    except Exception as exc:
        db.session.rollback()
        flash(f'Failed to save recommendation: {exc}', 'danger')
    return redirect(url_for('chair.dashboard'))

@chair_bp.route("/loan/reject/<int:loan_id>", methods=["POST"])
@login_required
def reject_loan(loan_id):
    # Old reject button now = Recommend Decline, NOT final reject
    unauthorized = _require_chair()
    if unauthorized:
        return unauthorized
    loan = Loan.query.get_or_404(loan_id)
    recommendation = (request.form.get("recommendation") or "Decline Due to DTI / Risk").strip()
    chair_notes = (request.form.get("chair_notes") or "").strip() or "Recommended for decline by Chair."
    try:
        _apply_recommendation(loan, recommendation, chair_notes)
        flash(f'Chair recommendation saved: {recommendation}. Finance will now decide final decision.', 'warning')
    except Exception as exc:
        db.session.rollback()
        flash(f'Failed to save recommendation: {exc}', 'danger')
    return redirect(url_for('chair.dashboard'))