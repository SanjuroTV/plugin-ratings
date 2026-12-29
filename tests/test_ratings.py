"""Ratings and recommendations (Sanjuro’s docs/plans/2026-12-04-17-13-22-ratings-and-recommendations.md). `tests` is Sanjuro's own
(README.md): what's here is only this plugin's."""

import itertools
import json
import re
import zipfile
from datetime import timedelta

import pytest
from sqlalchemy import select, text

from sanjuro import public_ids
from sanjuro.db import get_db, write_transaction
from sanjuro.library import featured, meta
from sanjuro.models import Profile, Series, User, Video, WatchProgress, utcnow
from sanjuro.plugin_host import lifecycle

from sanjuro_ratings import QUEUE, ratings, recommend, similar, worker
from sanjuro_ratings.models import LOVE, NOT_FOR_ME, RecommendationUser, VideoRating
from tests.conftest import PASSWORD, account_where, grant_to_role, new_client, signup
from tests.library_helpers import add_video
from tests.test_backup import make_backup, restore
from tests.test_library_data import plan

KUROSAWA = ("Ikiru", "Ran", "Seven Samurai", "Rashomon", "Yojimbo")


def _stock(db, app):
    app.films = {}
    for n, title in enumerate(KUROSAWA):
        app.films[title] = add_video(db, f"{title}.mp4", title, year=1950 + n,
                                     values={"genre": ["Drama"], "director": ["Akira Kurosawa"], "cast": ["Toshiro Mifune"]}).id  # fmt: skip
    for title, director, genre in (("Alien", "Ridley Scott", "Horror"), ("Blade Runner", "Ridley Scott", "Science Fiction"), ("Heat", "Michael Mann", "Crime")):
        app.films[title] = add_video(db, f"{title}.mp4", title, year=1980, values={"genre": [genre], "director": [director]}).id
    app.episodes = [
        add_video(db, f"Wire/{n}.mp4", f"Wire {n}", kind="episode", series="The Wire", season=1, episode=n, values={"genre": ["Crime"]}).id
        for n in (1, 2, 3)
    ]
    db.flush()
    app.wire = db.get(Video, app.episodes[0]).series_id


@pytest.fixture
def site(server):
    app = server()
    signup(app.test_client(), "alice")  # admin
    signup(app.test_client(), "bob")
    signup(app.test_client(), "carol")
    grant_to_role(app, "user", "video.view")
    grant_to_role(app, "user", "playlist.edit.own")
    app.bob, app.carol = new_client(app, "bob"), new_client(app, "carol")
    with app.app_context(), write_transaction() as db:
        _stock(db, app)
    return app


def ref(app, kind, number):
    with app.app_context():
        return public_ids.encode(kind, number)


def uid(app, name):
    """The account's first profile: whose ratings and recommendations they are."""
    with app.app_context():
        return get_db().scalar(select(Profile.id).join(User, User.id == Profile.account_id).where(account_where(name)))


def rate(app, client, kind, number, value):
    response = client.post("/plugins/ratings/rate", data={f"{kind}_id": ref(app, kind, number), "value": value}, headers={"X-Fragment": "1"})
    assert response.status_code == 200, response.data[:300]
    return response.json


def pressed(page):
    """The rating buttons pressed on a page: their `data-rate`."""
    return re.findall(r'data-rate="(\w+)" aria-pressed="true"', page)


def build_lists(app):
    """Every title's More like this, as the queue would build them (a test library is small enough to go through)."""
    with app.app_context(), write_transaction() as db:
        anchors = [("video", i) for i in db.scalars(select(Video.id).where(Video.kind != "episode"))] + [("series", i) for i in db.scalars(select(Series.id))]
        for kind, anchor_id in anchors:
            similar.store(db, kind, anchor_id, similar.build(db, kind, anchor_id))


def build(app):
    build_lists(app)
    with app.app_context():
        return recommend.build_all()


def recommended(app, name):
    with app.app_context():
        rows = recommend.rows_for(get_db(), uid(app, name))
    titles = {number: title for title, number in app.films.items()}
    name_of = lambda item: titles.get(item[1]) if item[0] == "video" else ("The Wire" if item[1] == app.wire else item[1])  # noqa: E731
    return [name_of(i) for i in rows["for_you"]], [(name_of(a), [name_of(i) for i in items]) for a, items in rows["because"]]


