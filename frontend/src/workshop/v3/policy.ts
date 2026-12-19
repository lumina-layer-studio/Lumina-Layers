export type WorkshopPolicyOperation =
  | "run_existing"
  | "new_install"
  | "auto_recommend"
  | "rollback_reinstall";

export interface WorkshopPolicyDecision {
  allowed: boolean;
  discontinuedNotice: boolean;
  reason: string;
}

export const PUBLISHER_DISCONTINUED_REASON = "publisher-discontinued";
export const PUBLISHER_DISCONTINUED_SEVERITY = "low";

export function isPublisherDiscontinuedLow(params: {
  state?: string | null;
  reasonCode?: string | null;
  severity?: string | null;
}): boolean {
  return (
    params.state === "blocked"
    && params.reasonCode === PUBLISHER_DISCONTINUED_REASON
    && params.severity === PUBLISHER_DISCONTINUED_SEVERITY
  );
}

/**
 * Shared operation-aware version policy matching ``core/workshop/policy.py``.
 * Only ``publisher-discontinued / low`` allows an intact already-installed version
 * to run (with a discontinued notice); new installs, auto-recommendations, and
 * rollback reinstalls remain strictly forbidden, as do all other blocked reasons.
 */
export function evaluateWorkshopVersionPolicy(params: {
  state?: string | null;
  revocationReasonCode?: string | null;
  revocationSeverity?: string | null;
  operation: WorkshopPolicyOperation;
  installedIntact?: boolean;
}): WorkshopPolicyDecision {
  const hasRevocation =
    params.revocationReasonCode != null || params.revocationSeverity != null;
  if (params.state !== "blocked" && !hasRevocation) {
    return {
      allowed: true,
      discontinuedNotice: false,
      reason: "ok",
    };
  }

  if (
    isPublisherDiscontinuedLow({
      state: params.state,
      reasonCode: params.revocationReasonCode,
      severity: params.revocationSeverity,
    })
  ) {
    if (params.operation === "run_existing" && (params.installedIntact ?? true)) {
      return {
        allowed: true,
        discontinuedNotice: true,
        reason: "publisher-discontinued-existing-allowed",
      };
    }
    return {
      allowed: false,
      discontinuedNotice: true,
      reason: "publisher-discontinued-operation-denied",
    };
  }

  return {
    allowed: false,
    discontinuedNotice: false,
    reason: "blocked-or-revoked",
  };
}
