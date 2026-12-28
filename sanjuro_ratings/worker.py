"""Building recommendations: a service in the server (started when `NIGHTLY` is on). The nightly featured build
says when its pools are stored (`featured.built`, `signals`): the next turn builds for everyone who needs it
(`recommend.build_all`) and notes what it did for Plugins › Manage. Otherwise it waits.

Under `bin/dev`, `flask featured refresh` then `flask plugins run ratings` builds them.
"""

from sanjuro.plugin_api import Service
from sanjuro.plugin_api.models import utcnow
from . import ctx, recommend

NAME = "recommendations"
IDLE_S = 600
START_DELAY_S = 120


def build():
    """Build for everyone who needs it, and remember when and how many. Returns `{"people", "rows"}`."""
    built = recommend.build_all()
    with ctx().write() as db:
        ctx().settings.set(db, "due", "0")
        ctx().settings.set(db, "built", f"{utcnow().isoformat(timespec='seconds')} {built['people']} {built['rows']}")
    ctx().log.info("Built recommendations: %d people, %d rows", built["people"], built["rows"])
    return built


def step(_app):
    with ctx().read() as db:
        due = ctx().settings.get(db, "due") == "1"
    if due:
        build()
    return IDLE_S


SERVICE = Service(NAME, step, start_delay_s=START_DELAY_S, error_wait_s=300)


def last_built(db):
    """`(when, people, rows)` of the last build, or None."""
    found = (ctx().settings.get(db, "built") or "").split()
    if len(found) != 3 or not found[1].isdigit() or not found[2].isdigit():
        return None
    return found[0], int(found[1]), int(found[2])
