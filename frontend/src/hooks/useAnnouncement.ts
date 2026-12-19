import { useCallback, useEffect, useMemo, useState } from "react";
import type { AnnouncementEntry } from "../data/announcements";
import { LATEST_ANNOUNCEMENT_VERSION } from "../data/announcementMeta";
import { loadDomain, retryDomain } from "../domains/loaderRegistry";
import { nowBeijingIso } from "../utils/beijingTime";

export const ANNOUNCEMENT_STORAGE_KEY = "lumina-announcement-dismissed";

/**
 * 启动弹窗内保留的日公告条数。
 *
 * 服务器可能隔几天才更新一次；这里按条数保留最近的历史记录，
 * 避免用户只看到最新一天而漏掉中间几天的变化。
 */
export const ANNOUNCEMENT_HISTORY_LIMIT = 26;

export type AnnouncementLoadStatus = "checking" | "ready" | "error";

export interface UseAnnouncementResult {
  visible: boolean;
  /**
   * 公告判定状态：
   * - `"checking"`：未读最新版本，正在异步拉取公告正文，其他首启弹窗应等待；
   * - `"ready"`：已判定完成（展示公告，或已确认无需展示）；
   * - `"error"`：公告数据块加载失败，需给用户明确的重试/关闭路径。
   */
  status: AnnouncementLoadStatus;
  /** 最近的日公告历史，按 version 降序；用于多条渲染。 */
  entries: AnnouncementEntry[];
  /** 最新一条 entry（即锚点），用于版本徽章和 dismiss。 */
  entry: AnnouncementEntry | null;
  /** 锚点 version；dismiss 时写入 localStorage。 */
  version: string;
  close: () => void;
  dismissThisVersion: () => void;
  retry: () => void;
}

/**
 * 选出最近的日公告历史（按 version 降序）。
 */
export function selectAnnouncementHistory(
  entries: ReadonlyArray<AnnouncementEntry>,
  limit: number = ANNOUNCEMENT_HISTORY_LIMIT,
): AnnouncementEntry[] {
  if (entries.length === 0 || limit <= 0) {
    return [];
  }

  const sorted = [...entries].sort((left, right) =>
    right.version.localeCompare(left.version),
  );
  return sorted.slice(0, Math.floor(limit));
}

function readDismissedVersion(): string | null {
  if (typeof window === "undefined") {
    return null;
  }

  try {
    const raw = window.localStorage.getItem(ANNOUNCEMENT_STORAGE_KEY);
    if (!raw) {
      return null;
    }

    const parsed = JSON.parse(raw) as { version?: unknown; dismissedAt?: unknown };
    return typeof parsed.version === "string" ? parsed.version : null;
  } catch {
    return null;
  }
}

function needsAnnouncementFetch(): boolean {
  if (typeof window === "undefined" || !LATEST_ANNOUNCEMENT_VERSION) {
    return false;
  }
  return readDismissedVersion() !== LATEST_ANNOUNCEMENT_VERSION;
}

export function useAnnouncement(): UseAnnouncementResult {
  const [rawEntries, setRawEntries] = useState<ReadonlyArray<AnnouncementEntry>>([]);
  const entries = useMemo(() => selectAnnouncementHistory(rawEntries), [rawEntries]);
  const entry = entries[0] ?? null;
  const version = entry?.version ?? LATEST_ANNOUNCEMENT_VERSION;
  const [visible, setVisible] = useState<boolean>(false);
  const [status, setStatus] = useState<AnnouncementLoadStatus>(() =>
    needsAnnouncementFetch() ? "checking" : "ready",
  );
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (!needsAnnouncementFetch()) {
      setVisible(false);
      setStatus("ready");
      return;
    }

    let cancelled = false;
    setStatus("checking");
    void loadDomain("announcementsData")
      .then((mod) => {
        if (cancelled) return;
        const loaded = mod.ANNOUNCEMENTS ?? [];
        setRawEntries(loaded);
        const history = selectAnnouncementHistory(loaded);
        const latest = history[0] ?? null;
        if (!latest) {
          setVisible(false);
          setStatus("ready");
          return;
        }
        const dismissedVersion = readDismissedVersion();
        setVisible(dismissedVersion !== latest.version);
        setStatus("ready");
      })
      .catch(() => {
        if (!cancelled) {
          setVisible(false);
          setStatus("error");
        }
      });

    return () => {
      cancelled = true;
    };
  }, [attempt]);

  const close = useCallback(() => {
    setVisible(false);
    setStatus("ready");
  }, []);

  const dismissThisVersion = useCallback(() => {
    setVisible(false);
    setStatus("ready");

    if (typeof window === "undefined" || !version) {
      return;
    }

    try {
      window.localStorage.setItem(
        ANNOUNCEMENT_STORAGE_KEY,
        JSON.stringify({
          version,
          dismissedAt: nowBeijingIso(),
        }),
      );
    } catch {
      // Ignore storage write failures such as private mode or quota errors.
    }
  }, [version]);

  const retry = useCallback(() => {
    retryDomain("announcementsData");
    setAttempt((prev) => prev + 1);
  }, []);

  return {
    visible,
    status,
    entries,
    entry,
    version,
    close,
    dismissThisVersion,
    retry,
  };
}
