"""Recommendations: each person's For you row and "Because you liked" rows, built overnight.

Once the nightly featured build has stored its pools (the `featured.built` event), the plugin's service calls
`build_all` (`worker`). It builds for the people marked stale (they rated or finished something, or opened Home
with nothing built yet) and for those whose rows are over `MAX_AGE` old, never by walking every user. A page reads
what was stored (`for_you`, `because`).

For one person (`build_for`):
1. Signals: their newest `SIGNALS` video and series ratings (love 3, like 2, not for me −3), and their newest
   `SIGNALS` finished videos (a movie or video 1; a series with two finished episodes 1), less what they rated.
2. A video's field values; a series' first `SERIES_SAMPLE` visible episodes' values.
3. Taste: each value gains the signal's weight × its field's weight, ÷ log(2 + its video count).
4. Candidates: for the `PER_FIELD` best values of each field that another video shares, the newest `PER_VALUE`
   visible videos with it. Per field, so a cast only one film has can't crowd out the genres. An episode stands
   for its series, scored as its best episode.
5. Left out: anything rated, videos started or finished, series with a resume point or started, unlisted series, and what scores 0 or less.
6. For you: the best `FOR_YOU`. Because you liked: the newest two loved (then liked) titles; each row that
   title's **More like this** list (`similar`), less what's left out (5.) and For you's first `SHOWN`, its first
   `BECAUSE`, kept with `MIN_ROW`. A title whose list isn't built yet has no row.

Reads, per person (each bounded by the limits above, whatever the library's size): their ratings on
`ix_video_ratings_recent` / `ix_series_ratings_recent`; finished videos on `ix_watch_progress_recent`; videos and
series by primary key; a series' first episodes on `ix_videos_series`; values on `video_values`' primary key and
`field_values` by primary key; candidates as `LIMIT` ranges of `ix_video_values_newest` that start with
`value_id = ? AND visible = 1`; exclusions by primary key; each anchor's list on its primary key (a video's record
by primary key). Whom to build: `ix_recommendation_users_stale` and
`ix_recommendation_users_built` ranges.
"""

import math
from datetime import timedelta

from sqlalchemy import bindparam, delete, select, text
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from sanjuro.plugin_api import library, still_working
from sanjuro.plugin_api.models import FieldValue, Series, SeriesResumePoint, Video, WatchProgress, utcnow
from . import ctx, ratings
from .models import LIKE, LOVE, NOT_FOR_ME, Recommendation, RecommendationRow, RecommendationUser, SeriesRating, VideoRating

SIGNALS = 200
SERIES_SAMPLE = 3
PER_FIELD = 4
PER_VALUE = 60
FOR_YOU = 30
BECAUSE = 12
SHOWN = 12
MIN_ROW = 4
ANCHORS = 2
CHUNK = 500
PEOPLE_BATCH = 200
MAX_AGE = timedelta(days=7)

RATING_WEIGHTS = {LOVE: 3.0, LIKE: 2.0, NOT_FOR_ME: -3.0}
FINISHED_WEIGHT = 1.0
FINISHED_EPISODES = 2
# How much each field says about what a title is like. A field that isn't here (one someone added, or the
# certificate, Lookups' Rated) has no weight and plays no part.
FIELD_WEIGHTS = {"director": 1.5, "writer": 1.2, "cast": 1.0, "genre": 0.8, "country": 0.4}

FOR_YOU_ROW = 0


def chunks(ids, size=CHUNK):
    ids = list(ids)
    for start in range(0, len(ids), size):
        yield ids[start : start + size]


def weights_by_field(db):
    """`{field_id: weight}` for the fields with a weight (`FIELD_WEIGHTS`), by their keys."""
    return {f.id: FIELD_WEIGHTS[key] for key, f in library.fields_by_key(db, FIELD_WEIGHTS).items()}


