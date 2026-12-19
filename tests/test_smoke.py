"""Smoke tests verifying the package installs and imports cleanly."""

import reccur


def test_package_imports() -> None:
    assert hasattr(reccur, "main")
