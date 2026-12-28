"""The **More like this** queue: one job builds one title's list (`similar.build`), a video's or a
series'. Kept and run by the core (`QUEUE`, in `__init__`), at night.

- **Walks** (approved by the maintainer on 2026-12-16; the plan's "Table scans and approvals"): `videos` and
  `series` by primary key, in batches, once for each `similar.VERSION`, and again when someone asks (its
  settings' **Build every list again**). A batch reads its videos' kinds, or its series' listing, by primary key.
- **New videos** (`videos.added`) queue their own, or their series.
- **Changed details** (`Change`): the changed video, or its series, and the titles on its list, since
  they may now rank it differently.
- **Related titles**: once a new or changed title's list is built, the titles on it are queued, so that theirs can
  name it too. Only then is it known what's like it: a new video often has no details until a lookup fills them
  in. A related title's own build queues nothing more.
"""

from sqlalchemy import select

from sanjuro.plugin_api.models import Series, Video
from sanjuro.plugin_api.queue import Done, Item, Shown
from sanjuro.plugin_api.web import series_still, video_still
from . import ctx, similar

NAME = "similar"
VIDEOS = "videos"
SERIES = "series"
BATCH = 500
PER_TURN = 4
# A title queued for one of these isn't new or changed itself: building it queues no others.
QUIET = ("library", "related")


def handle():
    return ctx().queue(NAME)


def version():
    return similar.VERSION


def video_rows(ctx_, read, ids):
    """A batch of `videos`' ids: the movies and other videos, to build."""
    found = read.scalars(select(Video.id).where(Video.id.in_(ids), Video.kind.in_(similar.KINDS)).order_by(Video.id))
    return [Item(video_id, "library", kind="video") for video_id in found]


def series_rows(ctx_, read, ids):
    """A batch of `series`' ids: the listed ones, to build."""
    found = read.scalars(select(Series.id).where(Series.id.in_(ids), Series.listed.is_(True)).order_by(Series.id))
    return [Item(series_id, "library", kind="series") for series_id in found]


def anchors_of(db, video_ids):
    """`[(kind, id)]`: these videos (movies and other videos) and their series (episodes), by primary key."""
    found, ids = [], list(video_ids)
    for chunk in (ids[i : i + BATCH] for i in range(0, len(ids), BATCH)):
        for kind, series_id, video_id in db.execute(select(Video.kind, Video.series_id, Video.id).where(Video.id.in_(chunk))):
            if kind == "episode":
                if series_id:
                    found.append(("series", series_id))
            elif kind in similar.KINDS:
                found.append(("video", video_id))
    return list(dict.fromkeys(found))


def queue_anchors(db, anchors, reason):
    if anchors:
        handle().enqueue(db, [Item(i, reason, kind=kind) for kind, i in anchors], again=True)


def on_new_videos(ctx_, db, video_ids=(), **_data):
    """New from a scan: build their titles' lists."""
    queue_anchors(db, anchors_of(db, video_ids), "new")


def before_change(ctx_, db, videos):
    return None


def after_change(ctx_, db, videos, before, form):
    """Their details changed: build their titles' lists again, and those of the titles on them as they were (their
    lists on their primary keys). The titles on their new lists follow once those are built (`process`)."""
    anchors = anchors_of(db, [video.id for video in videos])
    queue_anchors(db, anchors, "changed")
    listed = [item for kind, anchor_id in anchors for item, _shared in similar.list_of(db, kind, anchor_id)]
    queue_related(db, listed, anchors)


def queue_related(db, items, anchors):
    """Queue the titles on these anchors' lists, less the anchors themselves."""
    others = anchors_of(db, [i for kind, i in items if kind == "video"])
    others += [(kind, i) for kind, i in items if kind == "series"]
    own = set(anchors)
    queue_anchors(db, [other for other in dict.fromkeys(others) if other not in own], "related")


def process(ctx_, job, run):
    """Build one title's list and store it; a new or changed title's also queues the titles on it."""
    with ctx().read() as db:
        found = similar.build(db, job.kind, job.subject)
    with ctx().write() as db:
        similar.store(db, job.kind, job.subject, found)
        if job.reason not in QUIET:
            queue_related(db, [item for item, _score, _shared in found], [(job.kind, job.subject)])
    strong = sum(1 for _item, _score, shared in found if shared >= similar.STRONG)
    detail = f"{len(found)} alike, {strong} strongly" if found else None
    return Done("built" if found else "none", detail)


def describe(ctx_, db, jobs):
    """How the queue page shows each job: the video or the series. Two statements for any number
    of jobs."""
    video_ids = [j.subject for j in jobs if j.kind == "video"]
    series_ids = [j.subject for j in jobs if j.kind == "series"]
    videos = {v.id: v for v in db.scalars(select(Video).where(Video.id.in_(video_ids)))} if video_ids else {}
    series = {s.id: s for s in db.scalars(select(Series).where(Series.id.in_(series_ids)))} if series_ids else {}
    shown = {}
    for job in jobs:
        if job.kind == "series":
            show = series.get(job.subject)
            if show is not None:
                shown[job.id] = Shown(show.title, image=series_still(show), note="Series")
            continue
        video = videos.get(job.subject)
        if video is not None:
            note = {"movie": "Movie", "video": "Other video"}.get(video.kind, "") + (f" · {video.year}" if video.year else "")
            shown[job.id] = Shown(video.title, image=video_still(video), note=note)
    return shown


OUTCOMES = {"built": "Built", "none": "Nothing alike yet"}


def outcome_text(ctx_, job):
    text = OUTCOMES.get(job.outcome)
    if text is None:
        return None
    return (f"{text}: {job.detail}" if job.detail else text), False
