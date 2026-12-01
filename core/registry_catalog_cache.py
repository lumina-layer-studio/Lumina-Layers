"""Bounded anonymous catalog snapshots, scoped to one source and query."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
import uuid
from collections.abc import Iterable, Iterator, Sequence
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

_MAX_BYTES = 8 * 1024 * 1024
_MAX_ENTRIES = 32
_LEGACY_MAX_PAGE_SIZE = 200  # Largest LUT limit accepted by the b2cf2d2 client.
_SCOPE_KEY = secrets.token_bytes(32)


def _snapshot_filename(url: str, params: Any) -> str:
    key = json.dumps([url, params], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(key.encode("utf-8")).hexdigest() + ".json"


def catalog_source_scope(source: str, channels: Sequence[str], token: str | None) -> str:
    """Opaque identity for pages served from the same source and credential scope."""
    data = json.dumps([source, sorted(channels), token or ""]).encode("utf-8")
    return hmac.digest(_SCOPE_KEY, data, "sha256").hex()


def snapshot_is_recent(payload: dict[str, Any], max_age_seconds: float) -> bool:
    try:
        age = datetime.now(timezone.utc) - datetime.fromisoformat(payload["fetched_at"])
        return 0 <= age.total_seconds() < max_age_seconds
    except (KeyError, TypeError, ValueError):
        return False


class CatalogAccessDenied(RuntimeError):
    def __init__(self, status_code: int) -> None:
        super().__init__(f"Registry catalog request failed with status {status_code}")
        self.status_code = status_code


class CatalogSnapshot:
    def __init__(
        self, directory: Path, source: str, suffix: str, params: Any, *, group: str | None = None,
    ) -> None:
        self.url = source + suffix
        self.params = params
        filename = _snapshot_filename(self.url, params)
        self.group_prefix = ""
        if group is not None:
            group_key = json.dumps([self.url, group]).encode("utf-8")
            self.group_prefix = hashlib.sha256(group_key).hexdigest() + "-"
        self.path = directory / (self.group_prefix + filename)
        self._loaded_path = self.path
        self.payload = self._load(self._loaded_path)
        # Exact-query snapshots written by earlier clients remain usable.
        if self.payload is None and self.group_prefix:
            self._loaded_path = directory / filename
            self.payload = self._load(self._loaded_path)
            if self.payload is not None:
                self.payload["params"] = params

    def _load(self, path: Path) -> dict[str, Any] | None:
        try:
            if path.stat().st_size <= _MAX_BYTES:
                cached = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(cached, dict) and cached.get("url") == self.url and isinstance(cached.get("body"), (dict, list)):
                    return cached
        except (OSError, ValueError):
            pass
        return None

    @property
    def etag(self) -> str | None:
        value = (self.payload or {}).get("etag")
        return value if isinstance(value, str) and len(value) <= 1024 and "\r" not in value and "\n" not in value else None

    def response(self, *, offline: bool) -> httpx.Response | None:
        if self.payload is None:
            return None
        return httpx.Response(200, json=self.payload["body"], request=httpx.Request("GET", self.url), headers={
            "x-lumina-catalog-cached": str(offline).lower(),
            "x-lumina-catalog-fetched-at": str(self.payload.get("fetched_at", "")),
        })

    def _related_paths(self) -> set[Path]:
        paths = set(self.path.parent.glob(self.group_prefix + "*.json")) if self.group_prefix else set()
        if self.payload is not None:
            paths.add(self._loaded_path)
        return paths

    def _read_paths(self, paths: Iterable[Path]) -> Iterator[tuple[Path, dict[str, Any]]]:
        newest = []
        for path in paths:
            try:
                newest.append((path.stat().st_mtime_ns, path))
            except OSError:
                continue
        for _, path in sorted(newest, reverse=True)[:_MAX_ENTRIES]:
            # A concurrent refresh may have replaced the file since construction.
            payload = self._load(path)
            if payload is not None:
                yield path, payload

    def related_payloads(self, *, max_age_seconds: float | None = None) -> Iterator[dict[str, Any]]:
        """Read one query group newest first and stop reading files when the caller finds its rows."""
        for path, payload in self._read_paths(self._related_paths()):
            if path == self._loaded_path:
                payload.setdefault("params", self.params)
            if max_age_seconds is not None and not snapshot_is_recent(payload, max_age_seconds):
                continue
            yield payload

    def store(self, response: httpx.Response) -> None:
        if response.status_code != 200:
            return
        # A malformed live response must reach the caller. Keep the last good
        # disk file available for a later, genuinely interrupted request.
        self.payload = None
        if len(response.content) > _MAX_BYTES:
            return
        try:
            body = response.json()
            if not isinstance(body, (dict, list)):
                return
            payload = {"url": self.url, "etag": response.headers.get("etag"), "body": body,
                       "fetched_at": datetime.now(timezone.utc).isoformat()}
            if self.group_prefix:
                payload["params"] = self.params
            serialized = json.dumps(payload, ensure_ascii=False)
            if len(serialized.encode("utf-8")) > _MAX_BYTES:
                return
            self.payload = payload
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_suffix(f".{uuid.uuid4().hex}.tmp")
            try:
                temporary.write_text(serialized, encoding="utf-8")
                temporary.replace(self.path)
                self._loaded_path = self.path
            finally:
                temporary.unlink(missing_ok=True)
            self._prune()
        except (OSError, ValueError):
            # Cache persistence cannot turn a usable response into a failure.
            return

    def _prune(self) -> None:
        snapshots = sorted(self.path.parent.glob("*.json"), key=lambda path: path.stat().st_mtime, reverse=True)
        for expired in snapshots[_MAX_ENTRIES:]:
            expired.unlink(missing_ok=True)


class CatalogPageSuperseded(RuntimeError):
    """A newer listing was published while this page was in flight."""


class CatalogPageSnapshot(CatalogSnapshot):
    """A successful first page starts a listing. Later pages belong to the listing they requested."""

    def __init__(
        self, directory: Path, source: str, suffix: str, params: Any, *, group: str, for_request: bool = False,
    ) -> None:
        super().__init__(directory, source, suffix, params, group=group)
        self._query_filename = self.path.name.removeprefix(self.group_prefix)
        self._query = httpx.QueryParams(params)
        self._generation = self._current_generation()
        if self._generation:
            self.path = self._page_path(self._generation)
            self._loaded_path = self.path
            self.payload = self._load(self.path)
        elif self.payload is not None:
            # The exact legacy file may precede a newer, differently paginated
            # first page. Its ETag must retire with its representation.
            self.payload = self._legacy_exact_page()
        self._write_generation: str | None = self._generation
        if self._query.get("offset") == "0":
            self._write_generation = self._reserve_generation() if for_request else None

    def _reserve_generation(self) -> str | None:
        # Reserve in request order across threads and processes. A failed GET
        # never publishes its number. Existing page files establish the floor
        # when upgrading or rebuilding the cache's single-row counter.
        floor = int(self._generation[:20]) if self._generation else 0
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.path.parent / "catalog-order.sqlite3", timeout=2)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("CREATE TABLE IF NOT EXISTS catalog_order (id INTEGER PRIMARY KEY, ordinal INTEGER NOT NULL)")
                row = db.execute("SELECT ordinal FROM catalog_order WHERE id = 1").fetchone()
                if row and not isinstance(row[0], int):
                    return None
                ordinal = max(floor, row[0] if row else 0) + 1
                db.execute("INSERT OR REPLACE INTO catalog_order VALUES (1, ?)", (ordinal,))
            return f"{ordinal:020d}.{uuid.uuid4().hex[:12]}"
        except (OSError, sqlite3.Error, OverflowError):
            # The live result remains usable if the observed listing is still
            # current. Without a reserved number it cannot replace a snapshot.
            return None

    def _current_generation(self) -> str:
        prefix = self.group_prefix + "g"
        tokens = (p.name[len(prefix):].partition("-")[0] for p in self.path.parent.glob(prefix + "*-*.json"))
        # Accept both the nonce-only and extended clock/nonce filenames.
        return max((t for t in tokens if len(t) in (33, 49) and t[:20].isdigit() and t[20] == "."), default="")

    def _page_path(self, generation: str) -> Path:
        return self.path.with_name(f"{self.group_prefix}g{generation}-{self._query_filename}")

    def _related_paths(self) -> set[Path]:
        generation = self._current_generation()
        if generation:
            return set(self.path.parent.glob(f"{self.group_prefix}g{generation}-*.json"))
        return super()._related_paths()

    def _legacy_pages(self) -> Iterator[dict[str, Any]]:
        # The base client saved only the hash of (URL, ordered query) in the
        # filename. Page contents supply offset hints, never channel identity.
        paths = (path for path in self.path.parent.glob("*.json")
                 if len(path.stem.removeprefix(self.group_prefix)) == 64)
        offsets = {0, int(self._query["offset"])}
        channels = [("channel", value) for value in self._query.get_list("channel")]
        scope = httpx.QueryParams(channels)
        unresolved: dict[str, tuple[datetime, Path, int]] = {}
        matched: list[tuple[datetime, Path, int, Any]] = []
        for path, page in self._read_paths(paths):
            body = page["body"]
            rows = body.get("items", body.get("luts")) if isinstance(body, dict) else body
            if not isinstance(rows, list):
                continue
            try:
                fetched = datetime.fromisoformat(page["fetched_at"])
                if fetched.tzinfo is None:
                    continue
                if path.name.startswith(self.group_prefix):
                    params = page["params"]
                    query = httpx.QueryParams(params)
                    if (query.remove("limit").remove("offset") != scope
                            or path.name != self.group_prefix + _snapshot_filename(self.url, params)):
                        continue
                    offset = int(query["offset"])
                    limit = int(query["limit"])
                    if offset < 0 or not 1 <= limit <= _LEGACY_MAX_PAGE_SIZE or len(rows) > limit:
                        continue
                    matched.append((fetched, path, offset, params))
                    offsets.update((offset, offset + len(rows)))
                else:
                    unresolved[path.name] = (fetched, path, len(rows))
                    if isinstance(body, dict):
                        if type(body.get("offset")) is int:
                            offsets.add(body["offset"])
                        total = body.get("total", body.get("total_count"))
                        if type(total) is int:
                            offsets.add(total - len(rows))
            except (IndexError, KeyError, TypeError, ValueError):
                continue

        checked = set()
        while offsets and unresolved:
            offset = offsets.pop()
            if offset in checked or offset < 0:
                continue
            checked.add(offset)
            for size in range(1, _LEGACY_MAX_PAGE_SIZE + 1):
                params = [*channels, ("limit", str(size)), ("offset", str(offset))]
                record = unresolved.pop(_snapshot_filename(self.url, params), None)
                if record is not None:
                    fetched, path, count = record
                    if count <= size:
                        matched.append((fetched, path, offset, params))
                        # A bare list may omit its offset. Follow the authenticated
                        # preceding page, including a short last page.
                        offsets.add(offset + count)

        heads = [(stamp, httpx.QueryParams(params)["limit"]) for stamp, _, offset, params in matched if offset == 0]
        head_time = max((stamp for stamp, _ in heads), default=None)
        head_limits = {limit for stamp, limit in heads if stamp == head_time}
        if len(head_limits) > 1:
            # The old writer recorded no sequence. Clock-tied first pages of
            # different sizes have no authoritative order or validator.
            return
        seen = set()
        for stamp, path, _, params in sorted(matched, reverse=True):
            if head_time is not None and stamp < head_time:
                break
            if stamp == head_time and httpx.QueryParams(params)["limit"] not in head_limits:
                continue
            name = path.name.removeprefix(self.group_prefix)
            if name in seen:
                continue
            seen.add(name)
            page = self._load(path)
            if self._current_generation():
                return
            if page is not None:
                page["params"] = params
                yield page

    def _legacy_exact_page(self) -> dict[str, Any] | None:
        return next((page for page in self._legacy_pages()
                     if _snapshot_filename(self.url, page["params"]) == self._query_filename), None)

    def related_payloads(self, *, max_age_seconds: float | None = None) -> Iterator[dict[str, Any]]:
        if self._current_generation():
            yield from super().related_payloads(max_age_seconds=max_age_seconds)
        else:
            for page in self._legacy_pages():
                if max_age_seconds is None or snapshot_is_recent(page, max_age_seconds):
                    yield page

    def response(self, *, offline: bool) -> httpx.Response | None:
        if offline:
            if self._current_generation() != self._generation:
                return None
            if self._generation:
                self.payload = self._load(self.path)
            else:
                self.payload = self._legacy_exact_page()
        response = super().response(offline=offline)
        if not offline:
            self._check_write_generation()
        return response

    def _check_write_generation(self) -> None:
        current = self._current_generation()
        if self._write_generation is None:
            superseded = current != self._generation
        else:
            superseded = current > self._write_generation
        if superseded:
            raise CatalogPageSuperseded("The catalog changed while this page was being fetched")

    def store(self, response: httpx.Response) -> None:
        self._check_write_generation()
        if self._write_generation is None:
            self.payload = None
            return
        self._generation = self._write_generation
        if self._generation:
            self.path = self._page_path(self._generation)
        super().store(response)

    def _prune(self) -> None:
        # Retired pages must not displace active pages or thumbnail batches from the shared LRU.
        try:
            self._check_write_generation()
        except CatalogPageSuperseded:
            self.path.unlink(missing_ok=True)
            raise
        if self._generation and self._query.get("offset") == "0":
            for path in self.path.parent.glob(self.group_prefix + "*.json"):
                name = path.name.removeprefix(self.group_prefix)
                if not name.startswith("g") or name[1:].partition("-")[0] < self._generation:
                    path.unlink(missing_ok=True)
        super()._prune()
