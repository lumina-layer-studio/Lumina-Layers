"""Lumina Studio API — Dependency Injection.
Lumina Studio API — 依赖注入模块。

Global singletons and FastAPI dependency functions.
Separated from app.py to avoid circular imports between
app and router modules.
全局单例和 FastAPI 依赖注入函数。
从 app.py 分离以避免 app 与 router 模块之间的循环导入。

Phase A4 backend dispatch
-------------------------
``LUMINA_BACKEND`` selects which storage backend powers the global
``SessionStore`` / ``FileRegistry`` singletons. The default ``memory``
keeps the historical desktop / single-user behaviour bit-exact:
in-process Python dicts, restart drops everything. ``postgres`` selects
the server-side Phase A4 backends and requires ``LUMINA_DATABASE_URL``.

``LUMINA_BACKEND`` 决定全局 SessionStore / FileRegistry 单例的存储后端。
默认 ``memory`` 与 A4 之前完全一致 (内存字典, 重启清零). ``postgres`` 后端
选择 Phase A4 服务端实现, 并要求配置 ``LUMINA_DATABASE_URL``.
"""

from __future__ import annotations

import os

from api.file_registry import FileRegistry
from api.session_store import SessionStore
from api.worker_pool import WorkerPoolManager
from config import WorkerPoolConfig
from core.library.paths import is_library_disabled, resolve_library_root
from core.library.store import LibraryStore


_VALID_BACKENDS: tuple[str, ...] = ("memory", "postgres")


def _resolve_backend_name() -> str:
    """Read and validate the ``LUMINA_BACKEND`` env var.
    读取并校验 ``LUMINA_BACKEND`` 环境变量。

    Returns:
        str: A normalised backend name from :data:`_VALID_BACKENDS`. Empty
        / unset env value resolves to ``"memory"`` so existing desktop
        deployments are unaffected.
        归一化后的后端名称; 未设或为空时回落到 ``"memory"``, 不影响桌面环境.

    Raises:
        ValueError: ``LUMINA_BACKEND`` is set to an unknown value. Caller
            sees a precise list of accepted values rather than a silent
            fallback.
            ``LUMINA_BACKEND`` 取值不在白名单时抛错, 避免静默回落到默认.
    """
    raw = os.environ.get("LUMINA_BACKEND", "").strip().lower()
    if not raw:
        return "memory"
    if raw not in _VALID_BACKENDS:
        accepted = ", ".join(repr(name) for name in _VALID_BACKENDS)
        raise ValueError(
            f"LUMINA_BACKEND={raw!r} is not supported. "
            f"Accepted values: {accepted}. Leave the variable unset for "
            "the default desktop / single-user behavior."
        )
    return raw


def _build_session_store() -> SessionStore:
    """Construct the global :class:`SessionStore` singleton per env.
    根据环境变量构造全局 :class:`SessionStore` 单例。

    Returns:
        SessionStore: An in-memory store when ``LUMINA_BACKEND`` resolves
        to ``"memory"`` (the default).
        默认 ``memory`` 时返回内存版 :class:`SessionStore`.

    Raises:
        RuntimeError: ``LUMINA_BACKEND=postgres`` is set but
            ``LUMINA_DATABASE_URL`` is missing.
            ``postgres`` 后端已开启但缺少 ``LUMINA_DATABASE_URL``.
    """
    backend = _resolve_backend_name()
    if backend == "memory":
        return SessionStore(ttl=1800)
    if backend == "postgres":
        from api.postgres_db import resolve_database_url

        resolve_database_url()
        from api.session_store_postgres import PostgresSessionBackend

        return PostgresSessionBackend(ttl=1800)
    raise AssertionError(f"unreachable backend dispatch: {backend!r}")


def _build_file_registry() -> FileRegistry:
    """Construct the global :class:`FileRegistry` singleton per env.
    根据环境变量构造全局 :class:`FileRegistry` 单例。

    Returns:
        FileRegistry: An in-memory registry when ``LUMINA_BACKEND``
        resolves to ``"memory"`` (the default).
        默认 ``memory`` 时返回内存版 :class:`FileRegistry`.

    Raises:
        RuntimeError: ``LUMINA_BACKEND=postgres`` is set but
            ``LUMINA_DATABASE_URL`` is missing.
            ``postgres`` 后端已开启但缺少 ``LUMINA_DATABASE_URL``.
    """
    backend = _resolve_backend_name()
    if backend == "memory":
        return FileRegistry()
    if backend == "postgres":
        from api.postgres_db import resolve_database_url

        resolve_database_url()
        from api.file_registry_postgres import PostgresFileRegistryBackend

        return PostgresFileRegistryBackend()
    raise AssertionError(f"unreachable backend dispatch: {backend!r}")