# Rating


def test_rate_change_and_clear_a_movie(site):
    ikiru = site.films["Ikiru"]
    assert rate(site, site.bob, "video", ikiru, "up") == {"value": "up", "of": "video", "title": "Ikiru", "message": "Liked: “Ikiru”."}
    page = site.bob.get(f"/watch/{ref(site, 'video', ikiru)}").data.decode()
    assert pressed(page) == ["up"] and 'value="clear" data-rate="up"' in page  # pressing it again clears it
    assert rate(site, site.bob, "video", ikiru, "love")["value"] == "love"
    with site.app_context():
        assert ratings.get(get_db(), uid(site, "bob"), "video", ikiru) == LOVE
        assert get_db().get(RecommendationUser, uid(site, "bob")).stale  # built again tonight
    assert rate(site, site.bob, "video", ikiru, "clear")["value"] is None
    assert pressed(site.bob.get(f"/watch/{ref(site, 'video', ikiru)}").data.decode()) == []
    # Private: Carol sees nothing pressed.
    rate(site, site.bob, "video", ikiru, "up")
    assert pressed(site.carol.get(f"/watch/{ref(site, 'video', ikiru)}").data.decode()) == []
    assert site.bob.post("/plugins/ratings/rate", data={"video_id": ref(site, "video", ikiru), "value": "meh"}).status_code == 400


def test_rating_an_episode_rates_its_series(site):
    first, second = site.episodes[:2]
    found = rate(site, site.bob, "video", first, "love")
    assert found["of"] == "series" and found["title"] == "The Wire"
    with site.app_context():
        db = get_db()
        assert db.scalar(select(text("count(*)")).select_from(VideoRating)) == 0
        assert ratings.get(db, uid(site, "bob"), "series", site.wire) == LOVE
    # Every episode, and the series page, show the series' rating.
    page = site.bob.get(f"/watch/{ref(site, 'video', second)}").data.decode()
    assert pressed(page) == ["love"] and "Love the series, The Wire" in page
    assert pressed(site.bob.get(f"/series/{ref(site, 'series', site.wire)}").data.decode()) == ["love"]
    assert rate(site, site.bob, "series", site.wire, "clear")["value"] is None


def test_the_api_rates_and_shows_ratings(site):
    token = site.test_client().post("/api/v1/session", json={"identifier": "bob@example.com", "password": PASSWORD}).json["token"]
    headers = {"Authorization": f"Bearer {token}"}
    api = site.test_client()
    episode = ref(site, "video", site.episodes[0])
    assert api.post("/api/v1/rating", json={"video": episode, "value": "down"}, headers=headers).json == {
        "value": "down", "of": "series", "title": "The Wire",
    }  # fmt: skip
    assert api.get(f"/api/v1/videos/{episode}", headers=headers).json["plugins"]["ratings"]["rating"]["value"] == "down"
    series = api.get(f"/api/v1/series/{ref(site, 'series', site.wire)}", headers=headers).json
    assert series["plugins"]["ratings"]["rating"]["value"] == "down"
    assert api.post("/api/v1/rating", json={"series": ref(site, "series", site.wire), "value": None}, headers=headers).json["value"] is None
    assert api.post("/api/v1/rating", json={"video": episode, "value": "meh"}, headers=headers).status_code == 400
    assert api.post("/api/v1/rating", json={"value": "up"}, headers=headers).status_code == 400


def test_the_buttons_come_first_under_the_title(site):
    page = site.bob.get(f"/watch/{ref(site, 'video', site.films['Ikiru'])}").data.decode()
    bar = page[page.index('class="watch-actions watch-bar"'):page.index('class="about"')]
    assert bar.index('class="ratings-buttons"') < bar.index("data-my-list") < bar.index('class="wb-save"') < bar.index("wb-more")
    assert "/plugins/ratings/static/css/ratings.css" in page


# Recommendations