def values_of(db, video_ids, field_ids):
    """`{video_id: [value_id]}` in these fields: `video_values`' primary key, each value's field by its key."""
    found = {}
    if not field_ids:
        return found
    for chunk in chunks(video_ids):
        rows = db.execute(
            text(
                "SELECT vv.video_id, vv.value_id FROM video_values vv CROSS JOIN field_values fv ON fv.id = vv.value_id "
                "WHERE vv.video_id IN :ids AND fv.field_id IN :fields"
            ).bindparams(bindparam("ids", expanding=True), bindparam("fields", expanding=True)),
            {"ids": chunk, "fields": list(field_ids)},
        )
        for video_id, value_id in rows:
            found.setdefault(video_id, []).append(value_id)
    return found


def value_info(db, value_ids):
    """`{value_id: (field_id, video_count)}`: `field_values` by primary key."""
    found = {}
    for chunk in chunks(value_ids):
        for value_id, field_id, count in db.execute(
            select(FieldValue.id, FieldValue.field_id, FieldValue.video_count).where(FieldValue.id.in_(chunk))
        ):
            found[value_id] = (field_id, count or 0)
    return found


def _videos(db, video_ids):
    """`{id: (kind, series_id)}` by primary key."""
    found = {}
    for chunk in chunks(video_ids):
        for video_id, kind, series_id in db.execute(
            select(Video.id, Video.kind, Video.series_id).where(Video.id.in_(chunk))
        ):
            found[video_id] = (kind, series_id)
    return found


def sample_episodes(db, series_id):
    """A series' first visible episodes: an `ix_videos_series` range."""
    return list(
        db.scalars(
            select(Video.id)
            .where(Video.series_id == series_id, Video.visible.is_(True))
            .order_by(Video.season_no, Video.episode_no, Video.id)
            .limit(SERIES_SAMPLE)
        )
    )


def _signals(db, profile_id):
    """`(weights, rated)`: `{(kind, id): weight}` from ratings and finished videos, and `{(kind, id): (value,
    updated_at)}` for the rated ones."""
    weights, rated = {}, {}
    for kind, model, column in (("video", VideoRating, VideoRating.video_id), ("series", SeriesRating, SeriesRating.series_id)):
        rows = db.execute(
            select(column, model.value, model.updated_at)
            .where(model.profile_id == profile_id)
            .order_by(model.updated_at.desc(), column.desc())
            .limit(SIGNALS)
        )
        for target_id, value, when in rows:
            rated[(kind, target_id)] = (value, when)
            weights[(kind, target_id)] = RATING_WEIGHTS.get(value, 0.0)
    finished = list(
        db.scalars(
            select(WatchProgress.video_id)
            .where(WatchProgress.profile_id == profile_id, WatchProgress.completed == True)  # noqa: E712  (= 1: the index)
            .order_by(WatchProgress.updated_at.desc(), WatchProgress.video_id.desc())
            .limit(SIGNALS)
        )
    )
    episodes = {}
    for video_id, (kind, series_id) in _videos(db, finished).items():
        if kind == "episode" and series_id is not None:
            episodes[series_id] = episodes.get(series_id, 0) + 1
        elif ("video", video_id) not in rated:
            weights[("video", video_id)] = FINISHED_WEIGHT
    for series_id, count in episodes.items():
        if count >= FINISHED_EPISODES and ("series", series_id) not in rated:
            weights[("series", series_id)] = FINISHED_WEIGHT
    return weights, rated


def _item_values(db, items, field_ids):
    """`{(kind, id): set(value_id)}`: a video's values, a series' first episodes' values."""
    sampled = {series_id: sample_episodes(db, series_id) for kind, series_id in items if kind == "series"}
    video_ids = [i for kind, i in items if kind == "video"] + [v for ids in sampled.values() for v in ids]
    values = values_of(db, video_ids, field_ids)
    found = {}
    for kind, item_id in items:
        if kind == "video":
            found[(kind, item_id)] = set(values.get(item_id, []))
        else:
            found[(kind, item_id)] = {v for video_id in sampled[item_id] for v in values.get(video_id, [])}
    return found


