from datetime import datetime
from flask_login import UserMixin, current_user
from werkzeug.security import generate_password_hash, check_password_hash
from app import db, login_manager
from sqlalchemy import event
from sqlalchemy.orm import Session

@login_manager.user_loader
def load_user(user_id):
    return User.query.get(int(user_id))

# 1. Define the AuditLog model first using Flask-SQLAlchemy's db.Model
class AuditLog(db.Model):
    __tablename__ = "audit_logs"

    id = db.Column(db.Integer, primary_key=True, index=True)
    model_name = db.Column(db.String(50), nullable=False, index=True)
    record_id = db.Column(db.Integer, nullable=False, index=True)
    action = db.Column(db.String(20), nullable=False, default="DELETE")
    deleted_data = db.Column(db.JSON, nullable=False)
    deleted_by = db.Column(db.String(100), nullable=True)
    deleted_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

class User(UserMixin, db.Model):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)

    # Credentials & Status
    username = db.Column(db.String(50), unique=True, nullable=False)
    phone = db.Column(db.String(20), unique=True, nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    password_hash = db.Column(db.String(256), nullable=False)

    # Role & Account Activation (Pending until Secretary approves)
    role = db.Column(db.String(30), nullable=False, default="member")
    is_active_account = db.Column(db.Boolean, default=False)

    # Bio Data
    fname = db.Column(db.String(50), nullable=False)
    lname = db.Column(db.String(50), nullable=False)
    gender = db.Column(db.String(10), nullable=False)
    dob = db.Column(db.String(20), nullable=False)
    home_district = db.Column(db.String(50), nullable=False)
    nin = db.Column(db.String(30), unique=True, nullable=False)

    # KYC Documents (File paths/filenames)
    passport_photo = db.Column(db.String(255), nullable=True)
    id_scan = db.Column(db.String(255), nullable=True)

    # Next of Kin (NOK) Data
    emergency_name_1 = db.Column(db.String(100), nullable=False)
    emergency_phone_1 = db.Column(db.String(20), nullable=False)
    emergency_relation_1 = db.Column(db.String(50), nullable=False)

    # Emergency Contact 2
    emergency_name_2 = db.Column(db.String(100), nullable=False)
    emergency_phone_2 = db.Column(db.String(20), nullable=False)
    emergency_relation_2 = db.Column(db.String(50), nullable=False)

    # Emergency Contact 3 (Next of Kin)
    nok_name = db.Column(db.String(100), nullable=False)
    nok_phone = db.Column(db.String(20), nullable=False)
    nok_relation = db.Column(db.String(50), nullable=False)
    is_outsider = db.Column(db.Boolean, default=False, nullable=False)

    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    # Relationships
    savings = db.relationship(
        "Savings", backref="owner", lazy=True, cascade="all, delete-orphan"
    )
    loans = db.relationship("Loan", back_populates="user", lazy=True, foreign_keys="Loan.user_id")

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)

    def __repr__(self):
        return f"<User {self.username} | Active: {self.is_active_account}>"

class Savings(db.Model):
    __tablename__ = "savings"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    amount = db.Column(db.Float, nullable=False, default=0.0)
    deposit_type = db.Column(db.String(50), nullable=False, default="Monthly Share")
    date_recorded = db.Column(db.DateTime, default=datetime.utcnow)
    friday_date = db.Column(db.Date, nullable=True)
    custom_months = db.Column(db.String(100), nullable=True)

    # FIX: Finance dashboard uses Savings.user, old model only had .owner
    # Both now work: s.user == s.owner
    user = db.relationship("User", foreign_keys=[user_id], overlaps="owner,savings")

class Minute(db.Model):
    __tablename__ = "minutes"
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(150), nullable=False)
    meeting_date = db.Column(db.String(30), nullable=False)
    content = db.Column(db.Text, nullable=False)
    file_attachment = db.Column(db.String(255), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

class Notification(db.Model):
    __tablename__ = "notifications"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer, db.ForeignKey("users.id"), nullable=True
    )  # None/Null = Broadcast to ALL members
    title = db.Column(db.String(150), nullable=False)
    message = db.Column(db.Text, nullable=False)
    category = db.Column(
        db.String(30), default="general"
    )  # 'general', 'event', 'defaulter', 'reminder'
    is_read = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

from decimal import Decimal, ROUND_HALF_UP

