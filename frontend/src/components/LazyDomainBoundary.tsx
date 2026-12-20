import { Component, Suspense, useEffect, useId, useRef, useState } from "react";
import type { ReactNode } from "react";
import { useI18n } from "../i18n/context";
import {
  getDomainSnapshot,
  isLikelyStaleChunkError,
  resetFailedDomain,
  retryDomain,
  subscribeDomain,
  type DomainId,
} from "../domains/loaderRegistry";
import { useDialogFocusTrap } from "../hooks/useDialogFocusTrap";
import { useTopModalEscape } from "../hooks/useTopModalEscape";
import Button from "./ui/Button";

export type LazyBoundaryVariant = "panel" | "widget" | "overlay" | "canvas3d";
export type LazyOverlayModalOwner = "startup-announcement";

interface OverlayPendingShellProps {
  delayMs?: number;
  dismissLabel: string;
  dismissOnEscape?: boolean;
  dismissibleWhilePending?: boolean;
  modalOwner?: LazyOverlayModalOwner;
  onDismiss?: () => void;
  fallback?: ReactNode;
}

/**
 * Persistent waiting shell for overlay lazy domains.
 * Owns Escape-to-dismiss and a visible cancel action when `dismissibleWhilePending`
 * is true (default), while allowing mandatory first-run flows to keep the waiting
 * overlay non-dismissible until the target dialog mounts (or fails into the
 * recoverable `OverlayErrorShell`).
 */
function OverlayPendingShell({
  delayMs = 150,
  dismissLabel,
  dismissOnEscape = true,
  dismissibleWhilePending = true,
  modalOwner,
  onDismiss,
  fallback,
}: OverlayPendingShellProps) {
  const { t } = useI18n();
  const containerRef = useRef<HTMLDivElement>(null);
  const [visible, setVisible] = useState(Boolean(fallback));
  const pendingDismiss = dismissibleWhilePending ? onDismiss : undefined;
  const shouldRenderShell = !dismissibleWhilePending || visible || Boolean(fallback);

  useEffect(() => {
    if (fallback) {
      setVisible(true);
      return;
    }
    const timer = window.setTimeout(() => setVisible(true), delayMs);
    return () => window.clearTimeout(timer);
  }, [delayMs, fallback]);

  useDialogFocusTrap(containerRef, shouldRenderShell, {
    initialFocus: (container) =>
      container.querySelector<HTMLElement>("button:not([disabled])") ?? container,
  });

  useTopModalEscape(
    Boolean(pendingDismiss && dismissOnEscape) || !dismissibleWhilePending,
    () => {
      if (pendingDismiss && dismissOnEscape) {
        pendingDismiss();
      }
    },
    { priority: !dismissibleWhilePending ? 80 : 50 },
  );

  if (!shouldRenderShell) {
    return null;
  }

  const showCard = visible || Boolean(fallback);

  return (
    <div
      ref={containerRef}
      role={dismissibleWhilePending ? "status" : "dialog"}
      aria-modal={!dismissibleWhilePending ? "true" : undefined}
      aria-live={dismissibleWhilePending ? "polite" : undefined}
      aria-busy="true"
      aria-label={!dismissibleWhilePending ? t("common_loading") : undefined}
      tabIndex={-1}
      data-lazy-placeholder="true"
      data-testid="lazy-overlay-pending"
      data-startup-announcement={modalOwner === "startup-announcement" ? "true" : undefined}
      className="fixed inset-0 z-[70] flex items-center justify-center backdrop-blur-[1px] focus:outline-none"
    >
      {showCard && (
        <div
          className="flex items-center gap-3 rounded-xl border px-4 py-3 text-sm shadow-lg"
          style={{
            background: "var(--surface-panel-strong)",
            borderColor: "var(--surface-outline)",
            color: "var(--surface-text-muted)",
          }}
        >
          {fallback ? (
            fallback
          ) : (
            <>
              <span
                aria-hidden="true"
                className="h-4 w-4 animate-spin rounded-full border-2 border-blue-500/30 border-t-blue-500"
              />
              <span>{t("common_loading")}</span>
            </>
          )}
          {pendingDismiss && (
            <Button
              type="button"
              variant="secondary"
              size="sm"
              label={dismissLabel}
              onClick={pendingDismiss}
            />
          )}
        </div>
      )}
    </div>
  );
}