def test_for_you_follows_what_they_love(site):
    rate(site, site.bob, "video", site.films["Ikiru"], "love")
    assert build(site)["people"] == 1
    for_you, because = recommended(site, "bob")
    # Kurosawa's others first; Ikiru itself never; nothing unrelated scores.
    assert set(for_you[:4]) == {"Ran", "Seven Samurai", "Rashomon", "Yojimbo"} and "Ikiru" not in for_you
    assert "Alien" not in for_you and "Heat" not in for_you
    assert because == []  # everything like Ikiru is already in For you's first row
    page = site.bob.get("/").data.decode()
    assert "For you" in page and page.index("For you") < page.index("Seven Samurai")

    # Built again only when stale: nothing changed, nobody to build.
    assert build(site)["people"] == 0
    # Rated and started drop out: Not for me on Yojimbo (outweighed by two Kurosawa films they like), and Rashomon
    # started.
    rate(site, site.bob, "video", site.films["Seven Samurai"], "up")
    rate(site, site.bob, "video", site.films["Yojimbo"], "down")
    site.bob.post(f"/watch/{ref(site, 'video', site.films['Rashomon'])}/progress", data={"position": "60"})
    assert build(site)["people"] == 1
    for_you, _because = recommended(site, "bob")
    assert for_you == ["Ran"]
    # Not for me counts against: loving one and refusing one like it leaves nothing to say.
    rate(site, site.bob, "video", site.films["Seven Samurai"], "clear")
    build(site)
    assert recommended(site, "bob")[0] == []


def test_because_you_liked(site, monkeypatch):
    monkeypatch.setattr(recommend, "SHOWN", 0)  # a tiny library: let Because rows share titles with For you
    monkeypatch.setattr(recommend, "MIN_ROW", 2)
    rate(site, site.bob, "video", site.films["Alien"], "up")
    rate(site, site.bob, "video", site.films["Ikiru"], "love")
    build(site)
    _for_you, because = recommended(site, "bob")
    assert [anchor for anchor, _items in because] == ["Ikiru"]  # Alien's only neighbour is one film
    assert set(because[0][1]) == {"Ran", "Seven Samurai", "Rashomon", "Yojimbo"}
    page = site.bob.get("/").data.decode()
    assert "Because you liked" in page and ">Ikiru</a></h2>" in page


def test_finishing_counts_and_episodes_stand_for_their_series(site):
    carol = uid(site, "carol")
    with site.app_context(), write_transaction() as db:
        db.add(WatchProgress(profile_id=carol, video_id=site.films["Alien"], position_s=600, completed=True, updated_at=utcnow()))
        db.add(WatchProgress(profile_id=carol, video_id=site.films["Heat"], position_s=600, completed=True, updated_at=utcnow()))
        ratings.mark_stale(db, carol)
    build(site)
    for_you, _because = recommended(site, "carol")
    # Ridley Scott's other film, and The Wire (Crime, like Heat) as a series, never its episodes.
    assert "Blade Runner" in for_you and "The Wire" in for_you
    assert not any(isinstance(item, str) and item.startswith("Wire ") for item in for_you)


def test_a_rating_made_during_a_build_keeps_them_stale(site):
    rate(site, site.bob, "video", site.films["Ikiru"], "love")
    bob = uid(site, "bob")
    with site.app_context():
        started = utcnow()
        rate(site, site.bob, "video", site.films["Alien"], "up")  # after the build read its signals
        recommend.store(bob, {"for_you": [], "because": []}, started)
        assert get_db().get(RecommendationUser, bob).stale


def test_people_built_long_ago_are_each_listed_once(site, monkeypatch):
    monkeypatch.setattr(recommend, "PEOPLE_BATCH", 1)  # so the walk goes on from its last row each time
    alice, bob, carol = (uid(site, name) for name in ("alice", "bob", "carol"))
    now = utcnow()
    old = now - recommend.MAX_AGE - timedelta(days=1)
    with site.app_context():
        with write_transaction() as db:
            # Carol's is the oldest; Alice's and Bob's are from the same moment.
            for profile_id, built_at in ((alice, old), (bob, old), (carol, old - timedelta(days=1))):
                db.add(RecommendationUser(profile_id=profile_id, stale=False, built_at=built_at))
        # Cut short, so a walk that never ends fails instead of hanging.
        assert list(itertools.islice(recommend._people(get_db(), now), 10)) == [carol, alice, bob]
        assert recommend.build_all(now)["people"] == 3
    with site.app_context():  # a new read, which sees what the build stored
        assert list(recommend._people(get_db(), now)) == []


