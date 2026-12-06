"""Ownership of the active wire guide and immutable per-export inputs."""

from pathlib import Path

from api.errors import preview_session_expired, to_http_exception
from api.file_registry import FileRegistry
from api.schemas.converter import CloisonneOptions
from api.session_store import SessionStore, session_asset_lock
from core.errors import WireMapRequiredError

from .export_inputs import link_or_copy
from .generation_params import session_wire_map_params


_FIELDS = tuple(f"cloisonne_wire_map_{key}" for key in ("path", "kind", "size", "filename", "thumbnail_url"))


def wire_map_thumbnail_id(session: dict) -> str:
    return (session.get("cloisonne_wire_map_thumbnail_url") or "").removeprefix("/api/files/")


def swap_wire_map(store: SessionStore, sid: str, values: dict) -> tuple[str | None, str]:
    """Publish the new guide and return the pair previously owned by this session."""
    previous = store.get(sid) or {}
    old_path = previous.get("cloisonne_wire_map_path")
    old_thumbnail = wire_map_thumbnail_id(previous)
    if not store.update_active_fields(sid, values, remove=_FIELDS,
                                      temp_path=values.get("cloisonne_wire_map_path"), retire_path=old_path):
        raise preview_session_expired("请重新预览后上传掐丝图。 / Re-run preview before uploading a wire map.")
    return old_path, old_thumbnail


def retire_wire_map(store: SessionStore, registry: FileRegistry, sid: str, old_path: str | None, old_thumbnail: str) -> None:
    if old_path and not registry.unlink_if_unreferenced(old_path):
        # Retry a temporarily busy filesystem entry during session cleanup.
        store.register_temp_file(sid, old_path)
    if old_thumbnail:
        registry.cleanup_file(old_thumbnail)


def pin_wire_map(path: str, directory: Path) -> str:
    """A filesystem link keeps the selected bytes alive until the export workspace closes."""
    source = Path(path)
    target = directory / ("guide" + source.suffix)
    try:
        return link_or_copy(source, target)
    except FileNotFoundError as exc:
        raise to_http_exception(WireMapRequiredError(), "cloisonne") from exc


def pin_session_wire_map(request: CloisonneOptions, store: SessionStore, sid: str, *,
                         directory: Path) -> dict:
    if not request.enable_cloisonne or request.cloisonne_wire_source != "custom":
        return {}
    with session_asset_lock(sid):
        params = session_wire_map_params(request, store.get(sid) or {})
        source = params["cloisonne_wire_map_path"]
        return {"cloisonne_wire_map_path": pin_wire_map(source, directory)}
