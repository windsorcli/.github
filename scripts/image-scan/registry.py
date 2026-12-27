"""Image references, registry tag lists, and the choice of newer tags."""

import json
import re
import urllib.error
import urllib.parse
import urllib.request

VERSION = re.compile(r"^(\D*?)(\d+(?:\.\d+)+)(\D.*)?$")


def split_repository(repository):
    """Split an image repository into the registry host and the path in it."""
    first, _, rest = repository.partition("/")
    if rest and ("." in first or ":" in first or first == "localhost"):
        host, path = first, rest
    else:
        host, path = "docker.io", repository
    if host in ("docker.io", "index.docker.io"):
        host = "registry-1.docker.io"
        if "/" not in path:
            path = f"library/{path}"
    return host, path


def parse_version(tag):
    """Return (prefix, numbers, suffix shape), or None for a tag with no version."""
    match = VERSION.match(tag)
    if not match:
        return None
    prefix, core, suffix = match.groups()
    numbers = tuple(int(part) for part in core.split("."))
    return prefix, numbers, re.sub(r"\d+", "0", suffix or "")


def newer_tags(current, tags):
    """Return the newest patch tag of the same minor and the newest tag.

    Only a tag with the same prefix, number of version parts, and suffix
    form as the current tag is comparable. Return an empty list when no
    comparable tag is newer.
    """
    version = parse_version(current)
    if not version:
        return []
    prefix, numbers, suffix = version
    candidates = []
    for tag in tags:
        other = parse_version(tag)
        if not other or other[0] != prefix or other[2] != suffix or len(other[1]) != len(numbers):
            continue
        # A date tag such as 2025.1.1 must not rank above a 1.x release.
        if other[1][0] >= 1000 > numbers[0]:
            continue
        if other[1] > numbers:
            candidates.append((other[1], tag))
    if not candidates:
        return []
    picked = []
    same_minor = [c for c in candidates if len(numbers) > 2 and c[0][:2] == numbers[:2]]
    if same_minor:
        picked.append(max(same_minor)[1])
    newest = max(candidates)[1]
    if newest not in picked:
        picked.append(newest)
    return picked


def _get(url, token=None):
    request = urllib.request.Request(url, headers={"User-Agent": "image-scan"})
    if token:
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    return urllib.request.urlopen(request, timeout=60)


def _token(challenge):
    parameters = dict(re.findall(r'(\w+)="([^"]*)"', challenge))
    realm = parameters.pop("realm", "")
    if not realm.startswith("https://"):
        raise ValueError("the registry gave no https token realm")
    parameters.pop("error", None)
    with _get(f"{realm}?{urllib.parse.urlencode(parameters)}") as response:
        body = json.load(response)
    return body.get("token") or body.get("access_token")


def list_tags(repository):
    """Return all tags of a repository, with an anonymous token when asked."""
    host, path = split_repository(repository)
    url = f"https://{host}/v2/{path}/tags/list?n=1000"
    token = None
    tags = []
    for _ in range(100):
        try:
            response = _get(url, token)
        except urllib.error.HTTPError as error:
            if error.code != 401 or token:
                raise
            token = _token(error.headers.get("WWW-Authenticate", ""))
            response = _get(url, token)
        with response:
            tags += json.load(response).get("tags") or []
            link = re.search(r'<([^>]+)>;\s*rel="next"', response.headers.get("Link") or "")
        if not link:
            break
        url = urllib.parse.urljoin(url, link.group(1))
        if not url.startswith(f"https://{host}/"):
            break
    return tags