interface DelayedFallbackProps {
  variant: Exclude<LazyBoundaryVariant, "overlay">;
  delayMs?: number;
}

/**
 * Theme-aware, layout-stable Suspense fallback.
 * Delays visual indicator slightly so local / prefetched chunks transition
 * without any flash or white-screen flicker.
 */
function DelayedFallback({ variant, delayMs = 150 }: DelayedFallbackProps) {
  const { t } = useI18n();
  const [visible, setVisible] = useState(false);

  useEffect(() => {
    const timer = window.setTimeout(() => setVisible(true), delayMs);
    return () => window.clearTimeout(timer);
  }, [delayMs]);

  if (variant === "widget") {
    return (
      <div
        role="status"
        aria-live="polite"
        data-lazy-placeholder="true"
        className="flex min-h-20 w-full items-center justify-center bg-transparent px-3 py-4"
      >
        {visible && (
          <div className="flex items-center gap-2 text-xs text-[var(--surface-text-muted)]">
            <span
              aria-hidden="true"
              className="h-3.5 w-3.5 animate-spin rounded-full border-2 border-blue-500/30 border-t-blue-500"
            />
            <span>{t("common_loading")}</span>
          </div>
        )}
      </div>
    );
  }

  return (
    <div
      role="status"
      aria-live="polite"
      data-lazy-placeholder="true"
      className={
        variant === "canvas3d"
          ? "absolute inset-0 flex items-center justify-center bg-transparent"
          : "flex h-full min-h-0 w-full items-center justify-center bg-transparent"
      }
    >
      {visible && (
        <div className="flex items-center gap-2.5 text-sm text-[var(--surface-text-muted)]">
          <span
            aria-hidden="true"
            className="h-4 w-4 animate-spin rounded-full border-2 border-blue-500/30 border-t-blue-500"
          />
          <span>{t("common_loading")}</span>
        </div>
      )}
    </div>
  );
}

export interface OverlayErrorShellProps {
  errorLabel: string;
  staleHintLabel: string;
  retryLabel: string;
  reloadLabel: string;
  dismissLabel: string;
  dismissOnEscape?: boolean;
  modalOwner?: LazyOverlayModalOwner;
  showReload: boolean;
  onRetry: () => void;
  onReload: () => void;
  onDismiss?: () => void;
}

export function OverlayErrorShell({
  errorLabel,
  staleHintLabel,
  retryLabel,
  reloadLabel,
  dismissLabel,
  dismissOnEscape = true,
  modalOwner,
  showReload,
  onRetry,
  onReload,
  onDismiss,
}: OverlayErrorShellProps) {
  const dialogRef = useRef<HTMLDivElement>(null);
  const titleId = useId();
  useDialogFocusTrap(dialogRef, true, {
    initialFocus: (container) =>
      container.querySelector<HTMLElement>("button:not([disabled])") ?? container,
  });

  useTopModalEscape(
    Boolean(onDismiss && dismissOnEscape) || !dismissOnEscape,
    () => {
      if (onDismiss && dismissOnEscape) {
        onDismiss();
      }
    },
    { priority: 90 },
  );

  return (
    <div
      className="fixed inset-0 z-[90] flex items-center justify-center p-4 backdrop-blur-sm"
      data-testid="lazy-overlay-error"
    >
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        data-startup-announcement={modalOwner === "startup-announcement" ? "true" : undefined}
        tabIndex={-1}
        className="w-full max-w-sm rounded-2xl border p-5 text-center shadow-2xl focus:outline-none"
        style={{
          background: "var(--surface-panel-strong)",
          borderColor: "var(--surface-outline)",
        }}
      >
        <div role="alert" className="space-y-2">
          <p id={titleId} className="text-sm font-medium text-[var(--surface-text-strong)]">
            {errorLabel}
          </p>
          {showReload && (
            <p className="text-xs leading-5 text-[var(--surface-text-muted)]">
              {staleHintLabel}
            </p>
          )}
        </div>
        <div className="mt-4 flex flex-wrap items-center justify-center gap-2">
          <Button
            type="button"
            variant="primary"
            size="sm"
            label={retryLabel}
            onClick={onRetry}
          />
          {showReload && (
            <Button
              type="button"
              variant="secondary"
              size="sm"
              label={reloadLabel}
              onClick={onReload}
            />
          )}
          {onDismiss && (
            <Button
              type="button"
              variant="secondary"
              size="sm"
              label={dismissLabel}
              onClick={onDismiss}
            />
          )}
        </div>
      </div>
    </div>
  );
}

