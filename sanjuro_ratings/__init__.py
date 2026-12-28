"""Ratings & recommendations: each person rates Not for me, Like or Love (an episode rates its series), and gets
For you and Because you liked rows on Home, built overnight; a movie's and a series' page show **More like this**. A plugin (Sanjuro’s docs/plans/2026-12-08-19-25-00-plugins.md);
the feature's own plan is Sanjuro’s docs/plans/2026-12-04-17-13-22-ratings-and-recommendations.md.

- `ratings`: a person's ratings; `recommend`: building their rows; `worker`: the service that builds them after
  the nightly featured build (`signals`: what it does on the core's events).
- `similar`: each title's **More like this** list; `similar_jobs`: its queue, which builds them at night
  (Sanjuro’s docs/plans/2026-12-15-01-24-19-more-like-this.md).
- `web`: the buttons under a title, what the watch and series pages and the API show, `POST /api/v1/rating`,
  Home's rows, what it offers the Movies and Series carousels, and its settings; `backup`.
"""

from sanjuro.plugin_api import BackupSection, Change, Event, NavItem, Plugin, Queue, Read, Reason, Row, Scan, Shelf, Slot, Walk
from . import models  # noqa: F401  (its tables, for the metadata)

NAME = "ratings"
# The release: `v` and this is its tag.
VERSION = "1.0.0"


def ctx():
    from sanjuro.plugin_api import context

    return context(NAME)


def _part(module, name):
    def run(*args, **kwargs):
        import importlib

        return getattr(importlib.import_module(f"{__name__}.{module}"), name)(*args, **kwargs)

    return run


def _blueprint():
    from .web import bp

    return bp


def _api():
    from .web import api_blueprint

    return api_blueprint()


def _services():
    from .worker import SERVICE

    return (SERVICE,)


QUEUE = Queue(
    name="similar",
    label="More like this",
    verb="Finding what’s like",
    description="Each movie’s and series’ list of the titles most like it, for its page and for Because you liked.",
    subjects=("video", "series"),
    process=_part("similar_jobs", "process"),
    describe=_part("similar_jobs", "describe"),
    outcome=_part("similar_jobs", "outcome_text"),
    reasons=(
        Reason("new", "New from a scan", "new"),
        Reason("changed", "Details changed"),
        Reason("library", "Library"),
        # Last, so the jobs already waiting keep their bands.
        Reason("related", "Like something new or changed"),
    ),
    when="nightly",
    walks=(
        Walk("videos", "videos", "similar_works", _part("similar_jobs", "video_rows"), batch=500, per_turn=4,
             every="once", version=_part("similar_jobs", "version"), again=True),
        Walk("series", "series", "similar_series", _part("similar_jobs", "series_rows"), batch=500, per_turn=4,
             every="once", version=_part("similar_jobs", "version"), again=True),
    ),  # fmt: skip
    noun=("title", "titles"),
    who="edit",
    caught_up="Every title’s list is built",
    next_hint="In the order they’ll be built.",
)


PLUGIN = Plugin(
    name=NAME,
    label="Ratings & recommendations",
    version=VERSION,
    description="Not for me, Like and Love on every title, For you and Because you liked rows on Home, and each person’s own picks first in the Movies and Series carousels.",
    in_short={"watching": "To suggest titles to each person. It doesn’t go online."},
    api="1.1",
    license="Apache-2.0",
    package=__name__,
    tables=(
        "video_ratings", "series_ratings", "recommendations", "recommendation_rows", "recommendation_users",
        "similar_works", "similar_series",
    ),  # fmt: skip
    reads=(
        Read("videos", "what a rating rates (an episode's series), and what's like what someone rated"),
        Read("series", "a series' title, and whether it's listed"),
        Read("media_files", "each rated video's file, which a backup names it by"),
        Read("fields", "which fields say what a title is like"),
        Read("field_values", "how many videos share a director, cast member or genre"),
        Read("video_values", "each video's directors, cast and genres, to find what's like it"),
        Read("watch_progress", "what each person finished, and what they've started (left out)"),
        Read("series_resume_points", "the series each person is watching (left out)"),
    ),
    scans=(
        Scan("similar_works", "videos", "once for each version of More like this, and when someone asks, to build "
             "every movie's list", "2026-12-16"),
        Scan("similar_series", "series", "once for each version of More like this, and when someone asks, to build "
             "every series' list", "2026-12-16"),
    ),  # fmt: skip
    events=(
        Event("progress.saved", _part("signals", "finished"), "finishing something counts toward recommendations"),
        Event("videos.added", _part("similar_jobs", "on_new_videos"), "new videos, to find what's like them"),
        Event("featured.built", _part("signals", "featured_built"), "recommendations are built after the featured picks"),
    ),
    services=_services(),
    queues=(QUEUE,),
    changes=Change(
        _part("similar_jobs", "before_change"), _part("similar_jobs", "after_change"),
        "to find what's like it again when its details change",
    ),  # fmt: skip
    rows=(
        Row("home", "for_you", "For you", "Picked for each person from what they rate and watch, overnight",
            _part("web", "for_you_row"), after="watch_later"),
        Row("home", "because", "Because you liked", "Up to two rows, each like something the person loved or liked",
            _part("web", "because_row"), after="watch_later"),
    ),  # fmt: skip
    slots=(
        Slot("watch_bar", "ratings/bar.html", _part("web", "watch_bar"), "Not for me, Like and Love under a video’s title"),
        Slot("series_bar", "ratings/bar.html", _part("web", "series_bar"), "Not for me, Like and Love under a series’ title"),
    ),
    shelves=(
        Shelf("watch", "more_like_this", "More like this", _part("web", "watch_shelf"),
              "Adds More like this under a movie’s details"),
        Shelf("series", "more_like_this", "More like this", _part("web", "series_shelf"),
              "Adds More like this under a series’ seasons"),
    ),  # fmt: skip
    page_data={"watch": _part("web", "watch_data"), "series": _part("web", "series_data")},
    provides={"not_wanted": _part("web", "not_wanted"), "featured": _part("web", "featured")},
    scripts=("js/rating.js",),
    stylesheet="css/ratings.css",
    status=_part("web", "status"),
    backup=BackupSection(1, _part("backup", "export"), _part("backup", "replace"), "each person’s ratings, and its settings", remade="recommendations"),
    blueprint=_blueprint,
    api_blueprint=_api,
    nav=(NavItem("ratings", "Ratings & recommendations", "ratings.queue", "edit", ("ratings.settings",)),),
    settings_page="ratings.settings",
)
