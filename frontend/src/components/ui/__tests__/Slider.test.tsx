/**
 * Slider value-preservation regression tests.
 *
 * Background: native `<input type="range">` anchors its step grid to `min`,
 * so min=0.2/step=0.08 emits values like 0.2, 0.28, 0.36, ..., 3.48. A
 * previous implementation re-aligned these to a 0-anchored grid (multiples
 * of `step`), which systematically bumped every drag emission up by half a
 * step (e.g. 1.16 → 1.20, 1.24 → 1.28). Users perceived that as the slider
 * "auto-adding 0.08" every time they released it. The current Slider only
 * clamps to [min, max] and rounds to the step's display precision, so the
 * native-emitted value is preserved.
 *
 * 背景：原生 `<input type="range">` 的 step 网格以 `min` 为锚点，
 * min=0.2/step=0.08 会发出 0.2、0.28、0.36…3.48 等值。旧实现把这些值重新对齐
 * 到以 0 为锚点的网格（step 的整数倍），结果每次拖动都会被向上平移半格
 * （例如 1.16→1.20、1.24→1.28），用户感觉"一松手就自动加 0.08"。现在的
 * Slider 只做 [min, max] 夹紧与按 step 小数位取整，保留浏览器原生值。
 */

import { describe, it, expect, vi } from "vitest";
import { useState } from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { useStore } from "zustand";
import { converterDocumentHistory as history, useConverterStore as converter } from "../../../stores/converter";
import Slider from "../Slider";

describe("Slider value preservation", () => {
  it("range onChange preserves the browser-emitted value without shifting up half a step", () => {
    const onChange = vi.fn();
    render(
      <Slider
        label="Thickness"
        value={1.2}
        min={0.2}
        max={3.5}
        step={0.08}
        onChange={onChange}
      />,
    );

    const range = screen.getByLabelText("Thickness") as HTMLInputElement;

    // Native range with min=0.2, step=0.08 emits values like 1.16 / 1.24
    // (= 0.2 + n*0.08). These must pass through unchanged — re-aligning
    // them to a 0-anchored grid would bump every emission up by half a
    // step and feel like an "auto +0.08" on release.
    fireEvent.change(range, { target: { value: "1.16" } });
    expect(onChange.mock.calls.at(-1)?.[0]).toBeCloseTo(1.16, 10);

    fireEvent.change(range, { target: { value: "1.24" } });
    expect(onChange.mock.calls.at(-1)?.[0]).toBeCloseTo(1.24, 10);

    fireEvent.change(range, { target: { value: "0.2" } });
    expect(onChange.mock.calls.at(-1)?.[0]).toBeCloseTo(0.2, 10);
  });

  it("text input commit preserves precise values without snapping to the step grid", () => {
    // Regression: previously the text input also force-snapped to the step
    // grid, so typing 1.5 became 1.52. The text input is the precise-entry
    // path; it must only clamp to [min, max] and round to display precision.
    // 回归：此前文本输入也会强制对齐到 step 网格，导致手动输入 1.5 变成
    // 1.52。文本框作为精确输入路径，仅做 [min, max] 夹紧与显示精度圆整。
    const onChange = vi.fn();
    render(
      <Slider
        label="Thickness"
        value={1.2}
        min={0.2}
        max={3.5}
        step={0.08}
        onChange={onChange}
      />,
    );

    const text = screen.getByLabelText("Thickness value") as HTMLInputElement;

    fireEvent.focus(text);
    fireEvent.change(text, { target: { value: "1.5" } });
    fireEvent.blur(text);
    expect(onChange.mock.calls.at(-1)?.[0]).toBeCloseTo(1.5, 10);

    fireEvent.focus(text);
    fireEvent.change(text, { target: { value: "3.5" } });
    fireEvent.blur(text);
    expect(onChange.mock.calls.at(-1)?.[0]).toBeCloseTo(3.5, 10);

    fireEvent.focus(text);
    fireEvent.change(text, { target: { value: "1.17" } });
    fireEvent.blur(text);
    // 1.17 rounded to 2 decimals (step=0.08 has 2 decimals) stays 1.17,
    // not snapped to the nearest 0.08 multiple.
    expect(onChange.mock.calls.at(-1)?.[0]).toBeCloseTo(1.17, 10);
  });

  it("uses an optional text normalizer for both the emitted and displayed value", () => {
    const onChange = vi.fn();
    render(
      <Slider
        label="Thickness"
        value={0.32}
        min={0.24}
        max={3.44}
        step={0.08}
        onChange={onChange}
        normalizeTextValue={() => 0.32}
      />,
    );

    const text = screen.getByLabelText("Thickness value") as HTMLInputElement;
    fireEvent.focus(text);
    fireEvent.change(text, { target: { value: "0.36" } });
    fireEvent.blur(text);

    expect(onChange).toHaveBeenLastCalledWith(0.32);
    expect(text).toHaveValue("0.32");
  });

  it("passes the unrounded clamped value to normalizeTextValue without double rounding", () => {
    const onChange = vi.fn();
    const normalizeTextValue = vi.fn((v: number) => Math.floor(v / 0.02 + 0.5) * 0.02);
    render(
      <Slider
        label="Coating"
        value={0.08}
        min={0.04}
        max={0.2}
        step={0.02}
        displayDecimals={2}
        onChange={onChange}
        normalizeTextValue={normalizeTextValue}
      />,
    );

    const text = screen.getByLabelText("Coating value") as HTMLInputElement;
    fireEvent.focus(text);
    fireEvent.change(text, { target: { value: "0.189" } });
    fireEvent.blur(text);

    expect(normalizeTextValue).toHaveBeenLastCalledWith(0.189);
    expect(onChange.mock.calls.at(-1)?.[0]).toBeCloseTo(0.18, 10);

    fireEvent.focus(text);
    fireEvent.change(text, { target: { value: "0.149" } });
    fireEvent.blur(text);

    expect(normalizeTextValue).toHaveBeenLastCalledWith(0.149);
    expect(onChange.mock.calls.at(-1)?.[0]).toBeCloseTo(0.14, 10);
  });

  it("clamps text input into [min, max]", () => {
    const onChange = vi.fn();
    render(
      <Slider
        label="Thickness"
        value={1.2}
        min={0.2}
        max={3.5}
        step={0.08}
        onChange={onChange}
      />,
    );

    const text = screen.getByLabelText("Thickness value") as HTMLInputElement;

    fireEvent.focus(text);
    fireEvent.change(text, { target: { value: "9.9" } });
    fireEvent.blur(text);
    expect(onChange.mock.calls.at(-1)?.[0]).toBeLessThanOrEqual(3.5);

    fireEvent.focus(text);
    fireEvent.change(text, { target: { value: "-5" } });
    fireEvent.blur(text);
    expect(onChange.mock.calls.at(-1)?.[0]).toBeGreaterThanOrEqual(0.2);
  });

  it("keeps the everyday range bounded while allowing larger precise values", () => {
    const onChange = vi.fn();
    function ControlledSlider() {
      const [value, setValue] = useState(30000);
      return (
        <Slider
          label="Large format width"
          value={value}
          min={10}
          max={400}
          inputMax={Number.POSITIVE_INFINITY}
          step={1}
          onChange={(next) => {
            onChange(next);
            setValue(next);
          }}
          unit="mm"
        />
      );
    }

    render(
      <ControlledSlider />,
    );

    const range = screen.getByRole("slider", { name: "Large format width" }) as HTMLInputElement;
    const text = screen.getByRole("textbox", { name: "Large format width value" }) as HTMLInputElement;
    expect(range).toHaveAttribute("max", "400");
    expect(range).toHaveValue("400");
    expect(text).toHaveValue("30000");

    fireEvent.focus(text);
    fireEvent.change(text, { target: { value: "10000" } });
    fireEvent.blur(text);
    expect(onChange).toHaveBeenLastCalledWith(10000);
    expect(text).toHaveValue("10000");
  });

  it("keeps a focused draft until Escape and commits Enter exactly once", () => {
    const onChange = vi.fn();
    const slider = (value: number) => <Slider label="Size" min={1} max={100} step={0.1} value={value} onChange={onChange} />;
    const view = render(slider(5));
    const text = screen.getByRole("textbox");
    act(() => text.focus());
    fireEvent.change(text, { target: { value: "12." } });
    view.rerender(slider(7));
    expect(text).toHaveValue("12.");
    fireEvent.keyDown(text, { key: "Escape" });
    expect(text).toHaveValue("7.0");
    expect(onChange).not.toHaveBeenCalled();
    act(() => text.focus());
    fireEvent.change(text, { target: { value: "12.3" } });
    fireEvent.keyDown(text, { key: "Enter" });
    expect(onChange).toHaveBeenCalledExactlyOnceWith(12.3);
  });

  it("passes through already-aligned values unchanged", () => {
    const onChange = vi.fn();
    render(
      <Slider
        label="Gap"
        value={0.84}
        min={0.4}
        max={2.0}
        step={0.02}
        onChange={onChange}
      />,
    );

    const range = screen.getByLabelText("Gap") as HTMLInputElement;
    fireEvent.change(range, { target: { value: "0.86" } });
    expect(onChange.mock.calls.at(-1)?.[0]).toBeCloseTo(0.86, 10);
  });
});

