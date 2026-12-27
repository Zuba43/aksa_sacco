from flask import Blueprint, render_template, redirect, url_for, flash, request, session
from flask_login import login_required, current_user
from app.models import User, Loan, Savings, Expense, FineFee, LoanRepayment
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

    tx_token = str(uuid.uuid4())
    session["savings_tx_token"] = tx_token
    session.modified = True

    # --- Member side ---
    my_savings_list = Savings.query.filter_by(user_id=current_user.id).order_by(Savings.date_recorded.desc()).all()
    current_user_savings = sum(float(s.amount or 0) for s in my_savings_list)
    my_loans = Loan.query.filter_by(user_id=current_user.id).order_by(Loan.date_applied.desc()).all()
    for l in my_loans:
        reps = list(l.repayments or [])
        l.total_repaid_calc = round(sum(float(r.amount or 0) for r in reps), 2)
        l.total_due_calc = l.total_due
        l.balance_calc = l.balance_remaining

    # --- Treasurer side ---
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

    # Ledger filters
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

    # SACCO-wide KPIs
    all_savings_rows = Savings.query.options(joinedload(Savings.user)).order_by(Savings.date_recorded.desc()).all()
    total_savings = sum(float(s.amount or 0) for s in all_savings_rows)
    all_savings_transactions = [(s, s.user) for s in all_savings_rows]

    ledger_query = Savings.query.options(joinedload(Savings.user))
    if start_date:
        ledger_query = ledger_query.filter(Savings.date_recorded >= datetime.combine(start_date, datetime.min.time()))
    if end_date:
        ledger_query = ledger_query.filter(Savings.date_recorded <= datetime.combine(end_date, datetime.max.time()))
    all_savings = ledger_query.order_by(Savings.date_recorded.desc()).limit(500).all()
    filtered_ledger_total = sum(float(s.amount or 0) for s in all_savings)

    unpaid_loans = sum(float(l.balance_remaining or 0) for l in all_loans if l.status != 'Fully Paid' and float(l.balance_remaining or 0) > 0)

    loan_profits = 0.0
    for l in all_loans:
        req = float(l.amount_requested or 0)
        due = float(l.total_due or req)
        if due > req:
            loan_profits += (due - req)

    all_expenses_q = Expense.query.options(joinedload(Expense.user)).order_by(Expense.date_recorded.desc()).all()
    all_expenses = all_expenses_q
    total_expenses = sum(float(e.amount or 0) for e in all_expenses_q)
    recent_expenses = all_expenses_q[:10]

    # Fines — real model is FineFee
    fine_rows = FineFee.query.options(joinedload(FineFee.user)).order_by(FineFee.date_recorded.desc()).all()
    all_fines_transactions = []
    all_membership_fees = []
    membership_fees = 0.0
    total_fines_fees = 0.0
    for f in fine_rows:
        tup = (f, f.user)
        all_fines_transactions.append(tup)
        total_fines_fees += float(f.amount or 0)
        if 'membership' in (f.fee_type or '').lower():
            all_membership_fees.append(tup)
            membership_fees += float(f.amount or 0)

    all_members = User.query.order_by(User.fname.asc()).all()
    savers_map = {}
    for s in all_savings_rows:
        savers_map[s.user_id] = savers_map.get(s.user_id, 0.0) + float(s.amount or 0)
    top_savers = []
    for uid, tot in sorted(savers_map.items(), key=lambda x: x[1], reverse=True):
        u = User.query.get(uid)
        if u:
            top_savers.append((u, tot))

    performing_count = len([l for l in all_loans if l.status in ('Approved', 'Active')])
    fully_paid_count = len([l for l in all_loans if l.status == 'Fully Paid'])
    default_count = len([l for l in all_loans if l.status == 'Defaulted'])

    fy_labels, fy_disbursements, fy_repayments = [], [], []
    for i in range(5, -1, -1):
        y = today.year
        m = today.month - i
        while m <= 0:
            m += 12
            y -= 1
        fy_labels.append(date(y, m, 1).strftime('%b %Y'))
        disb = sum(float(l.approved_amount or l.amount_requested or 0) for l in all_loans
                   if l.date_applied and l.date_applied.year == y and l.date_applied.month == m and l.status not in ('Pending', 'Rejected'))
        fy_disbursements.append(round(disb, 2))
        rep_total = 0.0
        for l in all_loans:
            for r in (l.repayments or []):
                dt = getattr(r, 'date_paid', None)
                if dt and dt.year == y and dt.month == m:
                    rep_total += float(r.amount or 0)
        fy_repayments.append(round(rep_total, 2))

    total_to_disburse = sum(float(l.approved_amount or 0) for l in awaiting_disbursement)
    total_disbursed = sum(float(l.approved_amount or 0) for l in active_loans if l.approved_amount)
    total_outstanding = sum(float(l.balance_calc or 0) for l in all_loans)
    total_members = User.query.count()

    return render_template(
        'treasurer/dashboard.html',
        current_user_savings=current_user_savings,
        total_savings=total_savings,
        projected_profit=current_user_savings * 0.05,
        savings=my_savings_list,
        loans=my_loans,
        tx_token=tx_token,
        awaiting_disbursement=awaiting_disbursement,
        active_loans=active_loans,
        pending_loans=pending_loans,
        rejected_loans=rejected_loans,
        all_loans=all_loans,
        all_savings=all_savings,
        all_savings_transactions=all_savings_transactions,
        all_fines_transactions=all_fines_transactions,
        all_membership_fees=all_membership_fees,
        all_expenses=all_expenses,
        all_members=all_members,
        top_savers=top_savers,
        recent_expenses=recent_expenses,
        total_savings_all=total_savings,
        total_to_disburse=total_to_disburse,
        total_disbursed=total_disbursed,
        total_outstanding=total_outstanding,
        total_members=total_members,
        unpaid_loans=unpaid_loans,
        membership_fees=membership_fees,
        total_fines_fees=total_fines_fees,
        loan_profits=loan_profits,
        total_expenses=total_expenses,
        performing_count=performing_count,
        fully_paid_count=fully_paid_count,
        default_count=default_count,
        fy_labels=fy_labels,
        fy_disbursements=fy_disbursements,
        fy_repayments=fy_repayments,
        ledger_range=ledger_range,
        start=start_str,
        end=end_str,
        filtered_ledger_total=filtered_ledger_total,
        timedelta=timedelta,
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

@treasurer_bp.route('/loan/record', methods=['POST'])
@login_required
def admin_record_loan():
    if not _treasurer_only():
        return redirect(url_for('dashboard.index'))
    try:
        user_id = int(request.form.get('user_id', 0))
        amount = float(request.form.get('amount_requested', 0))
    except (TypeError, ValueError):
        flash('Invalid member or amount.', 'danger')
        return redirect(url_for('treasurer.dashboard'))
    loan_type = (request.form.get('loan_type') or 'General').strip()
    status = (request.form.get('status') or 'Active').strip()
    date_applied_str = request.form.get('date_applied') or ''
    try:
        date_applied = datetime.strptime(date_applied_str, '%Y-%m-%dT%H:%M') if date_applied_str else datetime.utcnow()
    except ValueError:
        try:
            date_applied = datetime.strptime(date_applied_str, '%Y-%m-%d') if date_applied_str else datetime.utcnow()
        except ValueError:
            date_applied = datetime.utcnow()
    member = User.query.get(user_id)
    if not member or amount <= 0:
        flash('Select a valid member and amount.', 'danger')
        return redirect(url_for('treasurer.dashboard'))
    interest = 7.0 if loan_type.lower() in ('emergency', 'business startup') else 10.0
    loan = Loan(
        user_id=member.id,
        loan_type=loan_type,
        amount_requested=amount,
        approved_amount=amount,
        interest_rate=interest,
        tenure_months=1,
        status=status,
        date_applied=date_applied,
        amount_repaid=0.0,
        monthly_income=0.0,
        existing_monthly_debt=0.0,
        dti_ratio=0.0,
        purpose='Historical / Treasurer recorded',
        # FIX: Loan model requires these (nullable=False)
        guarantor_name='Treasurer Record',
        guarantor_email='treasurer@aksa.local',
        guarantor_phone=member.phone or '0000000000',
    )
    if status == 'Fully Paid':
        loan.amount_repaid = loan.total_due
        loan.date_fully_paid = datetime.utcnow()
    db.session.add(loan)
    db.session.commit()
    flash(f'Loan recorded for {member.fname} {member.lname}: UGX {amount:,.0f} ({status}).', 'success')
    return redirect(url_for('treasurer.dashboard'))

@treasurer_bp.route('/loans/<int:loan_id>/edit', methods=['POST'])
@login_required
def edit_loan(loan_id):
    if not _treasurer_only():
        return redirect(url_for('dashboard.index'))
    loan = Loan.query.get_or_404(loan_id)
    try:
        loan.loan_type = (request.form.get('loan_type') or loan.loan_type).strip()
        loan.status = (request.form.get('status') or loan.status).strip()
        loan.amount_requested = float(request.form.get('amount_requested', loan.amount_requested or 0))
        loan.interest_rate = float(request.form.get('interest_rate', loan.interest_rate or 10))
        loan.tenure_months = int(float(request.form.get('tenure_months', loan.tenure_months or 1)))
        loan.amount_repaid = float(request.form.get('amount_repaid', loan.amount_repaid or 0))
    except (TypeError, ValueError):
        flash('Invalid loan values.', 'danger')
        return redirect(url_for('treasurer.dashboard'))
    if loan.status == 'Fully Paid' and not loan.date_fully_paid:
        loan.date_fully_paid = datetime.utcnow()
        loan.date_approved = loan.date_approved or datetime.utcnow()
    if loan.status != 'Fully Paid':
        loan.date_fully_paid = None
    db.session.commit()
    flash(f'Loan #{loan.id} updated.', 'success')
    return redirect(url_for('treasurer.dashboard'))

@treasurer_bp.route('/loans/<int:loan_id>/delete', methods=['POST'])
@login_required
def delete_loan(loan_id):
    if not _treasurer_only():
        return redirect(url_for('dashboard.index'))
    loan = Loan.query.get_or_404(loan_id)
    # cascade="all, delete-orphan" on Loan.repayments handles children,
    # but delete explicitly to be safe with audit listener
    for rep in list(loan.repayments or []):
        db.session.delete(rep)
    db.session.delete(loan)
    db.session.commit()
    flash(f'Loan #{loan_id} deleted.', 'success')
    return redirect(url_for('treasurer.dashboard'))

@treasurer_bp.route('/expense/add', methods=['POST'])
@login_required
def add_expense():
    return admin_make_expense()

@treasurer_bp.route('/expense/make', methods=['POST'])
@login_required
def admin_make_expense():
    if not _treasurer_only():
        return redirect(url_for('dashboard.index'))
    title = (request.form.get('title') or '').strip()
    try:
        amount = float(request.form.get('amount', 0))
    except (TypeError, ValueError):
        amount = 0
    category = (request.form.get('category') or 'Administrative').strip()
    date_str = request.form.get('date_recorded') or ''
    try:
        date_recorded = datetime.strptime(date_str, '%Y-%m-%d') if date_str else datetime.utcnow()
    except ValueError:
        date_recorded = datetime.utcnow()
    if not title or amount <= 0:
        flash('Expense title and valid amount are required.', 'danger')
        return redirect(url_for('treasurer.dashboard'))
    exp = Expense(title=title, amount=amount, category=category, recorded_by=current_user.id, date_recorded=date_recorded)
    db.session.add(exp)
    db.session.commit()
    flash(f'Expense recorded: {title} - UGX {amount:,.0f}', 'success')
    return redirect(url_for('treasurer.dashboard'))

@treasurer_bp.route('/expense/<int:id>/edit', methods=['POST'])
@login_required
def edit_expense(id):
    if not _treasurer_only():
        return redirect(url_for('dashboard.index'))
    exp = Expense.query.get_or_404(id)
    exp.title = (request.form.get('title') or exp.title).strip()
    exp.category = (request.form.get('category') or exp.category).strip()
    try:
        exp.amount = float(request.form.get('amount', exp.amount or 0))
    except (TypeError, ValueError):
        pass
    db.session.commit()
    flash(f'Expense #{id} updated.', 'success')
    return redirect(url_for('treasurer.dashboard'))

@treasurer_bp.route('/expense/<int:id>/delete', methods=['POST'])
@login_required
def delete_expense(id):
    if not _treasurer_only():
        return redirect(url_for('dashboard.index'))
    exp = Expense.query.get_or_404(id)
    db.session.delete(exp)
    db.session.commit()
    flash(f'Expense #{id} deleted.', 'success')
    return redirect(url_for('treasurer.dashboard'))

@treasurer_bp.route('/fine/record', methods=['POST'])
@login_required
def admin_record_fine():
    if not _treasurer_only():
        return redirect(url_for('dashboard.index'))
    try:
        user_id = int(request.form.get('user_id', 0))
        amount = float(request.form.get('amount', 0))
    except (TypeError, ValueError):
        flash('Invalid member or amount.', 'danger')
        return redirect(url_for('treasurer.dashboard'))
    fee_type = (request.form.get('fee_type') or 'Other Penalty').strip()
    date_str = request.form.get('date_recorded') or ''
    try:
        date_recorded = datetime.strptime(date_str, '%Y-%m-%d') if date_str else datetime.utcnow()
    except ValueError:
        date_recorded = datetime.utcnow()
    member = User.query.get(user_id)
    if not member or amount <= 0:
        flash('Select a valid member and amount.', 'danger')
        return redirect(url_for('treasurer.dashboard'))
    f = FineFee(user_id=member.id, fee_type=fee_type, amount=amount, status='Unpaid', date_recorded=date_recorded)
    db.session.add(f)
    db.session.commit()
    flash(f'Fine recorded for {member.fname} {member.lname}: {fee_type} - UGX {amount:,.0f}', 'success')
    return redirect(url_for('treasurer.dashboard'))

@treasurer_bp.route('/fine/<int:fine_id>/pay', methods=['POST'])
@login_required
def admin_pay_fine(fine_id):
    if not _treasurer_only():
        return redirect(url_for('dashboard.index'))
    f = FineFee.query.get_or_404(fine_id)
    f.status = 'Paid'
    db.session.commit()
    flash(f'Fine #{fine_id} marked as Paid.', 'success')
    return redirect(url_for('treasurer.dashboard'))

@treasurer_bp.route('/fine/<int:id>/edit', methods=['POST'])
@login_required
def edit_fine(id):
    if not _treasurer_only():
        return redirect(url_for('dashboard.index'))
    f = FineFee.query.get_or_404(id)
    f.fee_type = (request.form.get('fee_type') or f.fee_type).strip()
    f.status = (request.form.get('status') or f.status).strip()
    try:
        f.amount = float(request.form.get('amount', f.amount or 0))
    except (TypeError, ValueError):
        pass
    db.session.commit()
    flash(f'Fine #{id} updated.', 'success')
    return redirect(url_for('treasurer.dashboard'))

@treasurer_bp.route('/fine/<int:id>/delete', methods=['POST'])
@login_required
def delete_fine(id):
    if not _treasurer_only():
        return redirect(url_for('dashboard.index'))
    f = FineFee.query.get_or_404(id)
    db.session.delete(f)
    db.session.commit()
    flash(f'Fine #{id} deleted.', 'success')
    return redirect(url_for('treasurer.dashboard'))

@treasurer_bp.route('/savings/<int:id>/edit', methods=['POST'])
@login_required
def edit_savings(id):
    if not _treasurer_only():
        return redirect(url_for('dashboard.index'))
    s = Savings.query.get_or_404(id)
    s.deposit_type = (request.form.get('deposit_type') or s.deposit_type).strip()
    try:
        s.amount = float(request.form.get('amount', s.amount or 0))
    except (TypeError, ValueError):
        pass
    db.session.commit()
    flash(f'Savings record #{id} updated.', 'success')
    return redirect(url_for('treasurer.dashboard'))

@treasurer_bp.route('/savings/<int:id>/delete', methods=['POST'])
@login_required
def delete_savings(id):
    if not _treasurer_only():
        return redirect(url_for('dashboard.index'))
    s = Savings.query.get_or_404(id)
    db.session.delete(s)
    db.session.commit()
    flash(f'Savings record #{id} deleted.', 'success')
    return redirect(url_for('treasurer.dashboard'))

@treasurer_bp.route('/repayment/<int:id>/edit', methods=['POST'])
@login_required
def edit_loan_repayment(id):
    if not _treasurer_only():
        return redirect(url_for('dashboard.index'))
    rep = LoanRepayment.query.get_or_404(id)
    try:
        rep.amount = float(request.form.get('amount', rep.amount or 0))
    except (TypeError, ValueError):
        pass
    rep.payment_method = (request.form.get('payment_method') or rep.payment_method or '').strip()
    rep.reference = (request.form.get('reference') or rep.reference or '').strip()
    db.session.commit()
    loan = Loan.query.get(rep.loan_id) if getattr(rep, 'loan_id', None) else None
    if loan is not None:
        try:
            # total_repaid property already sums repayments, just sync amount_repaid col
            loan.amount_repaid = loan.total_repaid
            if float(loan.balance_remaining or 0) <= 0 and loan.status in ('Active', 'Approved'):
                loan.status = 'Fully Paid'
                loan.date_fully_paid = datetime.utcnow()
            db.session.commit()
        except Exception:
            db.session.rollback()
    flash(f'Repayment #{id} updated.', 'success')
    return redirect(url_for('treasurer.dashboard'))

@treasurer_bp.route('/repayment/<int:id>/delete', methods=['POST'])
@login_required
def delete_loan_repayment(id):
    if not _treasurer_only():
        return redirect(url_for('dashboard.index'))
    rep = LoanRepayment.query.get_or_404(id)
    loan_id = getattr(rep, 'loan_id', None)
    db.session.delete(rep)
    db.session.commit()
    if loan_id:
        loan = Loan.query.get(loan_id)
        if loan is not None:
            try:
                loan.amount_repaid = loan.total_repaid
                if loan.status == 'Fully Paid' and float(loan.balance_remaining or 0) > 0:
                    loan.status = 'Active'
                    loan.date_fully_paid = None
                db.session.commit()
            except Exception:
                db.session.rollback()
    flash(f'Repayment #{id} deleted.', 'success')
    return redirect(url_for('treasurer.dashboard'))