"""Resolve GitHub release locations without trusting a mutable repository name."""
import json
import os
import re

REPOSITORY_ID = 1497990902
OWNER_ID = 18106388
ORIGINAL = "d0lb33/exchange-mail-mcp"
LOOKUP = f"https://api.github.com/repositories/{REPOSITORY_ID}"


def slug(name):
    # Build all links locally. Never use a URL supplied by release text or the cache.
    if not isinstance(name, str) or not re.fullmatch(r"d0lb33/[A-Za-z0-9_-][A-Za-z0-9_.-]{0,99}", name):
        raise ValueError("Unexpected GitHub repository name")
    return name


def identity(data):
    if (not isinstance(data, dict) or data.get("id") != REPOSITORY_ID
            or not isinstance(data.get("owner"), dict) or data["owner"].get("id") != OWNER_ID):
        raise ValueError("Unexpected GitHub repository identity")
    return slug(data.get("full_name"))


def build_repository():
    """Use the verified Actions context for generated Homebrew and release links."""
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return ORIGINAL
    return identity(dict(id=int(os.environ["GITHUB_REPOSITORY_ID"]),
                         owner=dict(id=int(os.environ["GITHUB_REPOSITORY_OWNER_ID"])),
                         full_name=os.environ["GITHUB_REPOSITORY"]))


def metadata(http, url):
    with http.get(url, timeout=(3, 5), allow_redirects=False, stream=True) as reply:
        if reply.status_code != 200:
            reply.raise_for_status()
            raise ValueError("Unexpected GitHub response")
        body = bytearray()
        for part in reply.iter_content(8192):
            body.extend(part)
            if len(body) > 65536:
                raise ValueError("Oversized GitHub response")
        return json.loads(body)


def resolve():
    # Release scripts load this module with runpy in a standard-library-only environment.
    import requests
    with requests.Session() as http:
        http.trust_env = False
        return identity(metadata(http, LOOKUP))
