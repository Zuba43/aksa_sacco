from flask import Blueprint, render_template, redirect, url_for, flash, request
from flask_login import login_required, current_user
from app.models import User, Loan, Savings, LoanRepayment
from app import db
from datetime import datetime
from sqlalchemy.orm import joinedload

finance_bp = Blueprint('finance', __name__, url_prefix='/finance')

def _finance_only():
    if current_user.role != 'finance':
        flash('Access denied. Finance / Auditor only.', 'danger')
        return False
    return True

@finance_bp.route('/dashboard')
@login_required
def dashboard():
    if not _finance_only():
        return redirect(url_for('dashboard.index'))

    # --- LOANS: all, newest first, with member + repayments (read-only) ---
    all_loans = Loan.query.options(
        joinedload(Loan.repayments),
        joinedload(Loan.user)
    ).order_by(Loan.date_applied.desc()).all()

    for loan in all_loans:
        reps = list(loan.repayments or [])
        loan.total_repaid_calc = round(sum(float(r.amount or 0) for r in reps), 2)
        # total_due / balance now use approved_amount via model property
        loan.total_due_calc = loan.total_due
        loan.balance_calc = loan.balance_remaining

    pending_loans = [l for l in all_loans if l.status == 'Pending']
    approved_loans = [l for l in all_loans if l.status in ('Approved', 'Active')]
    rejected_loans = [l for l in all_loans if l.status == 'Rejected']

    # --- SAVINGS LEDGER: all members, read-only ---
    all_savings = Savings.query.options(joinedload(Savings.user)).order_by(Savings.date_recorded.desc()).limit(500).all()
    total_savings_all = sum(float(s.amount or 0) for s in Savings.query.all())
    total_loans_due_all = sum(float(l.total_due_calc or 0) for l in all_loans)
    total_loans_repaid_all = sum(float(l.total_repaid_calc or 0) for l in all_loans)
    total_loans_balance_all = sum(float(l.balance_calc or 0) for l in all_loans)

    # --- MEMBERS summary (read-only) ---
    members = User.query.filter_by(role='member').order_by(User.fname.asc()).all()
    member_stats = []
    for m in members:
        ms = sum(float(s.amount or 0) for s in Savings.query.filter_by(user_id=m.id).all())
        ml = [l for l in all_loans if l.user_id == m.id]
        member_stats.append({
            'user': m,
            'total_savings': ms,
            'loan_count': len(ml),
            'loan_balance': sum(float(l.balance_calc or 0) for l in ml),
            'pending_count': len([l for l in ml if l.status == 'Pending']),
        })

    return render_template(
        'finance/dashboard.html',
        pending_loans=pending_loans,
        approved_loans=approved_loans,
        rejected_loans=rejected_loans,
        all_loans=all_loans,
        all_savings=all_savings,
        member_stats=member_stats,
        total_savings_all=total_savings_all,
        total_loans_due_all=total_loans_due_all,
        total_loans_repaid_all=total_loans_repaid_all,
        total_loans_balance_all=total_loans_balance_all,
    )

@finance_bp.route('/loan/<int:loan_id>/approve', methods=['POST'])
@login_required
def approve_loan(loan_id):
    if not _finance_only():
        return redirect(url_for('dashboard.index'))

    loan = Loan.query.get_or_404(loan_id)
    if loan.status != 'Pending':
        flash(f'Loan #{loan.id} is already {loan.status}. Cannot approve again.', 'warning')
        return redirect(url_for('finance.dashboard'))

    try:
        approved_amount = float(request.form.get('approved_amount', 0))
    except (TypeError, ValueError):
        approved_amount = 0

    # RULE: Finance can approve LESS, never MORE than requested
    if approved_amount < 50000:
        flash('Approved amount must be at least UGX 50,000.', 'danger')
        return redirect(url_for('finance.dashboard'))
    if approved_amount > float(loan.amount_requested or 0):
        flash(f'Cannot approve more than requested (UGX {loan.amount_requested:,.0f}). Approve less or equal.', 'danger')
        return redirect(url_for('finance.dashboard'))

    loan.approved_amount = approved_amount
    loan.approved_by_id = current_user.id
    loan.status = 'Approved'
    loan.date_approved = datetime.utcnow()
    loan.rejection_reason = None
    # total_due auto-recalculates from approved_amount via model property
    db.session.commit()

    flash(f'Loan #{loan.id} APPROVED for UGX {approved_amount:,.0f} (requested UGX {loan.amount_requested:,.0f}). Total Due: UGX {loan.total_due:,.0f}.', 'success')
    return redirect(url_for('finance.dashboard'))

@finance_bp.route('/loan/<int:loan_id>/reject', methods=['POST'])
@login_required
def reject_loan(loan_id):
    if not _finance_only():
        return redirect(url_for('dashboard.index'))

    loan = Loan.query.get_or_404(loan_id)
    if loan.status != 'Pending':
        flash(f'Loan #{loan.id} is already {loan.status}.', 'warning')
        return redirect(url_for('finance.dashboard'))

    reason = (request.form.get('rejection_reason') or '').strip() or 'Rejected by Finance'
    loan.status = 'Rejected'
    loan.approved_amount = 0
    loan.rejection_reason = reason
    loan.date_approved = None
    db.session.commit()

    flash(f'Loan #{loan.id} REJECTED. Reason: {reason}', 'danger')
    return redirect(url_for('finance.dashboard'))