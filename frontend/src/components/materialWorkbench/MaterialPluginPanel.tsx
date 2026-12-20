import { useEffect, useRef } from "react";
import { useWidgetStore } from "../../stores/widgetStore";
import { workshopV3Runtime } from "../../workshop/v3/loader";
import { useMaterialTabs } from "../../workshop/v3/useMaterialTabs";
import { V3PluginErrorBoundary } from "../../workshop/v3/V3PluginErrorBoundary";

function PluginView({ moduleId }: { moduleId: string }) {
  const container = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (container.current) return workshopV3Runtime.mount(moduleId, "materials.tab", container.current);
  }, [moduleId]);
  return <div className="h-full overflow-auto overscroll-contain" ref={container} />;
}

export default function MaterialPluginPanel({ tabId }: { tabId: string }) {
  const tab = useMaterialTabs().find(item => `material-plugin:${item.qualifiedId}` === tabId);
  useEffect(() => {
    const state = useWidgetStore.getState();
    if (!tab && state.activeTab === tabId) state.setActiveTab("material-measurements");
  }, [tab, tabId]);

  return tab && (
    <V3PluginErrorBoundary key={tab.instanceKey} pluginId={tab.moduleId}>
      <PluginView moduleId={tab.moduleId} />
    </V3PluginErrorBoundary>
  );
}