def strength(info, field_weights, value_id):
    """How much sharing this value says: its field's weight, less for values many videos have."""
    field_id, count = info.get(value_id, (None, 0))
    return field_weights.get(field_id, 0.0) / math.log(2 + count)


def candidates(db, value_ids):
    """Video ids with any of these values: the newest `PER_VALUE` visible ones each (`ix_video_values_newest`)."""
    found = []
    for value_id in value_ids:
        found.extend(
            db.scalars(
                text(
                    "SELECT video_id FROM video_values WHERE value_id = :value_id AND visible = 1 "
                    "ORDER BY year_missing, year_desc, sort_title, video_id LIMIT :limit"
                ),
                {"value_id": value_id, "limit": PER_VALUE},
            )
        )
    return list(dict.fromkeys(found))


def _left_out(db, profile_id, video_rows):
    """`(videos, series)` this person shouldn't be offered among these candidates: rated, started or finished,
    series with a resume point, unlisted series. Primary-key reads, `profile_id = ? AND id IN (...)`."""
    video_ids = list(video_rows)
    series_ids = list({series_id for kind, series_id in video_rows.values() if kind == "episode" and series_id})
    videos = set(ratings.of(db, profile_id, "video", video_ids))
    series = set(ratings.of(db, profile_id, "series", series_ids))
    for chunk in chunks(video_ids):
        for video_id in db.scalars(
            select(WatchProgress.video_id).where(WatchProgress.profile_id == profile_id, WatchProgress.video_id.in_(chunk))
        ):
            videos.add(video_id)
            kind, series_id = video_rows[video_id]
            if kind == "episode" and series_id:
                series.add(series_id)
    for chunk in chunks(series_ids):
        series.update(
            db.scalars(
                select(SeriesResumePoint.series_id).where(
                    SeriesResumePoint.profile_id == profile_id, SeriesResumePoint.series_id.in_(chunk)
                )
            )
        )
        series.update(db.scalars(select(Series.id).where(Series.id.in_(chunk), Series.listed.is_(False))))
    return videos, series


def _rank(scores, left_out, limit, skip=()):
    """The best `limit` of `{(kind, id): score}`, best first; ties by kind and id."""
    kept = [(item, score) for item, score in scores.items() if score > 0 and item not in left_out and item not in skip]
    kept.sort(key=lambda entry: (-entry[1], entry[0]))
    return [item for item, _score in kept[:limit]]


def build_for(db, profile_id, field_weights=None):
    """`{"for_you": [(kind, id)], "because": [((kind, id), [(kind, id)])]}` for one person, from their signals."""
    field_weights = field_weights if field_weights is not None else weights_by_field(db)
    weights, rated = _signals(db, profile_id)
    if not weights:
        return {"for_you": [], "because": []}
    item_values = _item_values(db, list(weights), list(field_weights))
    info = value_info(db, {v for values in item_values.values() for v in values})

    taste = {}
    for item, weight in weights.items():
        for value_id in item_values.get(item, ()):
            taste[value_id] = taste.get(value_id, 0.0) + weight * strength(info, field_weights, value_id)
    best, per_field = [], {}
    for value_id, score in sorted(taste.items(), key=lambda e: (-e[1], e[0])):
        field_id, count = info.get(value_id, (None, 0))
        if score <= 0 or count < 2 or per_field.get(field_id, 0) >= PER_FIELD:
            continue  # only that title has it, or the field has its share
        per_field[field_id] = per_field.get(field_id, 0) + 1
        best.append(value_id)

    candidate_ids = candidates(db, best)
    video_rows = _videos(db, candidate_ids)
    candidate_values = values_of(db, candidate_ids, list(field_weights))
    info.update(value_info(db, {v for values in candidate_values.values() for v in values} - set(info)))
    left_videos, left_series = _left_out(db, profile_id, video_rows)
    left_out = {("video", i) for i in left_videos} | {("series", i) for i in left_series} | set(rated)

    def scores_with(weights_of):
        found = {}
        for video_id, (kind, series_id) in video_rows.items():
            score = sum(weights_of.get(v, 0.0) for v in candidate_values.get(video_id, ()))
            item = ("series", series_id) if kind == "episode" and series_id else ("video", video_id)
            if item not in found or score > found[item]:
                found[item] = score
        return found

    for_you = _rank(scores_with(taste), left_out, FOR_YOU)
    liked = [item for item, (value, _when) in rated.items() if value in (LOVE, LIKE)]
    liked.sort(key=lambda item: (-rated[item][0], -rated[item][1].timestamp(), item))
    because = []
    for anchor in liked[:ANCHORS]:
        row = _because_row(db, profile_id, anchor, set(rated) | set(for_you[:SHOWN]))
        if len(row) >= MIN_ROW:
            because.append((anchor, row))
    return {"for_you": for_you, "because": because}


