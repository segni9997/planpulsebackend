"""Server-side pagination shared by every list endpoint.

The convention is deliberately plain so the same React component can drive
every list:

* ``?limit=`` rows per page (clamped to 1..``MAX_LIMIT``)
* ``?offset=`` how many rows to skip (0-based)

The response always carries ``count``, ``limit`` and ``offset`` next to
``results``, so a client can compute the page count without extra calls.

Endpoints that also feed dropdowns pass ``default_limit=None``; they keep
returning the whole set unless the caller explicitly asks for a page.
"""

from __future__ import annotations

from rest_framework.response import Response

DEFAULT_LIMIT = 25
MAX_LIMIT = 200


def _as_int(raw, fallback: int) -> int:
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        return fallback


def _count(items) -> int:
    """QuerySets page lazily via ``.count()``; lists must use ``len()``.

    ``list.count`` also exists but takes an argument, so a bare ``hasattr``
    check is not enough.
    """

    if isinstance(items, (list, tuple)):
        return len(items)
    counter = getattr(items, "count", None)
    return counter() if callable(counter) else len(items)


def page_window(request, *, default_limit: int | None = DEFAULT_LIMIT, max_limit: int = MAX_LIMIT) -> tuple[int, int | None]:
    """Return ``(offset, limit)``. ``limit`` is ``None`` when the caller wants everything."""

    limit_raw = request.query_params.get("limit")
    offset_raw = request.query_params.get("offset")
    required = limit_raw is not None or offset_raw is not None
    if default_limit is None and not required:
        return 0, None
    chosen = default_limit or DEFAULT_LIMIT
    if limit_raw is not None:
        chosen = _as_int(limit_raw, chosen)
    limit = max(1, min(chosen, max_limit))
    offset = max(0, _as_int(offset_raw, 0))
    return offset, limit


def paginated_response(request, items, *, default_limit: int | None = DEFAULT_LIMIT, max_limit: int = MAX_LIMIT, extra: dict | None = None) -> Response:
    """Slice ``items`` (a list or queryset) and return the paged envelope."""

    offset, limit = page_window(request, default_limit=default_limit, max_limit=max_limit)
    total = _count(items)
    if limit is None:
        rows = list(items)
        limit = len(rows)
        offset = 0
    else:
        rows = list(items[offset : offset + limit])
    body = {
        "count": total,
        "limit": limit,
        "offset": offset,
        "results": rows,
    }
    if extra:
        body.update(extra)
    return Response(body)


def slice_page(request, items, *, default_limit: int | None = DEFAULT_LIMIT, max_limit: int = MAX_LIMIT) -> tuple[list, int, int, int]:
    """Like :func:`paginated_response` but returns ``(rows, total, limit, offset)``."""

    offset, limit = page_window(request, default_limit=default_limit, max_limit=max_limit)
    total = _count(items)
    if limit is None:
        rows = list(items)
        return rows, total, len(rows), 0
    return list(items[offset : offset + limit]), total, limit, offset
