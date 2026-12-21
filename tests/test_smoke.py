"""Smoke tests verifying the package installs and imports cleanly."""

import reccur
from reccur.api import create_app


def test_package_imports() -> None:
    assert reccur.__doc__
    assert callable(create_app)
