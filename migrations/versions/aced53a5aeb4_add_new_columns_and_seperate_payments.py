""" add new columns and seperate payments
Revision ID: aced53a5aeb4
Revises: bd1e06c3e92e
Create Date: 2026-12-16 11:38:05.202375
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = 'aced53a5aeb4'
down_revision = 'bd1e06c3e92e'
branch_labels = None
depends_on = None

def upgrade():
    bind = op.get_bind()
    insp = inspect(bind)

    if 'loan_repayments' not in insp.get_table_names():
        op.create_table('loan_repayments',
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('loan_id', sa.Integer(), nullable=False),
            sa.Column('user_id', sa.Integer(), nullable=False),
            sa.Column('amount', sa.Float(), nullable=False),
            sa.Column('date_paid', sa.DateTime(), nullable=False),
            sa.Column('payment_method', sa.String(length=40), nullable=True),
            sa.Column('reference', sa.String(length=100), nullable=True),
            sa.Column('notes', sa.String(length=255), nullable=True),
            sa.ForeignKeyConstraint(['loan_id'], ['loans.id']),
            sa.ForeignKeyConstraint(['user_id'], ['users.id']),
            sa.PrimaryKeyConstraint('id')
        )
    else:
        print("SKIP: loan_repayments already exists")

    loan_cols = [c['name'] for c in insp.get_columns('loans')]
    with op.batch_alter_table('loans', schema=None) as batch_op:
        if 'last_repaid_at' not in loan_cols:
            batch_op.add_column(sa.Column('last_repaid_at', sa.DateTime(), nullable=True))
        else:
            print("SKIP: loans.last_repaid_at already exists")
        if 'date_fully_paid' not in loan_cols:
            batch_op.add_column(sa.Column('date_fully_paid', sa.DateTime(), nullable=True))
        else:
            print("SKIP: loans.date_fully_paid already exists")
        # --- FIX: these 3 were in 00145 but never applied on server ---
        if 'approved_amount' not in loan_cols:
            batch_op.add_column(sa.Column('approved_amount', sa.Float(), nullable=True))
        else:
            print("SKIP: loans.approved_amount already exists")
        if 'approved_by_id' not in loan_cols:
            batch_op.add_column(sa.Column('approved_by_id', sa.Integer(), nullable=True))
        else:
            print("SKIP: loans.approved_by_id already exists")
        if 'rejection_reason' not in loan_cols:
            batch_op.add_column(sa.Column('rejection_reason', sa.String(length=255), nullable=True))
        else:
            print("SKIP: loans.rejection_reason already exists")

def downgrade():
    with op.batch_alter_table('loans', schema=None) as batch_op:
        batch_op.drop_column('rejection_reason')
        batch_op.drop_column('approved_by_id')
        batch_op.drop_column('approved_amount')
        batch_op.drop_column('date_fully_paid')
        batch_op.drop_column('last_repaid_at')
    op.drop_table('loan_repayments')