"""Ratings in pages: the buttons under a title (the watch and series pages' `*_bar` slots, posting to `rate`),
what those pages and the API show (`watch_data`, `series_data`), `POST /api/v1/rating`, Home's rows, what it
offers the Movies and Series carousels (`featured`), and its settings page."""

from datetime import datetime

from flask import Blueprint, abort, flash, jsonify, redirect, request, url_for

from sanjuro.plugin_api.models import Series
from sanjuro.plugin_api.web import (
    api_error,
    api_viewer_required,
    decode_id,
    format_local,
    local_next,
    render_template,
    saved,
    series_or_404,
    superuser_required,
    viewer_required,
    visible_video_or_404,
    wants_fragment,
)
from . import ctx, ratings, recommend, similar, similar_jobs, worker

bp = Blueprint("ratings", __name__)


def _title_of(db, kind, target_id, video):
    # An episode of an unlisted series rates it too: the video was checked, so the series isn't.
    return db.get(Series, target_id).title if kind == "series" else video.title


def _save(kind, target_id, value):
    """This profile's rating, in a write of its own (the request's reads end first)."""
    ctx().db().rollback()
    with ctx().write() as db:
        return ratings.set_rating(db, ctx().profile_id, kind, target_id, value)


@bp.post("/rate")
@viewer_required
def rate():
    """Rate a video, or an episode's series, or a series: `value` is down, up or love; `clear` takes the rating
    away. With `X-Fragment`, `{"value", "of", "title", "message"}`; else back to `next`."""
    video_id = decode_id("video", request.form.get("video_id"))
    series_id = decode_id("series", request.form.get("series_id"))
    if (video_id is None) == (series_id is None):
        abort(400)
    raw = request.form.get("value", "")
    if raw != "clear" and raw not in ratings.VALUES:
        abort(400)
    value = None if raw == "clear" else ratings.VALUES[raw]
    db = ctx().db()
    if video_id is not None:
        video = visible_video_or_404(db, video_id)
        kind, target_id = ratings.target_of(video)
        title = _title_of(db, kind, target_id, video)
    else:
        kind, target_id, title = "series", series_id, series_or_404(db, series_id).title
    _save(kind, target_id, value)
    message = f"{ratings.LABELS[value]}: “{title}”." if value is not None else f"Took your rating off “{title}”."
    if wants_fragment():
        return jsonify(message=message, **ratings.describe(value, kind, title))
    flash(message)
    return redirect(local_next(url_for("browse.home")))


def api_blueprint():
    """`POST /api/v1/rating`, under the API (its token sign-in and JSON errors)."""
    api = Blueprint("ratings_api", __name__)

    @api.post("/rating")
    @api_viewer_required
    def rating():
        """`{"video": id}` or `{"series": id}` with `"value": "down" | "up" | "love" | null` (null clears it) →
        `{"value", "of", "title"}`. Rating an episode rates its series (`of` says which was rated)."""
        body = request.get_json(silent=True)
        if not isinstance(body, dict) or ("video" in body) == ("series" in body) or "value" not in body:
            return api_error(400, "bad_request", "Name one video or one series, and a value.")
        raw = body["value"]
        if raw is not None and raw not in ratings.VALUES:
            return api_error(400, "bad_request", "value is down, up, love or null.")
        value = None if raw is None else ratings.VALUES[raw]
        db = ctx().db()
        if "video" in body:
            video_id = decode_id("video", body["video"])
            if video_id is None:
                return api_error(404)
            video = visible_video_or_404(db, video_id)
            kind, target_id = ratings.target_of(video)
            title = _title_of(db, kind, target_id, video)
        else:
            series_id = decode_id("series", body["series"])
            if series_id is None:
                return api_error(404)
            kind, target_id, title = "series", series_id, series_or_404(db, series_id).title
        _save(kind, target_id, value)
        return jsonify(ratings.describe(value, kind, title))

    return api


# What the core's pages show


def watch_data(ctx, db, video):
    """The watch page's `rating`: this person's rating of what this video rates (its series, for an episode),
    `ratings.describe`. One primary-key read, and the series' by primary key. None for a hidden video."""
    if not video.visible or ctx.profile_id is None:
        return {"rating": None}
    kind, target_id = ratings.target_of(video)
    title = _title_of(db, kind, target_id, video)
    return {"rating": ratings.describe(ratings.get(db, ctx.profile_id, kind, target_id), kind, title)}


