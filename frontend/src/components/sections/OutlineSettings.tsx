import { useConverterStore } from "../../stores/converter";
import { canExtendOutline } from "../../stores/converter/sources";
import { useI18n } from "../../i18n/context";
import Checkbox from "../ui/Checkbox";
import Slider from "../ui/Slider";
import { dependentGroupClass } from "../ui/panelPrimitives";
import { WIKI_DOCS } from "../../utils/wikiDocs";

/**
 * Compute whether the "Enable Outline" checkbox should be disabled and, if
 * so, which i18n key explains why. Drives the decision matrix from
 * `tests/test_vector_outline_pipeline_properties.py`:
 *
 *   - D1–D4 / D7 / D8 (default supported rows): return `null` → enabled.
 *   - D5 (subscription / 8-Color Max edge combo): return
 *     `outline_enable_unsupported_subscription_combo`.
 *   - D6 (alpha channel unavailable): return
 *     `outline_enable_unsupported_alpha_unavailable`.
 *
 * Detecting D5 / D6 requires signals that are not currently exposed to the
 * UI (subscription state, alpha-channel detection on the uploaded asset).
 * Until those signals exist, every supported vector / non-vector flow
 * resolves to the supported branch and the checkbox is enabled. The
 * disable mechanism stays wired so a future change can flip the reason on
 * without re-touching the JSX.
 *
 * 决策矩阵驱动的 disabled 原因计算：
 *   - D1–D4/D7/D8 默认支持，返回 null（不禁用）。
 *   - D5/D6 命中时返回对应 i18n key（当前没有判定信号，恒为 null）。
 */
function computeOutlineDisabledReason(): string | null {
  // No D5 / D6 detection signals available today; default to enabled for
  // all currently supported decision-matrix rows.
  // 目前没有 D5/D6 判定信号，所有支持的决策矩阵行都返回 null。
  return null;
}

export default function OutlineSettings() {
  const { t } = useI18n();
  const outer = useConverterStore((s) => s.enable_outline);
  const outerWidth = useConverterStore((s) => s.outline_width);
  const inner = useConverterStore((s) => s.enable_inner_outline);
  const innerWidth = useConverterStore((s) => s.inner_outline_width);
  const setOuter = useConverterStore((s) => s.setEnableOutline);
  const setOuterWidth = useConverterStore((s) => s.setOutlineWidth);
  const setInner = useConverterStore((s) => s.setEnableInnerOutline);
  const setInnerWidth = useConverterStore((s) => s.setInnerOutlineWidth);
  const showThrough = useConverterStore(canExtendOutline);
  const through = useConverterStore((s) => s.outline_through_backing);
  const setThrough = useConverterStore((s) => s.setOutlineThroughBacking);
  const relief = useConverterStore((s) => s.enable_relief);
  const disabledReason = computeOutlineDisabledReason();
  const controls = [
    { label: "outline_enable", hint: "outline_enable_hint", widthLabel: "outline_width",
      enabled: outer, width: outerWidth, toggle: setOuter, resize: setOuterWidth },
    { label: "inner_outline_enable", hint: "inner_outline_enable_hint", widthLabel: "inner_outline_width_label",
      enabled: inner, width: innerWidth, toggle: setInner, resize: setInnerWidth },
  ] as const;

  return (
    <div className="flex flex-col gap-4">
      {controls.map(({ label, hint, widthLabel, enabled, width, toggle, resize }) => (
        <div key={label} className="flex flex-col gap-2">
          <Checkbox
            label={t(label)}
            checked={enabled}
            onChange={toggle}
            disabled={disabledReason !== null}
            tooltip={t(disabledReason ?? hint)}
            wikiPath={WIKI_DOCS.outline}
          />
          {enabled && (
            <div className={dependentGroupClass}>
              <Slider
                label={t(widthLabel)}
                tooltip={t("outline_width_hint")}
                wikiPath={WIKI_DOCS.outline}
                value={width}
                min={0.5}
                max={10.0}
                step={0.1}
                unit="mm"
                onChange={resize}
              />
            </div>
          )}
        </div>
      ))}
      {showThrough && (
        <Checkbox
          label={t("outline_through_backing_label")}
          appearance="checkbox"
          checked={through}
          onChange={setThrough}
          tooltip={t(through ? "outline_through_on" : "outline_through_off") +
            (relief ? " " + t("outline_through_relief") : "")}
        />
      )}
    </div>
  );
}
