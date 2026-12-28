"""More like this: each title's list of the titles most like it, built by a queue, shown on its page and read by
Because you liked (Sanjuro’s docs/plans/2026-12-15-01-24-19-more-like-this.md)."""

import pytest
from sqlalchemy import select, text

from sanjuro import public_ids
from sanjuro.db import get_db, write_transaction
from sanjuro.library import meta
from sanjuro.models import Field, Video
from sanjuro.queues import registry, walks

from sanjuro_ratings import recommend, similar, similar_jobs
from sanjuro_ratings.models import SimilarVideo
from tests.conftest import PASSWORD, grant_to_role, new_client, signup
from tests.library_helpers import add_video
from tests.queue_helpers import job_of, run_once
from tests.test_library_data import plan
from tests.test_library_web import statements

KEY = "ratings.similar"
KUROSAWA, KIKUSHIMA, OGUNI = "Akira Kurosawa", "Ryûzô Kikushima", "Hideo Oguni"
MIFUNE, NAKADAI, SHIMURA = "Toshirô Mifune", "Tatsuya Nakadai", "Takashi Shimura"
# Yojimbo's and High and Low's casts came from a long import, Sanjuro's from a lookup (three names). High and Low
# shares more names with Yojimbo, one by one (four of its actors), so adding up what's shared puts it first; Sanjuro
# shares its writers and two of its three actors, so what it is, measured against all it has, puts it first.
YOJIMBO_CAST = [MIFUNE, NAKADAI, SHIMURA, "Eijirô Tôno", "Seizaburô Kawazu", "Isuzu Yamada", "Hiroshi Tachikawa",
                "Kyû Sazanka", "Daisuke Katô", "Ikio Sawamura", "Atsushi Watanabe", "Susumu Fujita"]  # fmt: skip


def _stock(db):
    films = {}

    def film(title, year, *, writers=(), cast=(), director=(KUROSAWA,), genre=("Drama",), country=("Japan",)):
        values = {"director": list(director), "writer": list(writers), "cast": list(cast), "genre": list(genre), "country": list(country)}
        films[title] = add_video(db, f"{title}.mp4", title, year=year, values={k: v for k, v in values.items() if v})

    film("Yojimbo", 1961, writers=(KUROSAWA, KIKUSHIMA), cast=YOJIMBO_CAST)
    film("Sanjuro", 1962, writers=(KUROSAWA, KIKUSHIMA, OGUNI), cast=(MIFUNE, NAKADAI, "Yûzô Kayama"))
    film("High and Low", 1963, writers=(KUROSAWA, OGUNI, "Eijirô Hisaita"), genre=("Crime",),
         cast=YOJIMBO_CAST[:4] + ["Kyôko Kagawa", "Tatsuya Mihashi", "Isao Kimura", "Kenjirô Ishiyama", "Takeshi Katô",
                                  "Yutaka Sada", "Kazuo Katô", "Yoshio Tsuchiya"])  # fmt: skip
    film("Throne of Blood", 1957, writers=(KUROSAWA, OGUNI, KIKUSHIMA, "Shinobu Hashimoto"), cast=(MIFUNE, "Isuzu Yamada", "Minoru Chiaki"))
    film("Red Beard", 1965, writers=(KUROSAWA, OGUNI, KIKUSHIMA), cast=(MIFUNE, "Yûzô Kayama"))
    film("Ran", 1985, writers=(KUROSAWA, OGUNI), cast=(NAKADAI,))
    film("Alien", 1979, director=("Ridley Scott",), cast=("Sigourney Weaver",), genre=("Horror",), country=("United States",))
    film("Blade Runner", 1982, director=("Ridley Scott",), cast=("Harrison Ford",), genre=("Science Fiction",), country=("United States",))
    episodes = [
        add_video(db, f"Samurai/{n}.mp4", f"Samurai {n}", year=1965, kind="episode", series="Samurai Tales", season=1, episode=n,
                  values={"director": [KUROSAWA], "writer": [KIKUSHIMA], "cast": [MIFUNE], "genre": ["Drama"], "country": ["Japan"]})
        for n in (1, 2, 3, 4)
    ]  # fmt: skip
    db.flush()
    return {title: video.id for title, video in films.items()}, db.get(Video, episodes[0].id).series_id


@pytest.fixture
def site(server):
    app = server()
    signup(app.test_client(), "alice")  # admin
    signup(app.test_client(), "bob")
    grant_to_role(app, "user", "video.view")
    app.bob = new_client(app, "bob")
    with app.app_context(), write_transaction() as db:
        app.films, app.samurai = _stock(db)
    return app


