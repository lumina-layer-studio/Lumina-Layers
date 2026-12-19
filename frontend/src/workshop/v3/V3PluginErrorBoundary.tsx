import React from "react";
import { useSettingsStore } from "../../stores/settingsStore";

interface V3PluginErrorBoundaryProps {
  pluginId: string;
  children: React.ReactNode;
  onError?: (error: Error) => void;
  fallbackTitle?: string;
}

interface V3PluginErrorBoundaryInnerProps extends V3PluginErrorBoundaryProps {
  resolvedErrorTitle: string;
}

interface V3PluginErrorBoundaryState {
  error: Error | null;
}

class V3PluginErrorBoundaryInner extends React.Component<
  V3PluginErrorBoundaryInnerProps,
  V3PluginErrorBoundaryState
> {
  constructor(props: V3PluginErrorBoundaryInnerProps) {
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
          <p className="font-medium">{this.props.resolvedErrorTitle}</p>
          <p className="mt-1 text-xs text-[var(--text-secondary)]">
            {this.state.error.message}
          </p>
        </div>
      );
    }
    return this.props.children;
  }
}

export const V3PluginErrorBoundary: React.FC<V3PluginErrorBoundaryProps> = ({
  pluginId,
  children,
  onError,
  fallbackTitle,
}) => {
  const language = useSettingsStore((s) => s.language);
  const template =
    fallbackTitle ??
    (language === "zh"
      ? "{pluginId}：插件视图渲染失败"
      : "{pluginId}: Plugin view failed to render");
  const resolvedErrorTitle = template.replace("{pluginId}", pluginId);

  return (
    <V3PluginErrorBoundaryInner
      pluginId={pluginId}
      onError={onError}
      resolvedErrorTitle={resolvedErrorTitle}
    >
      {children}
    </V3PluginErrorBoundaryInner>
  );
};
