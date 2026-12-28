"""Sanjuro's own test server and helpers, from its checkout (`bin/dev test-plugin` there puts them within reach)."""

import pytest

from tests.conftest import *  # noqa: F403


@pytest.fixture
def server(make_app):
    """A new test server, with the plugin installed."""
    from sanjuro.plugin_host import lifecycle

    def make(**config):
        app = make_app(**config)
        with app.app_context():
            lifecycle.install("ratings")
        return app

    return make
