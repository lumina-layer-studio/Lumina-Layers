import { useEffect, useRef } from "react";
import {
  beaconCloseSession,
  heartbeatSession,
  isSessionCloseRequested,
} from "../api/session";
import { usePlatePreviewStore } from "../plate/platePreview";

const PLATE_HEARTBEAT_INTERVAL_MS = 2 * 60 * 1000;

/**
 * Keep all non-active multi-object plate preview sessions alive via periodic
 * heartbeats so switching active objects never lets backend TTL cleanup delete
 * peer object 2D/3D preview files while they remain on the build plate.
 */
export function usePlateSessionLease(activeConverterSessionId: string | null | undefined): void {
  const entries = usePlatePreviewStore((state) => state.entries);
  const peerSessionIdsRef = useRef<string[]>([]);

  const peerSessionIds = Array.from(
    new Set(
      Object.values(entries)
        .map((entry) => entry.sessionId)
        .filter((sid): sid is string => Boolean(sid && sid !== activeConverterSessionId)),
    ),
  ).sort();
  const peerSessionKey = peerSessionIds.join("|");
  peerSessionIdsRef.current = peerSessionIds;

  useEffect(() => {
    if (!peerSessionKey) return;
    const sessionIds = peerSessionKey.split("|").filter(Boolean);
    const controller = new AbortController();

    const renewAll = async (): Promise<void> => {
      await Promise.allSettled(
        sessionIds.map((sid) => heartbeatSession(sid, controller.signal)),
      );
      if (!controller.signal.aborted) {
        timerId = window.setTimeout(() => void renewAll(), PLATE_HEARTBEAT_INTERVAL_MS);
      }
    };

    let timerId = window.setTimeout(() => void renewAll(), PLATE_HEARTBEAT_INTERVAL_MS);

    const handleBeforeUnload = () => {
      for (const sid of peerSessionIdsRef.current) {
        if (!isSessionCloseRequested(sid)) {
          beaconCloseSession(sid);
        }
      }
    };
    window.addEventListener("beforeunload", handleBeforeUnload);

    return () => {
      controller.abort();
      window.clearTimeout(timerId);
      window.removeEventListener("beforeunload", handleBeforeUnload);
    };
  }, [peerSessionKey]);
}
