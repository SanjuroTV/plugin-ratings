"""What Ratings does on the core's events: inside the core's write, in its scope."""

from . import ratings


def finished(ctx, db, video=None, first=False, completed=False, **_data):
    """Finishing something counts a little toward recommendations: this person's are built again tonight."""
    if completed and ctx.profile_id is not None:
        ratings.mark_stale(db, ctx.profile_id)


def featured_built(ctx, db, **_data):
    """The nightly featured pools are stored: recommendations are built next (`worker`)."""
    ctx.settings.set(db, "due", "1")
    ctx.wake("recommendations")
