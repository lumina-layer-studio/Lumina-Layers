import { fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { describe, expect, it } from "vitest";
import Slider from "../components/ui/Slider";

function Harness() {
  const [value, setValue] = useState(5);
  return <Slider label="Material layers" min={5} max={30} step={1} scale="logarithmic"
    value={value} onChange={setValue} />;
}

describe("logarithmic layer slider", () => {
  it("uses geometric rather than arithmetic spacing and shows the real layer count", () => {
    render(<Harness />);
    const range = screen.getByRole<HTMLInputElement>("slider", { name: "Material layers" });
    const numeric = screen.getByRole<HTMLInputElement>("textbox", { name: "Material layers value" });
    fireEvent.change(range, { target: { value: "500" } });
    expect(numeric.value).toBe("12");
    expect(range.getAttribute("aria-valuemin")).toBe("5");
    expect(range.getAttribute("aria-valuemax")).toBe("30");
    expect(range.getAttribute("aria-valuenow")).toBe("12");
    expect(range.getAttribute("aria-valuetext")).toBe("12");
    fireEvent.change(range, { target: { value: "1000" } });
    expect(numeric.value).toBe("30");
  });

  it("retains integer keyboard steps, end points and exact numeric entry", () => {
    render(<Harness />);
    const range = screen.getByRole<HTMLInputElement>("slider", { name: "Material layers" });
    const numeric = screen.getByRole<HTMLInputElement>("textbox", { name: "Material layers value" });
    fireEvent.keyDown(range, { key: "End" });
    expect(numeric.value).toBe("30");
    fireEvent.keyDown(range, { key: "ArrowLeft" });
    expect(numeric.value).toBe("29");
    fireEvent.focus(numeric);
    fireEvent.change(numeric, { target: { value: "13" } });
    fireEvent.blur(numeric);
    expect(range.getAttribute("aria-valuenow")).toBe("13");
    fireEvent.keyDown(range, { key: "ArrowRight" });
    expect(numeric.value).toBe("14");
    fireEvent.keyDown(range, { key: "Home" });
    fireEvent.keyUp(range, { key: "Home" });
    expect(numeric.value).toBe("5");
  });
});
