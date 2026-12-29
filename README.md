# Ratings & recommendations for Sanjuro

Each person rates movies, series and other videos **Not for me**, **Like** or **Love**, and gets suggestions of their own:

- **For you** and **Because you liked** rows on **Home**, built every night from what they rate and finish.
- Their own picks first in the **Movies** and **Series** carousels, and nothing there that's **Not for me**.
- **More like this** under a movie's or a series' details: the titles that share the most people with it.

Ratings are private to each profile, and rating an episode rates its series. Everything is worked out on your server, from its
own library: it doesn't go online.

## Installing it

In Sanjuro, an admin installs it from **Library → Plugins → Browse**. The first suggestions are there after the next night, for
anyone who has rated or finished something.

## In the API

Sanjuro's API is described in its `docs/api.md`. While this plugin is on, it adds:

- **`plugins.ratings.rating`** in `GET /api/v1/videos/<id>` and `GET /api/v1/series/<id>`: this person's rating,
  `{"value": "down" | "up" | "love" | null, "of": "video" | "series", "title"}`. An episode is never rated itself: `of` is
  `series` and `title` the series'. `rating` is `null` for a hidden video.
- **`POST /api/v1/rating`** with `{"video": id}` or `{"series": id}`, and `"value"`: `"down"` (Not for me), `"up"` (Like),
  `"love"` (Love), or `null` to clear it. Returns `{"value", "of", "title"}`.
- **Rows** in `GET /api/v1/home`: kind `for_you`, and up to two of kind `because`, each like its `anchor`.
- **A shelf** on a movie's, another video's or a series' page: `more_like_this`, the titles most like it, best first. It's there
  with three or more.

## What's here

| Path | What it is |
|---|---|
| `sanjuro_ratings/__init__.py` | Its manifest (`PLUGIN`): everything it does and uses. |
| `sanjuro_ratings/ratings.py` | A person's ratings: reading, setting and clearing them. |
| `sanjuro_ratings/recommend.py`, `worker.py`, `signals.py` | Building each person's rows at night, and what asks for it. |
| `sanjuro_ratings/similar.py`, `similar_jobs.py` | Each title's **More like this** list, and the queue that builds them. |
| `sanjuro_ratings/web.py` | The buttons, the rows, its settings, and `POST /api/v1/rating`. |
| `sanjuro_ratings/backup.py` | Its part of a backup. |
| `tests/` | Its tests, which run on Sanjuro's own test server. |

## Working on it

With a checkout of Sanjuro beside this one:

```
cd path/to/sanjuro
SANJURO_PLUGIN_PATH=path/to/plugin-ratings bin/dev run
bin/dev test-plugin path/to/plugin-ratings
```

`bin/dev flask featured refresh` and then `bin/dev flask plugins run ratings`, with the same `SANJURO_PLUGIN_PATH`, build the
rows without waiting for the night.

## Releasing

1. Change `VERSION` in `sanjuro_ratings/__init__.py`, and commit.
2. Tag the commit `v` and the version (`v1.0.1`), and push the tag.

The release's notes are the titles of the pull requests since the one before that changed the plugin itself. People read
them when they're offered the update, so write those titles for them.

The **Release** workflow makes `ratings-<version>.zip` and publishes the release with it attached. Sanjuro's list of plugins
has it within about an hour.

## Licence

Apache License 2.0: see `LICENSE`.
