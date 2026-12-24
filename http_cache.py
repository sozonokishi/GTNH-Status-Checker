"""Bandwidth savers that live in the app itself (so they keep working if the host or its edge changes):
gzip for clients that ask for it, and a weak ETag with 304 replies for GET JSON answers."""
import gzip
import hashlib

from flask import request

MIN_GZIP_BYTES = 500 #smaller bodies save next to nothing and cost a header
GZIP_LEVEL = 6


def accepts_gzip(header):
    """True when Accept-Encoding lists gzip (or x-gzip, or * ) with a quality above 0. No header: False (the in-game
    OpenComputers client sends none and must get the plain body)."""
    star = None
    for part in (header or "").split(","):
        name, _, params = part.partition(";")
        name = name.strip().lower()
        quality = 1.0
        for param in params.split(";"):
            key, _, value = param.partition("=")
            if key.strip().lower() == "q":
                try:
                    quality = float(value)
                except ValueError:
                    quality = 0.0
        if name in ("gzip", "x-gzip"):
            return quality > 0
        if name == "*":
            star = quality
    return bool(star)


def etag_matches(header, etag):
    """Weak comparison of an If-None-Match header against our ETag ('*' matches anything)."""
    wanted = etag[2:] if etag.startswith("W/") else etag
    for candidate in (header or "").split(","):
        candidate = candidate.strip()
        if candidate == "*":
            return True
        if candidate.startswith("W/"):
            candidate = candidate[2:]
        if candidate == wanted:
            return True
    return False


def shrink_response(response):
    """after_request hook. JSON bodies only; everything else (and streamed replies) passes untouched."""
    if response.direct_passthrough or response.mimetype != "application/json":
        return response
    response.vary.add("Accept-Encoding") #the body now depends on this request header (also when it is sent plain)

    if request.method == "GET" and response.status_code == 200:
        body = response.get_data()
        #weak: the same data may be sent plain or gzipped, which are different bytes
        #(an endpoint that already set its own, so it could answer 304 without building the body, keeps it)
        etag = response.headers.get("ETag") or 'W/"' + hashlib.sha1(body).hexdigest()[:27] + '"'
        response.headers["ETag"] = etag
        #the browser may store it but must ask before every reuse (an endpoint that set its own, stricter value keeps it)
        response.headers.setdefault("Cache-Control", "no-cache")
        if etag_matches(request.headers.get("If-None-Match"), etag):
            response.status_code = 304
            response.set_data(b"")
            response.headers.pop("Content-Type", None)
            response.headers.pop("Content-Length", None)
            return response

    if response.status_code in (204, 304) or response.headers.get("Content-Encoding"):
        return response
    #Never the game: its writes carry X-API-Key and its client may not decode gzip. Only reads are compressed:
    #GET, plus POST /inventory/query (a read that is a POST so that many keys fit).
    if request.headers.get("X-API-Key") is not None:
        return response
    if not (request.method == "GET" or (request.method == "POST" and request.path == "/inventory/query")):
        return response
    if not accepts_gzip(request.headers.get("Accept-Encoding")):
        return response
    body = response.get_data()
    if len(body) <= MIN_GZIP_BYTES:
        return response
    response.set_data(gzip.compress(body, GZIP_LEVEL, mtime=0))
    response.headers["Content-Encoding"] = "gzip"
    response.headers["Content-Length"] = str(len(response.get_data()))
    return response