def _because_row(db, profile_id, anchor, skip):
    """A Because you liked row: the anchor's **More like this** list (the video's or the series'), less
    what this person shouldn't be offered (as For you's) and `skip`, at most `BECAUSE`."""
    from . import similar

    kind, anchor_id = anchor
    items = [item for item, _shared in similar.list_of(db, kind, anchor_id) if item != anchor and item not in skip]
    video_rows = _videos(db, [i for k, i in items if k == "video"])
    left_videos, left_series = _left_out(db, profile_id, video_rows)
    series_ids = [i for k, i in items if k == "series"]
    left_series |= set(ratings.of(db, profile_id, "series", series_ids))
    for chunk in chunks(series_ids):
        left_series.update(
            db.scalars(
                select(SeriesResumePoint.series_id).where(
                    SeriesResumePoint.profile_id == profile_id, SeriesResumePoint.series_id.in_(chunk)
                )
            )
        )
        left_series.update(db.scalars(select(Series.id).where(Series.id.in_(chunk), Series.listed.is_(False))))
    left = {("video", i) for i in left_videos} | {("series", i) for i in left_series}
    return [item for item in items if item not in left][:BECAUSE]


def store(profile_id, built, started):
    """Replace this person's rows and mark them built, in one write transaction. Stays stale when it went
    stale again after `started`."""
    with ctx().write() as db:
        db.execute(delete(Recommendation).where(Recommendation.profile_id == profile_id))
        db.execute(delete(RecommendationRow).where(RecommendationRow.profile_id == profile_id))
        rows = [(FOR_YOU_ROW, None, built["for_you"])] + [
            (number, anchor, items) for number, (anchor, items) in enumerate(built["because"], start=1)
        ]
        for number, anchor, items in rows:
            if anchor is not None:
                db.add(RecommendationRow(
                    profile_id=profile_id, row=number,
                    anchor_video_id=anchor[1] if anchor[0] == "video" else None,
                    anchor_series_id=anchor[1] if anchor[0] == "series" else None,
                ))  # fmt: skip
            for rank, (kind, item_id) in enumerate(items):
                db.add(Recommendation(
                    profile_id=profile_id, row=number, rank=rank,
                    video_id=item_id if kind == "video" else None, series_id=item_id if kind == "series" else None,
                ))  # fmt: skip
        now = utcnow()
        state = db.get(RecommendationUser, profile_id)
        if state is None:
            db.add(RecommendationUser(profile_id=profile_id, stale=False, built_at=now))
        else:
            state.built_at = now
            if state.stale_at is None or state.stale_at <= started:
                state.stale = False


