import { useState, type ComponentType } from "react";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import {
  afterEach,
  beforeEach,
  describe,
  expect,
  it,
  vi,
} from "vitest";
import { AxiosError } from "axios";

vi.unmock("../i18n/context");
const postClientLog = vi.hoisted(() => vi.fn());
vi.mock("../utils/clientLog", async (importOriginal) => ({
  ...await importOriginal<typeof import("../utils/clientLog")>(),
  postClientLog,
}));
const materialLibrary = vi.hoisted(() => ({
  importGradientCardMaterials: vi.fn(),
  listGradientCardMaterials: vi.fn(),
}));
vi.mock("../api/extractor", async (importOriginal) => ({
  ...await importOriginal<typeof import("../api/extractor")>(),
  ...materialLibrary,
}));

import apiClient from "../api/client";
import { workshopApi } from "../api/workshop";
import type {
  InstalledWorkshopModule,
  InstalledWorkshopVersion,
  WorkshopCatalog,
  WorkshopManagerApi,
} from "../api/workshop";
import { I18nProvider } from "../i18n/context";
import { useActionHistoryStore } from "../stores/actionHistoryStore";
import { useErrorTicketPromptStore } from "../stores/errorTicketPromptStore";
import { useSettingsStore } from "../stores/settingsStore";
import { WorkshopPanel } from "../workshop/WorkshopPanel";
import type { ManagedWorkshopProjectStorage } from "../workshop/projectStorage";
import type { WorkshopFrameProps } from "../workshop/runtime/WorkshopFrame";
import { useWorkshopStore } from "../workshop/store";
import { workshopV3Runtime } from "../workshop/v3/loader";

function version(
  value: string,
  permissions: Array<
    | "image.pick"
    | "project.storage"
    | "color-library.read"
    | "handoff.image"
    | "material.import"
  > = ["project.storage"],
): InstalledWorkshopVersion {
  return {
    version: value,
    name: { zh_cn: "测试模块", en_us: "Fixture module" },
    description: { zh_cn: "用于测试", en_us: "For tests" },
    publisher: "Fixture Publisher",
    workshop_api_min: "1.0.0",
    workshop_api_max_exclusive: "2.0.0",
    lumina_version_min: "2.0.0",
    permissions: permissions.map((name) => ({
      name,
      reason: `Need ${name}`,
    })),
    runtime_url: `/api/workshop/v1/modules/fixture.hello/${value}/runtime`,
    details_url: `/api/workshop/v1/modules/fixture.hello/${value}/details`,
    icon_url: `/icon-${value}.png`,
    asset_base_url: `/assets-${value}`,
  };
}

function installed(
  overrides: Partial<InstalledWorkshopModule> = {},
): InstalledWorkshopModule {
  return {
    module_id: "fixture.hello",
    source: "registry",
    source_repository: "https://github.com/example/fixture",
    official: false,
    enabled: true,
    active_version: "1.0.0",
    previous_version: null,
    candidate_version: null,
    versions: ["1.0.0"],
    official_uninstalled: false,
    consecutive_start_failures: 0,
    runtime_url:
      "/api/workshop/v1/modules/fixture.hello/1.0.0/runtime",
    icon_url: "/icon.png",
    asset_base_url: "/assets",
    version_details: [version("1.0.0")],
    ...overrides,
  };
}

function catalog(verified = true): WorkshopCatalog {
  return {
    source: "remote",
    verified,
    generated_at: "2026-07-30T00:00:00Z",
    modules: [
      {
        module_id: "fixture.hello",
        repository: "https://github.com/example/fixture",
        official: false,
        publisher: "Fixture Publisher",
        name: { zh_cn: "测试模块", en_us: "Fixture module" },
        description: { zh_cn: "用于测试", en_us: "For tests" },
        versions: [
          {
            version: "1.1.0",
            state: "active",
            permissions: [
              {
                name: "project.storage",
                reason: "Need project.storage",
              },
            ],
          },
        ],
      },
    ],
  };
}

function fakeApi(
  modules: InstalledWorkshopModule[] = [installed()],
): WorkshopManagerApi {
  return {
    listModules: vi.fn().mockResolvedValue({ modules }),
    fetchCatalog: vi.fn().mockResolvedValue(catalog()),
    fetchDetails: vi.fn().mockResolvedValue({
      module_id: "fixture.hello",
      version: "1.0.0",
      readme_markdown: "# Fixture",
      license_text: "MIT",
      gallery_urls: [],
    }),
    installRegistry: vi.fn(),
    installGithub: vi.fn(),
    installLocal: vi.fn(),
    activateModule: vi.fn(),
    rollbackModule: vi.fn(),
    setModuleEnabled: vi.fn(),
    uninstallModule: vi.fn(),
    restoreOfficialSeed: vi.fn(),
    recordRuntimeSuccess: vi.fn(),
    recordRuntimeFailure: vi.fn(),
  };
}

