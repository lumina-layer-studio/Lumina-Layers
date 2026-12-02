import axios, { type AxiosResponse } from "axios";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createAsyncJobAdapter } from "../asyncJobAdapter";

function clientWith(responses: Omit<AxiosResponse, "config" | "statusText">[]) {
  const requests: string[] = [];
  const client = axios.create({
    adapter: createAsyncJobAdapter(async (config) => {
      requests.push(`${config.method} ${config.url}`);
      const response = responses.shift();
      if (!response) throw new Error("Unexpected request");
      return { ...response, config, statusText: "" };
    }),
  });
  return { client, requests };
}

describe("async job gateway status", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it.each([
    [502, "core_dependency_error"],
    [503, "processing_worker_unavailable"],
    [504, "processing_timeout"],
  ])("settles a completed job's HTTP %s without rescheduling the poll", async (status, code) => {
    const detail = { code, stage: "export", recoverable: true };
    const terminal = { status, data: { detail }, headers: { "X-Request-ID": "export-origin" } };
    const { client, requests } = clientWith([
      { status: 202, data: '{"job_id":"slow-export","origin_request_id":"export-origin"}', headers: {} },
      // Repeated GETs replay the same completed result until its server-side TTL expires.
      ...Array.from({ length: 5 }, () => terminal),
    ]);
    const outcome = client.post("/convert/generate", {}).catch((error: unknown) => error);
    await vi.runAllTimersAsync();
    expect(await outcome).toMatchObject({
      config: { url: "/convert/generate" },
      response: { status, data: { detail } },
    });
    expect(requests).toEqual(["post /convert/generate", "get /jobs/slow-export"]);
  });

  it("repolls the same job after a proxy failure with a different request ID", async () => {
    const { client, requests } = clientWith([
      { status: 202, data: { job_id: "slow-export" }, headers: { "x-request-id": "export-origin" } },
      { status: 504, data: "Gateway Timeout", headers: { "x-request-id": "gateway" } },
      { status: 200, data: { download_url: "/api/files/result.3mf" }, headers: {} },
    ]);
    const outcome = client.post("/convert/generate", {});
    await vi.advanceTimersByTimeAsync(999);
    expect(requests).toEqual(["post /convert/generate", "get /jobs/slow-export"]);
    await vi.advanceTimersByTimeAsync(1);
    expect((await outcome).data).toEqual({ download_url: "/api/files/result.3mf" });
    expect(requests).toEqual(["post /convert/generate", "get /jobs/slow-export", "get /jobs/slow-export"]);
  });

  it("cancels the server job during gateway backoff", async () => {
    const controller = new AbortController();
    const { client, requests } = clientWith([
      { status: 202, data: { job_id: "slow-export" }, headers: { "x-request-id": "export-origin" } },
      { status: 504, data: "Gateway Timeout", headers: {} },
      { status: 200, data: { status: "cancelled" }, headers: {} },
    ]);
    const outcome = client.post("/convert/generate", {}, { signal: controller.signal })
      .catch((error: unknown) => error);
    await vi.advanceTimersByTimeAsync(0);
    controller.abort();
    expect(axios.isCancel(await outcome)).toBe(true);
    expect(requests).toEqual(["post /convert/generate", "get /jobs/slow-export", "delete /jobs/slow-export"]);
    expect(vi.getTimerCount()).toBe(0);
  });
});
