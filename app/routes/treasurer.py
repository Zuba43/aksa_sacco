from flask import Blueprint, render_template, redirect, url_for, flash, request, session
from flask_login import login_required, current_user
from app.models import User, Loan, Savings, Expense
from app import db
from datetime import datetime, date, timedelta
from sqlalchemy.orm import joinedload
import uuid

treasurer_bp = Blueprint('treasurer', __name__, url_prefix='/treasurer')

def _treasurer_only():
    if current_user.role != 'treasurer':
        flash('Access denied. Treasurer only.', 'danger')
        return False
    return True

@treasurer_bp.route('/dashboard')
@login_required
def dashboard():
    if not _treasurer_only():
        return redirect(url_for('dashboard.index'))

    # --- Member side: Treasurer is ALSO a member ---
    tx_token = str(uuid.uuid4())
    session["savings_tx_token"] = tx_token
    session.modified = True

    my_savings_list = Savings.query.filter_by(user_id=current_user.id).order_by(Savings.date_recorded.desc()).all()
    current_user_savings = sum(float(s.amount or 0) for s in my_savings_list)
    my_loans = Loan.query.filter_by(user_id=current_user.id).order_by(Loan.date_applied.desc()).all()
    for l in my_loans:
        reps = list(l.repayments or [])
        l.total_repaid_calc = round(sum(float(r.amount or 0) for r in reps), 2)
        l.total_due_calc = l.total_due
        l.balance_calc = l.balance_remaining

    # --- Treasurer side: all members ---
    all_loans = Loan.query.options(joinedload(Loan.repayments), joinedload(Loan.user)).order_by(Loan.date_applied.desc()).all()
    for loan in all_loans:
        reps = list(loan.repayments or [])
        loan.total_repaid_calc = round(sum(float(r.amount or 0) for r in reps), 2)
        loan.total_due_calc = loan.total_due
        loan.balance_calc = loan.balance_remaining

    awaiting_disbursement = [l for l in all_loans if l.status == 'Approved' and float(l.total_repaid_calc or 0) == 0]
    active_loans = [l for l in all_loans if l.status in ('Active', 'Defaulted')]
    pending_loans = [l for l in all_loans if l.status == 'Pending']
    rejected_loans = [l for l in all_loans if l.status == 'Rejected']

    # --- FIX: Ledger filters — Today / Last 7 / This Month / Custom Range ---
    ledger_range = request.args.get('ledger_range', 'all')
    start_str = request.args.get('start', '') or ''
    end_str = request.args.get('end', '') or ''
    today = date.today()
    start_date = end_date = None

    if ledger_range == 'today':
        start_date = end_date = today
    elif ledger_range == 'week':
        start_date = today - timedelta(days=6)
        end_date = today
    elif ledger_range == 'month':
        start_date = today.replace(day=1)
        end_date = today
    elif ledger_range == 'custom':
        try:
            if start_str:
                start_date = datetime.strptime(start_str, '%Y-%m-%d').date()
            if end_str:
                end_date = datetime.strptime(end_str, '%Y-%m-%d').date()
        except ValueError:
            start_date = end_date = None
            ledger_range = 'all'

    # FIX: Keep KPI total unfiltered, ledger list filtered
    total_savings_all = sum(float(s.amount or 0) for s in Savings.query.all())

    ledger_query = Savings.query.options(joinedload(Savings.user))
    if start_date:
        ledger_query = ledger_query.filter(Savings.date_recorded >= datetime.combine(start_date, datetime.min.time()))
    if end_date:
        ledger_query = ledger_query.filter(Savings.date_recorded <= datetime.combine(end_date, datetime.max.time()))

    all_savings = ledger_query.order_by(Savings.date_recorded.desc()).limit(500).all()
    filtered_ledger_total = sum(float(s.amount or 0) for s in all_savings)

    total_to_disburse = sum(float(l.approved_amount or 0) for l in awaiting_disbursement)
    total_disbursed = sum(float(l.approved_amount or 0) for l in active_loans if l.approved_amount)
    total_outstanding = sum(float(l.balance_calc or 0) for l in all_loans)
    total_members = User.query.count()
    recent_expenses = Expense.query.order_by(Expense.date_recorded.desc()).limit(10).all()

    return render_template(
        'treasurer/dashboard.html',
        # member side (hero + modals)
        current_user_savings=current_user_savings,
        total_savings=current_user_savings,
        projected_profit=current_user_savings * 0.05,
        savings=my_savings_list,
        loans=my_loans,
        tx_token=tx_token,
        # treasurer side
        awaiting_disbursement=awaiting_disbursement,
        active_loans=active_loans,
        pending_loans=pending_loans,
        rejected_loans=rejected_loans,
        all_loans=all_loans,
        all_savings=all_savings,
        recent_expenses=recent_expenses,
        total_savings_all=total_savings_all,
        total_to_disburse=total_to_disburse,
        total_disbursed=total_disbursed,
        total_outstanding=total_outstanding,
        total_members=total_members,
        # FIX: pass filter state to HTML
        ledger_range=ledger_range,
        start=start_str,
        end=end_str,
        filtered_ledger_total=filtered_ledger_total,
    )

@treasurer_bp.route('/loan/<int:loan_id>/disburse', methods=['POST'])
@login_required
def disburse_loan(loan_id):
    if not _treasurer_only():
        return redirect(url_for('dashboard.index'))
    loan = Loan.query.get_or_404(loan_id)
    if loan.status != 'Approved':
        flash(f'Loan #{loan.id} is {loan.status}, cannot disburse.', 'warning')
        return redirect(url_for('treasurer.dashboard'))
    loan.status = 'Active'
    db.session.commit()
    flash(f'Loan #{loan.id} DISBURSED: UGX {loan.approved_amount:,.0f} to {loan.user.fname} {loan.user.lname}. Due: UGX {loan.total_due:,.0f}.', 'success')
    return redirect(url_for('treasurer.dashboard'))

@treasurer_bp.route('/expense/add', methods=['POST'])
@login_required
def add_expense():
    if not _treasurer_only():
        return redirect(url_for('dashboard.index'))
    title = (request.form.get('title') or '').strip()
    try:
        amount = float(request.form.get('amount', 0))
    except (TypeError, ValueError):
        amount = 0
    category = (request.form.get('category') or 'Administrative').strip()
    if not title or amount <= 0:
        flash('Expense title and valid amount are required.', 'danger')
        return redirect(url_for('treasurer.dashboard'))
    exp = Expense(title=title, amount=amount, category=category, recorded_by=current_user.id, date_recorded=datetime.utcnow())
    db.session.add(exp)
    db.session.commit()
    flash(f'Expense recorded: {title} - UGX {amount:,.0f}', 'success')
    return redirect(url_for('treasurer.dashboard'))