"""Ratings' part of a backup: each person's ratings, people as the core's backup names them (their account and
profile), movies and videos by their files' fingerprints and series by title, each with when it was made, so a
restore keeps the newer; and its settings (`settings.json`: Featured items). Recommendations aren't kept: everyone
restored is built for again. Section version 1: a backup without `settings.json` restores with Featured items on,
and an older server reads only `ratings.json`."""

from datetime import datetime

from sqlalchemy import select, tuple_

from sanjuro.plugin_api import library
from sanjuro.plugin_api.models import Series, Video
from . import ratings, web
from .models import SeriesRating, VideoRating

CHUNK = 1000


def _walk(db, model, column):
    """Every row of one of its own tables, a keyset over its primary key `(profile_id, id)`, a chunk at a time."""
    after = (0, 0)
    while True:
        rows = db.execute(
            select(model.profile_id, column, model.value, model.updated_at)
            .where(tuple_(model.profile_id, column) > tuple_(*after))
            .order_by(model.profile_id, column)
            .limit(CHUNK)
        ).all()
        if not rows:
            return
        yield rows
        after = (rows[-1][0], rows[-1][1])


def export(ctx, db, out):
    people = {}
    for rows in _walk(db, VideoRating, VideoRating.video_id):
        files = library.files_of_videos(db, [r[1] for r in rows])
        for profile_id, video_id, value, when in rows:
            if video_id in files and value in ratings.NAMES:
                people.setdefault(profile_id, []).append({**library.file_entry(files[video_id]), "value": ratings.NAMES[value], "updated_at": _stamp(when)})
    for rows in _walk(db, SeriesRating, SeriesRating.series_id):
        titles = dict(db.execute(select(Series.id, Series.title).where(Series.id.in_({r[1] for r in rows}))).all())
        for profile_id, series_id, value, when in rows:
            if series_id in titles and value in ratings.NAMES:
                people.setdefault(profile_id, []).append({"series": titles[series_id], "value": ratings.NAMES[value], "updated_at": _stamp(when)})
    owners = library.owners_of(db, list(people))
    data = [{**owners[profile_id], "ratings": found} for profile_id, found in sorted(people.items()) if profile_id in owners]
    out.json("ratings.json", data)
    out.json("settings.json", {"featured": web.featured_on(ctx, db)})
    return {"ratings": sum(len(person["ratings"]) for person in data)}


def replace(ctx, db, section):
    """Load a backup's ratings into the library being restored (`db`, a write transaction). A file that's an
    episode here rates its series, as rating it would. Returns its counts."""
    settings = section.json("settings.json", {})
    if isinstance(settings, dict) and isinstance(settings.get("featured"), bool):
        ctx.settings.set(db, web.FEATURED, "1" if settings["featured"] else "0")
    people = [p for p in section.json("ratings.json", []) or [] if isinstance(p, dict)]
    entries = lambda person: [r for r in person.get("ratings") or [] if isinstance(r, dict)]  # noqa: E731
    rated_files = [r for p in people for r in entries(p) if "fingerprint" in r]
    videos = {id(r): ids for r, ids in zip(rated_files, library.videos_of_entries(db, rated_files))}
    rated = missing = no_owner = 0
    for person in people:
        profile_id = library.local_profile(db, person)
        if profile_id is None:
            no_owner += 1
            continue
        for entry in entries(person):
            value = ratings.VALUES.get(entry.get("value"))
            if value is None:
                continue
            when = _parse(entry.get("updated_at"))
            targets = set()
            if "fingerprint" in entry:
                for video_id in videos[id(entry)]:
                    targets.add(ratings.target_of(db.get(Video, video_id)))
            elif isinstance(entry.get("series"), str):
                show = library.series_by_title(db, entry["series"])
                if show is not None:
                    targets.add(("series", show.id))
            if not targets:
                missing += 1
                continue
            for kind, target_id in targets:
                current = db.get(VideoRating if kind == "video" else SeriesRating, (profile_id, target_id))
                if current is not None and when is not None and current.updated_at >= when:
                    continue  # two of the backup's files are one here: the newer rating wins
                ratings.set_rating(db, profile_id, kind, target_id, value, when=when)
                rated += 1
    db.flush()
    return {"ratings": rated, "for_files_not_here": missing, "people_not_in_the_backups_accounts": no_owner}


def _stamp(when):
    return when.isoformat(timespec="seconds") + "Z" if when is not None else None


def _parse(value):
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.removesuffix("Z")).replace(tzinfo=None)
    except ValueError:
        return None