def test_a_build_says_it_is_getting_on(site, monkeypatch):
    said = []
    monkeypatch.setattr(recommend, "still_working", said.append)
    bob = uid(site, "bob")
    with site.app_context():
        with write_transaction() as db:
            db.merge(RecommendationUser(profile_id=bob, stale=True, built_at=None))
        recommend.build_all()
    assert ("listed", bob) in said and ("built", bob) in said


def test_home_lists_someone_new_for_tonight(site):
    with site.app_context():
        assert get_db().get(RecommendationUser, uid(site, "carol")) is None
    site.carol.get("/")
    with site.app_context():
        assert get_db().get(RecommendationUser, uid(site, "carol")).stale


def test_not_for_me_leaves_the_featured_carousel(site):
    bob = uid(site, "bob")
    with site.app_context():
        before = featured.for_viewer(get_db(), "movies", bob, limit=20)
    assert site.films["Heat"] in before
    rate(site, site.bob, "video", site.films["Heat"], "down")
    rate(site, site.bob, "series", site.wire, "down")
    with site.app_context():
        db = get_db()
        assert site.films["Heat"] not in featured.for_viewer(db, "movies", bob, limit=20)
        assert site.wire not in featured.for_viewer(db, "series", bob, limit=20)
        assert site.films["Heat"] in featured.for_viewer(db, "movies", uid(site, "carol"), limit=20)  # only theirs


# The carousels


def _headline(app, titles):
    """Give these films what a header needs: a description and a still."""
    from pathlib import Path

    from sanjuro.library.thumbs import thumb_path

    data_dir = Path(app.config["DATA_DIR"])
    with app.app_context(), write_transaction() as db:
        for title in titles:
            video = db.get(Video, app.films[title])
            video.description = f"{title}, described."
            path = thumb_path(data_dir, video.id)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"still")


def carousel(app, name, page="movies", limit=5):
    with app.app_context():
        return featured.for_viewer(get_db(), page, uid(app, name), limit=limit)


def test_their_recommendations_lead_the_carousel(site):
    _headline(site, ["Ikiru", "Ran", "Seven Samurai", "Yojimbo", "Alien", "Blade Runner", "Heat"])  # not Rashomon
    rate(site, site.bob, "video", site.films["Ikiru"], "love")
    build(site)
    with site.app_context():
        for_you = [i for kind, i in recommend.for_you(get_db(), uid(site, "bob")) if kind == "video"]
    assert site.films["Rashomon"] in for_you
    able = [i for i in for_you if i != site.films["Rashomon"]]  # no still: it can't make a header

    shown = carousel(site, "bob")
    assert shown[: len(able)] == able and site.films["Rashomon"] not in shown[: len(able)]
    assert len(shown) == 5 and len(set(shown)) == 5  # the rest from the day's picks, nothing twice
    # Carol has nothing rated or finished: the plugin offers nothing, and she gets the day's picks.
    plain = carousel(site, "carol")
    assert plain[:3] != able

    # Started or turned down since the build: left out, and the pool fills in.
    site.bob.post(f"/watch/{ref(site, 'video', able[0])}/progress", data={"position": "60"})
    rate(site, site.bob, "video", able[1], "down")
    shown = carousel(site, "bob")
    assert able[0] not in shown and able[1] not in shown and shown[0] == able[2]


def test_a_movie_carousel_takes_only_movies(site):
    _headline(site, ["Alien", "Blade Runner", "Heat"])
    carol = uid(site, "carol")
    with site.app_context(), write_transaction() as db:
        db.add(WatchProgress(profile_id=carol, video_id=site.films["Heat"], position_s=600, completed=True, updated_at=utcnow()))
        ratings.mark_stale(db, carol)
    build(site)
    with site.app_context():
        offered = recommend.for_you(get_db(), carol)
    assert ("series", site.wire) in offered  # The Wire is offered to the Series carousel, never to Movies
    with site.app_context(), write_transaction() as db:
        db.get(Series, site.wire).description = "Baltimore."
    assert carousel(site, "carol", "series")[0] == site.wire
    movies = carousel(site, "carol")
    assert site.films["Heat"] not in movies  # finished
    assert all(db_kind == "movie" for db_kind in _kinds(site, movies))


