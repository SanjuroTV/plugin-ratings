"""More like this: for each title, the titles that share the most people with it, built in the background and
stored (Sanjuro’s docs/plans/2026-12-15-01-24-19-more-like-this.md). A title's page shows its list (`shelf_items`); a
person's **Because you liked** rows read the lists of what they loved or liked (`recommend`).

A title (an anchor) is a movie or another video (`similar_works`), or a series
(`similar_series`). Building one (`build`):

1. Its values in the fields that say what a title is like (`recommend.weights_by_field`: director, writer, cast,
   genre, country; a field without a weight plays no part), from the video, or from a series' first
   `recommend.SERIES_SAMPLE` visible episodes; and its decade, from its year.
2. Each value weighs its field's weight ÷ log(2 + how many videos have it) (`recommend.strength`), so Drama says
   less than Kurosawa; the decade weighs `DECADE`.
3. Candidates: for the anchor's best `PER_FIELD` values of each field, the newest `recommend.PER_VALUE` visible
   videos with it (`ix_video_values_newest`). An episode stands for its series, scored as its best episode;
   the anchor itself, or its own episodes, are left out.
4. Score: the cosine of the two titles' weighted values, so a title with a long cast isn't favoured over one with
   a short one. `shared` is what they share, summed: `STRONG` or more is a strong match (a writer and an
   actor, say), and only strong ones are shown on a title's page. A shared director is always one, however many
   videos the director has: `shared` is then at least `STRONG`. The score, and so the order, doesn't change.
5. Stored: the best `LIST` that score above 0, replacing its list.

Reads, per title (bounded by the limits above, whatever the library's size): the video by
primary key or a series' first episodes on `ix_videos_series`; values on `video_values`' primary key;
`field_values` by primary key; candidates as `LIMIT` ranges of `ix_video_values_newest` starting `value_id = ? AND
visible = 1`; the candidates' rows by primary key and their values on `video_values`' primary key; the list on its
primary key.
"""

import math

from sqlalchemy import delete, exists, insert, select

from sanjuro.plugin_api import library
from sanjuro.plugin_api.models import Series, Video
from . import ratings, recommend
from .models import SimilarSeries, SimilarVideo

# A new version builds every list again (the walks).
VERSION = 2
LIST = 24
PER_FIELD = 6
DECADE = 0.3
STRONG = 1.0
# A title's page shows its list only with this many strong matches left for the person.
MIN_SHELF = 3
# Kinds of record with a list of their own: an episode's is its series'.
KINDS = ("movie", "video")
_DECADE = "decade"
_DIRECTOR = "director"


def _rows(db, video_ids):
    """`{id: (kind, series_id, year)}` by primary key."""
    found = {}
    for chunk in recommend.chunks(video_ids):
        for video_id, kind, series_id, year in db.execute(
            select(Video.id, Video.kind, Video.series_id, Video.year).where(Video.id.in_(chunk))
        ):
            found[video_id] = (kind, series_id, year)
    return found


