import { Component, Suspense, useEffect, useState } from "react";
import type { ReactNode } from "react";
import { useI18n } from "../i18n/context";
import Button from "./ui/Button";

export type LazyBoundaryVariant = "panel" | "widget" | "overlay";

interface DelayedFallbackProps {
  variant: LazyBoundaryVariant;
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

  if (variant === "overlay") {
    return null;
  }

  if (variant === "widget") {
    return (
      <div
        role="status"
        aria-live="polite"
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
      className="flex h-full min-h-0 w-full items-center justify-center bg-transparent"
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

interface ErrorBoundaryInnerProps {
  resetKey?: string | number | null;
  variant: LazyBoundaryVariant;
  errorLabel: string;
  retryLabel: string;
  children: ReactNode;
}

interface ErrorBoundaryInnerState {
  hasError: boolean;
  retryCount: number;
}

class LazyErrorBoundaryInner extends Component<
  ErrorBoundaryInnerProps,
  ErrorBoundaryInnerState
> {
  constructor(props: ErrorBoundaryInnerProps) {
    super(props);
    this.state = { hasError: false, retryCount: 0 };
  }

  static getDerivedStateFromError(): Partial<ErrorBoundaryInnerState> {
    return { hasError: true };
  }

  componentDidUpdate(prevProps: ErrorBoundaryInnerProps) {
    if (this.state.hasError && prevProps.resetKey !== this.props.resetKey) {
      this.setState({ hasError: false });
    }
  }

  handleRetry = () => {
    this.setState((prev) => ({ hasError: false, retryCount: prev.retryCount + 1 }));
  };

  render() {
    if (this.state.hasError) {
      if (this.props.variant === "overlay") {
        return null;
      }
      const containerClass =
        this.props.variant === "widget"
          ? "flex min-h-24 w-full flex-col items-center justify-center gap-2 px-3 py-4 text-center"
          : "flex h-full min-h-0 w-full flex-col items-center justify-center gap-3 p-6 text-center";
      return (
        <div role="alert" className={containerClass}>
          <p className="text-sm text-[var(--surface-text-muted)]">
            {this.props.errorLabel}
          </p>
          <Button
            type="button"
            variant="secondary"
            size="sm"
            label={this.props.retryLabel}
            onClick={this.handleRetry}
          />
        </div>
      );
    }

    return <div key={this.state.retryCount} className={this.props.variant === "panel" ? "h-full min-h-0 w-full" : undefined}>{this.props.children}</div>;
  }
}

export interface LazyDomainBoundaryProps {
  children: ReactNode;
  resetKey?: string | number | null;
  variant?: LazyBoundaryVariant;
  fallback?: ReactNode;
}

export function LazyDomainBoundary({
  children,
  resetKey,
  variant = "panel",
  fallback,
}: LazyDomainBoundaryProps) {
  const { t } = useI18n();
  return (
    <LazyErrorBoundaryInner
      resetKey={resetKey}
      variant={variant}
      errorLabel={t("resource_feedback_load_failed")}
      retryLabel={t("resources_retry")}
    >
      <Suspense fallback={fallback ?? <DelayedFallback variant={variant} />}>
        {children}
      </Suspense>
    </LazyErrorBoundaryInner>
  );
}
