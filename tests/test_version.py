import importlib.metadata

import use_cache


def test_version_matches_installed_metadata():
    assert use_cache.__version__ == importlib.metadata.version("use-cache")
