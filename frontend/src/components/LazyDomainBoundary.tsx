import { Component, Suspense, useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import { useI18n } from "../i18n/context";
import {
  getDomainSnapshot,
  isLikelyStaleChunkError,
  resetFailedDomain,
  retryDomain,
  type DomainId,
} from "../domains/loaderRegistry";
import { useDialogFocusTrap } from "../hooks/useDialogFocusTrap";
import Button from "./ui/Button";

export type LazyBoundaryVariant = "panel" | "widget" | "overlay" | "canvas3d";

interface DelayedFallbackProps {
  variant: LazyBoundaryVariant;
  delayMs?: number;
  onDismiss?: () => void;
}

/**
 * Theme-aware, layout-stable Suspense fallback.
 * Delays visual indicator slightly so local / prefetched chunks transition
 * without any flash or white-screen flicker.
 * For overlays, also listens to Escape while suspended so users are never trapped.
 */
function DelayedFallback({ variant, delayMs = 150, onDismiss }: DelayedFallbackProps) {
  const { t } = useI18n();
  const [visible, setVisible] = useState(false);

  useEffect(() => {
    const timer = window.setTimeout(() => setVisible(true), delayMs);
    return () => window.clearTimeout(timer);
  }, [delayMs]);

  useEffect(() => {
    if (variant !== "overlay" || !onDismiss) return;
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        onDismiss();
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [variant, onDismiss]);

  if (variant === "overlay") {
    if (!visible) {
      return null;
    }
    return (
      <div
        role="status"
        aria-live="polite"
        data-lazy-placeholder="true"
        className="fixed inset-0 z-[70] flex items-center justify-center backdrop-blur-[1px]"
      >
        <div
          className="flex items-center gap-2.5 rounded-xl border px-4 py-3 text-sm shadow-lg"
          style={{
            background: "var(--surface-panel-strong)",
            borderColor: "var(--surface-outline)",
            color: "var(--surface-text-muted)",
          }}
        >
          <span
            aria-hidden="true"
            className="h-4 w-4 animate-spin rounded-full border-2 border-blue-500/30 border-t-blue-500"
          />
          <span>{t("common_loading")}</span>
        </div>
      </div>
    );
  }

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

interface OverlayErrorShellProps {
  errorLabel: string;
  staleHintLabel: string;
  retryLabel: string;
  reloadLabel: string;
  dismissLabel: string;
  showReload: boolean;
  onRetry: () => void;
  onReload: () => void;
  onDismiss?: () => void;
}

function OverlayErrorShell({
  errorLabel,
  staleHintLabel,
  retryLabel,
  reloadLabel,
  dismissLabel,
  showReload,
  onRetry,
  onReload,
  onDismiss,
}: OverlayErrorShellProps) {
  const dialogRef = useRef<HTMLDivElement>(null);
  useDialogFocusTrap(dialogRef, true);

  useEffect(() => {
    if (!onDismiss) return;
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        onDismiss();
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [onDismiss]);

  return (
    <div
      className="fixed inset-0 z-[90] flex items-center justify-center p-4 backdrop-blur-sm"
      data-testid="lazy-overlay-error"
    >
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        className="w-full max-w-sm rounded-2xl border p-5 text-center shadow-2xl"
        style={{
          background: "var(--surface-panel-strong)",
          borderColor: "var(--surface-outline)",
        }}
      >
        <div role="alert" className="space-y-2">
          <p className="text-sm font-medium text-[var(--surface-text-strong)]">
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
  resetKey?: string | number | null;
  variant: LazyBoundaryVariant;
  errorLabel: string;
  renderErrorLabel?: string;
  staleHintLabel: string;
  retryLabel: string;
  reloadLabel: string;
  dismissLabel: string;
  onDismiss?: () => void;
  onRetry?: () => void;
  onError?: (error: Error) => void;
  children: ReactNode;
}

interface ErrorBoundaryInnerState {
  hasError: boolean;
  caughtError: Error | null;
  retryCount: number;
}

class LazyErrorBoundaryInner extends Component<
  ErrorBoundaryInnerProps,
  ErrorBoundaryInnerState
> {
  constructor(props: ErrorBoundaryInnerProps) {
    super(props);
    this.state = { hasError: false, caughtError: null, retryCount: 0 };
  }

  static getDerivedStateFromError(error: Error): Partial<ErrorBoundaryInnerState> {
    return { hasError: true, caughtError: error };
  }

  componentDidCatch(error: Error) {
    this.props.onError?.(error);
  }

  componentDidMount() {
    if (this.props.domain) {
      resetFailedDomain(this.props.domain);
    }
  }

  componentDidUpdate(prevProps: ErrorBoundaryInnerProps) {
    const resetChanged = prevProps.resetKey !== this.props.resetKey;
    const domainChanged = prevProps.domain !== this.props.domain;
    if (resetChanged || domainChanged) {
      if (this.state.hasError && prevProps.domain) {
        resetFailedDomain(prevProps.domain);
      }
      if (this.props.domain) {
        resetFailedDomain(this.props.domain);
      }
      if (this.state.hasError) {
        this.setState({ hasError: false, caughtError: null });
      }
    }
  }

  componentWillUnmount() {
    if (this.state.hasError && this.props.domain) {
      resetFailedDomain(this.props.domain);
    }
  }

  handleRetry = () => {
    if (this.props.domain) {
      retryDomain(this.props.domain);
    }
    this.props.onRetry?.();
    this.setState((prev) => ({
      hasError: false,
      caughtError: null,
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
        <div role="alert" className={containerClass}>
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
  resetKey?: string | number | null;
  variant?: LazyBoundaryVariant;
  fallback?: ReactNode;
  errorLabel?: string;
  renderErrorLabel?: string;
  onDismiss?: () => void;
  dismissLabel?: string;
  onRetry?: () => void;
  onError?: (error: Error) => void;
}

export function LazyDomainBoundary({
  children,
  domain,
  resetKey,
  variant = "panel",
  fallback,
  errorLabel,
  renderErrorLabel,
  onDismiss,
  dismissLabel,
  onRetry,
  onError,
}: LazyDomainBoundaryProps) {
  const { t } = useI18n();
  return (
    <LazyErrorBoundaryInner
      domain={domain}
      resetKey={resetKey}
      variant={variant}
      errorLabel={errorLabel ?? t("resource_feedback_load_failed")}
      renderErrorLabel={renderErrorLabel}
      staleHintLabel={t("lazy_domain_stale_hint")}
      retryLabel={t("resources_retry")}
      reloadLabel={t("lazy_domain_reload_app")}
      dismissLabel={dismissLabel ?? t("common_close")}
      onDismiss={onDismiss}
      onRetry={onRetry}
      onError={onError}
    >
      <Suspense fallback={fallback ?? <DelayedFallback variant={variant} onDismiss={onDismiss} />}>
        {children}
      </Suspense>
    </LazyErrorBoundaryInner>
  );
}