function fakeStorage(
  retained = false,
): ManagedWorkshopProjectStorage {
  return {
    save: vi.fn().mockResolvedValue(undefined),
    load: vi.fn(),
    latest: vi.fn().mockResolvedValue(
      retained
        ? {
            moduleId: "fixture.hello",
            projectId: "retained-project",
            schemaVersion: "fixture/v1",
            createdAt: "2026-07-30T00:00:00Z",
            updatedAt: "2026-07-30T00:00:00Z",
            project: {},
          }
        : null,
    ),
    remove: vi.fn(),
    snapshotModule: vi.fn().mockResolvedValue("snapshot-1"),
    restoreSnapshot: vi.fn(),
    deleteSnapshot: vi.fn(),
    deleteModuleProjects: vi.fn(),
  };
}

function ReadyFrame(props: WorkshopFrameProps) {
  return (
    <section aria-label="普通模块上传与校准页">
      <header>LUMINA</header>
      <output data-testid="module-ui-state">
        {`${props.uiState?.locale}/${props.uiState?.theme}`}
      </output>
      <p>{`${props.module.moduleId}@${props.module.moduleVersion}`}</p>
      <button
        type="button"
        onClick={async () => {
          if (props.module.candidate) {
            await props.prepareCandidate?.(
              props.module.moduleId,
              props.module.moduleVersion,
            );
            await props.activateCandidate?.(
              props.module.moduleId,
              props.module.moduleVersion,
            );
          }
          await props.onStartSuccess?.(
            props.module.moduleId,
            props.module.moduleVersion,
          );
        }}
      >
        模拟模块就绪
      </button>
    </section>
  );
}

function MaterialImportFrame(props: WorkshopFrameProps) {
  const [result, setResult] = useState("idle");
  return (
    <section aria-label="material import module">
      <button
        type="button"
        onClick={async () => {
          const value = await props.handlers?.["material.import"]?.(
            {
              archiveBytes: new Uint8Array(2048).buffer,
              fileName: "pla-white.zip",
              summary: {
                materials: [{ name: "PLA White", brand: "Example", notes: ["3 readings"] }],
              },
            },
            {
              identity: {
                moduleId: props.module.moduleId,
                moduleVersion: props.module.moduleVersion,
              },
              signal: new AbortController().signal,
              commitMaterialImport: async () => true,
            },
          );
          setResult(JSON.stringify(value));
        }}
      >
        request import
      </button>
      <output data-testid="material-import-result">{result}</output>
    </section>
  );
}

function renderManager(
  api: WorkshopManagerApi,
  storage = fakeStorage(),
  runtimeMode:
    | "desktop-secure"
    | "browser-restricted"
    | "unsafe-development" = "browser-restricted",
  FrameComponent: ComponentType<WorkshopFrameProps> = ReadyFrame,
) {
  return render(
    <I18nProvider>
      <WorkshopPanel
        api={api}
        projectStorage={storage}
        runtimeMode={runtimeMode}
        FrameComponent={FrameComponent}
      />
    </I18nProvider>,
  );
}