def _build_worker_pool(config: WorkerPoolConfig) -> WorkerPoolManager:
    """Construct the global worker pool from resolved config.
    根据解析后的配置构造全局 worker pool。
    """
    return WorkerPoolManager(
        max_workers=config.MAX_WORKERS,
    )


# Global singletons. Instantiated at import time so existing callers
# importing ``session_store`` / ``file_registry`` directly keep working
# without API changes (lossless refactor per AGENTS.md L48-51).
# 全局单例; 在 import 时实例化, 兼容直接导入 ``session_store`` /
# ``file_registry`` 的现有调用方, 公共 API 保持不变.
session_store: SessionStore = _build_session_store()
file_registry: FileRegistry = _build_file_registry()
session_store.file_registry = file_registry

_worker_pool_config = WorkerPoolConfig.from_env()
worker_pool: WorkerPoolManager = _build_worker_pool(_worker_pool_config)


def get_session_store() -> SessionStore:
    """FastAPI dependency: return global SessionStore.
    FastAPI 依赖注入: 返回全局 SessionStore 单例.
    """
    return session_store


def get_file_registry() -> FileRegistry:
    """FastAPI dependency: return global FileRegistry.
    FastAPI 依赖注入: 返回全局 FileRegistry 单例.
    """
    return file_registry


_library_store_lock = __import__("threading").Lock()
_library_store_cache: tuple[str, LibraryStore] | None = None


def _raise_library_http_error(exc: Exception) -> None:
    """Translate library domain errors into structured HTTP 400/409/503 responses (zero unhandled 500s)."""
    from fastapi import HTTPException
    from core.library.store import (
        LibraryBoundaryError,
        LibraryCorruptedError,
        LibraryDisabledError,
        LibraryError,
        LibraryVersionIncompatibleError,
        is_sqlite_corruption_error,
    )

    if isinstance(exc, LibraryVersionIncompatibleError):
        raise HTTPException(
            status_code=409,
            detail={
                "status": "error",
                "code": "library_version_incompatible",
                "recoverable": True,
                "message": str(exc),
                "recovery_hint": "请升级 Lumina Studio 至最新版本以访问或写入该作品库，或使用「另存为」保留当前作品。",
            },
        ) from exc
    if isinstance(exc, LibraryDisabledError):
        raise HTTPException(
            status_code=503,
            detail={
                "status": "error",
                "code": "library_disabled",
                "recoverable": True,
                "message": str(exc),
                "recovery_hint": "本地作品库已被配置禁用；如需恢复请重新启用或使用「另存为」。",
            },
        ) from exc
    if isinstance(exc, LibraryBoundaryError):
        raise HTTPException(
            status_code=400,
            detail={
                "status": "error",
                "code": "library_boundary_error",
                "recoverable": True,
                "message": str(exc),
                "recovery_hint": "请检查作品库目录是否存在符号链接或越界路径，修复后重试。",
            },
        ) from exc
    if isinstance(exc, (LibraryCorruptedError, LibraryError)) or is_sqlite_corruption_error(exc):
        raise HTTPException(
            status_code=503,
            detail={
                "status": "error",
                "code": "library_corrupted",
                "recoverable": True,
                "message": str(exc),
                "recovery_hint": "本地作品库 library.json 或索引已损坏且已保留现场未覆盖；请备份并修复/移走损坏文件，或使用「另存为」紧急保存当前作品。",
            },
        ) from exc
    raise exc


def get_library_store() -> LibraryStore | None:
    """FastAPI dependency: return the local LibraryStore or None when disabled.
    FastAPI 依赖注入：返回本地作品库实例；当显式禁用时返回 None。

    Live-checks library.json metadata on every request (even when cached) and
    converts corrupted metadata, disabled config, or incompatible schema versions
    into structured actionable HTTP 503/409 responses instead of unhandled 500s.
    """
    global _library_store_cache
    if is_library_disabled():
        return None
    root = str(resolve_library_root())
    with _library_store_lock:
        if _library_store_cache is not None and _library_store_cache[0] == root:
            store = _library_store_cache[1]
            try:
                store.validate_live_metadata(require_writable=False)
            except Exception as exc:
                _raise_library_http_error(exc)
            return store
        try:
            store = LibraryStore(root)
        except Exception as exc:
            _raise_library_http_error(exc)
        _library_store_cache = (root, store)
        return store


def get_worker_pool() -> WorkerPoolManager:
    """FastAPI dependency: return global WorkerPoolManager.
    FastAPI 依赖注入：返回全局 WorkerPoolManager 实例。

    Returns:
        WorkerPoolManager: The global worker pool singleton. (全局工作进程池单例)
    """
    return worker_pool