interface ErrorBoundaryInnerProps {
  domain?: DomainId;
  active?: boolean;
  resetKey?: string | number | null;
  variant: LazyBoundaryVariant;
  errorLabel: string;
  renderErrorLabel?: string;
  staleHintLabel: string;
  retryLabel: string;
  reloadLabel: string;
  dismissLabel: string;
  dismissOnEscape?: boolean;
  modalOwner?: LazyOverlayModalOwner;
  onDismiss?: () => void;
  onRetry?: () => void;
  onError?: (error: Error) => void;
  children: ReactNode;
}

interface ErrorBoundaryInnerState {
  hasError: boolean;
  caughtError: Error | null;
  caughtIsLoadError: boolean;
  caughtDomainGeneration: number;
  retryCount: number;
}

class LazyErrorBoundaryInner extends Component<
  ErrorBoundaryInnerProps,
  ErrorBoundaryInnerState
> {
  private unsubscribeDomain: (() => void) | null = null;
  // Synchronous instance flags prevent races between getDerivedStateFromError,
  // componentDidMount (resetFailedDomain), and componentDidCatch setState batching.
  private caughtIsLoadErrorFlag = false;
  private caughtDomainGenerationFlag = 0;

  constructor(props: ErrorBoundaryInnerProps) {
    super(props);
    const initialGen = props.domain ? getDomainSnapshot(props.domain).generation : 0;
    this.caughtDomainGenerationFlag = initialGen;
    this.state = {
      hasError: false,
      caughtError: null,
      caughtIsLoadError: false,
      caughtDomainGeneration: initialGen,
      retryCount: 0,
    };
  }

  static getDerivedStateFromError(error: Error): Partial<ErrorBoundaryInnerState> {
    return { hasError: true, caughtError: error };
  }

  componentDidCatch(error: Error) {
    const domainSnap = this.props.domain ? getDomainSnapshot(this.props.domain) : null;
    const isLoadError =
      this.caughtIsLoadErrorFlag ||
      domainSnap?.status === "error" ||
      isLikelyStaleChunkError(error);
    const generation = domainSnap?.generation ?? this.caughtDomainGenerationFlag;
    this.caughtIsLoadErrorFlag = isLoadError;
    this.caughtDomainGenerationFlag = generation;
    this.setState({
      caughtIsLoadError: isLoadError,
      caughtDomainGeneration: generation,
    });
    this.props.onError?.(error);
  }

  private attachDomainSubscription(domain?: DomainId) {
    this.unsubscribeDomain?.();
    this.unsubscribeDomain = null;
    if (!domain) return;
    this.unsubscribeDomain = subscribeDomain(domain, () => {
      if (!this.state.hasError) return;
      const snap = getDomainSnapshot(domain);
      const isLoadError =
        this.caughtIsLoadErrorFlag ||
        this.state.caughtIsLoadError ||
        isLikelyStaleChunkError(this.state.caughtError);
      if (!isLoadError) return;
      const caughtGen = Math.min(
        this.caughtDomainGenerationFlag,
        this.state.caughtDomainGeneration,
      );
      if (snap.status === "loaded" || snap.generation > caughtGen) {
        this.caughtIsLoadErrorFlag = false;
        this.caughtDomainGenerationFlag = snap.generation;
        this.setState((prev) => ({
          hasError: false,
          caughtError: null,
          caughtIsLoadError: false,
          caughtDomainGeneration: snap.generation,
          retryCount: prev.retryCount + 1,
        }));
      }
    });
  }

  componentDidMount() {
    this.attachDomainSubscription(this.props.domain);
    if (this.props.domain) {
      const snap = getDomainSnapshot(this.props.domain);
      if (
        this.state.hasError &&
        (snap.status === "error" || isLikelyStaleChunkError(this.state.caughtError))
      ) {
        this.caughtIsLoadErrorFlag = true;
        this.caughtDomainGenerationFlag = snap.generation;
      }
      resetFailedDomain(this.props.domain);
    }
  }

  componentDidUpdate(prevProps: ErrorBoundaryInnerProps) {
    const resetChanged = prevProps.resetKey !== this.props.resetKey;
    const domainChanged = prevProps.domain !== this.props.domain;
    const becameActive = prevProps.active === false && this.props.active === true;

    if (domainChanged) {
      this.attachDomainSubscription(this.props.domain);
    }

    if (resetChanged || domainChanged) {
      if (
        this.state.hasError &&
        prevProps.domain &&
        (this.caughtIsLoadErrorFlag || this.state.caughtIsLoadError)
      ) {
        resetFailedDomain(prevProps.domain);
      }
      if (this.props.domain) {
        resetFailedDomain(this.props.domain);
      }
      if (this.state.hasError) {
        this.caughtIsLoadErrorFlag = false;
        this.setState({
          hasError: false,
          caughtError: null,
          caughtIsLoadError: false,
        });
      }
    } else if (
      becameActive &&
      this.state.hasError &&
      (this.caughtIsLoadErrorFlag || this.state.caughtIsLoadError)
    ) {
      this.handleRetry();
    }
  }

  componentWillUnmount() {
    this.unsubscribeDomain?.();
    this.unsubscribeDomain = null;
    if (
      this.state.hasError &&
      (this.caughtIsLoadErrorFlag || this.state.caughtIsLoadError) &&
      this.props.domain
    ) {
      resetFailedDomain(this.props.domain);
    }
  }

  handleRetry = () => {
    const isLoadError =
      this.caughtIsLoadErrorFlag ||
      this.state.caughtIsLoadError ||
      (this.props.domain ? getDomainSnapshot(this.props.domain).status === "error" : false) ||
      isLikelyStaleChunkError(this.state.caughtError);
    if (this.props.domain && isLoadError) {
      retryDomain(this.props.domain);
    }
    this.caughtIsLoadErrorFlag = false;
    const nextGen = this.props.domain
      ? getDomainSnapshot(this.props.domain).generation
      : this.caughtDomainGenerationFlag;
    this.caughtDomainGenerationFlag = nextGen;
    this.props.onRetry?.();
    this.setState((prev) => ({
      hasError: false,
      caughtError: null,
      caughtIsLoadError: false,
      caughtDomainGeneration: nextGen,
      retryCount: prev.retryCount + 1,
    }));
  };

  handleReload = () => {
    window.location.reload();
  };

  render() {
    if (this.state.hasError) {
      const domainSnap = this.props.domain
        ? getDomainSnapshot(this.props.domain)
        : null;
      const isLoadFailure =
        this.state.caughtIsLoadError ||
        domainSnap?.status === "error" ||
        isLikelyStaleChunkError(this.state.caughtError);
      const effectiveErrorLabel =
        !isLoadFailure && this.props.renderErrorLabel
          ? this.props.renderErrorLabel
          : this.props.errorLabel;
      const showReload =
        isLikelyStaleChunkError(this.state.caughtError) ||
        Boolean(domainSnap?.staleAssetLikely) ||
        (isLoadFailure && this.state.retryCount >= 1);

      if (this.props.variant === "overlay") {
        return (
          <OverlayErrorShell
            errorLabel={effectiveErrorLabel}
            staleHintLabel={this.props.staleHintLabel}
            retryLabel={this.props.retryLabel}
            reloadLabel={this.props.reloadLabel}
            dismissLabel={this.props.dismissLabel}
            dismissOnEscape={this.props.dismissOnEscape}
            modalOwner={this.props.modalOwner}
            showReload={showReload}
            onRetry={this.handleRetry}
            onReload={this.handleReload}
            onDismiss={this.props.onDismiss}
          />
        );
      }

      const containerClass =
        this.props.variant === "widget"
          ? "flex min-h-24 w-full flex-col items-center justify-center gap-2 px-3 py-4 text-center"
          : this.props.variant === "canvas3d"
            ? "absolute inset-0 flex flex-col items-center justify-center gap-3 bg-[var(--surface-panel-strong)] p-6 text-center"
            : "flex h-full min-h-0 w-full flex-col items-center justify-center gap-3 p-6 text-center";

      return (
        <div role="alert" data-lazy-placeholder="true" className={containerClass}>
          <p className="text-sm text-[var(--surface-text-muted)]">
            {effectiveErrorLabel}
          </p>
          {showReload && (
            <p className="max-w-sm text-xs leading-5 text-[var(--surface-text-muted)]">
              {this.props.staleHintLabel}
            </p>
          )}
          <div className="flex flex-wrap items-center justify-center gap-2">
            <Button
              type="button"
              variant="secondary"
              size="sm"
              label={this.props.retryLabel}
              onClick={this.handleRetry}
            />
            {showReload && (
              <Button
                type="button"
                variant="secondary"
                size="sm"
                label={this.props.reloadLabel}
                onClick={this.handleReload}
              />
            )}
            {this.props.onDismiss && (
              <Button
                type="button"
                variant="secondary"
                size="sm"
                label={this.props.dismissLabel}
                onClick={this.props.onDismiss}
              />
            )}
          </div>
        </div>
      );
    }

    const wrapperClass =
      this.props.variant === "panel"
        ? "h-full min-h-0 w-full"
        : this.props.variant === "canvas3d"
          ? "relative h-full min-h-0 w-full"
          : undefined;

    return (
      <div key={this.state.retryCount} className={wrapperClass}>
        {this.props.children}
      </div>
    );
  }
}