def _kinds(app, video_ids):
    with app.app_context():
        return [get_db().get(Video, i).kind for i in video_ids]


def test_featured_items_can_be_turned_off(site):
    _headline(site, ["Ikiru", "Ran", "Seven Samurai", "Yojimbo", "Alien", "Blade Runner", "Heat"])
    rate(site, site.bob, "video", site.films["Ikiru"], "love")
    build(site)
    plain = carousel(site, "carol")
    assert carousel(site, "bob") != plain

    alice = new_client(site, "alice")
    page = alice.get("/plugins/ratings/settings").data.decode()
    assert "Featured items" in page and 'name="featured" value="1" checked' in page
    assert re.search(r'href="/plugins/ratings/settings"[^>]*aria-current="page"', page)  # its own sidebar item
    assert "Recommendations are built at night" in page  # its status, as on Manage
    assert 'href="/plugins/ratings/settings"' in alice.get("/admin/plugins").data.decode()  # the gear
    assert site.bob.get("/plugins/ratings/settings").status_code in (403, 404)

    response = alice.post("/plugins/ratings/settings", data={})
    assert response.status_code == 302
    assert 'name="featured" value="1" checked' not in alice.get("/plugins/ratings/settings").data.decode()
    assert carousel(site, "bob") == plain  # the day's picks, as everyone's
    assert recommended(site, "bob")[0]  # Home's rows are as they were
    assert "For you" in site.bob.get("/").data.decode()

    alice.post("/plugins/ratings/settings", data={"featured": "1"})
    assert carousel(site, "bob") != plain


def test_the_carousel_reads_the_same_however_many_recommendations(site):
    from tests.test_library_web import statements

    _headline(site, ["Ikiru", "Ran", "Seven Samurai", "Yojimbo", "Alien", "Blade Runner", "Heat"])
    bob = uid(site, "bob")
    started = utcnow()
    with site.app_context():
        recommend.store(bob, {"for_you": [("video", site.films["Ran"])], "because": []}, started)
    statements(site, site.bob, "/movies")  # warm
    before = statements(site, site.bob, "/movies")
    with site.app_context():
        recommend.store(bob, {"for_you": [("video", site.films[t]) for t in ("Ran", "Alien", "Heat", "Ikiru", "Yojimbo")]
                              + [("series", site.wire)], "because": []}, started)
    assert statements(site, site.bob, "/movies") == before


# Backups


def test_ratings_travel_in_backups(site, server, tmp_path):
    rate(site, site.bob, "video", site.films["Ikiru"], "love")
    rate(site, site.bob, "video", site.episodes[0], "down")
    path = make_backup(site, tmp_path)
    with zipfile.ZipFile(path) as zf:
        people = {p["email"].partition("@")[0]: p for p in json.loads(zf.read("plugins/ratings/ratings.json"))}
        assert "ratings" not in zf.read("watch_history.json").decode()  # the plugin's part now
    assert people["bob"]["profile"] == "bob" and people["bob"]["first"] is True
    assert sorted(people["bob"]["ratings"], key=str) == sorted([
        {"fingerprint": "Ikiru.mp4", "path": "Ikiru.mp4", "value": "love", "updated_at": people["bob"]["ratings"][0]["updated_at"]},
        {"series": "The Wire", "value": "down", "updated_at": people["bob"]["ratings"][1]["updated_at"]},
    ], key=str)  # fmt: skip

    other = server()
    signup(other.test_client(), "alice")
    with other.app_context(), write_transaction() as db:
        _stock(db, other)

    done = restore(other, path)
    assert {t: c for _k, c, t in done["plugin:ratings"]["chips"]} == {"ratings": 2}
    with other.app_context():
        db = get_db()
        bob = db.scalar(select(Profile.id).join(User, User.id == Profile.account_id).where(User.email == "bob@example.com"))
        assert ratings.get(db, bob, "video", other.films["Ikiru"]) == LOVE
        wire = db.scalar(select(Series.id).where(Series.title == "The Wire"))  # series get new ids
        assert ratings.get(db, bob, "series", wire) == NOT_FOR_ME
        assert db.get(RecommendationUser, bob).stale
    again = {t: c for _k, c, t in restore(other, path)["plugin:ratings"]["chips"]}
    assert again["ratings"] == 2


