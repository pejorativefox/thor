"""project marker detection (headless)."""

import os
import tempfile

import thor.project as projectmode


def test_is_unsafe_root():
    home = os.path.realpath(os.path.expanduser("~"))
    assert projectmode.is_unsafe_root(home) is True
    assert projectmode.is_unsafe_root("/") is True
    assert projectmode.is_unsafe_root(os.path.dirname(home)) is True
    with tempfile.TemporaryDirectory() as tmp:
        assert projectmode.is_unsafe_root(tmp) is False
