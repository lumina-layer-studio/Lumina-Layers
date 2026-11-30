import { fireEvent, render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"

import VectorizerPanel from "../components/VectorizerPanel"
import { useVectorizerStore } from "../stores/vectorizerStore"

vi.mock("../i18n/context", () => ({
  useI18n: () => ({ t: (key: string) => key, lang: "zh" as const }),
}))

const RESULT = {
  status: "ok",
  message: "",
  svg_url: "/files/vectorized.svg",
  width: 100,
  height: 80,
  num_shapes: 12,
  num_colors: 4,
  palette: ["#111111", "#222222"],
}

function renderWithResult(imageFile: File | null = null): HTMLElement {
  useVectorizerStore.setState({
    imageFile,
    imagePreviewUrl: "/files/source.png",
    result: RESULT,
    isProcessing: false,
    error: null,
  })
  render(<VectorizerPanel />)
  return screen.getByRole("slider", { name: "vec.compare_slider" })
}

describe("VectorizerPanel comparison slider", () => {
  beforeEach(() => {
    useVectorizerStore.getState().reset()
  })

  it("wipes between the original and the vectorized SVG", () => {
    const divider = renderWithResult()

    expect(screen.getByAltText("vec.original")).toHaveAttribute("src", "/files/source.png")
    expect(screen.getByAltText("vec.svg_preview")).toHaveAttribute("src", "/files/vectorized.svg")
    expect(divider).toHaveStyle({ left: "50%" })
    // The overlay palette comes from tokens, not raw colours.
    expect(divider).toHaveClass("image-compare-divider")
    expect(divider.firstElementChild).toHaveClass("image-compare-divider-line")
    expect(screen.getByTestId("zoom-viewport-comparison")).toHaveStyle({
      clipPath: "inset(0 0 0 50%)",
    })
  })

  it("moves the split when the divider is dragged", () => {
    const divider = renderWithResult()
    const wrapper = divider.parentElement as HTMLElement
    vi.spyOn(wrapper, "getBoundingClientRect").mockReturnValue({
      left: 0, top: 0, width: 400, height: 300,
      right: 400, bottom: 300, x: 0, y: 0, toJSON: () => ({}),
    } as DOMRect)

    fireEvent.pointerDown(divider, { button: 0, pointerId: 3, pointerType: "touch", isPrimary: true, clientX: 200 })
    expect(divider).toHaveStyle({ left: "50%" })
    fireEvent.pointerMove(divider, { pointerId: 3, clientX: 100 })
    expect(divider).toHaveStyle({ left: "25%" })
    expect(screen.getByTestId("zoom-viewport-comparison")).toHaveStyle({
      clipPath: "inset(0 0 0 25%)",
    })
    fireEvent.pointerDown(divider, { button: 0, pointerId: 4, pointerType: "touch", isPrimary: false, clientX: 200 })
    fireEvent.pointerMove(divider, { pointerId: 4, clientX: 300 })
    expect(divider).toHaveStyle({ left: "25%" })
    fireEvent.pointerMove(divider, { pointerId: 3, clientX: 900 })
    expect(divider).toHaveStyle({ left: "100%" })
    fireEvent.pointerUp(divider, { pointerId: 3, clientX: 900 })
  })

  it("continues adjusting with the keyboard immediately after a drag", async () => {
    const user = userEvent.setup()
    const divider = renderWithResult()
    vi.spyOn(divider.parentElement!, "getBoundingClientRect").mockReturnValue(new DOMRect(40, 60, 320, 300))
    screen.getByRole("button", { name: "zoom_reset" }).focus()

    fireEvent.pointerDown(divider, { button: 0, pointerId: 3, clientX: 200 })
    fireEvent.pointerMove(divider, { pointerId: 3, clientX: 120 })
    fireEvent.pointerUp(divider, { pointerId: 3, clientX: 120 })
    expect(divider).toHaveFocus()
    expect(divider).toHaveAttribute("aria-valuenow", "25")

    await user.keyboard("{ArrowLeft}")
    expect(divider).toHaveAttribute("aria-valuenow", "23")
    await user.keyboard("{Shift>}{ArrowRight}{/Shift}")
    expect(divider).toHaveAttribute("aria-valuenow", "33")
    await user.keyboard("{Home}")
    expect(divider).toHaveStyle({ left: "0%" })
    await user.keyboard("{End}")
    expect(divider).toHaveStyle({ left: "100%" })
  })

  it("zooms both images once around the cursor when the wheel hits the divider", () => {
    const divider = renderWithResult()
    const original = screen.getByAltText("vec.original")
    const svg = screen.getByAltText("vec.svg_preview")
    vi.spyOn(divider, "getBoundingClientRect").mockReturnValue(new DOMRect(144, 0, 32, 300))

    const wheel = new WheelEvent("wheel", {
      bubbles: true, cancelable: true, clientX: 160, clientY: 80, deltaY: -6.25, deltaMode: 1,
    })
    fireEvent(divider, wheel)

    expect(wheel.defaultPrevented).toBe(true)
    expect(original).toHaveStyle({ transform: "translate(-16px, -8px) scale(1.1)" })
    expect(svg.style.transform).toBe(original.style.transform)
    expect(divider).toHaveAttribute("aria-valuenow", "50")
  })

  it("accepts vertical arrow keys when reached by Tab and announces the visible percentage", async () => {
    const user = userEvent.setup()
    const divider = renderWithResult()
    screen.getByRole("button", { name: "zoom_reset" }).focus()
    await user.tab()
    expect(divider).toHaveFocus()
    await user.keyboard("{ArrowUp}")
    expect(divider).toHaveAttribute("aria-valuetext", "52%")
    await user.keyboard("{Shift>}{ArrowDown}{/Shift}")
    expect(divider).toHaveAttribute("aria-valuenow", "42")
  })

  it.each([
    ["photo.jpg", "image/jpeg", "none"],
    ["photo.tiff", "image/tiff", "from-image"],
  ])("shows %s in the same orientation as the vectorizer", (filename, type, imageOrientation) => {
    renderWithResult(new File([], filename, { type }))
    expect(screen.getByAltText("vec.original")).toHaveStyle({ imageOrientation })
  })
})
