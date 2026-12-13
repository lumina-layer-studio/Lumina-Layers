/**
 * TAB widget map integrity.
 *
 * Feature: granular-floating-widgets, Property 1: TAB 页面过滤正确性
 * **Validates: Requirements 1.2, 2.4, 3.5, 5.2**
 *
 * The workspace shows ``WIDGET_REGISTRY`` entries whose id is listed in
 * ``TAB_WIDGET_MAP[tab]``. That only shows the intended set when every listed
 * id has exactly one registry entry and no tab lists an id twice.
 */

import { describe, it, expect } from "vitest";
import { WIDGET_REGISTRY, TAB_WIDGET_MAP } from "../stores/widgetStore";
import type { TabId } from "../types/widget";

describe("Property 1: TAB_WIDGET_MAP resolves to registry widgets", () => {
  it.each(Object.keys(TAB_WIDGET_MAP) as TabId[])(
    "%s lists unique widgets that each have one registry entry",
    (tabId) => {
      const ids = TAB_WIDGET_MAP[tabId];
      expect(new Set(ids).size).toBe(ids.length);
      for (const id of ids) {
        expect(WIDGET_REGISTRY.filter((entry) => entry.id === id)).toHaveLength(1);
      }
    },
  );
});