describe("Workshop installable module manager", () => {
  afterEach(() => {
    useActionHistoryStore.getState()._resetForTests();
    useErrorTicketPromptStore.getState()._resetForTests();
    vi.useRealTimers();
  });

  beforeEach(() => {
    postClientLog.mockClear();
    useActionHistoryStore.getState()._resetForTests();
    useErrorTicketPromptStore.getState()._resetForTests();
    localStorage.clear();
    useSettingsStore.setState({ language: "zh", theme: "light" });
    useWorkshopStore.setState({
      view: "installed",
      activeModule: null,
      activeRuntimeContext: null,
      catalogStatus: "idle",
      runtimeMode: "browser-restricted",
      pendingRecipeSource: null,
      diagnostics: null,
    });
  });

  it("shows source, state, versions, rollback, update, and retained projects", async () => {
    const official = installed({
      module_id: "lumina.official",
      source: "seed",
      official: true,
      previous_version: "0.9.0",
    });
    const unreviewed = installed({
      module_id: "fixture.local",
      source: "github",
      source_repository: "https://github.com/example/local",
      version_details: [
        {
          ...version("1.0.0"),
          name: { zh_cn: "未审核模块", en_us: "Unreviewed module" },
        },
      ],
    });
    const api = fakeApi([official, installed(), unreviewed]);
    renderManager(api, fakeStorage(true));

    expect(await screen.findByText("官方")).toBeInTheDocument();
    expect(screen.getByText("社区")).toBeInTheDocument();
    expect(screen.getByText("未审核")).toBeInTheDocument();
    expect(screen.getAllByText("已启用").length).toBeGreaterThan(0);
    expect(screen.getAllByText(/当前版本 1\.0\.0/).length).toBeGreaterThan(0);
    expect(
      screen.getAllByText("保留了本地工程").length,
    ).toBeGreaterThan(0);
    expect(screen.getByRole("button", { name: "回退" })).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "更新" }).length).toBeGreaterThan(0);
  });

  it("keeps host navigation in a dedicated safe rail beside ordinary module content", async () => {
    useWorkshopStore
      .getState()
      .openModule("fixture.hello", "1.0.0");

    const result = renderManager(
      fakeApi([installed()]),
      fakeStorage(),
      "desktop-secure",
    );

    const runtimeShell = await screen.findByTestId(
      "workshop-runtime-shell",
    );
    expect(runtimeShell).toHaveClass(
      "flex",
      "h-full",
      "min-h-0",
      "w-full",
      "overflow-hidden",
    );
    expect(runtimeShell).not.toHaveClass(
      "panel-surface",
      "overflow-auto",
    );
    const backButton = screen.getByRole("button", {
      name: "返回创意工坊",
    });
    expect(backButton).toHaveClass("size-8");
    const hostNavigation = screen.getByRole("navigation", {
      name: "创意工坊",
    });
    const moduleViewport = screen.getByTestId(
      "workshop-module-viewport",
    );
    const ordinaryModule = screen.getByRole("region", {
      name: "普通模块上传与校准页",
    });
    expect(hostNavigation).toContainElement(backButton);
    expect(hostNavigation).not.toContainElement(ordinaryModule);
    expect(moduleViewport).toContainElement(ordinaryModule);
    expect(runtimeShell).toContainElement(hostNavigation);
    expect(runtimeShell).toContainElement(moduleViewport);
    expect(hostNavigation.parentElement).toBe(runtimeShell);
    expect(moduleViewport.parentElement).toBe(runtimeShell);
    expect(hostNavigation).not.toHaveClass("absolute", "fixed");
    expect(result.container.querySelector(".max-w-\\[96rem\\]")).toBeNull();
    expect(
      screen.queryByText(/测试模块 · v1\.0\.0/),
    ).not.toBeInTheDocument();
    expect(
      ordinaryModule.parentElement,
    ).toHaveClass("h-full", "min-h-0", "overflow-hidden");
  });

  it("passes live language and theme state to the open runtime", async () => {
    useWorkshopStore
      .getState()
      .openModule("fixture.hello", "1.0.0");
    renderManager(
      fakeApi([installed()]),
      fakeStorage(),
      "desktop-secure",
    );

    expect(await screen.findByTestId("module-ui-state")).toHaveTextContent(
      "zh-CN/light",
    );
    act(() => {
      useSettingsStore.setState({ language: "en", theme: "dark" });
    });
    await waitFor(() =>
      expect(screen.getByTestId("module-ui-state")).toHaveTextContent(
        "en-US/dark",
      ),
    );
  });

  it("keeps the runtime mounted briefly when returning to the manager", async () => {
    renderManager(
      fakeApi([installed()]),
      fakeStorage(true),
      "desktop-secure",
    );
    fireEvent.click(
      await screen.findByRole("button", { name: "打开" }),
    );
    expect(
      screen.getByRole("region", { name: "普通模块上传与校准页" }),
    ).toBeInTheDocument();

    vi.useFakeTimers();
    fireEvent.click(
      screen.getByRole("button", { name: "返回创意工坊" }),
    );

    expect(
      screen.getByRole("region", { name: "普通模块上传与校准页" }),
    ).toBeInTheDocument();
    expect(useWorkshopStore.getState().activeModule).not.toBeNull();

    act(() => vi.advanceTimersByTime(349));
    expect(
      screen.getByRole("region", { name: "普通模块上传与校准页" }),
    ).toBeInTheDocument();

    await act(async () => { vi.advanceTimersByTime(1); });
    expect(useWorkshopStore.getState().activeModule).toBeNull();
    expect(
      screen.getByRole("heading", { name: "创意工坊" }),
    ).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "打开" }));
    expect(
      screen.getByRole("button", { name: "返回创意工坊" }),
    ).toBeEnabled();
  });

  it("keeps the manager usable when the module-list response is malformed", async () => {
    const api = fakeApi([]);
    vi.mocked(api.listModules).mockResolvedValue({
      modules: undefined,
    } as unknown as Awaited<ReturnType<WorkshopManagerApi["listModules"]>>);

    renderManager(api);

    expect(
      await screen.findByText("无法读取已安装模块。"),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("heading", { name: "创意工坊" }),
    ).toBeInTheDocument();
    expect(
      screen.getByText("尚未安装任何创意工坊模块。"),
    ).toBeInTheDocument();
  });

  it("shows Discover entries only from a verified catalog", async () => {
    const api = fakeApi([]);
    vi.mocked(api.fetchCatalog).mockResolvedValue(catalog(false));
    renderManager(api);

    fireEvent.click(screen.getByRole("button", { name: "发现" }));
    expect(
      await screen.findByText("暂时无法验证创意工坊目录，未显示任何模块。"),
    ).toBeInTheDocument();
    expect(screen.queryByText("测试模块")).not.toBeInTheDocument();

    vi.mocked(api.fetchCatalog).mockResolvedValue(catalog(true));
    fireEvent.click(screen.getByRole("button", { name: "重试" }));
    expect(await screen.findByText("测试模块")).toBeInTheDocument();
  });

  it("shows neutral retry guidance when the catalog cannot be reached", async () => {
    const api = fakeApi([]);
    vi.mocked(api.fetchCatalog).mockRejectedValue(new Error("network timeout"));
    renderManager(api);

    fireEvent.click(screen.getByRole("button", { name: "发现" }));
    expect(await screen.findByText("暂时无法加载创意工坊目录，请检查网络后重试。")).toBeInTheDocument();
    vi.mocked(api.fetchCatalog).mockResolvedValue(catalog(true));
    fireEvent.click(screen.getByRole("button", { name: "重试" }));
    expect(await screen.findByText("测试模块")).toBeInTheDocument();
  });

  it.each([
    {
      language: "zh" as const,
      status: 502,
      updateLabel: "更新",
      backLabel: "返回创意工坊",
      message: "插件包暂时无法下载，请检查网络后重试。",
      activeVersion: "当前版本 1.0.0",
      retainedProject: "保留了本地工程",
      stagedVersion: "待激活版本 1.1.0",
    },
    {
      language: "en" as const,
      status: 504,
      updateLabel: "Update",
      backLabel: "Back to Creative Workshop",
      message: "The connection timed out. Check your network and try again.",
      activeVersion: "Current version 1.0.0",
      retainedProject: "Local projects retained",
      stagedVersion: "Candidate version 1.1.0",
    },
  ])("shows neutral download guidance in $language and allows an update retry", async (labels) => {
    useSettingsStore.setState({ language: labels.language });
    const api = { ...fakeApi(), installRegistry: workshopApi.installRegistry };
    const storage = fakeStorage(true);
    const originalAdapter = apiClient.defaults.adapter;
    let connectionFailed = true;
    apiClient.defaults.adapter = async (config) => {
      const response = {
        status: connectionFailed ? labels.status : 200,
        statusText: connectionFailed ? "Download failed" : "OK",
        data: connectionFailed
          ? {
              detail: {
                code: "registry-download-network-error",
                message: "The upstream connection ended before the package arrived.",
              },
            }
          : {
              module: installed({
                candidate_version: "1.1.0",
                versions: ["1.0.0", "1.1.0"],
                version_details: [version("1.0.0"), version("1.1.0")],
              }),
            },
        headers: {},
        config,
      };
      if (connectionFailed) {
        throw new AxiosError("Request failed", "ERR_BAD_RESPONSE", config, undefined, response);
      }
      return response;
    };

    try {
      renderManager(api, storage);
      fireEvent.click(await screen.findByRole("button", { name: labels.updateLabel }));

      expect(await screen.findByText(labels.message)).toBeInTheDocument();
      expect(useErrorTicketPromptStore.getState().pending).toBeNull();
      expect(postClientLog).toHaveBeenCalledWith("api: request failed", expect.objectContaining({
        details: expect.objectContaining({
          url: "/workshop/v1/install/registry",
          status_code: labels.status,
        }),
      }));
      expect(useActionHistoryStore.getState().history).toEqual(expect.arrayContaining([
        expect.objectContaining({
          action_type: "api_error",
          error: expect.objectContaining({ path: "/workshop/v1/install/registry", status_code: labels.status }),
        }),
      ]));
      expect(screen.getByText(labels.activeVersion)).toBeInTheDocument();
      expect(screen.getByText(labels.retainedProject)).toBeInTheDocument();
      expect(storage.deleteModuleProjects).not.toHaveBeenCalled();
      expect(storage.restoreSnapshot).not.toHaveBeenCalled();
      expect(screen.getByRole("button", { name: labels.updateLabel })).toBeEnabled();

      connectionFailed = false;
      fireEvent.click(screen.getByRole("button", { name: labels.updateLabel }));

      expect(await screen.findByText("fixture.hello@1.1.0")).toBeInTheDocument();
      fireEvent.click(screen.getByRole("button", { name: labels.backLabel }));
      expect(await screen.findByText(labels.stagedVersion)).toBeInTheDocument();
      expect(screen.queryByText(labels.message)).not.toBeInTheDocument();
      expect(screen.getByText(labels.activeVersion)).toBeInTheDocument();
      expect(screen.getByText(labels.retainedProject)).toBeInTheDocument();
      expect(storage.deleteModuleProjects).not.toHaveBeenCalled();
    } finally {
      apiClient.defaults.adapter = originalAdapter;
    }
  });

  it("keeps package-validation failures separate from GitHub connection failures", async () => {
    const api = { ...fakeApi(), installRegistry: workshopApi.installRegistry };
    const originalAdapter = apiClient.defaults.adapter;
    apiClient.defaults.adapter = async (config) => {
      throw new AxiosError("Invalid package", "ERR_BAD_RESPONSE", config, undefined, {
        status: 502,
        statusText: "Bad Gateway",
        data: { detail: "The Registry package is invalid." },
        headers: {},
        config,
      });
    };
    try {
      renderManager(api);

      fireEvent.click(await screen.findByRole("button", { name: "更新" }));

      expect(await screen.findByText("模块操作失败，现有安装和工程数据未被替换。")).toBeInTheDocument();
      expect(screen.queryByText(/网络加速器/)).not.toBeInTheDocument();
      expect(useErrorTicketPromptStore.getState().pending).toBeNull();
      expect(postClientLog).toHaveBeenCalledWith("api: request failed", expect.anything());
    } finally {
      apiClient.defaults.adapter = originalAdapter;
    }
  });

  it("keeps converter recovery and explains how to install a missing recipe module", async () => {
    useWorkshopStore.getState().openRecipe({
      manifestSchemaVersion: 1,
      moduleId: "third-party.missing",
      moduleVersion: "2.3.4",
      projectSchemaVersion: "missing/v1",
      renderSchemaVersion: "missing-render/v1",
      payload: { privateProject: [1, 2, 3] },
    });

    renderManager(fakeApi([]));

    expect(
      await screen.findByText(
        "主图和转换参数已恢复。若要继续编辑，请安装 third-party.missing 的 2.3.4 版本。",
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "前往发现" }),
    ).toBeInTheDocument();
  });

  it("accepts only a package file or a canonical GitHub repository URL", async () => {
    const api = fakeApi([]);
    vi.mocked(api.installLocal).mockResolvedValue({ module: installed() });
    vi.mocked(api.installGithub).mockResolvedValue({ module: installed() });
    renderManager(api);

    fireEvent.click(screen.getByRole("button", { name: "开发者" }));
    const input = screen.getByLabelText("本地模块包");
    fireEvent.change(input, {
      target: {
        files: [
          new File(["package"], "fixture.lumina-workshop", {
            type: "application/zip",
          }),
        ],
      },
    });
    await waitFor(() =>
      expect(api.installLocal).toHaveBeenCalledTimes(1),
    );

    fireEvent.change(
      screen.getByRole("textbox", { name: "GitHub 仓库" }),
      { target: { value: "https://github.com/example/fixture" } },
    );
    fireEvent.change(
      screen.getByRole("textbox", { name: "精确版本" }),
      { target: { value: "1.0.0" } },
    );
    fireEvent.click(screen.getByRole("button", { name: "从 GitHub 安装" }));
    await waitFor(() =>
      expect(api.installGithub).toHaveBeenCalledWith(
        "https://github.com/example/fixture",
        "1.0.0",
        expect.any(Function),
      ),
    );
  });

  it("reviews every first-install permission before opening and activating a local candidate", async () => {
    const candidate = installed({
      source: "local",
      active_version: null,
      candidate_version: "1.0.0",
      runtime_url: null,
      version_details: [
        version("1.0.0", [
          "image.pick",
          "project.storage",
          "color-library.read",
          "handoff.image",
        ]),
      ],
    });
    const activated = {
      ...candidate,
      active_version: "1.0.0",
      candidate_version: null,
    };
    const api = fakeApi([]);
    vi.mocked(api.installLocal).mockResolvedValue({
      module: candidate,
    });
    vi.mocked(api.activateModule).mockResolvedValue({
      module: activated,
    });
    vi.mocked(api.recordRuntimeSuccess).mockResolvedValue({
      module: activated,
    });
    renderManager(api, fakeStorage(), "desktop-secure");

    fireEvent.click(screen.getByRole("button", { name: "开发者" }));
    fireEvent.change(screen.getByLabelText("本地模块包"), {
      target: {
        files: [
          new File(["package"], "fixture.lumina-workshop", {
            type: "application/zip",
          }),
        ],
      },
    });

    const dialog = await screen.findByRole("dialog", {
      name: "确认模块权限",
    });
    expect(within(dialog).getByText("选择图片")).toBeInTheDocument();
    expect(within(dialog).getByText("读写模块工程")).toBeInTheDocument();
    expect(
      within(dialog).getByText("读取当前打印色库"),
    ).toBeInTheDocument();
    expect(
      within(dialog).getByText("将图像交给转换器"),
    ).toBeInTheDocument();
    expect(
      screen.queryByLabelText("普通模块上传与校准页"),
    ).not.toBeInTheDocument();
    expect(api.activateModule).not.toHaveBeenCalled();

    fireEvent.click(
      within(dialog).getByRole("button", {
        name: "确认权限并打开",
      }),
    );
    expect(
      await screen.findByLabelText("普通模块上传与校准页"),
    ).toBeInTheDocument();
    expect(api.activateModule).not.toHaveBeenCalled();

    fireEvent.click(
      screen.getByRole("button", { name: "模拟模块就绪" }),
    );
    await waitFor(() =>
      expect(api.activateModule).toHaveBeenCalledWith(
        "fixture.hello",
        "1.0.0",
      ),
    );
  });

  it("can resume permission review for an already staged first-install candidate", async () => {
    const candidate = installed({
      source: "local",
      active_version: null,
      candidate_version: "1.0.0",
      runtime_url: null,
      version_details: [
        version("1.0.0", [
          "image.pick",
          "project.storage",
          "color-library.read",
          "handoff.image",
        ]),
      ],
    });
    renderManager(
      fakeApi([candidate]),
      fakeStorage(),
      "desktop-secure",
    );

    fireEvent.click(
      await screen.findByRole("button", {
        name: "审查权限并打开候选版本",
      }),
    );

    expect(
      await screen.findByRole("dialog", {
        name: "确认模块权限",
      }),
    ).toBeInTheDocument();
  });

  it("requires permission-expansion confirmation and candidate readiness before activation", async () => {
    const current = installed();
    const expandedCatalog = catalog();
    expandedCatalog.modules[0].versions[0].permissions.push({
      name: "image.pick",
      reason: "Choose a pattern",
    });
    const candidate = installed({
      candidate_version: "1.1.0",
      versions: ["1.0.0", "1.1.0"],
      version_details: [
        version("1.0.0"),
        version("1.1.0", ["project.storage", "image.pick"]),
      ],
    });
    const api = fakeApi([current]);
    vi.mocked(api.fetchCatalog).mockResolvedValue(expandedCatalog);
    vi.mocked(api.installRegistry).mockResolvedValue({
      module: candidate,
    });
    vi.mocked(api.activateModule).mockResolvedValue({
      module: {
        ...candidate,
        active_version: "1.1.0",
        candidate_version: null,
      },
    });
    vi.mocked(api.recordRuntimeSuccess).mockResolvedValue({
      module: candidate,
    });
    renderManager(api, fakeStorage(), "desktop-secure");

    fireEvent.click(await screen.findByRole("button", { name: "更新" }));
    expect(await screen.findByText("新增权限")).toBeInTheDocument();
    expect(screen.getByText("选择图片")).toBeInTheDocument();
    expect(api.installRegistry).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "确认权限并更新" }));
    expect(
      await screen.findByLabelText("普通模块上传与校准页"),
    ).toBeInTheDocument();
    expect(api.activateModule).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "模拟模块就绪" }));
    await waitFor(() =>
      expect(api.activateModule).toHaveBeenCalledWith(
        "fixture.hello",
        "1.1.0",
      ),
    );
  });

  it("asks again when an update adds material.import", async () => {
    const current = installed();
    const expandedCatalog = catalog();
    expandedCatalog.modules[0].versions[0].permissions.push({
      name: "material.import",
      reason: "Import the measured material",
    });
    const api = fakeApi([current]);
    vi.mocked(api.fetchCatalog).mockResolvedValue(expandedCatalog);
    renderManager(api, fakeStorage(), "desktop-secure");

    fireEvent.click(await screen.findByRole("button", { name: "更新" }));
    expect(await screen.findByText("新增权限")).toBeInTheDocument();
    expect(screen.getByText("经你确认后导入耗材到耗材库")).toBeInTheDocument();
    expect(screen.getByText("Import the measured material")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "取消" }));
    expect(api.installRegistry).not.toHaveBeenCalled();
  });

  it("confirms each material import in a host dialog before uploading", async () => {
    useSettingsStore.setState({ language: "en", theme: "light" });
    useWorkshopStore.setState({
      activeModule: { moduleId: "fixture.hello", version: "1.0.0" },
    });
    materialLibrary.importGradientCardMaterials.mockReset().mockResolvedValue({
      status: "success",
      message: "ok",
      imported_count: 1,
      imported_materials: [
        { material_name: "PLA White", directory_name: "example-pla-white" },
      ],
    });
    materialLibrary.listGradientCardMaterials.mockReset().mockResolvedValue({
      status: "success",
      message: "ok",
      materials: [],
    });
    const module = installed({
      version_details: [version("1.0.0", ["material.import"])],
    });
    renderManager(fakeApi([module]), fakeStorage(), "desktop-secure", MaterialImportFrame);

    fireEvent.click(await screen.findByRole("button", { name: "request import" }));
    const dialog = await screen.findByRole("dialog", { name: "Import material" });
    expect(within(dialog).getByText("Fixture module (fixture.hello 1.0.0)")).toBeInTheDocument();
    expect(within(dialog).getByText("Fixture Publisher")).toBeInTheDocument();
    expect(within(dialog).getByText("pla-white.zip · 2.0 KB")).toBeInTheDocument();
    expect(within(dialog).getByText("Provided by the module (not verified by Lumina)")).toBeInTheDocument();
    expect(within(dialog).getByText("PLA White")).toBeInTheDocument();
    expect(within(dialog).getByText("3 readings")).toBeInTheDocument();

    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() =>
      expect(screen.getByTestId("material-import-result")).toHaveTextContent(
        JSON.stringify({ status: "cancelled" }),
      ),
    );
    expect(screen.queryByRole("dialog", { name: "Import material" })).toBeNull();
    expect(materialLibrary.importGradientCardMaterials).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "request import" }));
    fireEvent.click(
      within(await screen.findByRole("dialog", { name: "Import material" }))
        .getByRole("button", { name: "Import" }),
    );
    await waitFor(() =>
      expect(screen.getByTestId("material-import-result")).toHaveTextContent(
        JSON.stringify({
          status: "imported",
          materials: [{ directoryName: "example-pla-white", name: "PLA White" }],
        }),
      ),
    );
    expect(materialLibrary.importGradientCardMaterials).toHaveBeenCalledTimes(1);
    expect(materialLibrary.listGradientCardMaterials).toHaveBeenCalledTimes(1);
  });

  it("shows archive transfer progress and then asks for the staged localized update permission", async () => {
    const api = fakeApi([installed()]);
    const published = catalog();
    published.modules[0].versions[0].workshop_api_min = "1.2.0";
    published.modules[0].versions[0].permissions.push({ name: "image.pick", reason: "Choose a pattern." });
    vi.mocked(api.fetchCatalog).mockResolvedValue(published);
    const updatedVersion = version("1.1.0", ["project.storage"]);
    updatedVersion.permissions.push({
      name: "image.pick",
      reason: "Choose a pattern.",
      reason_i18n: { zh_cn: "选择用于编辑的图案", en_us: "Choose a pattern." },
    });
    const staged = installed({
      candidate_version: "1.1.0",
      versions: ["1.0.0", "1.1.0"],
      version_details: [version("1.0.0"), updatedVersion],
    });
    let finishInstall: (() => void) | undefined;
    vi.mocked(api.installRegistry).mockImplementation((_id, _version, report) => {
      report?.({
        phase: "downloading",
        download: {
          source: "github.com", file_name: "fixture.hello-1.1.0.lumina-workshop",
          file_index: 1, file_count: 1, received_bytes: 1024, total_bytes: 4096,
          bytes_per_second: 1024, eta_seconds: 3,
        },
      });
      return new Promise((resolve) => {
        finishInstall = () => resolve({ module: staged });
      });
    });
    renderManager(api, fakeStorage(), "desktop-secure");

    fireEvent.click(await screen.findByRole("button", { name: "更新" }));
    expect(await screen.findByText("下载扩展包")).toBeInTheDocument();
    expect(screen.getByText("本阶段已下载 1.0 KB / 4.0 KB")).toBeInTheDocument();
    expect(screen.getByText("1.0 KB/秒")).toBeInTheDocument();
    expect(screen.getByText("本阶段约剩 3 秒")).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).toBeNull();

    finishInstall?.();
    const dialog = await screen.findByRole("dialog", { name: "确认模块权限" });
    expect(within(dialog).getByText("选择用于编辑的图案")).toBeInTheDocument();
    expect(within(dialog).queryByText("Choose a pattern.")).toBeNull();
    expect(api.activateModule).not.toHaveBeenCalled();
    expect(screen.queryByLabelText("普通模块上传与校准页")).toBeNull();
  });

  it("keeps official uninstall tombstones and offers offline seed restore", async () => {
    const tombstone = installed({
      source: "seed",
      official: true,
      enabled: false,
      active_version: null,
      versions: [],
      version_details: [],
      runtime_url: null,
      official_uninstalled: true,
    });
    const api = fakeApi([tombstone]);
    vi.mocked(api.restoreOfficialSeed).mockResolvedValue({
      module: installed({
        source: "seed",
        official: true,
        active_version: null,
        candidate_version: "1.0.0",
      }),
    });
    renderManager(api);

    expect(
      await screen.findByText("官方模块已卸载"),
    ).toBeInTheDocument();
    fireEvent.click(
      screen.getByRole("button", { name: "从离线种子恢复" }),
    );
    await waitFor(() =>
      expect(api.restoreOfficialSeed).toHaveBeenCalledWith(
        "fixture.hello",
      ),
    );
    expect(await screen.findByText("确认模块权限")).toBeInTheDocument();
    expect(screen.getByText("读写模块工程")).toBeInTheDocument();
  });

  it("preserves projects by default and requires an explicit destructive checkbox", async () => {
    const api = fakeApi([installed()]);
    const storage = fakeStorage(true);
    vi.mocked(api.uninstallModule).mockResolvedValue({ module: null });
    renderManager(api, storage);

    fireEvent.click(await screen.findByRole("button", { name: "卸载" }));
    const dialog = screen.getByRole("dialog", { name: "卸载模块" });
    expect(
      within(dialog).getByRole("checkbox", { name: "同时删除本地工程" }),
    ).not.toBeChecked();
    fireEvent.click(within(dialog).getByRole("button", { name: "确认卸载" }));
    await waitFor(() =>
      expect(api.uninstallModule).toHaveBeenCalledWith(
        "fixture.hello",
        false,
      ),
    );
    expect(storage.deleteModuleProjects).not.toHaveBeenCalled();
  });

  it("deletes project storage only after the destructive checkbox is selected", async () => {
    const api = fakeApi([installed()]);
    const storage = fakeStorage(true);
    vi.mocked(api.uninstallModule).mockResolvedValue({ module: null });
    renderManager(api, storage);

    fireEvent.click(await screen.findByRole("button", { name: "卸载" }));
    const dialog = screen.getByRole("dialog", { name: "卸载模块" });
    fireEvent.click(
      within(dialog).getByRole("checkbox", {
        name: "同时删除本地工程",
      }),
    );
    expect(api.uninstallModule).not.toHaveBeenCalled();
    fireEvent.click(
      within(dialog).getByRole("button", { name: "确认卸载" }),
    );

    await waitFor(() =>
      expect(api.uninstallModule).toHaveBeenCalledWith(
        "fixture.hello",
        true,
      ),
    );
    expect(storage.deleteModuleProjects).toHaveBeenCalledWith(
      "fixture.hello",
    );
  });

  it("allows community and local modules to open in browser mode without a legacy sandbox banner", async () => {
    const api = fakeApi([
      installed(),
      installed({
        module_id: "fixture.local",
        source: "github",
        official: true,
      }),
      installed({
        module_id: "fixture.filesystem",
        source: "local",
        official: true,
      }),
    ]);
    renderManager(api);

    const openButtons = await screen.findAllByRole("button", {
      name: "打开",
    });
    expect(openButtons).toHaveLength(3);
    expect(openButtons.every((button) => !button.hasAttribute("disabled"))).toBe(
      true,
    );
    expect(screen.queryByText(/浏览器限制模式|桌面安全模式/)).not.toBeInTheDocument();
  });

  it("opens an official Registry module in browser mode", async () => {
    const api = fakeApi([installed({ official: true })]);
    renderManager(api);

    const openButton = await screen.findByRole("button", {
      name: "打开",
    });
    expect(openButton).toBeEnabled();
    fireEvent.click(openButton);

    expect(
      screen.getByRole("region", {
        name: "普通模块上传与校准页",
      }),
    ).toBeInTheDocument();
    await waitFor(() =>
      expect(
        useWorkshopStore.getState().activeRuntimeContext,
      ).toEqual({
        installSource: "registry",
        auditStatus: "official",
      }),
    );
  });

  it("renders README as sanitized Markdown and never executes raw HTML", async () => {
    const api = fakeApi([installed()]);
    vi.mocked(api.fetchDetails).mockResolvedValue({
      module_id: "fixture.hello",
      version: "1.0.0",
      readme_markdown:
        "<script>alert('unsafe')</script>\n\n# 安全标题\n\n**加粗内容**",
      license_text: "MIT",
      gallery_urls: [],
    });
    const result = renderManager(api);

    fireEvent.click(await screen.findByRole("button", { name: "详情" }));
    expect(await screen.findByRole("heading", { name: "安全标题" })).toBeInTheDocument();
    expect(screen.getByText("加粗内容")).toBeInTheDocument();
    expect(result.container.querySelector("script")).toBeNull();
    expect(
      screen.getByText("<script>alert('unsafe')</script>"),
    ).toBeInTheDocument();
  });

  it("persists only the view and active module identity", () => {
    useWorkshopStore.getState().openRecipe({
      manifestSchemaVersion: 1,
      moduleId: "fixture.hello",
      moduleVersion: "1.0.0",
      projectSchemaVersion: "fixture/v1",
      renderSchemaVersion: "fixture-render/v1",
      payload: { privateMatrix: [1, 2, 3] },
    });
    useWorkshopStore.getState().setDiagnostics({
      projectSchemaVersion: "fixture/v1",
      inputMode: "private-mode",
      rows: 3,
      columns: 3,
      compression: 50,
      errorCode: "private-error",
    });

    const persisted =
      localStorage.getItem("lumina-workshop-shell") ?? "";
    expect(persisted).toContain("fixture.hello");
    expect(persisted).not.toContain("privateMatrix");
    expect(persisted).not.toContain("private-mode");
    expect(persisted).not.toContain("private-error");
  });

  it("opens local and github installed v3 packages using their actual source instead of local-dev", async () => {
    const activatedManifests: Array<{ id: string; source: string }> = [];
    const realActivate = workshopV3Runtime.activate.bind(workshopV3Runtime);
    const activateSpy = vi
      .spyOn(workshopV3Runtime, "activate")
      .mockImplementation((manifest) => {
        activatedManifests.push({ id: manifest.id, source: manifest.source });
        return realActivate(manifest, {
          moduleLoader: async (url) => {
            expect(url).toBe(
              `/api/workshop/v1/v3/modules/${encodeURIComponent(manifest.id)}/${encodeURIComponent(manifest.version)}/assets/${manifest.entry}`,
            );
            return {
              activate() {},
              mount(_slot, container) {
                const node = document.createElement("div");
                node.textContent = `mounted:${manifest.id}`;
                container.append(node);
                return () => node.remove();
              },
            };
          },
        });
      });

    const fetchSpy = vi
      .spyOn(globalThis, "fetch")
      .mockImplementation(async () =>
        new Response(
          JSON.stringify({
            installed: {
              "fixture.v3.local": { entry: "index.js", required_capabilities: ["ui"] },
              "fixture.v3.github": { entry: "dist/main.js", required_capabilities: ["ui"] },
            },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      );

    try {
      const localV3 = installed({
        module_id: "fixture.v3.local",
        source: "local",
        active_version: "2.1.0",
        versions: ["2.1.0"],
        version_details: [
          {
            ...version("2.1.0", []),
            manifest_version: 3,
          },
        ],
      });
      const githubV3 = installed({
        module_id: "fixture.v3.github",
        source: "github",
        active_version: "1.4.0",
        versions: ["1.4.0"],
        version_details: [
          {
            ...version("1.4.0", []),
            manifest_version: 3,
          },
        ],
      });
      const api = fakeApi([localV3, githubV3]);
      renderManager(api);

      const openButtons = await screen.findAllByRole("button", { name: "打开" });
      expect(openButtons).toHaveLength(2);

      fireEvent.click(openButtons[0]);
      expect(await screen.findByText("mounted:fixture.v3.local")).toBeInTheDocument();

      fireEvent.click(openButtons[1]);
      expect(await screen.findByText("mounted:fixture.v3.github")).toBeInTheDocument();

      expect(activatedManifests).toEqual([
        { id: "fixture.v3.local", source: "local" },
        { id: "fixture.v3.github", source: "github" },
      ]);
      expect(screen.queryByText(/模块操作失败/)).not.toBeInTheDocument();
    } finally {
      fetchSpy.mockRestore();
      activateSpy.mockRestore();
      await workshopV3Runtime.disposeAll();
    }
  });
});