def _decade(year):
    return (_DECADE, year // 10 * 10) if year else None


def _anchor(db, kind, anchor_id):
    """`(video_ids, year)`: the anchor's videos whose values say what it is (the video itself, or a series'
    first episodes) and its year; None when it has none to go by."""
    if kind == "video":
        video = db.get(Video, anchor_id)
        if video is None or video.kind not in KINDS or not video.visible:
            return None
        return [video.id], video.year
    show = db.get(Series, anchor_id)
    if show is None or not show.listed:
        return None
    episodes = recommend.sample_episodes(db, anchor_id)
    if not episodes:
        return None
    years = [year for _kind, _series, year in _rows(db, episodes).values() if year]
    return episodes, min(years) if years else None


def build(db, kind, anchor_id, field_weights=None):
    """An anchor's list (`kind` "video" or "series"): `[((kind, id), score, shared)]`, best first, at most `LIST`."""
    field_weights = field_weights if field_weights is not None else recommend.weights_by_field(db)
    found = _anchor(db, kind, anchor_id)
    if found is None or not field_weights:
        return []
    own_videos, year = found
    values = recommend.values_of(db, own_videos, list(field_weights))
    own = {v for video_id in own_videos for v in values.get(video_id, [])}
    info = recommend.value_info(db, own)

    def strength(value):
        return DECADE if isinstance(value, tuple) else recommend.strength(info, field_weights, value)

    # By its key, which never changes (its label can); without the field nothing shares a director.
    director = library.fields_by_key(db, [_DIRECTOR]).get(_DIRECTOR)
    directors = {v for v in own if director is not None and info.get(v, (None, 0))[0] == director.id}
    # The anchor's best values in each field find the candidates.
    by_field = {}
    for value in sorted(own, key=lambda v: (-strength(v), v)):
        field_id, count = info.get(value, (None, 0))
        if count >= 2 and len(by_field.setdefault(field_id, [])) < PER_FIELD:
            by_field[field_id].append(value)
    candidate_ids = recommend.candidates(db, [v for chosen in by_field.values() for v in chosen])
    rows = _rows(db, candidate_ids)
    candidate_values = recommend.values_of(db, list(rows), list(field_weights))
    info.update(recommend.value_info(db, {v for vs in candidate_values.values() for v in vs} - set(info)))

    anchor_vector = {v: strength(v) for v in own}
    if _decade(year):
        anchor_vector[_decade(year)] = DECADE
    anchor_norm = math.sqrt(sum(w * w for w in anchor_vector.values()))
    if not anchor_norm:
        return []
    best = {}
    for video_id, (video_kind, series_id, video_year) in sorted(rows.items()):
        if kind == "video" and video_id == anchor_id or kind == "series" and series_id == anchor_id and video_kind == "episode":
            continue
        if video_kind == "episode":
            if not series_id:
                continue
            item = ("series", series_id)
        else:
            item = ("video", video_id)
        vector = {v: strength(v) for v in candidate_values.get(video_id, ())}
        if _decade(video_year):
            vector[_decade(video_year)] = DECADE
        norm = math.sqrt(sum(w * w for w in vector.values()))
        shared = [w for v, w in vector.items() if v in anchor_vector]
        if not norm or not shared:
            continue
        score = sum(w * w for w in shared) / (anchor_norm * norm)
        # A series' episodes are one title (its best episode).
        if item not in best or score > best[item][1]:
            total = sum(shared)
            best[item] = (item, score, total if directors.isdisjoint(vector) else max(total, STRONG))
    ranked = sorted(best.values(), key=lambda entry: (-entry[1], entry[0]))
    return [entry for entry in ranked if entry[1] > 0][:LIST]


def _model(kind):
    return (SimilarVideo, SimilarVideo.anchor_id) if kind == "video" else (SimilarSeries, SimilarSeries.anchor_id)


def store(db, kind, anchor_id, found):
    """Replace an anchor's list, in the caller's write transaction."""
    model, column = _model(kind)
    db.execute(delete(model).where(column == anchor_id))
    rows = [
        {column.key: anchor_id, "rank": rank, "video_id": item_id if item_kind == "video" else None,
         "series_id": item_id if item_kind == "series" else None, "score": score, "shared": shared}
        for rank, ((item_kind, item_id), score, shared) in enumerate(found)
    ]  # fmt: skip
    if rows:
        db.execute(insert(model), rows)


def list_of(db, kind, anchor_id):
    """An anchor's stored list: `[((kind, id), shared)]`, best first. One range of its primary key."""
    model, column = _model(kind)
    return [
        (("video", video_id) if video_id is not None else ("series", series_id), shared)
        for video_id, series_id, shared in db.execute(
            select(model.video_id, model.series_id, model.shared).where(column == anchor_id).order_by(model.rank)
        )
    ]


def _shown(db, items):
    """Which of these are still shown: visible videos, and listed series with a visible episode (as their cards
    need). By primary key, and a seek on `ix_videos_series` per series."""
    video_ids = [i for kind, i in items if kind == "video"]
    series_ids = [i for kind, i in items if kind == "series"]
    shown = set()
    if video_ids:
        shown |= {("video", i) for i in db.scalars(select(Video.id).where(Video.id.in_(video_ids), Video.visible.is_(True)))}
    if series_ids:
        has_episode = exists().where(Video.series_id == Series.id, Video.visible.is_(True))
        shown |= {
            ("series", i)
            for i in db.scalars(select(Series.id).where(Series.id.in_(series_ids), Series.listed.is_(True), has_episode))
        }
    return shown


def _not_for_me(db, profile_id, items):
    """Which of these this person said is Not for me: their ratings by primary key."""
    return {
        (kind, i)
        for kind in ("video", "series")
        for i in ratings.of(db, profile_id, kind, [i for k, i in items if k == kind], ratings.NOT_FOR_ME)
    }


def shelf_items(db, kind, anchor_id, profile_id):
    """What a title's page shows (the **More like this** shelf): its strong matches that are still shown, less what
    this person said is Not for me; none unless `MIN_SHELF` are left. Its list on its primary key, the titles and
    the person's ratings by primary key."""
    strong = [item for item, shared in list_of(db, kind, anchor_id) if shared >= STRONG]
    if len(strong) < MIN_SHELF:
        return []
    shown = _shown(db, strong)
    unwanted = _not_for_me(db, profile_id, [i for i in strong if i in shown]) if profile_id is not None else set()
    items = [item for item in strong if item in shown and item not in unwanted]
    return items if len(items) >= MIN_SHELF else []
