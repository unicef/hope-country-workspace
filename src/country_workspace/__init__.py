from importlib.metadata import PackageNotFoundError, version

try:
    # Single source of truth: the version derived from git tags by hatch-vcs at build/install time.
    VERSION = __version__ = version("hope-country-workspace")
except PackageNotFoundError:  # pragma: no cover
    VERSION = __version__ = "0.0.0"
