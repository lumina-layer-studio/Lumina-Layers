import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ANNOUNCEMENTS } from "../data/announcements";
import type { AnnouncementEntry } from "../data/announcements";
import { LATEST_ANNOUNCEMENT_VERSION } from "../data/announcementMeta";
import { DEFAULT_DOMAIN_LOADERS } from "../domains/defaultLoaders";
import {
  registerDomainLoaders,
  resetDomainRegistryForTests,
} from "../domains/loaderRegistry";
import {
  ANNOUNCEMENT_HISTORY_LIMIT,
  ANNOUNCEMENT_STORAGE_KEY,
  selectAnnouncementHistory,
  useAnnouncement,
} from "../hooks/useAnnouncement";

beforeEach(() => {
  localStorage.clear();
  resetDomainRegistryForTests({ keepLoaders: true });
});

afterEach(() => {
  resetDomainRegistryForTests();
  registerDomainLoaders(DEFAULT_DOMAIN_LOADERS);
  vi.restoreAllMocks();
});

function makeEntry(version: string): AnnouncementEntry {
  return {
    version,
    title: { zh: `标题 ${version}`, en: `Title ${version}` },
    sections: [
      {
        category: { zh: "新功能", en: "New" },
        items: [{ zh: `条目 ${version}`, en: `Item ${version}` }],
      },
    ],
  };
}