def test_featured_items_travel_in_backups(site, server, tmp_path):
    from sanjuro.plugin_api import context

    from tests.test_backup import edit_backup

    new_client(site, "alice").post("/plugins/ratings/settings", data={})  # off
    path = make_backup(site, tmp_path)
    with zipfile.ZipFile(path) as zf:
        assert json.loads(zf.read("plugins/ratings/settings.json")) == {"featured": False}

    def featured_setting(app):
        with app.app_context():
            return context("ratings").settings.get(get_db(), "featured")

    other = server()
    signup(other.test_client(), "alice")
    restore(other, path)
    assert featured_setting(other) == "0"

    # One made before it had settings: on.
    older = edit_backup(path, tmp_path / "older.zip", lambda name, data: None if name == "plugins/ratings/settings.json" else data)
    third = server()
    signup(third.test_client(), "alice")
    restore(third, older)
    assert featured_setting(third) != "0"


# Reads


def test_queries_seek(site):
    with site.app_context():
        db = get_db()
        for sql, params in (
            ("SELECT video_id, value FROM video_ratings WHERE profile_id = 1 AND video_id IN (1, 2)", {}),
            ("SELECT series_id, value FROM series_ratings WHERE profile_id = 1 AND series_id IN (1, 2)", {}),
            ("SELECT video_id, value, updated_at FROM video_ratings WHERE profile_id = 1 ORDER BY updated_at DESC, video_id DESC LIMIT 200", {}),
            ("SELECT series_id, value, updated_at FROM series_ratings WHERE profile_id = 1 ORDER BY updated_at DESC, series_id DESC LIMIT 200", {}),
            ("SELECT video_id FROM watch_progress WHERE profile_id = 1 AND completed = 1 ORDER BY updated_at DESC, video_id DESC LIMIT 200", {}),
            ("SELECT profile_id FROM recommendation_users WHERE stale = 1 AND profile_id > 0 ORDER BY profile_id LIMIT 200", {}),
            ("SELECT profile_id, built_at FROM recommendation_users WHERE built_at < '2026-01-01' ORDER BY built_at, profile_id LIMIT 200", {}),
            ("SELECT video_id, series_id FROM recommendations WHERE profile_id = 1 AND row = 0 ORDER BY rank", {}),
            ("SELECT row, video_id, series_id FROM recommendations WHERE profile_id = 1 AND row > 0 ORDER BY row, rank", {}),
            # Its part of a backup: a keyset over each rating table's primary key.
            ("SELECT * FROM video_ratings WHERE (profile_id, video_id) > (1, 2) ORDER BY profile_id, video_id LIMIT 1000", {}),
            ("SELECT * FROM series_ratings WHERE (profile_id, series_id) > (1, 2) ORDER BY profile_id, series_id LIMIT 1000", {}),
            ("SELECT * FROM recommendation_rows WHERE profile_id = 1 ORDER BY row", {}),
            ("SELECT id FROM videos WHERE series_id = 1 AND visible = 1 ORDER BY season_no, episode_no, id LIMIT 3", {}),
            (
                "SELECT video_id FROM video_values WHERE value_id = 1 AND visible = 1 "
                "ORDER BY year_missing, year_desc, sort_title, video_id LIMIT 60",
                {},
            ),
            ("SELECT series_id FROM series_resume_points WHERE profile_id = 1 AND series_id IN (1, 2)", {}),
            # What can make a header, of an offer (`featured.can_feature`).
            ("SELECT video_id FROM video_values WHERE video_id IN (1, 2, 3) AND value_id = 1 AND visible = 1", {}),
            (
                "SELECT id, description, art_still, EXISTS (SELECT review_items.group_id FROM review_items "
                "WHERE review_items.video_id = videos.id) AS needs_review FROM videos WHERE id IN (1, 2, 3)",
                {},
            ),
            ("SELECT id, description, visible_episodes FROM series WHERE id IN (1, 2) AND listed = 1", {}),
        ):
            steps = plan(db, sql, params)
            assert not [s for s in steps if s.startswith("SCAN") or "TEMP B-TREE" in s], (sql, steps)


