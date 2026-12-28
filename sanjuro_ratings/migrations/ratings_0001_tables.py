"""Ratings' tables

`video_ratings` and `series_ratings` hold each profile's Not for me / Like / Love; `recommendations`,
`recommendation_rows` and `recommendation_users` what the nightly build recommends and whom it builds for.
`similar_works` and `similar_series` are **More like this**: each video's or series' best matches, in rank order.

Revision ID: ratings_0001
Revises:
Create Date: 2026-12-25
"""
import sqlalchemy as sa
from alembic import op

revision = "ratings_0001"
down_revision = None
branch_labels = ("ratings",)
# No `depends_on` a core revision: a plugin's migrations run only once the core's are done.
depends_on = None

TABLES = (
    "video_ratings", "series_ratings", "recommendations", "recommendation_rows", "recommendation_users",
    "similar_works", "similar_series",
)  # fmt: skip


def upgrade():
    for table, column, target in (("video_ratings", "video_id", "videos.id"), ("series_ratings", "series_id", "series.id")):
        op.create_table(
            table,
            sa.Column("profile_id", sa.Integer, sa.ForeignKey("profiles.id", ondelete="CASCADE"), nullable=False),
            sa.Column(column, sa.Integer, sa.ForeignKey(target, ondelete="CASCADE"), nullable=False),
            sa.Column("value", sa.Integer, nullable=False),
            sa.Column("updated_at", sa.DateTime, nullable=False),
            sa.PrimaryKeyConstraint("profile_id", column),
        )
        op.create_index(f"ix_{table}_recent", table, ["profile_id", "updated_at", column])
        op.create_index(f"ix_{table}_{column[:-3]}", table, [column])
    op.create_table(
        "recommendations",
        sa.Column("profile_id", sa.Integer, sa.ForeignKey("profiles.id", ondelete="CASCADE"), nullable=False),
        sa.Column("row", sa.Integer, nullable=False),
        sa.Column("rank", sa.Integer, nullable=False),
        sa.Column("video_id", sa.Integer),
        sa.Column("series_id", sa.Integer),
        sa.PrimaryKeyConstraint("profile_id", "row", "rank"),
    )
    op.create_table(
        "recommendation_rows",
        sa.Column("profile_id", sa.Integer, sa.ForeignKey("profiles.id", ondelete="CASCADE"), nullable=False),
        sa.Column("row", sa.Integer, nullable=False),
        sa.Column("anchor_video_id", sa.Integer),
        sa.Column("anchor_series_id", sa.Integer),
        sa.PrimaryKeyConstraint("profile_id", "row"),
    )
    op.create_table(
        "recommendation_users",
        sa.Column("profile_id", sa.Integer, sa.ForeignKey("profiles.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("stale", sa.Boolean, nullable=False),
        sa.Column("stale_at", sa.DateTime),
        sa.Column("built_at", sa.DateTime),
    )
    op.create_index("ix_recommendation_users_stale", "recommendation_users", ["stale", "profile_id"])
    op.create_index("ix_recommendation_users_built", "recommendation_users", ["built_at", "profile_id"])
    for table, target in (("similar_works", "videos.id"), ("similar_series", "series.id")):
        op.create_table(
            table,
            sa.Column("anchor_id", sa.Integer, sa.ForeignKey(target, ondelete="CASCADE"), nullable=False),
            sa.Column("rank", sa.Integer, nullable=False),
            sa.Column("video_id", sa.Integer, nullable=True),
            sa.Column("series_id", sa.Integer, nullable=True),
            sa.Column("score", sa.Float, nullable=False),
            sa.Column("shared", sa.Float, nullable=False),
            sa.PrimaryKeyConstraint("anchor_id", "rank"),
        )


def downgrade():
    for table in reversed(TABLES):
        op.drop_table(table)
