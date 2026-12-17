"""Version ordering shared by packaging, CI and the Mac updater."""
import re

VERSION = re.compile(r"(0|[1-9][0-9]{0,3})\.(0|[1-9]?[0-9])\.(0|[1-9]?[0-9])(?:b([1-9][0-9]{0,2}))?")


def order(version):
    match = VERSION.fullmatch(version)
    if not match or int(match[4] or 0) > 255:
        raise ValueError("Expected X.Y.Z or X.Y.ZbN (beta number 1–255)")
    major, minor, patch, beta = match.groups()
    return int(major), int(minor), int(patch), beta is None, int(beta or 0)


def channel(version):
    return "stable" if order(version)[3] else "beta"
