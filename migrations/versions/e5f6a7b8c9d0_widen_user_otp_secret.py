"""Widen user otp_secret for compliant TOTP secrets

pyotp 2.12 requires decoded TOTP secrets of at least 112 bits and this
application now enrolls 160-bit secrets (32 base32 characters). The
column must hold them. Already-enrolled shorter secrets stay valid at
verification time, so no row needs rewriting here.

Revision ID: e5f6a7b8c9d0
Revises: b2c3d4e5f6a7
Create Date: 2026-11-29 00:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = 'e5f6a7b8c9d0'
down_revision = 'b2c3d4e5f6a7'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('user') as batch_op:
        batch_op.alter_column('otp_secret',
                              existing_type=sa.String(length=16),
                              type_=sa.String(length=64),
                              nullable=True)


def downgrade():
    with op.batch_alter_table('user') as batch_op:
        batch_op.alter_column('otp_secret',
                              existing_type=sa.String(length=64),
                              type_=sa.String(length=16),
                              nullable=True)
