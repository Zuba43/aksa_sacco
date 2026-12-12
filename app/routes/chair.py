from flask import Blueprint, render_template, redirect, url_for, flash, request,session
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

    # Fetch all members list for Chairman's Role Management table & modal
    all_members = User.query.order_by(User.fname.asc()).all()
    print("DEBUG: All members fetched ->", [u.username for u in all_members])

    # Personal member context for the Chairman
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

# Executive Role Assignment / Promotion & Demotion by Chairman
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

    # Prevent chair from demoting themselves accidentally
    if target_user.id == current_user.id:
        flash('You cannot alter your own Chairman status directly from this panel.', 'warning')
        return redirect(url_for('chair.dashboard'))

    try:
        old_role = target_user.role
        target_user.role = new_role
        
        # Notify user of role change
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


@chair_bp.route("/loan/approve/<int:loan_id>", methods=["POST"])
@login_required
def approve_loan(loan_id):
    unauthorized = _require_chair()
    if unauthorized:
        return unauthorized

    loan = Loan.query.get_or_404(loan_id)
    now = datetime.utcnow()
    chair_notes = (request.form.get("chair_notes") or "").strip()
    recommendation = (request.form.get("recommendation") or "").strip()

    loan.status = "Approved"
    loan.date_approved = now
    loan.date_reviewed = now
    loan.chair_recommendation = recommendation or "Approve as Requested"
    loan.chair_notes = chair_notes or None

    note_suffix = f" Chairperson notes: {chair_notes}" if chair_notes else ""
    notif = Notification(
        user_id=loan.user_id,
        title="Loan Approved by Chairman",
        message=(
            f"Your loan request of UGX {loan.amount_requested:,.2f} has been "
            f"approved by the SACCO Chairman.{note_suffix}"
        ),
        category="loan",
    )
    db.session.add(notif)
    db.session.commit()

    flash(
        f"Loan request for UGX {loan.amount_requested:,.2f} approved successfully.",
        "success",
    )
    return redirect(url_for("chair.dashboard"))


@chair_bp.route("/loan/reject/<int:loan_id>", methods=["POST"])
@login_required
def reject_loan(loan_id):
    unauthorized = _require_chair()
    if unauthorized:
        return unauthorized

    loan = Loan.query.get_or_404(loan_id)
    now = datetime.utcnow()
    chair_notes = (request.form.get("chair_notes") or "").strip()
    recommendation = (request.form.get("recommendation") or "").strip()

    loan.status = "Rejected"
    loan.date_reviewed = now
    loan.chair_recommendation = recommendation or "Decline Due to DTI / Risk"
    loan.chair_notes = chair_notes or None

    reason_suffix = f" Reason/Notes: {chair_notes}" if chair_notes else ""
    notif = Notification(
        user_id=loan.user_id,
        title="Loan Request Rejected",
        message=(
            f"Your loan request of UGX {loan.amount_requested:,.2f} was not "
            f"approved after executive review.{reason_suffix}"
        ),
        category="loan",
    )
    db.session.add(notif)
    db.session.commit()

    flash(
        f"Loan request of UGX {loan.amount_requested:,.2f} rejected.",
        "warning",
    )
    return redirect(url_for("chair.dashboard"))