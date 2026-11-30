"""course keys and search text, withdrawn notes, closed accounts, 2FA, password resets, audit log

Revision ID: 5f1c2a7e9b10
Revises: dc8fee754192
Create Date: 2026-11-30 12:00:00

"""
import re
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '5f1c2a7e9b10'
down_revision: Union[str, Sequence[str], None] = 'dc8fee754192'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Frozen copy of app/courses.py at the time of this migration, so later changes there do not
# change what this migration did.
_CODE_RE = re.compile(
    r"^(?P<prefix>[^\W\d_]{2,6})[\s\-_./]*(?P<number>\d{2,4}[^\W\d_]?)(?![^\W_])(?P<rest>.*)$"
)


def _fold(text):
    return text.replace("İ", "i").casefold().replace("ı", "i")


def _upper(text):
    return text.replace("i", "İ").replace("ı", "I").upper()


def _split(text):
    match = _CODE_RE.match(text)
    if match is None:
        return None
    rest = match["rest"].strip().lstrip(" -–—:|/").strip()
    return match["prefix"], match["number"], rest


def _normalize(text):
    text = " ".join(text.split())
    parts = _split(text)
    if parts is None:
        return text
    code = f"{_upper(parts[0])} {_upper(parts[1])}"
    return f"{code} {parts[2]}" if parts[2] else code


def _key(text):
    text = " ".join(text.split())
    parts = _split(text)
    source = parts[0] + parts[1] if parts else text
    return "".join(c for c in _fold(source) if c.isalnum())[:100]


def upgrade() -> None:
    """Upgrade schema."""
    # Plain ALTER TABLE only (see dc8fee754192): rebuilding `users` or `documents` fails while
    # other tables refer to them.
    op.add_column('users', sa.Column('closed_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('users', sa.Column('totp_secret', sa.String(length=64), nullable=True))
    op.add_column('users', sa.Column('totp_pending', sa.String(length=64), nullable=True))
    op.add_column('users', sa.Column('totp_last_step', sa.Integer(), nullable=True))

    op.add_column(
        'documents',
        sa.Column('course_key', sa.String(length=100), server_default='', nullable=False),
    )
    op.add_column('documents', sa.Column('search_text', sa.Text(), server_default='', nullable=False))
    op.add_column(
        'documents',
        sa.Column('withdrawn', sa.Boolean(), server_default=sa.text('0'), nullable=False),
    )
    op.create_index(op.f('ix_documents_course_key'), 'documents', ['course_key'], unique=False)

    # Existing notes: canonical course spelling, grouping key and search text.
    connection = op.get_bind()
    rows = connection.execute(sa.text("SELECT id, title, course, description FROM documents"))
    for row in rows.mappings().all():
        course = _normalize(row["course"])
        text = "\n".join(
            _fold(part) for part in (row["title"], course, _key(course), row["description"] or "")
        )
        connection.execute(
            sa.text(
                "UPDATE documents SET course = :course, course_key = :key, search_text = :text "
                "WHERE id = :id"
            ),
            {"course": course, "key": _key(course), "text": text, "id": row["id"]},
        )

    op.create_table(
        'password_resets',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('token_hash', sa.String(length=64), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('created_by', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ['created_by'], ['users.id'],
            name=op.f('fk_password_resets_created_by_users'), ondelete='SET NULL',
        ),
        sa.ForeignKeyConstraint(
            ['user_id'], ['users.id'],
            name=op.f('fk_password_resets_user_id_users'), ondelete='CASCADE',
        ),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_password_resets')),
    )
    with op.batch_alter_table('password_resets', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_password_resets_token_hash'), ['token_hash'], unique=True)
        batch_op.create_index(batch_op.f('ix_password_resets_user_id'), ['user_id'], unique=False)

    op.create_table(
        'audit_events',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('actor_id', sa.Integer(), nullable=True),
        sa.Column('action', sa.String(length=50), nullable=False),
        sa.Column('target_user_id', sa.Integer(), nullable=True),
        sa.Column('target_document_id', sa.Integer(), nullable=True),
        sa.Column('detail', sa.String(length=500), nullable=True),
        sa.Column('ip_address', sa.String(length=45), nullable=True),
        sa.ForeignKeyConstraint(
            ['actor_id'], ['users.id'],
            name=op.f('fk_audit_events_actor_id_users'), ondelete='SET NULL',
        ),
        sa.ForeignKeyConstraint(
            ['target_document_id'], ['documents.id'],
            name=op.f('fk_audit_events_target_document_id_documents'), ondelete='SET NULL',
        ),
        sa.ForeignKeyConstraint(
            ['target_user_id'], ['users.id'],
            name=op.f('fk_audit_events_target_user_id_users'), ondelete='SET NULL',
        ),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_audit_events')),
    )
    with op.batch_alter_table('audit_events', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_audit_events_action'), ['action'], unique=False)
        batch_op.create_index(batch_op.f('ix_audit_events_actor_id'), ['actor_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_audit_events_created_at'), ['created_at'], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table('audit_events')
    op.drop_table('password_resets')
    op.drop_index(op.f('ix_documents_course_key'), table_name='documents')
    # Rebuilds the tables; run with `downloads` empty or accept the rebuild.
    with op.batch_alter_table('documents', schema=None) as batch_op:
        batch_op.drop_column('withdrawn')
        batch_op.drop_column('search_text')
        batch_op.drop_column('course_key')
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.drop_column('totp_last_step')
        batch_op.drop_column('totp_pending')
        batch_op.drop_column('totp_secret')
        batch_op.drop_column('closed_at')