it("drags unlocked quantization from 256 to 8192 in one undo step without nested updates", async () => {
  const original = converter.getState();
  converter.setState({ quantize_colors_unlocked: true, quantize_colors: 256 });
  history.reset();
  const updates = vi.fn();
  const unsubscribe = history.store.subscribe(updates);
  const errors: string[] = [];
  const capture = (event: ErrorEvent) => errors.push(event.message);
  window.addEventListener("error", capture);
  function Quantization() {
    const value = converter(state => state.quantize_colors);
    const position = useStore(history.store, state => state.position);
    return <div data-position={position}>
      <Slider label="Colors" min={8} max={8192} step={8} value={value} onChange={converter.getState().setQuantizeColors} />
    </div>;
  }
  const view = render(<Quantization />);
  try {
    const slider = screen.getByRole("slider");
    const text = screen.getByRole("textbox");
    fireEvent.pointerDown(slider);
    for (let value = 264; value <= 8192; value += 8) {
      fireEvent.input(slider, { target: { value: String(value) } });
      if (value === 4096) expect(text).toHaveValue("4096");
    }
    fireEvent.pointerUp(slider);
    expect(errors.filter(message => /#185|maximum update depth/i.test(message))).toEqual([]);
    expect(text).toHaveValue("8192");
    expect(updates.mock.calls.length).toBeLessThanOrEqual(2);
    await act(() => history.undo());
    expect(text).toHaveValue("256");
    expect(history.store.getState().canUndo).toBe(false);
    await act(() => history.redo());
    expect(text).toHaveValue("8192");
    fireEvent.keyDown(slider, { key: "ArrowLeft" });
    fireEvent.input(slider, { target: { value: "8184" } });
    fireEvent.keyUp(slider, { key: "ArrowLeft" });
    expect(text).toHaveValue("8184");
    await act(() => history.undo());
    expect(text).toHaveValue("8192");
  } finally {
    window.removeEventListener("error", capture);
    unsubscribe();
    view.unmount();
    converter.setState(original, true);
    history.reset();
  }
});
