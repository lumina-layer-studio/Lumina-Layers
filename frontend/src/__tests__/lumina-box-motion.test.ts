import { describe, expect, it } from "vitest";
import { BoxStopDetector, type BoxLiveObservation, type BoxXYZ } from "../api/luminaBoxMotion";
import { parsePanelFrame } from "../api/luminaBoxPanel";

const boot = "d885ac5df138-12345678";
const observation = (seq: number, values: BoxXYZ = [12, 13, 14], at = seq * 500): BoxLiveObservation => ({
  seq, boot, at, receivedAt: at, ready: true, lights: "reflect", xyz: values, lux: 12, reflectance_xyz: values,
});
const plateau = (detector: BoxStopDetector, values: BoxXYZ, start = 1) =>
  Array.from({ length: 5 }, (_, index) => detector.push(observation(start + index, values))).at(-1);

describe("native live readings and one stop per capture", () => {
  it("needs five distinct fresh samples, and invalidates the plateau on the next divergent sample", () => {
    const detector = new BoxStopDetector();
    for (let index = 0; index < 20; index++) detector.push(observation(1));
    expect(detector.push(observation(2))?.state).not.toBe("ready");
    detector.push(observation(3)); detector.push(observation(4));
    expect(detector.push(observation(5))?.state).toBe("ready");
    expect(detector.push(observation(6, [70, 70, 70]))).toMatchObject({ count: 1 });
  });

  it("does not record the same patch again, even after a transient motion spike", () => {
    const detector = new BoxStopDetector([12, 13, 14]);
    expect(plateau(detector, [12, 13, 14])?.state).toBe("ambiguous");
    detector.push(observation(6, [70, 71, 72]));
    expect(plateau(detector, [12, 13, 14], 7)?.state).toBe("ambiguous");
    expect(plateau(detector, [25, 26, 27], 12)).toMatchObject({ state: "ready", values: [25, 26, 27] });
  });

  it("does not turn a reading gap or changing surface into a stable stop", () => {
    const detector = new BoxStopDetector();
    for (let seq = 1; seq <= 4; seq++) detector.push(observation(seq));
    expect(detector.push(observation(5, [12, 13, 14], 5000))?.count).toBe(1);
    for (let seq = 6; seq <= 16; seq++) expect(detector.push(observation(seq, [seq % 2 ? 10 : 40, 12, 13], 5000 + seq * 500))?.state).not.toBe("ready");
  });

  it("keeps uint32 rollover continuous, ignores replays and rearms after a sequence gap or reboot", () => {
    const detector = new BoxStopDetector();
    const sample = (seq: number, time: number, identity = boot) => ({
      ...observation(seq >>> 0, [5,5,5], time >>> 0), receivedAt: time, boot: identity,
    });
    for (let i = 0; i < 5; i++) detector.push(sample(0xfffffffd + i, 0xfffffe00 + i * 500));
    expect(detector.state.state).toBe("ready");
    expect(detector.push(sample(0xffffffff, 2500))).toBeNull();
    expect(detector.push(sample(8, 3500))?.count).toBe(1);
    expect(detector.push(sample(0, 4000, "new-boot"))?.count).toBe(1);
  });

  it("allows a manually aligned black or identical patch, with fresh stability checks", () => {
    const detector = new BoxStopDetector([0, 0, 0]);
    expect(plateau(detector, [0, 0, 0])?.state).toBe("ambiguous");
    detector.confirmPosition();
    expect(detector.push(observation(6, [0, 0, 0]))?.state).not.toBe("ready");
    for (let seq = 7; seq < 10; seq++) detector.push(observation(seq, [0, 0, 0]));
    expect(detector.push(observation(10, [0, 0, 0]))?.state).toBe("ready");
    const manual = new BoxStopDetector(); manual.automatic = false;
    expect(plateau(manual, [121, 122, 123])?.state).toBe("ambiguous");
    manual.confirmPosition();
    expect(plateau(manual, [121, 122, 123], 6)?.state).toBe("ready");
  });

  it("keeps legacy OLED frames and discards malformed live data without clipping valid raw values", () => {
    const frame = { protocol: "lumina-box-panel", version: 1, type: "frame", id: 1, boot, rev: 2,
      loc: 0xc01, busy: false, cal: 7, result: "view", pixels: "00".repeat(1024) };
    expect(parsePanelFrame(frame)?.live_supported).toBeUndefined();
    expect(parsePanelFrame({ ...frame, live_supported: true, live: observation(1, [0, 122, 130]) })?.live?.reflectance_xyz).toEqual([0, 122, 130]);
    expect(parsePanelFrame({ ...frame, live: { ...observation(1), seq: -1 } })?.live).toBeUndefined();
    expect(parsePanelFrame({ ...frame, live: { ...observation(1), ready: true, lights: "mixed" } })?.live).toBeUndefined();
    expect(parsePanelFrame({ ...frame, live: { ...observation(1), xyz: [-2, 0, 1], ready: false, reflectance_xyz: null } })?.live?.xyz).toEqual([-2, 0, 1]);
  });
});