describe("useAnnouncement", () => {
  it("keeps compensation and batch-coating news in one daily entry", () => {
    const entries = ANNOUNCEMENTS.filter((entry) => entry.version === "2026-09-13");
    expect(entries).toHaveLength(1);
    const items = entries[0].sections.flatMap((section) => section.items);
    expect(items).toEqual(expect.arrayContaining([
      expect.objectContaining({
        zh: expect.stringContaining("SVG 小洞补偿"),
        en: expect.stringContaining("SVG hole compensation"),
      }),
      expect.objectContaining({
        zh: expect.stringContaining("透明镀层"),
        en: expect.stringContaining("transparent coating"),
      }),
    ]));
  });

  it("announces smooth SVG previews and the compatibility setting", () => {
    const entry = ANNOUNCEMENTS.find((item) => item.version === "2026-08-30");
    const items = entry?.sections.flatMap((section) => section.items) ?? [];

    expect(
      items.some(
        (item) =>
          item.zh.includes("平滑 SVG 轻量预览") &&
          item.zh.includes("尺寸") &&
          item.zh.includes("设置") &&
          item.en.includes("smooth lightweight SVG preview") &&
          item.en.includes("size") &&
          item.en.includes("Settings"),
      ),
    ).toBe(true);
    expect(
      items.some(
        (item) =>
          item.zh.includes("模型覆面") &&
          item.zh.includes("改色") &&
          item.en.includes("model-surface") &&
          item.en.includes("recoloured"),
      ),
    ).toBe(true);
  });

  it("announces the optional uploaded filename setting", () => {
    const entry = ANNOUNCEMENTS.find((item) => item.version === "2026-08-13");
    const items = entry?.sections.flatMap((section) => section.items) ?? [];

    expect(
      items.some(
        (item) =>
          item.zh.includes("导出 3MF 时沿用上传文件名") &&
          item.zh.includes("默认关闭") &&
          item.zh.includes("批量、拼图和大画幅") &&
          item.en.includes("Use uploaded filename for 3MF exports") &&
          item.en.includes("off by default") &&
          item.en.includes("batch, puzzle, and large-format"),
      ),
    ).toBe(true);
  });

  it("announces slicer-native build plate selection", () => {
    const entry = ANNOUNCEMENTS.find((item) => item.version === "2026-08-14");
    const items = entry?.sections.flatMap((section) => section.items) ?? [];

    expect(
      items.some(
        (item) =>
          item.zh.includes("切片软件原生打印板") &&
          item.zh.includes("写进生成的 3MF") &&
          item.en.includes("native build plate") &&
          item.en.includes("generated 3MF files"),
      ),
    ).toBe(true);
  });

  it("keeps consistent material recipe colours in announcement history", () => {
    const entry = ANNOUNCEMENTS.find((item) => item.version === "2026-08-08");
    const items = entry?.sections.flatMap((section) => section.items) ?? [];

    expect(
      items.some(
        (item) =>
          item.zh.includes("相同的耗材叠层") &&
          item.zh.includes("动态 5–8 层") &&
          item.en.includes("consistent simulated colour") &&
          item.en.includes("full printable eight-layer range"),
      ),
    ).toBe(true);
  });

  it("keeps the material-profile 3D preview fix in announcement history", () => {
    const entry = ANNOUNCEMENTS.find((item) => item.version === "2026-07-19");
    const items = entry?.sections.flatMap((section) => section.items) ?? [];

    expect(
      items.some(
        (item) =>
          item.zh.includes("耗材档案") &&
          item.zh.includes("模拟颜色") &&
          item.zh.includes("浮雕") &&
          item.en.includes("Material-profile") &&
          item.en.toLowerCase().includes("simulated recipe colours") &&
          item.en.toLowerCase().includes("relief"),
      ),
    ).toBe(true);
  });

  it("announces backing thickness and infill controls in the latest update", () => {
    const entry = ANNOUNCEMENTS.find((item) => item.version === "2026-08-14");
    const items = entry?.sections.flatMap((section) => section.items) ?? [];

    expect(
      items.some(
        (item) =>
          item.zh.includes("10 mm") &&
          item.zh.includes("填充率") &&
          item.zh.includes("观赏面") &&
          item.en.includes("10 mm") &&
          item.en.toLowerCase().includes("infill") &&
          item.en.toLowerCase().includes("viewing-surface"),
      ),
    ).toBe(true);
  });

  it("announces Flash Studio Desktop and Flashforge multicolor support", () => {
    const entry = ANNOUNCEMENTS.find((item) => item.version === "2026-07-22");
    const items = entry?.sections.flatMap((section) => section.items) ?? [];

    expect(
      items.some(
        (item) =>
          item.zh.includes("Flash Studio Desktop") &&
          item.zh.includes("AD5X") &&
          item.zh.includes("Creator 5") &&
          item.zh.includes("Guider 3 Ultra") &&
          item.zh.includes("Guider4") &&
          item.en.includes("Flash Studio Desktop") &&
          item.en.includes("0.25") &&
          item.en.includes("0.4") &&
          item.en.includes("2.3.2") &&
          item.en.includes("Lumina process settings"),
      ),
    ).toBe(true);
  });

  it("announces the Creative Workshop bead-pattern workflow", () => {
    const entry = ANNOUNCEMENTS.find((item) => item.version === "2026-07-30");
    const items = entry?.sections.flatMap((section) => section.items) ?? [];

    expect(
      items.some(
        (item) =>
          item.zh.includes("创意工坊") &&
          item.zh.includes("图像转矢量") &&
          item.zh.includes("拼豆图纸") &&
          item.zh.includes("压合") &&
          item.zh.includes("预装") &&
          item.zh.includes("卸载") &&
          item.zh.includes("Lumina") &&
          item.en.includes("Creative Workshop") &&
          item.en.includes("Vectorizer") &&
          item.en.includes("bead pattern") &&
          item.en.includes("ironing pressure") &&
          item.en.includes("preinstalled") &&
          item.en.includes("uninstalled") &&
          item.en.includes("Lumina"),
      ),
    ).toBe(true);
  });

  it("announces QIDI Studio and its machine-specific nozzle support", () => {
    const entry = ANNOUNCEMENTS.find((item) => item.version === "2026-08-23");
    const items = entry?.sections.flatMap((section) => section.items) ?? [];

    expect(
      items.some(
        (item) =>
          item.zh.includes("QIDI Studio") &&
          item.zh.includes("Q2C") &&
          item.zh.includes("X-Max 4") &&
          item.zh.includes("X-Plus 5") &&
          item.zh.includes("0.4") &&
          item.en.includes("QIDI Studio") &&
          item.en.includes("Lumina process settings"),
      ),
    ).toBe(true);
  });

  it("keeps scoped large-format recolouring in announcement history", () => {
    const entry = ANNOUNCEMENTS.find((item) => item.version === "2026-07-18");
    const items = entry?.sections.flatMap((section) => section.items) ?? [];

    expect(
      items.some(
        (item) =>
          item.zh.includes("大画幅") &&
          item.zh.includes("选中区域") &&
          item.en.includes("Large-format") &&
          item.en.includes("selected area"),
      ),
    ).toBe(true);
  });

  it("keeps the base-layer alignment fix in announcement history", () => {
    const entry = ANNOUNCEMENTS.find((item) => item.version === "2026-07-18");
    const items = entry?.sections.flatMap((section) => section.items) ?? [];

    expect(
      items.some(
        (item) =>
          item.zh.includes("底板层高") &&
          item.zh.includes("浮雕") &&
          item.zh.includes("双面") &&
          item.en.toLowerCase().includes("base-layer") &&
          item.en.toLowerCase().includes("relief") &&
          item.en.toLowerCase().includes("double-sided"),
      ),
    ).toBe(true);
  });

  it("keeps SVG vector relief support in announcement history", () => {
    const reliefEntry = ANNOUNCEMENTS.find((entry) => entry.version === "2026-07-15");
    const items = reliefEntry?.sections.flatMap((section) => section.items) ?? [];

    expect(
      items.some(
        (item) =>
          item.zh.includes("SVG") &&
          item.zh.includes("浮雕") &&
          item.en.includes("SVG") &&
          item.en.toLowerCase().includes("relief"),
      ),
    ).toBe(true);
  });

  it("keeps the Karvax material rename in announcement history", () => {
    const items = ANNOUNCEMENTS.flatMap((entry) =>
      entry.sections.flatMap((section) => section.items),
    );

    expect(items.some((item) => item.zh.includes("Karvax") && item.en.includes("Karvax")))
      .toBe(true);
  });

  it("case-1 首次访问", async () => {
    const { result } = renderHook(() => useAnnouncement());

    await waitFor(() => {
      expect(result.current.visible).toBe(true);
    });

    expect(result.current.entry).not.toBeNull();
    expect(result.current.entry?.version).toBe(ANNOUNCEMENTS[0].version);
  });

  it("keeps startup announcementMeta version in sync with ANNOUNCEMENTS[0]", () => {
    expect(LATEST_ANNOUNCEMENT_VERSION).toBe(ANNOUNCEMENTS[0].version);
  });

  it("case-2 已 dismiss 当前版本时不拉取历史公告数据块", () => {
    const loaderSpy = vi.fn(() => Promise.resolve({ ANNOUNCEMENTS }));
    registerDomainLoaders({
      announcementsData: loaderSpy as never,
    });
    localStorage.setItem(
      ANNOUNCEMENT_STORAGE_KEY,
      JSON.stringify({
        version: ANNOUNCEMENTS[0].version,
        dismissedAt: "2026-01-01T00:00:00+08:00",
      }),
    );

    const { result } = renderHook(() => useAnnouncement());

    expect(result.current.status).toBe("ready");
    expect(result.current.visible).toBe(false);
    expect(result.current.version).toBe(LATEST_ANNOUNCEMENT_VERSION);
    expect(loaderSpy).not.toHaveBeenCalled();
  });

  it("distinguishes pending checking state from ready and supports retry on load failure", async () => {
    let attempts = 0;
    let resolvePending!: (mod: { ANNOUNCEMENTS: typeof ANNOUNCEMENTS }) => void;
    registerDomainLoaders({
      announcementsData: () => {
        attempts += 1;
        if (attempts === 1) {
          return Promise.reject(new Error("503 announcements-data"));
        }
        return new Promise((res) => {
          resolvePending = res;
        }) as never;
      },
    });

    const { result } = renderHook(() => useAnnouncement());
    expect(result.current.status).toBe("checking");
    expect(result.current.visible).toBe(false);

    await waitFor(() => {
      expect(result.current.status).toBe("error");
    });
    expect(result.current.visible).toBe(false);

    act(() => {
      result.current.retry();
    });
    expect(result.current.status).toBe("checking");

    await act(async () => {
      resolvePending({ ANNOUNCEMENTS });
    });

    await waitFor(() => {
      expect(result.current.status).toBe("ready");
      expect(result.current.visible).toBe(true);
    });
    expect(attempts).toBe(2);
  });

  it("case-3 已 dismiss 旧版本", async () => {
    localStorage.setItem(
      ANNOUNCEMENT_STORAGE_KEY,
      JSON.stringify({
        version: "1900-01-01",
        dismissedAt: "2026-01-01T00:00:00+08:00",
      }),
    );

    const { result } = renderHook(() => useAnnouncement());

    await waitFor(() => {
      expect(result.current.visible).toBe(true);
    });
  });

  it("case-4 dismissThisVersion 会写 localStorage 并关闭", async () => {
    const { result } = renderHook(() => useAnnouncement());

    await waitFor(() => {
      expect(result.current.visible).toBe(true);
    });

    act(() => {
      result.current.dismissThisVersion();
    });

    expect(result.current.visible).toBe(false);

    const stored = localStorage.getItem(ANNOUNCEMENT_STORAGE_KEY);
    expect(stored).not.toBeNull();
    const parsed = JSON.parse(stored ?? "{}") as {
      version?: string;
      dismissedAt?: string;
    };
    expect(parsed.version).toBe(ANNOUNCEMENTS[0].version);
    expect(parsed.dismissedAt?.endsWith("+08:00")).toBe(true);
  });

  it("case-5 close 不写 localStorage", async () => {
    const { result } = renderHook(() => useAnnouncement());

    await waitFor(() => {
      expect(result.current.visible).toBe(true);
    });

    act(() => {
      result.current.close();
    });

    expect(result.current.visible).toBe(false);
    expect(localStorage.getItem(ANNOUNCEMENT_STORAGE_KEY)).toBeNull();
  });

  it("case-6 entries 至少包含锚点 entry 并与 entry 一致", async () => {
    const { result } = renderHook(() => useAnnouncement());

    await waitFor(() => {
      expect(result.current.entries.length).toBeGreaterThan(0);
    });

    expect(result.current.entries[0]).toBe(result.current.entry);
    expect(result.current.entries[0]?.version).toBe(ANNOUNCEMENTS[0].version);
  });
});