export interface LazyDomainBoundaryProps {
  children: ReactNode;
  domain?: DomainId;
  /**
   * Optional visibility flag for always-mounted panels (e.g. Workshop).
   * Returning from `false` to `true` after a load failure triggers a fresh retry
   * without remounting healthy instances.
   */
  active?: boolean;
  resetKey?: string | number | null;
  variant?: LazyBoundaryVariant;
  fallback?: ReactNode;
  errorLabel?: string;
  renderErrorLabel?: string;
  onDismiss?: () => void;
  dismissLabel?: string;
  /**
   * Whether pressing Escape once dismisses the overlay waiting/error shell.
   * Defaults to `true`. Set to `false` for mandatory first-run flows (e.g. the
   * beginner tutorial welcome dialog) that must never be skipped by a single Escape.
   */
  dismissOnEscape?: boolean;
  /**
   * Whether the overlay waiting shell renders a dismiss action while chunks are
   * still loading. Defaults to `true`. Set to `false` for mandatory first-run
   * overlays so only actual load failures (`OverlayErrorShell`) expose `onDismiss`.
   */
  dismissibleWhilePending?: boolean;
  modalOwner?: LazyOverlayModalOwner;
  onRetry?: () => void;
  onError?: (error: Error) => void;
}

export function LazyDomainBoundary({
  children,
  domain,
  active,
  resetKey,
  variant = "panel",
  fallback,
  errorLabel,
  renderErrorLabel,
  onDismiss,
  dismissLabel,
  dismissOnEscape = true,
  dismissibleWhilePending = true,
  modalOwner,
  onRetry,
  onError,
}: LazyDomainBoundaryProps) {
  const { t } = useI18n();
  const resolvedDismissLabel = dismissLabel ?? t("common_close");
  const suspenseFallback =
    variant === "overlay" ? (
      <OverlayPendingShell
        onDismiss={onDismiss}
        dismissLabel={resolvedDismissLabel}
        dismissOnEscape={dismissOnEscape}
        dismissibleWhilePending={dismissibleWhilePending}
        modalOwner={modalOwner}
        fallback={fallback}
      />
    ) : (
      fallback ?? <DelayedFallback variant={variant} />
    );

  return (
    <LazyErrorBoundaryInner
      domain={domain}
      active={active}
      resetKey={resetKey}
      variant={variant}
      errorLabel={errorLabel ?? t("resource_feedback_load_failed")}
      renderErrorLabel={renderErrorLabel}
      staleHintLabel={t("lazy_domain_stale_hint")}
      retryLabel={t("resources_retry")}
      reloadLabel={t("lazy_domain_reload_app")}
      dismissLabel={resolvedDismissLabel}
      dismissOnEscape={dismissOnEscape}
      modalOwner={modalOwner}
      onDismiss={onDismiss}
      onRetry={onRetry}
      onError={onError}
    >
      <Suspense fallback={suspenseFallback}>
        {children}
      </Suspense>
    </LazyErrorBoundaryInner>
  );
}