def api(app):
    """A client of the API, signed in as Bob, and its headers."""
    token = app.test_client().post("/api/v1/session", json={"identifier": "bob@example.com", "password": PASSWORD}).json["token"]
    return app.test_client(), {"Authorization": f"Bearer {token}"}


def work_of(app, title):
    with app.app_context():
        return get_db().get(Video, app.films[title]).id


def build_all(app):
    """The walks queue every title; each job builds one list. `{(kind, id): outcome}`."""
    with app.app_context():
        walks.turn(registry.get(KEY), None)
        done = {}
        while (found := run_once(KEY)) is not None:
            job, outcome = found
            done[(job.kind, job.subject)] = outcome.outcome
        return done


def titles(app, items):
    names = {number: title for title, number in app.films.items()}
    return [names.get(i, f"series {i}") if kind == "video" else ("Samurai Tales" if i == app.samurai else i) for kind, i in items]


def listed(app, kind, anchor_id):
    with app.app_context():
        return titles(app, [item for item, _shared in similar.list_of(get_db(), kind, anchor_id)])


def ref(app, kind, number):
    with app.app_context():
        return public_ids.encode(kind, number)


def test_yojimbo_finds_sanjuro_first(site):
    done = build_all(site)
    # Every movie's record and the series; an episode's record has no list of its own.
    assert done[("video", work_of(site, "Yojimbo"))] == "built" and done[("series", site.samurai)] == "built"
    assert len(done) == len(site.films) + 1
    yojimbo = listed(site, "video", work_of(site, "Yojimbo"))
    # A short cast isn't penalised: Sanjuro shares the writers, and three names of three.
    assert yojimbo[0] == "Sanjuro" and "Yojimbo" not in yojimbo
    assert yojimbo.index("Sanjuro") < yojimbo.index("High and Low")
    assert "Alien" not in yojimbo and "Blade Runner" not in yojimbo
    assert "Yojimbo" in listed(site, "video", work_of(site, "Sanjuro"))
    # The series is one title, never its episodes, and it finds Kurosawa's films.
    with site.app_context():
        listed_videos = get_db().scalars(select(SimilarVideo.video_id).where(SimilarVideo.video_id.is_not(None))).all()
        kinds = set(get_db().scalars(select(Video.kind).where(Video.id.in_(listed_videos))))
        assert kinds == {"movie"}
        assert "Samurai Tales" in listed(site, "video", work_of(site, "Red Beard"))
        samurai = listed(site, "series", site.samurai)
        assert samurai and "Samurai Tales" not in samurai and "Throne of Blood" in samurai
    assert listed(site, "video", work_of(site, "Alien")) == ["Blade Runner"]


def test_a_shared_director_is_always_a_strong_match(site):
    # Ten films, each in its own decade, with only their director in common: the more there are, the less sharing
    # the director weighs, but it's still a strong match.
    with site.app_context(), write_transaction() as db:
        films = [add_video(db, f"Film {n}.mp4", f"Film {n}", year=1900 + 10 * n, values={"director": ["Prolific Director"]}) for n in range(10)]
        db.flush()
        site.films.update({video.title: video.id for video in films})
    build_all(site)
    with site.app_context():
        found = similar.list_of(get_db(), "video", get_db().get(Video, site.films["Film 0"]).id)
        assert len(found) == 9 and all(shared >= similar.STRONG for _item, shared in found)
    assert "More like this" in site.bob.get(f"/watch/{ref(site, 'video', site.films['Film 0'])}").data.decode()


def test_a_shared_director_does_not_change_the_order(site):
    with site.app_context(), write_transaction() as db:
        def film(title, n, **values):
            site.films[title] = add_video(db, f"{title}.mp4", title, year=1900 + 10 * n, values=values).id

        film("Anchor", 0, director=["Prolific Director"], cast=["Shared Actor"])
        film("Same actor", 1, cast=["Shared Actor"])
        for n in range(2, 10):
            film(f"Same director {n}", n, director=["Prolific Director"], cast=[f"Actor {n}", f"Extra {n}"])
    with site.app_context():
        found = similar.build(get_db(), "video", get_db().get(Video, site.films["Anchor"]).id)
    # The actor's film is the closest, though it's no strong match; the director's are strong, and still after it.
    (first, _score, shared), *rest = found
    assert first == ("video", site.films["Same actor"]) and shared < similar.STRONG
    assert len(rest) == 8 and all(entry[2] >= similar.STRONG for entry in rest)
    assert [entry[1] for entry in found] == sorted((entry[1] for entry in found), reverse=True)


