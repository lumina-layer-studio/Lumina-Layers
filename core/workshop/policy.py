"""Shared operation-aware Workshop version policy evaluation.

Single source of truth used by:
- ``api/routers/workshop.py`` (runtime serving & install checks)
- ``core/workshop/backend/runtime.py`` (backend authorization & launch)
- ``frontend/src/workshop/WorkshopPanel.tsx`` (mirrored rule for UI open/install controls)
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

PolicyOperation = Literal[
    "run_existing",
    "new_install",
    "auto_recommend",
    "rollback_reinstall",
]

PUBLISHER_DISCONTINUED_REASON = "publisher-discontinued"
PUBLISHER_DISCONTINUED_SEVERITY = "low"


@dataclass(frozen=True, slots=True)
class VersionPolicyDecision:
    allowed: bool
    discontinued_notice: bool
    reason: str


def is_publisher_discontinued_low(
    *,
    state: str | None,
    reason_code: str | None,
    severity: str | None,
) -> bool:
    """Return True only for the exact ``publisher-discontinued / low`` policy case."""

    return (
        state == "blocked"
        and reason_code == PUBLISHER_DISCONTINUED_REASON
        and severity == PUBLISHER_DISCONTINUED_SEVERITY
    )


def evaluate_workshop_version_policy(
    *,
    state: str | None,
    revocation_reason_code: str | None,
    revocation_severity: str | None,
    operation: PolicyOperation,
    installed_intact: bool = True,
) -> VersionPolicyDecision:
    """Evaluate whether a Workshop module version is permitted for ``operation``.

    Rules:
    - Non-blocked versions without revocation are allowed.
    - ``publisher-discontinued`` with severity ``low`` allows ``run_existing`` ONLY
      when the installed version is intact, and emits a discontinued notice.
    - ``new_install``, ``auto_recommend``, and ``rollback_reinstall`` are strictly
      denied for ``publisher-discontinued / low``.
    - All other ``blocked`` states or revocations are strictly denied for every operation.
    """

    has_revocation = revocation_reason_code is not None or revocation_severity is not None
    if state != "blocked" and not has_revocation:
        return VersionPolicyDecision(
            allowed=True,
            discontinued_notice=False,
            reason="ok",
        )

    if is_publisher_discontinued_low(
        state=state,
        reason_code=revocation_reason_code,
        severity=revocation_severity,
    ):
        if operation == "run_existing" and installed_intact:
            return VersionPolicyDecision(
                allowed=True,
                discontinued_notice=True,
                reason="publisher-discontinued-existing-allowed",
            )
        return VersionPolicyDecision(
            allowed=False,
            discontinued_notice=True,
            reason="publisher-discontinued-operation-denied",
        )

    return VersionPolicyDecision(
        allowed=False,
        discontinued_notice=False,
        reason="blocked-or-revoked",
    )