/**
 * 公告弹窗展示最近的日公告历史，防止服务器隔几天上线时只露出最新一天。
 */
describe("selectAnnouncementHistory", () => {
  it("空数组返回空", () => {
    expect(selectAnnouncementHistory([])).toEqual([]);
  });

  it("多条 entry 按 version 降序返回", () => {
    const entries = [
      makeEntry("2026-05-09"),
      makeEntry("2026-05-10"),
      makeEntry("2026-05-08"),
    ];

    const selected = selectAnnouncementHistory(entries);

    expect(selected.map((e) => e.version)).toEqual([
      "2026-05-10",
      "2026-05-09",
      "2026-05-08",
    ]);
  });

  it("最多返回指定条数的历史记录", () => {
    const entries = Array.from({ length: 5 }, (_, index) =>
      makeEntry(`2026-05-${String(10 - index).padStart(2, "0")}`),
    );

    const selected = selectAnnouncementHistory(entries, 3);

    expect(selected.map((e) => e.version)).toEqual([
      "2026-05-10",
      "2026-05-09",
      "2026-05-08",
    ]);
  });

  it("限制为 0 或负数时返回空", () => {
    const entries = [makeEntry("2026-05-10")];

    expect(selectAnnouncementHistory(entries, 0)).toEqual([]);
    expect(selectAnnouncementHistory(entries, -1)).toEqual([]);
  });

  it("新增公告后保留最近的默认窗口，不永久绑定旧月份", () => {
    const history = selectAnnouncementHistory(ANNOUNCEMENTS);
    expect(history).toHaveLength(Math.min(ANNOUNCEMENT_HISTORY_LIMIT, ANNOUNCEMENTS.length));
    expect(history[0]).toBe(ANNOUNCEMENTS[0]);
    expect(history.at(-1)).toBe(ANNOUNCEMENTS[history.length - 1]);
    expect(history).not.toContain(ANNOUNCEMENTS[ANNOUNCEMENT_HISTORY_LIMIT]);
  });

  it("keeps the configured number of most recent daily announcements", () => {
    expect(ANNOUNCEMENT_HISTORY_LIMIT).toBeGreaterThanOrEqual(20);
    expect(selectAnnouncementHistory(ANNOUNCEMENTS).length).toBeGreaterThanOrEqual(20);
    expect(selectAnnouncementHistory(ANNOUNCEMENTS)).toEqual(
      [...ANNOUNCEMENTS].sort((a, b) => b.version.localeCompare(a.version))
        .slice(0, ANNOUNCEMENT_HISTORY_LIMIT));
  });

  it("非法日期文本也按普通版本文本排序，不会丢掉其它历史", () => {
    const entries = [
      makeEntry("2026-05-09"),
      { ...makeEntry("2026-05-10"), version: "not-a-date" },
    ];

    const selected = selectAnnouncementHistory(entries);
    expect(selected.map((e) => e.version)).toEqual(["not-a-date", "2026-05-09"]);
  });
});