def test_a_field_without_a_weight_plays_no_part(site):
    with site.app_context(), write_transaction() as db:
        db.add(Field(key="studio", label="Studio", multi=True, browsable=True, position=50))
        db.flush()
        for n in range(4):
            site.films[f"Studio {n}"] = add_video(db, f"Studio {n}.mp4", f"Studio {n}", year=1900 + 10 * n, values={"studio": ["Toho"]}).id
    with site.app_context():
        db = get_db()
        fields = meta.fields_by_key(db, [*recommend.FIELD_WEIGHTS, "studio"])
        assert "studio" in fields and fields["studio"].id not in recommend.weights_by_field(db)
        assert similar.build(db, "video", db.get(Video, site.films["Studio 0"]).id) == []


def test_a_related_title_already_waiting_keeps_its_place(site):
    build_all(site)
    ran = work_of(site, "Ran")
    with site.app_context(), write_transaction() as db:
        similar_jobs.queue_anchors(db, [("video", ran)], "new")
    with site.app_context():
        before = job_of(get_db(), KEY, ran, "video")
    with site.app_context(), write_transaction() as db:
        similar_jobs.queue_related(db, [("video", site.films["Ran"])], [])
    with site.app_context():
        after = job_of(get_db(), KEY, ran, "video")
    assert (after.reason, after.rank) == ("new", before.rank)


def test_the_shelf_needs_three_strong_matches(site):
    with site.app_context(), write_transaction() as db:
        for director, count in (("Three Others", 4), ("Two Others", 3)):
            for n in range(count):
                title = f"{director} {n}"
                site.films[title] = add_video(db, f"{title}.mp4", title, year=1900 + 10 * n, values={"director": [director]}).id
    build_all(site)
    for title, shown in (("Three Others 0", True), ("Two Others 0", False)):
        page = site.bob.get(f"/watch/{ref(site, 'video', site.films[title])}").data.decode()
        assert ("More like this" in page) is shown


def test_the_shelf_on_a_movie_and_a_series(site):
    build_all(site)
    page = site.bob.get(f"/watch/{ref(site, 'video', site.films['Yojimbo'])}").data.decode()
    assert '<h2 id="shelf-ratings-more_like_this">More like this</h2>' in page
    shelf = page.split('id="shelf-ratings-more_like_this"', 1)[1]
    assert shelf.index(">Sanjuro<") < shelf.index(">High and Low<") and ">Yojimbo<" not in shelf
    assert "js/movies.js" in page
    client, headers = api(site)
    data = client.get(f"/api/v1/videos/{ref(site, 'video', site.films['Yojimbo'])}", headers=headers).json
    (found,) = data["shelves"]
    assert (found["key"], found["title"]) == ("more_like_this", "More like this")
    assert found["entries"][0]["kind"] == "video" and found["entries"][0]["card"]["title"] == "Sanjuro"
    series = site.bob.get(f"/series/{ref(site, 'series', site.samurai)}").data.decode()
    assert "More like this" in series and ">Throne of Blood<" in series
    assert client.get(f"/api/v1/series/{ref(site, 'series', site.samurai)}", headers=headers).json["shelves"][0]["entries"]
    # An episode's page has none (its series' page does), and nor has a title with fewer than three strong matches.
    with site.app_context():
        first = get_db().scalar(select(Video.id).where(Video.series_id == site.samurai).order_by(Video.episode_no).limit(1))
    assert "More like this" not in site.bob.get(f"/watch/{ref(site, 'video', first)}").data.decode()
    alien = site.bob.get(f"/watch/{ref(site, 'video', site.films['Alien'])}")
    assert "More like this" not in alien.data.decode()
    assert client.get(f"/api/v1/videos/{ref(site, 'video', site.films['Alien'])}", headers=headers).json["shelves"] == []


def test_not_for_me_and_hidden_titles_leave_the_shelf(site):
    build_all(site)
    yojimbo = f"/watch/{ref(site, 'video', site.films['Yojimbo'])}"
    response = site.bob.post("/plugins/ratings/rate", data={"video_id": ref(site, "video", site.films["Sanjuro"]), "value": "down"}, headers={"X-Fragment": "1"})
    assert response.status_code == 200
    shelf = site.bob.get(yojimbo).data.decode().split('id="shelf-ratings-more_like_this"', 1)[1]
    assert ">Sanjuro<" not in shelf and ">High and Low<" in shelf
    with site.app_context(), write_transaction() as db:
        for title in ("High and Low", "Throne of Blood", "Red Beard"):
            db.get(Video, site.films[title]).visible = False
    # Fewer than three strong matches left for Bob: no shelf at all.
    assert "More like this" not in site.bob.get(yojimbo).data.decode()


