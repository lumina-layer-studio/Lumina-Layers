import { useSyncExternalStore } from "react";
import { workshopV3Registry } from "./registry";

const subscribe = (listener: () => void) => workshopV3Registry.subscribe(listener);

export function useWorkspaceTabs() {
  useSyncExternalStore(subscribe, workshopV3Registry.getRevision);
  return workshopV3Registry.listBySlot("workspace.tab");
}
