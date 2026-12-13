"""Reusable Streamlit session-state, query-param, toast, async-bridge, and preference helpers."""

from __future__ import annotations

import asyncio
import concurrent.futures
from typing import Any, Callable, Collection, Coroutine, Mapping, TypeVar

import streamlit as st
from platform_core.outbox import run_with_snapshot_reload
from platform_core.preferences import ThemePreferenceStore

_T = TypeVar("_T")


def run_async(coro: Coroutine[Any, Any, _T]) -> _T:
    """Execute an async coroutine cleanly inside Streamlit's synchronous script runner."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def push_toast(message: str, *, icon: str | None = None, key: str = "_platform_toast") -> None:
    """Queue a transient toast notification for display at the end of a Streamlit render cycle."""
    st.session_state[key] = {"message": str(message), "icon": icon}


def flush_toast(*, key: str = "_platform_toast") -> None:
    """Display and clear any pending toast notification queued in ``st.session_state[key]``."""
    payload = st.session_state.get(key)
    if isinstance(payload, dict) and payload.get("message"):
        st.session_state[key] = None
        try:
            st.toast(str(payload["message"]), icon=payload.get("icon"))
        except Exception:
            pass


def sync_query_param(name: str, value: str, *, allowed: Collection[str] | None = None) -> None:
    """Write ``st.query_params[name] = value`` cleanly when allowed."""
    if allowed is not None and value not in allowed:
        return
    try:
        st.query_params[name] = value
    except Exception:
        pass


def hydrate_query_params(
    specs: Mapping[str, Mapping[str, Any]],
    *,
    guard_key: str = "_platform_qp_hydrated",
) -> dict[str, str]:
    """Hydrate session-state keys from initial URL query parameters once per session.

    Each entry in ``specs`` maps a query parameter name (e.g. ``"tab"``) to a mapping with:
      - ``state_keys``: sequence/tuple of ``st.session_state`` keys to populate
      - ``allowed`` (optional): collection of allowed string values
      - ``lower`` (optional, default ``False``): lowercase normalized parameter before check/store
    """
    if st.session_state.get(guard_key):
        return {}
    st.session_state[guard_key] = True
    hydrated: dict[str, str] = {}
    for param_name, spec in specs.items():
        try:
            raw = str(st.query_params.get(param_name) or "").strip()
        except Exception:
            raw = ""
        if not raw:
            continue
        val = raw.lower() if spec.get("lower") else raw
        allowed = spec.get("allowed")
        if allowed is not None and val not in allowed:
            continue
        for state_key in spec.get("state_keys") or ():
            st.session_state[str(state_key)] = val
        hydrated[param_name] = val
    return hydrated


class ResilientThemePreferences:
    """Wrapper around ``ThemePreferenceStore`` that reloads stale read snapshots on ``SnapshotOutOfDate``."""

    def __init__(self, runtime_getter: Callable[[], Any], *, principal_id: str) -> None:
        self._runtime_getter = runtime_getter
        self.principal_id = principal_id

    def _store(self) -> ThemePreferenceStore:
        rt = self._runtime_getter()
        return ThemePreferenceStore(rt.outbox, rt.ro_db, principal_id=self.principal_id)

    def load(self) -> str | None:
        rt = self._runtime_getter()

        def _reload() -> bool:
            snapshot_path = getattr(rt, "snapshot_path", None)
            if snapshot_path is not None and snapshot_path.exists():
                rt.ro_db.swap_snapshot(snapshot_path)
                return True
            return False

        return run_with_snapshot_reload(
            lambda: self._store().load(),
            _reload,
            on_exhausted=lambda: None,
        )

    def save(self, mode: str) -> None:
        self._store().save(mode)


__all__ = [
    "ResilientThemePreferences",
    "flush_toast",
    "hydrate_query_params",
    "push_toast",
    "run_async",
    "sync_query_param",
]