class Loan(db.Model):
    __tablename__ = "loans"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)

    loan_type = db.Column(db.String(20), nullable=False)          # "member" (10%/mo) or "non_member" (20%/mo)
    amount_requested = db.Column(db.Float, nullable=False)
    tenure_months = db.Column(db.Integer, nullable=False)
    interest_rate = db.Column(db.Float, nullable=False)           # 10.0 or 20.0 per month
    status = db.Column(db.String(20), default="Pending")

    # ===== NEW: FINANCE APPROVAL - AUDITOR =====
    # What Finance actually approved. None = not yet decided.
    # If member asked 500k and Finance approves 300k, Due is on 300k.
    approved_amount = db.Column(db.Float, nullable=True)
    approved_by_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    rejection_reason = db.Column(db.String(255), nullable=True)
    # ============================================

    # DTI & affordability fields
    monthly_income = db.Column(db.Float, nullable=False, default=0.0)
    existing_monthly_debt = db.Column(db.Float, nullable=False, default=0.0)
    dti_ratio = db.Column(db.Float, nullable=False, default=0.0)

    purpose = db.Column(db.String(255), nullable=True)

    guarantor_name = db.Column(db.String(100), nullable=False)
    guarantor_email = db.Column(db.String(120), nullable=False)
    guarantor_phone = db.Column(db.String(20), nullable=False)

    # Lifecycle & repayment tracking
    date_applied = db.Column(db.DateTime, default=datetime.utcnow)
    date_approved = db.Column(db.DateTime, nullable=True)
    amount_repaid = db.Column(db.Float, default=0.0)
    last_repaid_at = db.Column(db.DateTime, nullable=True)
    date_fully_paid = db.Column(db.DateTime, nullable=True)

    # Chairperson / Committee review fields
    chair_recommendation = db.Column(db.String(60), nullable=True)
    chair_notes = db.Column(db.Text, nullable=True)
    date_reviewed = db.Column(db.DateTime, nullable=True)

    # Relationships
    user = db.relationship("User", back_populates="loans", foreign_keys=[user_id])
    approved_by = db.relationship("User", foreign_keys=[approved_by_id])
    repayments = db.relationship(
        "LoanRepayment",
        back_populates="loan",
        order_by="LoanRepayment.date_paid.desc()",
        cascade="all, delete-orphan",
        lazy=True,
    )

    # ===== NEW: Effective Principal =====
    @property
    def effective_principal(self) -> float:
        """Principal Due is calculated on. Approved amount wins, else requested."""
        if self.approved_amount is not None and float(self.approved_amount) > 0:
            return float(self.approved_amount)
        return float(self.amount_requested or 0.0)

    @property
    def compounding_cycles(self) -> int:
        if self.status in ("Rejected", "Pending"):
            return 0
        start_dt = self.date_approved or self.date_applied or datetime.utcnow()
        # FIX: Freeze cycles at Fully Paid date, not today
        if self.status == "Fully Paid":
            end_dt = self.date_fully_paid or self.last_repayment_date or self.last_repaid_at or datetime.utcnow()
        else:
            end_dt = datetime.utcnow()
        elapsed_days = max(0, (end_dt - start_dt).days)
        return (elapsed_days // 30) + 1

    @property
    def total_due(self) -> float:
        # FIXED: Rejected / Pending have NO Due yet
        if self.status == "Rejected":
            return 0.0
        if self.status == "Pending":
            return 0.0
        # FIX: If Fully Paid, Total Due = Amount Actually Paid. Interest stops.
        if self.status == "Fully Paid":
            return float(
                Decimal(str(self.amount_repaid or 0.0)).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
            )
        # FIXED: Use effective_principal (approved), NOT amount_requested
        principal = Decimal(str(self.effective_principal))
        cycles = self.compounding_cycles
        if principal <= 0 or cycles <= 0:
            return float(principal.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
        rate_factor = Decimal("1") + (Decimal(str(self.interest_rate or 0.0)) / Decimal("100"))
        due = principal * (rate_factor ** cycles)
        return float(due.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))

    @property
    def total_repaid(self) -> float:
        # SOURCE OF TRUTH = loan_repayments, not loans.amount_repaid column
        if self.repayments:
            total = sum(float(r.amount or 0) for r in self.repayments)
        else:
            total = float(self.amount_repaid or 0.0)
        return float(
            Decimal(str(total)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        )

    @property
    def balance_remaining(self) -> float:
        if self.status in ("Fully Paid", "Rejected", "Pending"):
            return 0.0
        remaining = Decimal(str(self.total_due)) - Decimal(str(self.total_repaid))
        return float(
            max(Decimal("0.00"), remaining).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
        )

    @property
    def last_repayment_date(self):
        """Returns the timestamp of the most recent installment payment."""
        if self.repayments:
            return self.repayments[0].date_paid
        return self.last_repaid_at

    def calculate_dti(self) -> float:
        income = Decimal(str(self.monthly_income or 0.0))
        if income <= 0:
            return 0.0
        # FIXED: DTI uses effective_principal (approved if approved, else requested)
        principal = Decimal(str(self.effective_principal))
        months = max(1, int(self.tenure_months or 1))
        monthly_rate = Decimal(str(self.interest_rate or 0.0)) / Decimal("100")
        month_1_installment = (principal / Decimal(months)) + (principal * monthly_rate)
        total_monthly_burden = Decimal(str(self.existing_monthly_debt or 0.0)) + month_1_installment
        dti = (total_monthly_burden / income) * Decimal("100")
        return float(dti.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))

    def record_repayment(
        self,
        amount: float,
        paid_by_user_id: int | None = None,
        payment_method: str | None = None,
        reference: str | None = None,
        notes: str | None = None,
        paid_at: datetime | None = None,
    ) -> "LoanRepayment":
        now = paid_at or datetime.utcnow()
        payment_decimal = Decimal(str(amount)).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        if payment_decimal <= Decimal("0.00"):
            raise ValueError("Repayment amount must be greater than zero.")
        current_repaid = Decimal(str(self.amount_repaid or 0.0))
        self.amount_repaid = float(
            (current_repaid + payment_decimal).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
        )
        self.last_repaid_at = now
        repayment = LoanRepayment(
            loan_id=self.id,
            user_id=paid_by_user_id or self.user_id,
            amount=float(payment_decimal),
            date_paid=now,
            payment_method=payment_method,
            reference=reference,
            notes=notes,
        )
        db.session.add(repayment)
        self.check_and_update_status(now=now)
        return repayment

    def check_and_update_status(self, now: datetime | None = None) -> str:
        now = now or datetime.utcnow()
        if self.status == "Rejected":
            return self.status
        # Pending loans should NOT become Defaulted / Active
        if self.status == "Pending":
            return self.status
        # FIX: Once Fully Paid, stay Fully Paid. Backfill date if missing.
        if self.status == "Fully Paid":
            if not self.date_fully_paid:
                self.date_fully_paid = self.last_repayment_date or self.last_repaid_at or now
            return self.status
        if self.status in ("Approved", "Active", "Defaulted") and self.balance_remaining <= 0:
            self.status = "Fully Paid"
            if not self.date_fully_paid:
                self.date_fully_paid = now
            return self.status
        start_dt = self.date_approved or self.date_applied or now
        delta_days = (now - start_dt).days
        if self.status in ("Approved", "Active") and delta_days >= 90:
            self.status = "Defaulted"
        elif self.status == "Approved" and (self.amount_repaid or 0.0) > 0:
            self.status = "Active"
        return self.status

class LoanRepayment(db.Model):
    __tablename__ = "loan_repayments"

    id = db.Column(db.Integer, primary_key=True)
    loan_id = db.Column(db.Integer, db.ForeignKey("loans.id"), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)

    amount = db.Column(db.Float, nullable=False)
    date_paid = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    payment_method = db.Column(db.String(40), nullable=True)
    reference = db.Column(db.String(100), nullable=True)
    notes = db.Column(db.String(255), nullable=True)

    loan = db.relationship("Loan", back_populates="repayments")
    user = db.relationship("User", backref=db.backref("loan_repayments", lazy=True))
     
class Expense(db.Model):
    __tablename__ = "expenses"

    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(150), nullable=False)
    amount = db.Column(db.Float, nullable=False)
    category = db.Column(db.String(50), nullable=False, default="Administrative")
    recorded_by = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    date_recorded = db.Column(db.DateTime, default=datetime.utcnow)

    user = db.relationship("User", foreign_keys=[recorded_by])

