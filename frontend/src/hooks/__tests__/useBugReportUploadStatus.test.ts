import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { getBugReportStatus, resubmitBugReport } from "../../api/feedback";
import type { BugReportStatusResponse, BugReportSubmissionStatus } from "../../api/feedback";
import {
  BUG_REPORT_STATUS_MAX_POLLS,
  BUG_REPORT_STATUS_POLL_MS,
  useBugReportUploadStatus,
} from "../useBugReportUploadStatus";

vi.mock("../../api/feedback", () => ({
  getBugReportStatus: vi.fn(),
  resubmitBugReport: vi.fn(),
}));

function status(ticket_id: string, submission_status: BugReportSubmissionStatus): BugReportStatusResponse {
  return {
    ticket_id,
    submission_status,
    assembly_status: "ready",
    error_type: null,
    uploaded_attachments: [],
    held_back_attachments: [],
  };
}

describe("feedback upload tracking", () => {
  beforeEach(() => vi.useFakeTimers());

  afterEach(() => {
    cleanup();
    vi.useRealTimers();
    vi.resetAllMocks();
  });

  it("ignores a poll from the previous ticket and stops at the new ticket's terminal status", async () => {
    let completeOldPoll!: (result: BugReportStatusResponse) => void;
    const oldPoll = new Promise<BugReportStatusResponse>((resolve) => { completeOldPoll = resolve; });
    const next = status("ticket-b", "failed");
    vi.mocked(getBugReportStatus).mockImplementation((id) =>
      id === "ticket-a" ? oldPoll : Promise.resolve(next),
    );
    const { result, rerender } = renderHook(
      ({ id }) => useBugReportUploadStatus(id, "pending"),
      { initialProps: { id: "ticket-a" } },
    );
    await act(() => vi.advanceTimersByTimeAsync(BUG_REPORT_STATUS_POLL_MS));
    expect(getBugReportStatus).toHaveBeenCalledWith("ticket-a");

    rerender({ id: "ticket-b" });
    await act(() => vi.advanceTimersByTimeAsync(BUG_REPORT_STATUS_POLL_MS));
    expect(result.current.details).toEqual(next);
    await act(async () => completeOldPoll(status("ticket-a", "submitted")));
    expect(result.current).toMatchObject({ status: "failed", details: next });
    expect(vi.getTimerCount()).toBe(0);
  });

  it("stops scheduling polls after the pending upload exceeds the poll limit", async () => {
    vi.mocked(getBugReportStatus).mockResolvedValue(status("slow-ticket", "pending"));
    const { result } = renderHook(() => useBugReportUploadStatus("slow-ticket", "pending"));

    await act(() => vi.advanceTimersByTimeAsync(BUG_REPORT_STATUS_POLL_MS * BUG_REPORT_STATUS_MAX_POLLS));

    expect(result.current).toMatchObject({ status: "pending", timedOut: true });
    expect(getBugReportStatus).toHaveBeenCalledTimes(BUG_REPORT_STATUS_MAX_POLLS);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("does not poll a ticket after its tracking hook unmounts", async () => {
    const { unmount } = renderHook(() => useBugReportUploadStatus("closed-ticket", "pending"));
    unmount();
    await vi.advanceTimersByTimeAsync(BUG_REPORT_STATUS_POLL_MS);
    expect(getBugReportStatus).not.toHaveBeenCalled();
  });

  it("does not let a late retry overwrite a different ticket's status or retry", async () => {
    let completeOldRetry!: (result: BugReportStatusResponse) => void;
    let completeNewRetry!: (result: BugReportStatusResponse) => void;
    vi.mocked(resubmitBugReport).mockImplementation((id) =>
      new Promise((resolve) => {
        if (id === "ticket-a") completeOldRetry = resolve;
        else completeNewRetry = resolve;
      }),
    );
    const { result, rerender } = renderHook(
      ({ id }) => useBugReportUploadStatus(id, "failed"),
      { initialProps: { id: "ticket-a" } },
    );
    let firstRetry!: Promise<void>;
    act(() => { firstRetry = result.current.retry(); });
    rerender({ id: "ticket-b" });
    let secondRetry!: Promise<void>;
    act(() => { secondRetry = result.current.retry(); });
    await act(async () => {
      completeOldRetry(status("ticket-a", "submitted"));
      await firstRetry;
    });
    const whileRetrying = result.current;
    const accepted = status("ticket-b", "submitted");
    await act(async () => {
      completeNewRetry(accepted);
      await secondRetry;
    });

    expect(whileRetrying).toMatchObject({ status: "failed", details: null, retrying: true });
    expect(result.current).toMatchObject({ status: "submitted", details: accepted, retrying: false });
  });
});