def test_a_series_with_no_visible_episode_leaves_the_shelf(site):
    build_all(site)
    red_beard = work_of(site, "Red Beard")
    with site.app_context():
        assert ("series", site.samurai) in similar.shelf_items(get_db(), "video", red_beard, None)
    with site.app_context(), write_transaction() as db:
        for video in db.scalars(select(Video).where(Video.series_id == site.samurai)):
            video.visible = False
    # Still listed, but its card has nothing to show: it doesn't count toward the shelf.
    with site.app_context():
        assert ("series", site.samurai) not in similar.shelf_items(get_db(), "video", red_beard, None)


def test_because_you_liked_reads_the_lists(site, monkeypatch):
    monkeypatch.setattr(recommend, "SHOWN", 0)  # a tiny library: let Because rows share titles with For you
    rate = lambda title, value: site.bob.post(  # noqa: E731
        "/plugins/ratings/rate", data={"video_id": ref(site, "video", site.films[title]), "value": value}, headers={"X-Fragment": "1"}
    )
    rate("Yojimbo", "love")
    rate("Red Beard", "down")
    site.bob.post(f"/watch/{ref(site, 'video', site.films['Throne of Blood'])}/progress", data={"position": "60"})
    with site.app_context():
        bob = get_db().scalar(text("SELECT id FROM profiles WHERE name = 'bob'"))
        # No list built yet: no row.
        assert recommend.build_for(get_db(), bob)["because"] == []
    build_all(site)
    with site.app_context():
        because = recommend.build_for(get_db(), bob)["because"]
    (anchor, items), = because
    assert anchor == ("video", site.films["Yojimbo"])
    named = titles(site, items)
    # Yojimbo's list in its order, less what Bob rated (Red Beard) or started (Throne of Blood).
    assert named[0] == "Sanjuro" and "Red Beard" not in named and "Throne of Blood" not in named
    assert named == [t for t in listed(site, "video", work_of(site, "Yojimbo")) if t not in ("Red Beard", "Throne of Blood")][: recommend.BECAUSE]


def test_new_and_changed_titles_are_queued(site):
    build_all(site)
    with site.app_context():
        assert run_once(KEY) is None
    with site.app_context(), write_transaction() as db:
        kagemusha = add_video(db, "Kagemusha.mp4", "Kagemusha", year=1980, values={"director": [KUROSAWA], "cast": [NAKADAI]})
        db.flush()
        from sanjuro.plugin_host import emit

        emit(db, "videos.added", video_ids=[kagemusha.id])
        kagemusha_work = kagemusha.id
    with site.app_context():
        assert run_once(KEY)[0].subject == kagemusha_work
        # Then the titles on its list, once each, so theirs name it too.
        related = []
        while (found := run_once(KEY)) is not None:
            related.append((found[0].kind, found[0].subject, found[0].reason))
    assert "Ran" in listed(site, "video", kagemusha_work)
    assert ("video", work_of(site, "Ran"), "related") in related
    assert len(related) == len(set(related)) and ("video", kagemusha_work) not in {r[:2] for r in related}
    site.films["Kagemusha"] = kagemusha.id
    assert "Kagemusha" in listed(site, "video", work_of(site, "Ran"))
    # A changed title is built again, and so are the titles on its list.
    alice = new_client(site, "alice")
    sanjuro = ref(site, "video", site.films["Sanjuro"])
    form = alice.get(f"/manage/videos/{sanjuro}").data.decode()
    assert "Sanjuro" in form
    with site.app_context(), write_transaction() as db:
        from sanjuro.plugin_host import changing

        video = db.get(Video, site.films["Sanjuro"])
        with changing(db, [video]):
            meta.apply_changes(db, video, {"genre": ["Drama", "Action"]})
    with site.app_context():
        queued = set()
        while (found := run_once(KEY)) is not None:
            queued.add((found[0].kind, found[0].subject))
    assert ("video", work_of(site, "Sanjuro")) in queued and ("video", work_of(site, "Yojimbo")) in queued