# The plugin


def test_its_row_follows_my_list_until_home_is_arranged(site):
    from sanjuro.library import pages

    with site.app_context():
        assert pages.builtins("home") == ("continue", "watch_later", "for_you", "because", "movies", "series", "videos")
        assert [r.builtin for r in pages.rows_of(get_db(), "home")][:4] == ["continue", "watch_later", "for_you", "because"]
    alice = new_client(site, "alice")
    page = alice.get("/arrange/home").data.decode()
    assert "For you" in page and "Picked for each person from what they rate and watch, overnight" in page


def test_off_it_leaves_every_page(site):
    ikiru = site.films["Ikiru"]
    rate(site, site.bob, "video", site.films["Heat"], "down")
    rate(site, site.bob, "video", ikiru, "love")
    build(site)
    assert "For you" in site.bob.get("/").data.decode()
    with site.app_context():
        lifecycle.disable("ratings")
    assert "For you" not in site.bob.get("/").data.decode()
    page = site.bob.get(f"/watch/{ref(site, 'video', ikiru)}").data.decode()
    assert "data-rating" not in page and "rating.js" not in page
    assert "data-rating" not in site.bob.get(f"/series/{ref(site, 'series', site.wire)}").data.decode()
    assert site.bob.post("/plugins/ratings/rate", data={"video_id": ref(site, "video", ikiru), "value": "up"}).status_code == 404
    token = site.test_client().post("/api/v1/session", json={"identifier": "bob@example.com", "password": PASSWORD}).json["token"]
    headers = {"Authorization": f"Bearer {token}"}
    assert site.test_client().post("/api/v1/rating", json={"video": ref(site, "video", ikiru), "value": "up"}, headers=headers).status_code == 404
    assert site.test_client().get(f"/api/v1/videos/{ref(site, 'video', ikiru)}", headers=headers).json["plugins"] == {}
    with site.app_context():
        assert site.films["Heat"] in featured.for_viewer(get_db(), "movies", uid(site, "bob"), limit=20)  # Not for me is its


def test_the_nightly_build_hands_over_to_its_service(site):
    rate(site, site.bob, "video", site.films["Ikiru"], "love")
    with site.app_context():
        assert worker.step(site) == worker.IDLE_S and recommended(site, "bob")[0] == []  # nothing asked for yet
        featured.build(site, _claim(), featured.today())
        worker.step(site)
    assert set(recommended(site, "bob")[0][:4]) == {"Ran", "Seven Samurai", "Rashomon", "Yojimbo"}
    page = new_client(site, "alice").get("/admin/plugins").data.decode()
    assert "Recommendations last built" in page and "for 1 person" in page


def _claim():
    from sanjuro import runs

    return runs.claim("featured", "Featured picks are being built.", {"day": featured.today(), "counts": {}})


def test_flask_plugins_run_takes_its_turn(site):
    rate(site, site.bob, "video", site.films["Ikiru"], "love")
    runner = site.test_cli_runner()
    result = runner.invoke(args=["plugins", "run", "ratings"])
    assert result.exit_code == 0 and "recommendations: done" in result.output
    assert recommended(site, "bob")[0] == []  # nothing asked for it yet
    assert runner.invoke(args=["featured", "refresh"]).exit_code == 0
    assert runner.invoke(args=["plugins", "run", "ratings"]).exit_code == 0
    assert recommended(site, "bob")[0]
    assert "ratings" not in [c for c in site.cli.list_commands(None)]  # plugins add no commands


def test_the_certificate_plays_no_part(site):
    with site.app_context():
        db = get_db()
        weights = recommend.weights_by_field(db)
        by_key = {f.key: f.id for f in meta.all_fields(db)}
        assert by_key["rated"] not in weights
        assert weights[by_key["writer"]] == 1.2 and weights[by_key["country"]] == 0.4


def test_a_failed_list_is_tried_again():
    assert (QUEUE.attempts, QUEUE.backoff_s, QUEUE.retry_failed_days) == (3, (3600, 86400), 14)