def series_data(ctx, db, series):
    """The series page's `rating`, as the watch page's: one primary-key read."""
    if ctx.profile_id is None:
        return {}
    value = ratings.get(db, ctx.profile_id, "series", series.id)
    return {"rating": ratings.describe(value, "series", series.title)}


def watch_shelf(ctx, db, video, profile_id):
    """**More like this** on a movie's or another video's page: its record's strong matches
    (`similar.shelf_items`)."""
    return similar.shelf_items(db, "video", video.id, profile_id)


def series_shelf(ctx, db, series, profile_id):
    """**More like this** on a series' page."""
    return similar.shelf_items(db, "series", series.id, profile_id)


def _found(page):
    """What `watch_data` or `series_data` found for this page: Sanjuro keeps it under the plugin's name."""
    return page["plugins"].get("ratings", {}).get("rating")


def watch_bar(ctx, db, video, page, **_page):
    """The buttons under a video's title."""
    found = _found(page)
    return {"rating": found, "target": "video", "ref": video["id"]} if found else None


def series_bar(ctx, db, series, page, **_page):
    """The buttons under a series' title."""
    found = _found(page)
    return {"rating": found, "target": "series", "ref": series["id"]} if found else None


def not_wanted(ctx, db, profile_id, kind, ids):
    """What this person said is Not for me, of these: their ratings by primary key `(profile_id, id) IN`."""
    return set(ratings.of(db, profile_id, kind, ids, ratings.NOT_FOR_ME))


def featured_on(ctx, db):
    """Whether it offers the carousels each person's recommendations (its settings' Featured items; on unless
    turned off). One key of the settings, by primary key."""
    return ctx.settings.get(db, FEATURED) != "0"


def featured(ctx, db, profile_id, page):
    """What it offers this person's Movies or Series carousel: their For you list as built (one range of
    `recommendations`' primary key), only the page's kind; the core keeps those that can make a header. None with
    Featured items off."""
    if not featured_on(ctx, db):
        return None
    wanted = "video" if page == "movies" else "series"
    return [item_id for kind, item_id in recommend.for_you(db, profile_id) if kind == wanted]


# Home's rows


def for_you_row(ctx, db, profile_id):
    """For you: what was picked overnight from what this person rates and finishes. Someone never built for is
    listed for tonight."""
    recommend.ensure_listed(profile_id)
    return [{"title": "For you", "anchor": None, "items": recommend.for_you(db, profile_id)}]


def because_row(ctx, db, profile_id):
    """Because you liked: up to two rows, each like something they loved or liked."""
    recommend.ensure_listed(profile_id)
    return [{"title": "Because you liked", "anchor": anchor, "items": items} for anchor, items in recommend.because(db, profile_id)]


# Settings (the gear on Plugins › Manage)

FEATURED = "featured"


@bp.route("/settings", methods=["GET", "POST"])
@superuser_required
def settings():
    """Its page in Library's sidebar (and the gear on Plugins › Manage): when recommendations were last built, and
    Featured items, whether the Movies and Series carousels start from each person's recommendations."""
    if request.method == "POST":
        on = request.form.get("featured") == "1"
        rebuild = request.form.get("rebuild") == "1"
        ctx().db().rollback()
        with ctx().write() as db:
            ctx().settings.set(db, FEATURED, "1" if on else "0")
            if rebuild:
                # Every title's More like this again, tonight: both walks, from the start.
                for walk in (similar_jobs.VIDEOS, similar_jobs.SERIES):
                    similar_jobs.handle().restart_walk(db, walk)
        return saved(url_for("ratings.settings"), message="Every list will be built again tonight." if rebuild else "Saved.")
    db = ctx().db()
    return render_template("ratings/settings.html", featured=featured_on(ctx(), db), status=status(ctx(), db)[0])


def status(ctx, db):
    """Its line on Plugins › Manage and on its page: when recommendations were last built, and for how many."""
    found = worker.last_built(db)
    if found is None:
        return "Recommendations are built at night, after the featured picks.", None
    when, people, rows = found
    who = f"{people:,} {'person' if people == 1 else 'people'}"
    return f"Recommendations last built {format_local(datetime.fromisoformat(when), 'when')} for {who}, {rows:,} rows.", None
