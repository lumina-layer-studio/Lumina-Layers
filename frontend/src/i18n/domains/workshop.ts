import type { TranslationEntry } from "../translations";

export const workshopTranslations: Record<string, TranslationEntry> = {
  "workshop.title": {
    zh: "创意工坊",
    en: "Creative Workshop",
  },
  "workshop.description": {
    zh: "使用 Lumina 官方与受信任模块分析、编辑并准备特殊图像工作流。",
    en: "Use official and trusted Lumina modules to analyze, edit, and prepare specialized image workflows.",
  },
  "workshop.official": {
    zh: "官方",
    en: "Official",
  },
  "workshop.moduleMeta": {
    zh: "{author} · v{version}",
    en: "{author} · v{version}",
  },
  "workshop.open": {
    zh: "打开",
    en: "Open",
  },
  "workshop.continue": {
    zh: "继续",
    en: "Continue",
  },
  "workshop.newProject": {
    zh: "新建项目",
    en: "New project",
  },
  "workshop.back": {
    zh: "返回创意工坊",
    en: "Back to Creative Workshop",
  },
  "workshop.localOnly": {
    zh: "第一版仅加载随 Lumina 发布并列入白名单的模块，项目保存在本机。",
    en: "This first release loads only modules shipped with and whitelisted by Lumina. Projects stay on this device.",
  },
  "workshop.capabilityManaged": {
    zh: "模块权限由 Lumina 宿主管理。",
    en: "Module capabilities are managed by the Lumina host.",
  },
  "workshop.persistenceUnavailable": {
    zh: "浏览器无法使用持久化存储。本次项目仍可编辑，但关闭页面后不会保留。",
    en: "Persistent browser storage is unavailable. You can keep editing this session, but the project will not survive closing the page.",
  },
  "workshop.moduleErrorTitle": {
    zh: "模块暂时无法打开",
    en: "The module could not open",
  },
  "workshop.moduleErrorDescription": {
    zh: "项目数据仍然保留。请返回工坊后重试。",
    en: "Your project data is still preserved. Return to the workshop and try again.",
  },
  workshop_source_banner_title: {
    zh: "创意工坊图像",
    en: "Creative Workshop image",
  },
  workshop_source_banner_module: {
    zh: "来源模块",
    en: "Source module",
  },
  workshop_source_banner_module_value: {
    zh: "{id} · v{version}",
    en: "{id} · v{version}",
  },
  workshop_source_banner_print_library: {
    zh: "当前打印色库",
    en: "Current print library",
  },
  workshop_source_banner_library_unavailable: {
    zh: "尚未选择可用色库",
    en: "No usable library selected",
  },
  workshop_source_banner_library_changed: {
    zh: "打印色库已变化；图纸原色不受影响，将按当前色库重新叠色。",
    en: "The print library changed. Source colors are unchanged and will be remapped with the current library.",
  },
  workshop_source_banner_guidance: {
    zh: "源色色块由创意工坊保留；下方 LUT 或耗材档案只负责叠色打印，不会覆盖源色。",
    en: "Source color blocks stay with the Workshop project. The LUT or material archive below controls layered printing without replacing those source colors.",
  },
  workshop_runtime_preparing: {
    zh: "正在准备模块",
    en: "Preparing module",
  },
  workshop_runtime_loading: {
    zh: "正在加载模块",
    en: "Loading module",
  },
  workshop_runtime_handshaking: {
    zh: "正在建立安全连接",
    en: "Establishing secure connection",
  },
  workshop_runtime_waiting_ready: {
    zh: "正在等待模块就绪",
    en: "Waiting for module readiness",
  },
  workshop_runtime_running: {
    zh: "运行中",
    en: "Running",
  },
  workshop_runtime_desktop_required: {
    zh: "此模块需要 Lumina 桌面版才能运行",
    en: "This module requires the Lumina desktop app",
  },
  workshop_runtime_disabled: {
    zh: "此模块已被禁用",
    en: "This module is disabled",
  },
  workshop_runtime_incompatible: {
    zh: "此模块与当前创意工坊接口不兼容",
    en: "This module is incompatible with the current Workshop API",
  },
  workshop_runtime_handshake_timeout: {
    zh: "模块启动超时",
    en: "Module startup timed out",
  },
  workshop_runtime_snapshot_failed: {
    zh: "更新前项目快照失败，模块未启动",
    en: "The pre-update project snapshot failed, so the module was not started",
  },
  workshop_runtime_activation_failed: {
    zh: "候选版本未能安全激活",
    en: "The candidate version could not be activated safely",
  },
  workshop_runtime_load_failed: {
    zh: "模块加载失败",
    en: "Module failed to load",
  },
  workshop_runtime_disconnected: {
    zh: "模块连接已断开。未保存的编辑可能无法恢复。",
    en: "The module disconnected. Unsaved edits may be lost.",
  },
  workshop_runtime_reload: {
    zh: "重新加载模块",
    en: "Reload module",
  },
  "workshop.manager.eyebrow": {
    zh: "Lumina Studio",
    en: "Lumina Studio",
  },
  "workshop.manager.description": {
    zh: "安装、管理并在隔离环境中运行图像创作模块。",
    en: "Install, manage, and run image-creation modules in an isolated environment.",
  },
  "workshop.manager.navigation": {
    zh: "创意工坊页面",
    en: "Creative Workshop views",
  },
  "workshop.manager.view.installed": {
    zh: "已安装",
    en: "Installed",
  },
  "workshop.manager.view.discover": {
    zh: "发现",
    en: "Discover",
  },
  "workshop.manager.view.developer": {
    zh: "开发者",
    en: "Developer",
  },
  "workshop.manager.source.official": {
    zh: "官方",
    en: "Official",
  },
  "workshop.manager.source.community": {
    zh: "社区",
    en: "Community",
  },
  "workshop.manager.source.unreviewed": {
    zh: "未审核",
    en: "Unreviewed",
  },
  "workshop.manager.enabled": {
    zh: "已启用",
    en: "Enabled",
  },
  "workshop.manager.disabled": {
    zh: "已停用",
    en: "Disabled",
  },
  "workshop.manager.currentVersion": {
    zh: "当前版本 {version}",
    en: "Current version {version}",
  },
  "workshop.manager.candidateVersion": {
    zh: "待激活版本 {version}",
    en: "Candidate version {version}",
  },
  "workshop.manager.activeMeta": {
    zh: "{name} · v{version}",
    en: "{name} · v{version}",
  },
  "workshop.manager.updateAvailable": {
    zh: "可更新至 {version}",
    en: "Update available: {version}",
  },
  "workshop.manager.projectsRetained": {
    zh: "保留了本地工程",
    en: "Local projects retained",
  },
  "workshop.manager.officialUninstalled": {
    zh: "官方模块已卸载",
    en: "Official module is uninstalled",
  },
  "workshop.manager.restoreSeed": {
    zh: "从离线种子恢复",
    en: "Restore from offline seed",
  },
  "workshop.manager.open": {
    zh: "打开",
    en: "Open",
  },
  "workshop.manager.reviewCandidate": {
    zh: "审查权限并打开候选版本",
    en: "Review permissions and open candidate",
  },
  "workshop.manager.blocked": {
    zh: "已被 Registry 阻止",
    en: "Blocked by the Registry",
  },
  "workshop.manager.desktopOnly": {
    zh: "仅桌面版可打开",
    en: "Desktop app required",
  },
  "workshop.manager.details": {
    zh: "详情",
    en: "Details",
  },
  "workshop.manager.update": {
    zh: "更新",
    en: "Update",
  },
  "workshop.manager.rollback": {
    zh: "回退",
    en: "Roll back",
  },
  "workshop.manager.enable": {
    zh: "启用",
    en: "Enable",
  },
  "workshop.manager.disable": {
    zh: "停用",
    en: "Disable",
  },
  "workshop.manager.uninstall": {
    zh: "卸载",
    en: "Uninstall",
  },
  "workshop.manager.install": {
    zh: "安装",
    en: "Install",
  },
  "workshop.manager.installedCurrent": {
    zh: "已安装最新兼容版本",
    en: "Latest compatible version installed",
  },
  "workshop.manager.loading": {
    zh: "正在读取已安装模块…",
    en: "Loading installed modules…",
  },
  "workshop.manager.loadError": {
    zh: "无法读取已安装模块。",
    en: "Installed modules could not be loaded.",
  },
  "workshop.manager.noInstalled": {
    zh: "尚未安装任何创意工坊模块。",
    en: "No Creative Workshop modules are installed.",
  },
  "workshop.manager.catalogLoading": {
    zh: "正在验证创意工坊目录…",
    en: "Verifying the Workshop catalog…",
  },
  "workshop.manager.catalogInvalid": {
    zh: "目录签名验证失败，未显示任何模块。",
    en: "Catalog signature verification failed. No modules are shown.",
  },
  "workshop.manager.catalogUnavailable": {
    zh: "暂时无法加载创意工坊目录，请检查网络后重试。",
    en: "Unable to load the Workshop catalog. Check your network and try again.",
  },
  "workshop.manager.retry": {
    zh: "重试",
    en: "Retry",
  },
  "workshop.manager.runtime.desktop-secure": {
    zh: "桌面安全模式：社区模块在独立沙箱中运行，无法访问网络或本机文件路径。",
    en: "Desktop secure mode: community modules run in an isolated sandbox without network or filesystem-path access.",
  },
  "workshop.manager.runtime.browser-restricted": {
    zh: "浏览器限制模式：预装官方模块和签名 Registry 中的官方模块可在受限沙箱运行；社区与未审核模块需要桌面版。",
    en: "Browser restricted mode: bundled official modules and official modules from the signed Registry can run in the restricted sandbox; community and unreviewed modules require the desktop app.",
  },
  "workshop.manager.runtime.unsafe-development": {
    zh: "不安全开发模式：仅本地模块可用合成数据调试，不会获得真实图片、工程或色库。",
    en: "Unsafe development mode: local modules receive synthetic debug data instead of real images, projects, or color libraries.",
  },
  "workshop.manager.operationError": {
    zh: "模块操作失败，现有安装和工程数据未被替换。",
    en: "The module operation failed. Existing installation and project data were not replaced.",
  },
  "workshop.manager.downloadNetworkError": {
    zh: "插件包暂时无法下载，请检查网络后重试。",
    en: "The plugin package is temporarily unavailable. Check your network and try again.",
  },
  "workshop.manager.downloadTimeout": {
    zh: "网络连接超时，请检查网络后重试。",
    en: "The connection timed out. Check your network and try again.",
  },
  "workshop.manager.recipeImportSaveError": {
    zh: "无法把分享配方交给模块；转换器内容仍然可用。",
    en: "The shared recipe could not be handed to the module; converter content remains available.",
  },
  "workshop.manager.recipeModuleMissing": {
    zh: "主图和转换参数已恢复。若要继续编辑，请安装 {id} 的 {version} 版本。",
    en: "The image and converter settings were restored. Install {id} version {version} to continue editing.",
  },
  "workshop.manager.recipeModuleDiscover": {
    zh: "前往发现",
    en: "Open Discover",
  },
  "workshop.manager.localTitle": {
    zh: "安装本地模块包",
    en: "Install a local module package",
  },
  "workshop.manager.localDescription": {
    zh: "选择经过验证的 .lumina-workshop 单文件安装包。浏览器中不会向它提供真实数据。",
    en: "Choose a validated single-file .lumina-workshop package. Browser mode does not provide it with real data.",
  },
  "workshop.manager.localPackage": {
    zh: "本地模块包",
    en: "Local module package",
  },
  "workshop.manager.localInvalid": {
    zh: "请选择扩展名为 .lumina-workshop 的安装包。",
    en: "Choose a package with the .lumina-workshop extension.",
  },
  "workshop.manager.githubTitle": {
    zh: "从 GitHub Release 安装",
    en: "Install from a GitHub Release",
  },
  "workshop.manager.githubRepository": {
    zh: "GitHub 仓库",
    en: "GitHub repository",
  },
  "workshop.manager.githubPlaceholder": {
    zh: "https://github.com/所有者/仓库",
    en: "https://github.com/owner/repository",
  },
  "workshop.manager.exactVersion": {
    zh: "精确版本",
    en: "Exact version",
  },
  "workshop.manager.installGithub": {
    zh: "从 GitHub 安装",
    en: "Install from GitHub",
  },
  "workshop.manager.githubInvalid": {
    zh: "请输入规范的 GitHub 仓库地址和精确语义版本。",
    en: "Enter a canonical GitHub repository URL and an exact semantic version.",
  },
  "workshop.manager.permissionTitle": {
    zh: "确认新增权限",
    en: "Confirm added permissions",
  },
  "workshop.manager.permissionInstallTitle": {
    zh: "确认模块权限",
    en: "Confirm module permissions",
  },
  "workshop.manager.permissionDescription": {
    zh: "这个更新请求了当前版本没有的权限。确认前不会安装或激活候选版本。",
    en: "This update requests permissions not used by the current version. The candidate will not be installed or activated before confirmation.",
  },
  "workshop.manager.permissionInstallDescription": {
    zh: "安装包已通过校验并暂存。确认后才会在隔离环境中启动，并在成功就绪后激活。",
    en: "The package has been validated and staged. It runs only after confirmation and activates only after becoming ready in the sandbox.",
  },
  "workshop.manager.newPermissions": {
    zh: "新增权限",
    en: "Added permissions",
  },
  "workshop.manager.requestedPermissions": {
    zh: "请求的权限",
    en: "Requested permissions",
  },
  "workshop.manager.confirmPermissions": {
    zh: "确认权限并更新",
    en: "Confirm permissions and update",
  },
  "workshop.manager.confirmPermissionsAndOpen": {
    zh: "确认权限并打开",
    en: "Confirm permissions and open",
  },
  "workshop.manager.cancel": {
    zh: "取消",
    en: "Cancel",
  },
  "workshop.manager.permission.image.pick": {
    zh: "选择图片",
    en: "Choose images",
  },
  "workshop.manager.permission.project.storage": {
    zh: "读写模块工程",
    en: "Read and write module projects",
  },
  "workshop.manager.permission.color-library.read": {
    zh: "读取当前打印色库",
    en: "Read the current print color library",
  },
  "workshop.manager.permission.handoff.image": {
    zh: "将图像交给转换器",
    en: "Hand images to the converter",
  },
  "workshop.manager.permission.material.import": {
    zh: "经你确认后导入耗材到耗材库",
    en: "Import materials into the material library after you confirm",
  },
  "workshop.materialImport.title": {
    zh: "导入耗材",
    en: "Import material",
  },
  "workshop.materialImport.description": {
    zh: "此模块请求把一个耗材归档导入你的耗材库。Lumina 会先校验归档，失败时不会留下任何改动。",
    en: "This module asks to import one material archive into your material library. Lumina validates the archive first and leaves no changes if the import fails.",
  },
  "workshop.materialImport.module": {
    zh: "模块",
    en: "Module",
  },
  "workshop.materialImport.publisher": {
    zh: "发布者",
    en: "Publisher",
  },
  "workshop.materialImport.review": {
    zh: "审核等级",
    en: "Review level",
  },
  "workshop.materialImport.file": {
    zh: "文件",
    en: "File",
  },
  "workshop.materialImport.summary": {
    zh: "由模块提供的说明（Lumina 未核实）",
    en: "Provided by the module (not verified by Lumina)",
  },
  "workshop.materialImport.confirm": {
    zh: "导入",
    en: "Import",
  },
  "workshop.manager.uninstallTitle": {
    zh: "卸载模块",
    en: "Uninstall module",
  },
  "workshop.manager.uninstallDescription": {
    zh: "卸载会删除这个模块，本地工程默认保留。",
    en: "Uninstalling removes this module. Its local projects are kept by default.",
  },
  "workshop.manager.deleteProjects": {
    zh: "同时删除本地工程",
    en: "Also delete local projects",
  },
  "workshop.manager.confirmUninstall": {
    zh: "确认卸载",
    en: "Confirm uninstall",
  },
  "workshop.manager.close": {
    zh: "关闭",
    en: "Close",
  },
  "workshop.manager.detailsError": {
    zh: "无法读取此版本的公开说明。",
    en: "Public details for this version could not be loaded.",
  },
  "workshop.manager.license": {
    zh: "许可证",
    en: "License",
  },
  "workshop.manager.view.storage": {
    zh: "存储",
    en: "Storage",
  },
  "workshop.manager.deleteTaskData": {
    zh: "同时删除原图副本和处理结果",
    en: "Also delete source-image copies and results",
  },
  "workshop.manager.retainModels": {
    zh: "保留已下载的模型，重装时直接复用",
    en: "Keep downloaded models to reuse if you reinstall",
  },
  "workshop.manager.uninstallBackendNote": {
    zh: "后端的运行环境会一并删除，其他模块仍在用的部分除外。保留的原图副本和处理结果会在任务完成 14 天后自动删除。",
    en: "The backend's environment is removed too, except parts other modules still use. If you keep source-image copies and results, they're deleted automatically 14 days after their task finished.",
  },
  "workshop.backend.setupTitle": {
    zh: "运行本机后端",
    en: "Run a local backend",
  },
  "workshop.backend.setupIntro": {
    zh: "{name} 需要在这台电脑上运行后端程序。Lumina 会先下载所需组件，之后后端只在有任务时启动，空闲后自动停止。",
    en: "{name} needs to run a backend program on this computer. Lumina downloads what it needs first. After that, the backend starts only when there's a task and stops when idle.",
  },
  "workshop.backend.review.official": {
    zh: "官方模块：已与创意工坊目录核对。",
    en: "Official module: verified against the Workshop catalog.",
  },
  "workshop.backend.review.reviewed": {
    zh: "社区模块：此版本已通过审核。",
    en: "Community module: this version has been reviewed.",
  },
  "workshop.backend.review.unreviewed": {
    zh: "未审核：此版本没有审核记录。",
    en: "Unreviewed: this version has no review record.",
  },
  "workshop.backend.capabilities": {
    zh: "模块声明",
    en: "Module declaration",
  },
  "workshop.backend.noCapabilities": {
    zh: "模块声明不会联网、启动其他程序或访问任务文件夹以外的文件。",
    en: "The module declares that it will not access the network, start other programs, or access files outside its task folder.",
  },
  "workshop.backend.capability.network": {
    zh: "联网",
    en: "Network access",
  },
  "workshop.backend.capability.subprocess": {
    zh: "启动其他程序",
    en: "Running other programs",
  },
  "workshop.backend.capability.external-files": {
    zh: "访问任务文件夹以外的文件",
    en: "Files outside its task folder",
  },
  "workshop.backend.footprint": {
    zh: "下载与磁盘占用",
    en: "Download and disk space",
  },
  "workshop.backend.newDownload": {
    zh: "需要下载约 {bytes}",
    en: "About {bytes} to download",
  },
  "workshop.backend.newDownloadPartial": {
    zh: "已知需下载约 {bytes}，总量待确认",
    en: "About {bytes} of known downloads. The total is still being determined.",
  },
  "workshop.backend.environmentReused": {
    zh: "本机已有相同的运行环境，直接复用，不用再下载运行库。",
    en: "The same environment is already on this computer and will be reused; no libraries need downloading.",
  },
  "workshop.backend.dependencies": {
    zh: "运行库：{packages} 个，其中 {shared} 个本机已有；需下载约 {bytes}",
    en: "Libraries: {packages}, {shared} already on this computer; about {bytes} to download",
  },
  "workshop.backend.unknownSizes": {
    zh: "{count} 个运行库没有标明大小，安装后会显示实际占用。",
    en: "Libraries without a listed size: {count}. Actual disk use is shown after installing.",
  },
  "workshop.backend.interpreter": {
    zh: "需要下载 Python {version}（各模块共用，占用约 {bytes}）",
    en: "Python {version} will be downloaded (shared by all modules, about {bytes} on disk)",
  },
  "workshop.backend.model": {
    zh: "模型 {file}（{bytes}，许可：{license}）",
    en: "Model {file} ({bytes}, license: {license})",
  },
  "workshop.backend.shared": {
    zh: "已在本机",
    en: "Already on this computer",
  },
  "workshop.backend.variantsAvailable": {
    zh: "可选加速（{names}）开启后才下载；不开启时用 CPU 运行。",
    en: "Optional acceleration ({names}) downloads only if you turn it on; otherwise the backend runs on the CPU.",
  },
  "workshop.backend.blocked": {
    zh: "此版本已被创意工坊目录阻止，后端无法启动。你的数据会保留。",
    en: "The Workshop catalog has blocked this version, so its backend can't start. Your data is kept.",
  },
  "workshop.backend.platformUnsupported": {
    zh: "这个模块的后端不支持当前系统。",
    en: "This module's backend doesn't support this system.",
  },
  "workshop.backend.toolUnavailable": {
    zh: "当前 Lumina 缺少安装后端所需的工具，无法安装后端。",
    en: "This copy of Lumina is missing the tool needed to install backends.",
  },
  "workshop.backend.unreviewedWarning": {
    zh: "后端以你的账户权限运行，可以读取、修改或删除你能访问的本地文件，也可以执行代码。仅在信任开发者时继续。",
    en: "The backend runs with your account permissions. It can read, modify, or delete local files you can access and can execute code. Continue only if you trust the developer.",
  },
  "workshop.backend.unreviewedRisk": {
    zh: "安全风险 · 未经审查的后端",
    en: "Security risk · Unreviewed backend",
  },
  "workshop.backend.sources": {
    zh: "首选下载源",
    en: "Preferred download sources",
  },
  "workshop.backend.sourcePlan": {
    zh: "预计首选下载源",
    en: "Expected download sources",
  },
  "workshop.backend.sourcePlanFiles": {
    zh: "{source} · {count} 个文件 · {size}",
    en: "{source} · {count} file(s) · {size}",
  },
  "workshop.backend.sourcePending": {
    zh: "来源待确认",
    en: "Source pending",
  },
  "workshop.backend.source.tuna": {
    zh: "清华 PyPI 镜像",
    en: "Tsinghua PyPI mirror",
  },
  "workshop.backend.source.python": {
    zh: "Python 解释器",
    en: "Python interpreter",
  },
  "workshop.backend.source.wheels": {
    zh: "Python 依赖包",
    en: "Python dependencies",
  },
  "workshop.backend.source.models": {
    zh: "模型",
    en: "Models",
  },
  "workshop.backend.source.artifacts": {
    zh: "附加文件",
    en: "Additional files",
  },
  "workshop.backend.source.auto": {
    zh: "自动 · 失败后尝试备用源",
    en: "Automatic · Try another source on failure",
  },
  "workshop.backend.source.original": {
    zh: "原始地址",
    en: "Original source",
  },
  "workshop.backend.artifact": {
    zh: "附加文件 {file}（{bytes}，许可 {license}）",
    en: "Additional file {file} ({bytes}, license {license})",
  },
  "workshop.backend.phase.python-download": {
    zh: "下载 Python",
    en: "Downloading Python",
  },
  "workshop.backend.phase.python-install": {
    zh: "解包并安装 Python",
    en: "Extracting and installing Python",
  },
  "workshop.backend.phase.wheel-download": {
    zh: "下载运行库",
    en: "Downloading libraries",
  },
  "workshop.backend.phase.file-download": {
    zh: "下载模型与附加文件",
    en: "Downloading models and additional files",
  },
  "workshop.backend.phase.variant-download": {
    zh: "下载加速运行库",
    en: "Downloading acceleration libraries",
  },
  "workshop.backend.phase.variant-install": {
    zh: "安装加速运行库",
    en: "Installing acceleration libraries",
  },
  "workshop.backend.variantCancelled": {
    zh: "已取消加速准备，当前可使用 CPU。",
    en: "Acceleration setup was cancelled. CPU remains available.",
  },
  "workshop.backend.retryAcceleration": {
    zh: "重试加速安装",
    en: "Retry acceleration setup",
  },
  "workshop.backend.phase.variant-check": {
    zh: "检查加速后端",
    en: "Checking the accelerated backend",
  },
  "workshop.backend.phase.complete": {
    zh: "安装完成",
    en: "Installation complete",
  },
  "workshop.backend.progress.step": {
    zh: "第 {index}/{count} 步",
    en: "Step {index} of {count}",
  },
  "workshop.backend.progress.overall": {
    zh: "安装总进度",
    en: "Overall installation progress",
  },
  "workshop.backend.progress.starting": {
    zh: "正在准备安装",
    en: "Preparing installation",
  },
  "workshop.backend.progress.currentFile": {
    zh: "当前文件",
    en: "Current file",
  },
  "workshop.backend.progress.fileIndex": {
    zh: "第 {index}/{count} 个",
    en: "{index} of {count}",
  },
  "workshop.backend.progress.phaseBytes": {
    zh: "本阶段已下载",
    en: "This phase",
  },
  "workshop.backend.progress.speed": {
    zh: "下载速度",
    en: "Speed",
  },
  "workshop.backend.progress.phaseRemaining": {
    zh: "本阶段剩余",
    en: "Phase time left",
  },
  "workshop.backend.progress.totalBytes": {
    zh: "合计已下载",
    en: "Total downloaded",
  },
  "workshop.backend.progress.totalRemaining": {
    zh: "全部下载剩余",
    en: "All downloads left",
  },
  "workshop.backend.progress.measuring": {
    zh: "测速中",
    en: "Measuring",
  },
  "workshop.backend.progress.calculating": {
    zh: "计算中",
    en: "Calculating",
  },
  "workshop.backend.progress.unknown": {
    zh: "未知",
    en: "Unknown",
  },
  "workshop.backend.progress.done": {
    zh: "已完成",
    en: "Done",
  },
  "workshop.backend.progress.downloadsDone": {
    zh: "下载已完成",
    en: "Downloads finished",
  },
  "workshop.backend.progress.etaSeconds": {
    zh: "约 {count} 秒",
    en: "About {count} sec",
  },
  "workshop.backend.progress.etaMinutes": {
    zh: "约 {count} 分钟",
    en: "About {count} min",
  },
  "workshop.backend.progress.cancelling": {
    zh: "正在取消…",
    en: "Cancelling…",
  },
  "workshop.backend.downloadFile": {
    zh: "{file} · {source} · 第 {index}/{count} 个",
    en: "{file} · {source} · File {index} of {count}",
  },
  "workshop.backend.downloadBytes": {
    zh: "本阶段已下载 {received} / {total}",
    en: "Downloaded in this phase {received} / {total}",
  },
  "workshop.backend.downloadFileBytes": {
    zh: "当前文件已下载 {received} / {total}",
    en: "Current file {received} / {total}",
  },
  "workshop.backend.downloadOverall": {
    zh: "合计已下载 {received} / {total}",
    en: "Total downloaded {received} / {total}",
  },
  "workshop.backend.downloadAbout": {
    zh: "约 {bytes}",
    en: "about {bytes}",
  },
  "workshop.backend.downloadKnownSizes": {
    zh: "已知部分约 {bytes}",
    en: "about {bytes} with known sizes",
  },
  "workshop.backend.downloadOverallEtaSeconds": {
    zh: "全部下载约剩 {count} 秒",
    en: "About {count} sec for all downloads",
  },
  "workshop.backend.downloadOverallEtaMinutes": {
    zh: "全部下载约剩 {count} 分钟",
    en: "About {count} min for all downloads",
  },
  "workshop.manager.archive.resolving": {
    zh: "准备扩展包",
    en: "Preparing the extension package",
  },
  "workshop.manager.archive.downloading": {
    zh: "下载扩展包",
    en: "Downloading the extension package",
  },
  "workshop.manager.archive.uploading": {
    zh: "传输本地扩展包",
    en: "Transferring the local package",
  },
  "workshop.manager.archive.localFile": {
    zh: "本地文件",
    en: "Local file",
  },
  "workshop.manager.archive.uploadedBytes": {
    zh: "已传输 {received} / {total}",
    en: "Transferred {received} / {total}",
  },
  "workshop.manager.archive.verifying": {
    zh: "校验扩展包",
    en: "Verifying the extension package",
  },
  "workshop.manager.archive.installing": {
    zh: "安装扩展包",
    en: "Installing the extension package",
  },
  "workshop.storage.wheelCache": {
    zh: "已校验的运行库下载缓存 {count} 个文件，共 {bytes}",
    en: "Verified library download cache · {count} files, {bytes}",
  },
  "workshop.backend.downloadSizeUnknown": {
    zh: "总量未知",
    en: "Unknown total",
  },
  "workshop.backend.downloadMeter": {
    zh: "下载进度",
    en: "Download progress",
  },
  "workshop.backend.downloadSpeed": {
    zh: "{speed}/秒",
    en: "{speed}/s",
  },
  "workshop.backend.downloadEtaSeconds": {
    zh: "本阶段约剩 {count} 秒",
    en: "About {count} sec left in this phase",
  },
  "workshop.backend.downloadEtaMinutes": {
    zh: "本阶段约剩 {count} 分钟",
    en: "About {count} min left in this phase",
  },
  "workshop.backend.downloadFileEtaSeconds": {
    zh: "当前文件约剩 {count} 秒",
    en: "About {count} sec left for this file",
  },
  "workshop.backend.downloadFileEtaMinutes": {
    zh: "当前文件约剩 {count} 分钟",
    en: "About {count} min left for this file",
  },
  "workshop.backend.acknowledgeUnreviewed": {
    zh: "我信任发布者，允许运行未经审核的代码",
    en: "I trust the publisher and allow this unreviewed code to run",
  },
  "workshop.backend.authorizeAndPrepare": {
    zh: "允许并安装",
    en: "Allow and install",
  },
  "workshop.backend.prepare": {
    zh: "安装",
    en: "Install",
  },
  "workshop.backend.preparing": {
    zh: "正在安装后端",
    en: "Installing the backend",
  },
  "workshop.backend.phase.interpreter": {
    zh: "准备 Python",
    en: "Setting up Python",
  },
  "workshop.backend.phase.environment": {
    zh: "安装运行库",
    en: "Installing libraries",
  },
  "workshop.backend.phase.models": {
    zh: "下载模型",
    en: "Downloading models",
  },
  "workshop.backend.phase.self-check": {
    zh: "检查能否正常运行",
    en: "Checking that it runs",
  },
  "workshop.backend.cancelPreparation": {
    zh: "取消安装",
    en: "Cancel installation",
  },
  "workshop.backend.prepareFailed": {
    zh: "后端安装失败。错误代码：{code}",
    en: "Backend installation failed. Error code: {code}",
  },
  "workshop.backend.statusUnavailable": {
    zh: "暂时无法获取后端状态。",
    en: "Backend status isn't available right now.",
  },
  "workshop.backend.state.unprepared": {
    zh: "后端未安装",
    en: "Backend not installed",
  },
  "workshop.backend.state.preparing": {
    zh: "后端安装中",
    en: "Installing backend",
  },
  "workshop.backend.state.prepareFailed": {
    zh: "后端安装失败",
    en: "Backend installation failed",
  },
  "workshop.backend.state.authorizationRequired": {
    zh: "需要你重新允许后端运行",
    en: "Backend needs your approval again",
  },
  "workshop.backend.state.stopped": {
    zh: "后端已就绪，用到时自动启动",
    en: "Backend ready; starts when needed",
  },
  "workshop.backend.state.starting": {
    zh: "后端正在启动",
    en: "Backend starting",
  },
  "workshop.backend.state.ready": {
    zh: "后端空闲，稍后自动停止",
    en: "Backend idle; stops automatically after a while",
  },
  "workshop.backend.state.busy": {
    zh: "后端正在处理任务，停止会取消任务",
    en: "Backend running a task; stopping cancels it",
  },
  "workshop.backend.state.stopping": {
    zh: "后端正在停止",
    en: "Backend stopping",
  },
  "workshop.backend.state.failed": {
    zh: "后端启动失败",
    en: "Backend failed to start",
  },
  "workshop.backend.prepareAction": {
    zh: "安装后端",
    en: "Set up backend",
  },
  "workshop.backend.stop": {
    zh: "停止后端",
    en: "Stop backend",
  },
  "workshop.backend.footprintMeasured": {
    zh: "磁盘占用：新增 {new}，复用 {shared}",
    en: "Disk use: {new} new, {shared} reused",
  },
  "workshop.backend.acceleration": {
    zh: "加速",
    en: "Acceleration",
  },
  "workshop.backend.cpu": {
    zh: "仅 CPU",
    en: "CPU only",
  },
  "workshop.backend.variantFailed": {
    zh: "加速无法启用，已改用 CPU。",
    en: "Acceleration couldn't start; using the CPU instead.",
  },
  "workshop.backend.stopFailed": {
    zh: "后端未停止：{reason}",
    en: "Backend didn't stop: {reason}",
  },
  "workshop.backend.accelerationFailed": {
    zh: "加速设置未更改：{reason}",
    en: "Acceleration wasn't changed: {reason}",
  },
  "workshop.backend.cancelFailed": {
    zh: "未能取消，安装仍在继续：{reason}",
    en: "Couldn't cancel; installation is still running: {reason}",
  },
  "workshop.backend.statusStale": {
    zh: "后端状态未能刷新，可能不是最新的。",
    en: "Couldn't refresh the backend status; it may be out of date.",
  },
  "workshop.backend.error.authorization": {
    zh: "需要你重新允许后端运行。点击“安装后端”，确认后再试。",
    en: "The backend needs your approval again. Choose “Set up backend”, confirm, then try again.",
  },
  "workshop.backend.error.taskActive": {
    zh: "还有任务在运行。等任务完成或停止后端后再试。",
    en: "A task is still running. Wait for it to finish or stop the backend, then try again.",
  },
  "workshop.backend.error.conflict": {
    zh: "后端状态已变化，请查看当前状态后再试。",
    en: "The backend's state has changed. Check it, then try again.",
  },
  "workshop.backend.error.gone": {
    zh: "该项已不存在，可能已被删除或卸载。",
    en: "This item no longer exists; it may have been deleted or uninstalled.",
  },
  "workshop.backend.error.network": {
    zh: "Lumina 没有响应。请稍后重试；如果一直这样，请重启 Lumina。",
    en: "Lumina didn't respond. Try again in a moment, or restart Lumina if this keeps happening.",
  },
  "workshop.backend.error.generic": {
    zh: "操作未完成。请重试；如果问题持续，请提交反馈。",
    en: "The action didn't complete. Try again, or submit feedback if it keeps happening.",
  },
  "workshop.report.title": {
    zh: "卸载结果",
    en: "Uninstall results",
  },
  "workshop.report.cleared": {
    zh: "已删除",
    en: "Deleted",
  },
  "workshop.report.shared": {
    zh: "其他模块仍在使用",
    en: "Still used by other modules",
  },
  "workshop.report.retained": {
    zh: "按你的选择保留",
    en: "Kept as you chose",
  },
  "workshop.report.failed": {
    zh: "未能删除",
    en: "Couldn't delete",
  },
  "workshop.report.none": {
    zh: "无",
    en: "None",
  },
  "workshop.report.users": {
    zh: "使用者：{users}",
    en: "Used by: {users}",
  },
  "workshop.report.willRetry": {
    zh: "正被占用，稍后自动重试",
    en: "In use; Lumina will retry later",
  },
  "workshop.report.scope": {
    zh: "这里只列出 Lumina 管理的文件。模块写到其他位置的文件不在其中，也没有被删除。",
    en: "This covers only files Lumina manages. Anything the module saved elsewhere isn't listed and wasn't deleted.",
  },
  "workshop.report.kind.module-code": {
    zh: "模块代码",
    en: "Module code",
  },
  "workshop.report.kind.projects": {
    zh: "工程",
    en: "Projects",
  },
  "workshop.report.kind.module-cache": {
    zh: "缓存和临时文件",
    en: "Cache and temporary files",
  },
  "workshop.report.kind.task-data": {
    zh: "原图副本和处理结果",
    en: "Source-image copies and results",
  },
  "workshop.report.kind.environments": {
    zh: "运行环境",
    en: "Environments",
  },
  "workshop.report.kind.environment": {
    zh: "运行环境",
    en: "Environment",
  },
  "workshop.report.kind.shared-files": {
    zh: "共享文件",
    en: "Shared files",
  },
  "workshop.report.kind.interpreters": {
    zh: "Python",
    en: "Python",
  },
  "workshop.report.kind.model": {
    zh: "模型",
    en: "Model",
  },
  "workshop.report.kind.model-files": {
    zh: "模型副本",
    en: "Model copies",
  },
  "workshop.report.kind.file": {
    zh: "文件",
    en: "File",
  },
  "workshop.storage.title": {
    zh: "后端存储",
    en: "Backend storage",
  },
  "workshop.storage.description": {
    zh: "查看模块后端占用的空间，删除不再需要的模型和处理结果。",
    en: "See how much space module backends use, and delete kept models or task results you no longer need.",
  },
  "workshop.storage.loadError": {
    zh: "无法读取后端存储信息。",
    en: "Couldn't load backend storage.",
  },
  "workshop.storage.refreshError": {
    zh: "存储信息未能刷新，可能不是最新的。",
    en: "Couldn't refresh storage; it may be out of date.",
  },
  "workshop.storage.deleteFailed": {
    zh: "未删除：{reason}",
    en: "Not deleted: {reason}",
  },
  "workshop.storage.modelCopies": {
    zh: "模型副本：{count} 个，{bytes}（此磁盘无法共用同一份文件，每个版本各存一份）",
    en: "Model copies: {count}, {bytes} (this drive can't share one file between versions, so each keeps its own copy)",
  },
  "workshop.storage.empty": {
    zh: "模块后端还没有占用空间。",
    en: "Module backends aren't using any space yet.",
  },
  "workshop.storage.environments": {
    zh: "运行环境",
    en: "Environments",
  },
  "workshop.storage.environmentRow": {
    zh: "Python {python} · {packages} 个运行库 · 单独占用 {bytes} · 使用者：{users}",
    en: "Python {python} · {packages} libraries · {bytes} not shared · used by: {users}",
  },
  "workshop.storage.noUsers": {
    zh: "无，之后会自动删除",
    en: "none; will be removed automatically",
  },
  "workshop.storage.sharedStore": {
    zh: "共享文件：{count} 个，{bytes}",
    en: "Shared files: {count}, {bytes}",
  },
  "workshop.storage.interpreters": {
    zh: "Python 版本：{versions}",
    en: "Python versions: {versions}",
  },
  "workshop.storage.retainedModels": {
    zh: "卸载时保留的模型",
    en: "Models kept after uninstalling",
  },
  "workshop.storage.delete": {
    zh: "删除",
    en: "Delete",
  },
  "workshop.storage.taskData": {
    zh: "原图副本和处理结果",
    en: "Source-image copies and results",
  },
  "workshop.storage.taskRow": {
    zh: "{module}：{count} 个任务，{bytes}",
    en: "{module}: {count} tasks, {bytes}",
  },
  "workshop.storage.retention": {
    zh: "原图副本和处理结果会在任务完成 14 天后自动删除，也可以现在手动删除。",
    en: "Copies and results are deleted automatically 14 days after their task finishes. You can also delete them now.",
  },
  "workshop.storage.pending": {
    zh: "{count} 个文件正被占用，稍后或下次启动时会再尝试删除。",
    en: "Files in use and not yet deleted: {count}. Lumina will retry later or at next startup.",
  },
};