def _people(db, now):
    """Whom to build for tonight: everyone stale (`ix_recommendation_users_stale`), then those built over
    `MAX_AGE` ago (`ix_recommendation_users_built`), each a keyset walk of its range."""
    after = 0
    while True:
        ids = list(db.scalars(
            select(RecommendationUser.profile_id)
            .where(RecommendationUser.stale.is_(True), RecommendationUser.profile_id > after)
            .order_by(RecommendationUser.profile_id)
            .limit(PEOPLE_BATCH)
        ))  # fmt: skip
        if not ids:
            break
        yield from ids
        after = ids[-1]
    cutoff = now - MAX_AGE
    after = (None, 0)
    while True:
        query = select(RecommendationUser.profile_id, RecommendationUser.built_at).where(RecommendationUser.built_at < cutoff)
        if after[0] is not None:
            query = query.where(
                (RecommendationUser.built_at > after[0])
                | ((RecommendationUser.built_at == after[0]) & (RecommendationUser.profile_id > after[1]))
            )
        rows = db.execute(query.order_by(RecommendationUser.built_at, RecommendationUser.profile_id).limit(PEOPLE_BATCH)).all()
        if not rows:
            break
        yield from (profile_id for profile_id, _built in rows)
        after = (rows[-1].built_at, rows[-1].profile_id)


def build_all(now=None):
    """Build for everyone who needs it. Returns `{"people", "rows"}`."""
    now = now or utcnow()
    with ctx().read() as read:
        people = {}
        for profile_id in _people(read, now):
            people[profile_id] = True
            still_working(("listed", profile_id))
    built_rows = 0
    for profile_id in people:
        started = utcnow()
        with ctx().read() as read:
            built = build_for(read, profile_id)
        store(profile_id, built, started)
        built_rows += bool(built["for_you"]) + len(built["because"])
        still_working(("built", profile_id))
    return {"people": len(people), "rows": built_rows}


# --- A page view ------------------------------------------------------------------------------------------------


def ensure_listed(profile_id):
    """Someone who has never had recommendations built is built for tonight (`recommendation_users` by primary
    key; a write only the first time). Call before a page's reads."""
    with ctx().read() as read:
        if read.get(RecommendationUser, profile_id) is not None:
            return
    with ctx().write() as db:
        db.execute(
            sqlite_insert(RecommendationUser)
            .values(profile_id=profile_id, stale=True, stale_at=utcnow(), built_at=None)
            .on_conflict_do_nothing(index_elements=["profile_id"])
        )


def for_you(db, profile_id):
    """`[(kind, id)]` as stored: one range of `recommendations`' primary key, `(profile_id, row = 0)`."""
    return [
        ("video", video_id) if video_id is not None else ("series", series_id)
        for video_id, series_id in db.execute(
            select(Recommendation.video_id, Recommendation.series_id)
            .where(Recommendation.profile_id == profile_id, Recommendation.row == FOR_YOU_ROW)
            .order_by(Recommendation.rank)
        )
    ]


def because(db, profile_id):
    """`[((kind, id), [(kind, id)])]` as stored: one range each of `recommendation_rows` and `recommendations` on
    their primary keys, the rows after For you's."""
    items = {}
    for row, video_id, series_id in db.execute(
        select(Recommendation.row, Recommendation.video_id, Recommendation.series_id)
        .where(Recommendation.profile_id == profile_id, Recommendation.row > FOR_YOU_ROW)
        .order_by(Recommendation.row, Recommendation.rank)
    ):
        items.setdefault(row, []).append(("video", video_id) if video_id is not None else ("series", series_id))
    found = []
    for row in db.scalars(select(RecommendationRow).where(RecommendationRow.profile_id == profile_id).order_by(RecommendationRow.row)):
        anchor = ("video", row.anchor_video_id) if row.anchor_video_id is not None else ("series", row.anchor_series_id)
        if row.row in items:
            found.append((anchor, items[row.row]))
    return found


def rows_for(db, profile_id):
    """`{"for_you": [(kind, id)], "because": [((kind, id), [(kind, id)])]}` as stored."""
    return {"for_you": for_you(db, profile_id), "because": because(db, profile_id)}
