import { useEffect, useRef } from "react";
import { useWidgetStore } from "../../stores/widgetStore";
import { workshopV3Runtime } from "./loader";
import { useWorkspaceTabs } from "./useWorkspaceTabs";
import { V3PluginErrorBoundary } from "./V3PluginErrorBoundary";

function PluginView({ moduleId }: { moduleId: string }) {
  const container = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (container.current) return workshopV3Runtime.mount(moduleId, "workspace.tab", container.current);
  }, [moduleId]);
  return <div className="h-full min-h-0 w-full overflow-auto overscroll-contain" ref={container} />;
}

export default function WorkshopPluginPanel({ tabId }: { tabId: string }) {
  const tab = useWorkspaceTabs().find((item) => `workshop-plugin:${item.qualifiedId}` === tabId);
  useEffect(() => {
    const state = useWidgetStore.getState();
    if (!tab && state.activeTab === tabId) state.setActiveTab("workshop");
  }, [tab, tabId]);

  return tab && (
    <V3PluginErrorBoundary key={tab.instanceKey} pluginId={tab.moduleId}>
      <PluginView moduleId={tab.moduleId} />
    </V3PluginErrorBoundary>
  );
}
