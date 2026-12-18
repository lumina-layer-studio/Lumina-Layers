import React from "react";

interface V3PluginErrorBoundaryProps {
  pluginId: string;
  children: React.ReactNode;
  onError?: (error: Error) => void;
}

interface V3PluginErrorBoundaryState {
  error: Error | null;
}

export class V3PluginErrorBoundary extends React.Component<
  V3PluginErrorBoundaryProps,
  V3PluginErrorBoundaryState
> {
  constructor(props: V3PluginErrorBoundaryProps) {
    super(props);
    this.state = { error: null };
  }

  static getDerivedStateFromError(error: Error): V3PluginErrorBoundaryState {
    return { error };
  }

  componentDidCatch(error: Error): void {
    this.props.onError?.(error);
  }

  render() {
    if (this.state.error) {
      return (
        <div
          role="alert"
          className="rounded-md bg-[var(--surface-well)] p-3 text-sm text-[var(--text-primary)]"
        >
          <p className="font-medium">
            {this.props.pluginId}: Plugin view failed to render
          </p>
          <p className="mt-1 text-xs text-[var(--text-secondary)]">
            {this.state.error.message}
          </p>
        </div>
      );
    }
    return this.props.children;
  }
}