class FineFee(db.Model):
    __tablename__ = "fines_fees"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    fee_type = db.Column(db.String(50), nullable=False)
    amount = db.Column(db.Float, nullable=False)
    status = db.Column(db.String(20), default="Unpaid")
    date_recorded = db.Column(db.DateTime, default=datetime.utcnow)

    user = db.relationship("User", foreign_keys=[user_id])

# ==========================================
# UNIVERSAL DELETE AUDIT EVENT LISTENER
# ==========================================

def model_to_dict(model_instance):
  return {
      column.name: getattr(model_instance, column.name)
      for column in model_instance.__table__.columns
  }

def generic_audit_delete_listener(mapper, connection, target):
  # Skip auditing the AuditLog table itself if it ever gets deleted
  if isinstance(target, AuditLog):
    return

  session = Session.object_session(target)
  if not session:
    return

  model_name = target.__class__.__name__
  record_id = getattr(target, "id", None)
  row_data = model_to_dict(target)

  # Convert datetime/date objects to strings for JSON compatibility
  for key, value in row_data.items():
    if hasattr(value, "isoformat"):
      row_data[key] = value.isoformat()

  # Safely extract who performed the deletion using Flask-Login context if available
  deleted_by_user = "system"
  try:
    if current_user and current_user.is_authenticated:
      deleted_by_user = getattr(current_user, "username", str(current_user.id))
  except Exception:
    pass

  # Create the AuditLog model instance and add it directly to the active session
  audit_entry = AuditLog(
      model_name=model_name,
      record_id=record_id,
      action="DELETE",
      deleted_data=row_data,
      deleted_by=deleted_by_user,
      deleted_at=datetime.utcnow(),
  )

  session.add(audit_entry)

# CRITICAL FIX: propagate=True ensures this listens to ALL models inheriting from db.Model
event.listen(
    db.Model, "before_delete", generic_audit_delete_listener, propagate=True
)