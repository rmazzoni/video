"""Window-title version, read from the app config directory."""

import os
import re

VERSION_FILENAME = "version.yaml"
APP_TITLE = "AI Cinematic Video and Cloned Audio Pipeline"
UNKNOWN_VERSION = "unknown"

# Read the raw token so a hand-edited 1.10 is not shortened by the YAML float parser.
_VERSION_LINE = re.compile(
    r"""(?m)^\s*version\s*:\s*(?:"([^"]*)"|'([^']*)'|([^\s#]+))"""
)


def load_app_version(config_dir: str) -> str:
    """Return the version string from config/version.yaml, or 'unknown'."""
    path = os.path.join(config_dir, VERSION_FILENAME)
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            text = handle.read()
    except OSError:
        return UNKNOWN_VERSION
    match = _VERSION_LINE.search(text)
    if not match:
        return UNKNOWN_VERSION
    value = next(group for group in match.groups() if group is not None).strip()
    return value or UNKNOWN_VERSION


def format_window_title(version: str) -> str:
    return f"{APP_TITLE} - version {version}"
