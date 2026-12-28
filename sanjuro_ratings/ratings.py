"""Each person's ratings: Not for me, Like, Love. Private; they feed recommendations (`recommend`).

An episode is never rated: rating one rates its series. A movie or another video is rated itself.

Reads: a rating by its primary key `(profile_id, video_id)` or `(profile_id, series_id)`; several, for one person, by
primary key `IN`. Writes: the rating by primary key, and the person's `recommendation_users` row.
"""

from sqlalchemy import delete, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from sanjuro.plugin_api.models import utcnow
from .models import LIKE, LOVE, NOT_FOR_ME, RecommendationUser, SeriesRating, VideoRating

# How a rating is named outside the database (forms, the API, backups), and back.
NAMES = {NOT_FOR_ME: "down", LIKE: "up", LOVE: "love"}
VALUES = {name: value for value, name in NAMES.items()}
LABELS = {NOT_FOR_ME: "Not for me", LIKE: "Liked", LOVE: "Loved"}


def target_of(video):
    """`("series", series_id)` for an episode in a series, else `("video", video_id)`: what rating it rates."""
    if video.kind == "episode" and video.series_id is not None:
        return "series", video.series_id
    return "video", video.id


def _model(kind):
    return (VideoRating, VideoRating.video_id) if kind == "video" else (SeriesRating, SeriesRating.series_id)


def get(db, profile_id, kind, target_id):
    """This person's rating of a video or series (`NOT_FOR_ME`, `LIKE`, `LOVE`), or None. A primary-key read."""
    model, column = _model(kind)
    return db.scalar(select(model.value).where(model.profile_id == profile_id, column == target_id))


def of(db, profile_id, kind, target_ids, value=None):
    """`{id: value}` for those of these videos or series this person rated (only `value`, when given): one
    statement on the primary key, `profile_id = ? AND <id> IN (...)`."""
    target_ids = list(dict.fromkeys(target_ids))
    if not target_ids:
        return {}
    model, column = _model(kind)
    query = select(column, model.value).where(model.profile_id == profile_id, column.in_(target_ids))
    if value is not None:
        query = query.where(model.value == value)
    return dict(db.execute(query).all())


def mark_stale(db, profile_id):
    """Their recommendations are to be built again tonight (`recommendation_users` by primary key)."""
    now = utcnow()
    db.execute(
        sqlite_insert(RecommendationUser)
        .values(profile_id=profile_id, stale=True, stale_at=now, built_at=None)
        .on_conflict_do_update(index_elements=["profile_id"], set_={"stale": True, "stale_at": now})
    )


def set_rating(db, profile_id, kind, target_id, value, when=None):
    """Rate a video or series (`value` one of the three), or clear the rating (None). Inside the caller's write
    transaction. Returns the rating now."""
    model, column = _model(kind)
    if value is None:
        db.execute(delete(model).where(model.profile_id == profile_id, column == target_id))
    else:
        if value not in NAMES:
            raise ValueError(value)
        when = when or utcnow()
        db.execute(
            sqlite_insert(model)
            .values(profile_id=profile_id, **{column.key: target_id}, value=value, updated_at=when)
            .on_conflict_do_update(index_elements=["profile_id", column.key], set_={"value": value, "updated_at": when})
        )
    mark_stale(db, profile_id)
    return value


def describe(value, kind, title):
    """What a page or the API says about a rating: `{"value": name or None, "of": kind, "title"}`, `of` and
    `title` naming what's rated (a series, for an episode)."""
    return {"value": NAMES.get(value), "of": kind, "title": title}
