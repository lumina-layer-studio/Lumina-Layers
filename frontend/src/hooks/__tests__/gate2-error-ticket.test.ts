import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { renderHook, cleanup } from "@testing-library/react";
import { useErrorTicketPromptCapture } from "../useErrorTicketPromptCapture";
import { useErrorTicketPromptStore as tickets } from "../../stores/errorTicketPromptStore";
import apiClient from "../../api/client";
import { getGlbStatus } from "../../api/converter";
import { AxiosError } from "axios";

beforeEach(() => tickets.getState()._resetForTests());
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

it.each(["Failed to fetch", "Load failed", "NetworkError when attempting to fetch resource."])(
  "does not offer a ticket for native module fetch failure: %s", (message) => {
    renderHook(() => useErrorTicketPromptCapture(true));
    const error = new TypeError(message);
    error.stack = `TypeError: ${message}\n at loadModel (http://localhost/assets/converter.js:26:13)`;
    const event = new Event("unhandledrejection");
    Object.assign(event, { reason: error });
    window.dispatchEvent(event);
    expect(tickets.getState().pending).toBeNull();
    window.dispatchEvent(new ErrorEvent("error", { error }));
    expect(tickets.getState().pending).toBeNull();
  },
);

it("retains real render errors", () => {
  renderHook(() => useErrorTicketPromptCapture(true));
  window.dispatchEvent(new ErrorEvent("error", { error: new TypeError("Cannot read properties of undefined") }));
  expect(tickets.getState().pending?.kind).toBe("client");
});

it.each([
  [500, false, "current", true, true], [500, false, "old", true, false],
  [500, false, "current", false, false], [504, true, "current", true, false],
  [409, true, "current", true, false], [0, false, "current", true, false],
  [500, false, undefined, true, true], [500, false, undefined, false, false],
  [500, true, undefined, true, false], [504, true, undefined, true, false],
  [409, true, undefined, true, false], [0, false, undefined, true, false],
])("classifies GLB %s recoverable=%s token=%s owner=%s", async (status, recoverable, token, active, expected) => {
  const original = apiClient.defaults.adapter;
  apiClient.defaults.adapter = async (config) => {
    throw new AxiosError("failed", status ? "ERR_BAD_RESPONSE" : "ERR_NETWORK", config, undefined,
      status ? { status, statusText: "failed", headers: { "x-request-id": "glb-42" }, config,
        data: { detail: { code: status === 500 ? "internal_processing_error" : "processing_timeout", ...(token === undefined ? {} : { job_token: token }), recoverable } } } : undefined);
  };
  try {
    await expect(getGlbStatus("session", { expectedJobToken: "current", isCurrent: () => active })).rejects.toBeDefined();
    expect(tickets.getState().pending !== null).toBe(expected);
    if (expected) expect(tickets.getState().pending).toMatchObject({ kind: "api", requestId: "glb-42", statusCode: 500 });
  } finally { apiClient.defaults.adapter = original; }
});
