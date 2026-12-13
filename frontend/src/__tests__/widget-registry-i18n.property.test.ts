/**
 * Property-Based Test: WIDGET_REGISTRY titleKey 与 i18n 一致性
 * WIDGET_REGISTRY titleKey consistency with i18n translations.
 *
 * Feature: granular-floating-widgets, Property 3: WIDGET_REGISTRY titleKey 与 i18n 一致性
 * **Validates: Requirements 8.1, 8.3**
 *
 * For any entry in WIDGET_REGISTRY, its titleKey should exist in the
 * translations object and contain both zh and en translation values
 * (non-empty strings).
 */

import { describe, it, expect } from 'vitest';
import { WIDGET_REGISTRY } from '../stores/widgetStore';
import { translations } from '../i18n/translations';

describe('Granular Floating Widgets — Property-Based Tests', () => {
  // Feature: granular-floating-widgets, Property 3: WIDGET_REGISTRY titleKey 与 i18n 一致性
  describe('Property 3: WIDGET_REGISTRY titleKey 与 i18n 一致性', () => {
    it.each(WIDGET_REGISTRY.map((entry) => [entry.id, entry.titleKey]))(
      '%s titleKey %s has non-empty zh and en translations',
      (_id, titleKey) => {
        // **Validates: Requirements 8.1, 8.3**
        expect(translations).toHaveProperty(titleKey);
        const translation = translations[titleKey];
        expect(typeof translation.zh).toBe('string');
        expect(translation.zh.length).toBeGreaterThan(0);
        expect(typeof translation.en).toBe('string');
        expect(translation.en.length).toBeGreaterThan(0);
      },
    );
  });
});
