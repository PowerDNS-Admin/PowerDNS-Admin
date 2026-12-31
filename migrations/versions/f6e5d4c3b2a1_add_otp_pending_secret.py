"""Add pending TOTP enrollment secrets

Self-service enrollment needs a place to keep a generated secret inactive
until the user proves their authenticator can calculate codes from it. The
existing ``otp_secret`` column remains the active secret. Existing rows are
left untouched: an already-populated active secret must not be weakened or
hidden merely because no successful sign-in has been recorded yet.

Revision ID: f6e5d4c3b2a1
Revises: e5f6a7b8c9d0
Create Date: 2026-11-29 00:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = 'f6e5d4c3b2a1'
down_revision = 'e5f6a7b8c9d0'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        'user',
        sa.Column('otp_pending_secret', sa.String(length=64), nullable=True),
    )


def downgrade():
    op.drop_column('user', 'otp_pending_secret')
