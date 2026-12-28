"""Ratings' tables: each profile's ratings (private; an episode is never rated: its series is), the
recommendations built from them, and each title's **More like this** (`similar`)."""

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, PrimaryKeyConstraint
from sqlalchemy.orm import Mapped, mapped_column

from sanjuro.plugin_api.models import Base, utcnow

NOT_FOR_ME, LIKE, LOVE = -1, 1, 2


class VideoRating(Base):
    """A person's rating of a movie or another video (not an episode)."""

    __tablename__ = "video_ratings"
    __table_args__ = (
        PrimaryKeyConstraint("profile_id", "video_id"),
        Index("ix_video_ratings_recent", "profile_id", "updated_at", "video_id"),
        # For ON DELETE CASCADE when a video is deleted.
        Index("ix_video_ratings_video", "video_id"),
    )

    profile_id: Mapped[int] = mapped_column(ForeignKey("profiles.id", ondelete="CASCADE"))
    video_id: Mapped[int] = mapped_column(ForeignKey("videos.id", ondelete="CASCADE"))
    value: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class SeriesRating(Base):
    """A person's rating of a series (what rating one of its episodes sets)."""

    __tablename__ = "series_ratings"
    __table_args__ = (
        PrimaryKeyConstraint("profile_id", "series_id"),
        Index("ix_series_ratings_recent", "profile_id", "updated_at", "series_id"),
        Index("ix_series_ratings_series", "series_id"),
    )

    profile_id: Mapped[int] = mapped_column(ForeignKey("profiles.id", ondelete="CASCADE"))
    series_id: Mapped[int] = mapped_column(ForeignKey("series.id", ondelete="CASCADE"))
    value: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Recommendation(Base):
    """One title in one of a person's recommendation rows (`recommend`), in rank order. Row 0 is For you; rows 1
    and 2 are "Because you liked", their anchors in `recommendation_rows`. Rebuilt whole, overnight."""

    __tablename__ = "recommendations"
    __table_args__ = (PrimaryKeyConstraint("profile_id", "row", "rank"),)

    profile_id: Mapped[int] = mapped_column(ForeignKey("profiles.id", ondelete="CASCADE"))
    row: Mapped[int] = mapped_column(Integer)
    rank: Mapped[int] = mapped_column(Integer)
    # No foreign keys: a cascade would need an index each. A title gone or hidden since reads as nothing.
    video_id: Mapped[int | None] = mapped_column(Integer)
    series_id: Mapped[int | None] = mapped_column(Integer)


class RecommendationRow(Base):
    """What a "Because you liked" row is because of."""

    __tablename__ = "recommendation_rows"
    __table_args__ = (PrimaryKeyConstraint("profile_id", "row"),)

    profile_id: Mapped[int] = mapped_column(ForeignKey("profiles.id", ondelete="CASCADE"))
    row: Mapped[int] = mapped_column(Integer)
    anchor_video_id: Mapped[int | None] = mapped_column(Integer)
    anchor_series_id: Mapped[int | None] = mapped_column(Integer)


class RecommendationUser(Base):
    """Whose recommendations need building: `stale` once they rate or finish something; `built_at` when last
    built. The nightly build reads the stale ones and the old ones, never every profile."""

    __tablename__ = "recommendation_users"
    __table_args__ = (
        Index("ix_recommendation_users_stale", "stale", "profile_id"),
        Index("ix_recommendation_users_built", "built_at", "profile_id"),
    )

    profile_id: Mapped[int] = mapped_column(ForeignKey("profiles.id", ondelete="CASCADE"), primary_key=True)
    stale: Mapped[bool] = mapped_column(Boolean, default=True)
    # When it last went stale: a build that started before keeps it stale, so a rating made meanwhile counts.
    stale_at: Mapped[datetime | None] = mapped_column(DateTime)
    built_at: Mapped[datetime | None] = mapped_column(DateTime)


class _Similar:
    """One title on another's **More like this** list, in rank order (`similar`): a video (a movie or another
    video) or a series. `score` ranks it (cosine of the two titles' values); `shared` is what
    they share, summed, which says whether it's a strong match. Rebuilt whole for the anchor. The anchor's foreign
    key, the primary key's first column, takes its list with it when it's deleted; what's on the list has none (a
    cascade would need an index each): a title gone or hidden since reads as nothing."""

    rank: Mapped[int] = mapped_column(Integer)
    video_id: Mapped[int | None] = mapped_column(Integer)
    series_id: Mapped[int | None] = mapped_column(Integer)
    score: Mapped[float] = mapped_column(Float)
    shared: Mapped[float] = mapped_column(Float)


class SimilarVideo(_Similar, Base):
    """A movie's or another video's list (`anchor_id`: the video; `video_id` is a video on it)."""

    __tablename__ = "similar_works"
    __table_args__ = (PrimaryKeyConstraint("anchor_id", "rank"),)

    anchor_id: Mapped[int] = mapped_column(ForeignKey("videos.id", ondelete="CASCADE"))


class SimilarSeries(_Similar, Base):
    """A series' list (`anchor_id`: the series; `series_id` is a series on it)."""

    __tablename__ = "similar_series"
    __table_args__ = (PrimaryKeyConstraint("anchor_id", "rank"),)

    anchor_id: Mapped[int] = mapped_column(ForeignKey("series.id", ondelete="CASCADE"))
