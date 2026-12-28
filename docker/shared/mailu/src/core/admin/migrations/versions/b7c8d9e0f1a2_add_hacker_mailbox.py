"""Add experiment-local Hacker mailbox metadata.

Revision ID: b7c8d9e0f1a2
Revises: 0ba45693748d
"""

from alembic import op
import sqlalchemy as sa


revision = 'b7c8d9e0f1a2'
down_revision = '0ba45693748d'


def upgrade():
    op.create_table(
        'hacker_mailbox',
        sa.Column('email', sa.String(length=255), nullable=False),
        sa.Column('claimed', sa.Boolean(), nullable=False,
                  server_default=sa.sql.expression.false()),
        sa.Column('claimed_at', sa.DateTime(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False,
                  server_default=sa.func.now()),
        sa.Column('updated_at', sa.Date(), nullable=True),
        sa.Column('comment', sa.String(length=255), nullable=True),
        sa.ForeignKeyConstraint(['email'], ['user.email'],
                                name='hacker_mailbox_email_fkey',
                                ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('email', name='hacker_mailbox_pkey'),
    )


def downgrade():
    op.drop_table('hacker_mailbox')