def test_a_title_whose_details_come_later_reaches_the_others_lists(site):
    from sanjuro.plugin_host import changing, emit

    build_all(site)
    with site.app_context(), write_transaction() as db:
        video = add_video(db, "kagemusha.mp4", "Kagemusha")
        db.flush()
        site.films["Kagemusha"] = video.id
        emit(db, "videos.added", video_ids=[video.id])
    build_all(site)
    assert listed(site, "video", work_of(site, "Kagemusha")) == []
    # A lookup fills in its director: its list was empty, so only its new one says whose lists it belongs on.
    with site.app_context(), write_transaction() as db:
        video = db.get(Video, site.films["Kagemusha"])
        with changing(db, [video]):
            meta.apply_changes(db, video, {"director": [KUROSAWA]})
    build_all(site)
    assert "Kagemusha" in listed(site, "video", work_of(site, "Ran"))


def test_build_every_list_again(site):
    build_all(site)
    alice = new_client(site, "alice")
    assert "Build every list again" in alice.get("/plugins/ratings/settings").data.decode()
    alice.post("/plugins/ratings/settings", data={"featured": "1", "rebuild": "1"})
    assert len(build_all(site)) == len(site.films) + 1
    assert site.bob.get("/plugins/ratings/settings").status_code in (403, 404)


def test_pages_read_the_shelf_in_bulk(site):
    with site.app_context(), write_transaction() as db:
        # A second series, so each kind of card is on a shelf already.
        add_video(db, "Other/1.mp4", "Other 1", kind="episode", series="Other Tales", season=1, episode=1,
                  values={"director": [KUROSAWA], "writer": [KIKUSHIMA], "cast": [MIFUNE]})  # fmt: skip
    build_all(site)
    urls = [f"/watch/{ref(site, 'video', site.films['Yojimbo'])}", f"/series/{ref(site, 'series', site.samurai)}"]
    before = {url: statements(site, site.bob, url) for url in urls}
    with site.app_context(), write_transaction() as db:
        for n in range(6):
            add_video(db, f"More{n}.mp4", f"More {n}", year=1960 + n,
                      values={"director": [KUROSAWA], "writer": [KIKUSHIMA], "cast": [MIFUNE], "genre": ["Drama"]})  # fmt: skip
        add_video(db, "Third/1.mp4", "Third 1", kind="episode", series="Third Tales", season=1, episode=1,
                  values={"director": [KUROSAWA], "writer": [KIKUSHIMA], "cast": [MIFUNE]})  # fmt: skip
    build_all(site)
    with site.app_context(), write_transaction() as db:
        for kind, anchor_id in (("video", work_of(site, "Yojimbo")), ("series", site.samurai)):
            similar.store(db, kind, anchor_id, similar.build(db, kind, anchor_id))
    with site.app_context():
        assert len(similar.list_of(get_db(), "video", work_of(site, "Yojimbo"))) > 8
    assert {url: statements(site, site.bob, url) for url in urls} == before


def test_reads_are_indexed(site):
    with site.app_context():
        db = get_db()
        db.execute(text("ANALYZE"))
        checks = (
            "SELECT video_id, series_id, shared FROM similar_works WHERE anchor_id = 1 ORDER BY rank",
            "SELECT video_id, series_id, shared FROM similar_series WHERE anchor_id = 1 ORDER BY rank",
            "DELETE FROM similar_works WHERE anchor_id = 1",
            "SELECT id FROM videos WHERE id IN (1, 2) AND kind IN ('movie', 'video') ORDER BY id",
            "SELECT id, key FROM fields WHERE key IN ('director', 'writer')",
            "SELECT kind, series_id, id FROM videos WHERE id IN (1, 2)",
            "SELECT id FROM series WHERE id IN (1, 2) AND listed = 1"
            " AND EXISTS (SELECT 1 FROM videos WHERE videos.series_id = series.id AND videos.visible = 1)",
        )
        for sql in checks:
            steps = plan(db, sql, {})
            assert not [s for s in steps if s.startswith("SCAN") or "TEMP B-TREE" in s], (sql, steps)


def test_a_deleted_title_takes_its_list(site):
    build_all(site)
    work_id = work_of(site, "Alien")
    with site.app_context():
        assert similar_jobs.anchors_of(get_db(), [site.films["Alien"]]) == [("video", work_id)]
        assert [item.id for item in similar_jobs.series_rows(None, get_db(), [site.samurai])] == [site.samurai]
    with site.app_context(), write_transaction() as db:
        assert similar.list_of(db, "video", work_id)
        meta.delete_video(db, db.get(Video, site.films["Alien"]))
    with site.app_context():
        assert get_db().scalar(select(SimilarVideo.rank).where(SimilarVideo.anchor_id == work_id).limit(1)) is None
    # Blade Runner's list still names it until it's built again; its page leaves it out.
    assert "More like this" not in site.bob.get(f"/watch/{ref(site, 'video', site.films['Blade Runner'])}").data.decode()
