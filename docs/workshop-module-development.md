# 创意工坊模块开发与发布指南

Creative Workshop module development and release guide

## 先理解边界

创意工坊模块是独立发布、由用户安装的自包含网页应用。模块不能导入 Lumina Studio
源码、React 组件、Zustand store、Electron preload 或私有接口；它只能通过公开
`@lumina/workshop-sdk` 与宿主通信。

正式模块运行在 `sandbox="allow-scripts"` 的 iframe 中。桌面版还会按已提交的模块
frame 拦截网络、WebSocket、跳转、弹窗、权限和下载。普通浏览器只运行签名
Registry 中标记为 `official` 的模块、预装官方 seed 和测试 fixture；Registry 社区
模块、GitHub 模块和普通本地模块需要桌面版，本地模块只有在显式不安全开发模式中
才能用合成数据调试。

浏览器放行不会增加权限：iframe 不获得 `allow-same-origin`，固定 CSP 仍保持
`default-src 'none'` 和 `connect-src 'none'`。模块只能使用 manifest 声明且由宿主
实现的 RPC 能力；服务端安装状态仍是 `source` 与 `official` 身份的最终来源。

这套边界对官方模块和第三方模块相同。不要尝试通过 `fetch`、CDN、动态 `import()`、
`eval`、本地文件路径或父页面 DOM 绕过它。

## 获取不可变 SDK

新模块推荐使用的公开 SDK 是：

- npm 包名：`@lumina/workshop-sdk`
- 版本：`1.0.2`
- 公开源码仓库：`https://github.com/lumina-layer-studio/Lumina-Workshop-SDK`
- GitHub Release tag：`v1.0.2`
- 资产：`lumina-workshop-sdk-1.0.2.tgz`
- 校验文件：`lumina-workshop-sdk-1.0.2.tgz.sha256`

SDK 只通过独立公开仓库的不可变 GitHub Release 分发，不发布可变 `latest` 资产，
也不发布到 npm registry。依赖必须写成包含精确版本的 Release URL：

```bash
pnpm add --save-exact \
  https://github.com/lumina-layer-studio/Lumina-Workshop-SDK/releases/download/v1.0.2/lumina-workshop-sdk-1.0.2.tgz
```

发布资产的 SHA-256 是
`f23f8d0b5181116e8173c0a6f4171405980269615f429be4805973ec4efa93ad`；
也可下载同一 Release 的校验文件独立核对。模块仓库必须提交 `pnpm-lock.yaml`，
CI 使用 `pnpm install --frozen-lockfile`。不要依赖本机 vendor 文件、Lumina
工作区中的 `workspace:*` 路径或未发布的 SDK 源码。

### 版本兼容与预装包 / Compatibility and bundled modules

SDK 包版本、Workshop API 版本和模块版本分别管理，不能用它们的数字是否相同判断兼容性。

| 项目 / Item | 当前版本 / Version | 用途 / Purpose |
| --- | --- | --- |
| 宿主锁定的 SDK / Host SDK pin | `1.0.1` | 固定宿主依赖，不限制模块使用 SDK 1.0.2 / Host pin, not a module SDK requirement |
| 推荐的模块 SDK / Recommended module SDK | `1.0.2` | 新模块开发 / New module development |
| Workshop API / Manifest | `1.0.0` / `1` | 两个 SDK 版本共用 / Shared protocol and package format |
| 官方预装拼豆包 / Bundled bead module | `1.0.9` | 固定的离线安装与恢复包 / Pinned offline installation and recovery |
| 在线拼豆更新 / Catalog bead update | `1.0.9` | 用户可安装的已审核更新 / Reviewed user-installed update |

SDK 1.0.2 保留 PNG 交接和 `ui.getState()`，新增可选 `svgBytes`、
`recommendedTotalThicknessMm` 和 `ui.stateChanged` 事件订阅。当前宿主已实现这些扩展；
面向不支持扩展的旧宿主时，应只发送基础 PNG 交接字段，省略 `svgBytes` 和
`recommendedTotalThicknessMm`；同时提供 PNG 并不会让旧宿主接受未知字段。
只面向支持扩展的宿主时，应声明并测试对应宿主范围。宿主不推送事件时仍读取初始状态。
兼容范围由 manifest 的 `workshopApi` 和 `luminaVersion` 声明，并由宿主安装时校验。

SDK 1.0.1 and 1.0.2 share Workshop API 1.0.0 and manifest v1. SDK 1.0.2 adds
optional SVG/thickness handoff and live UI events. The current host supports
these extensions. For older hosts without extension support, send only the base
PNG handoff fields and omit `svgBytes` and `recommendedTotalThicknessMm`;
including PNG alongside unknown fields is not a fallback. Alternatively, require
a tested host range that supports the extensions. Use `ui.getState()` when a host
does not push UI events.
Declare and test the required host range in the manifest rather than matching
the host's SDK dependency version.

预装包保持锁定，不会因为在线目录出现新版本而在启动时强制升级。在线更新仍先作为候选
版本安装，成功启动后才启用；离线恢复仍使用锁定的预装包。SDK、预装包和签名目录的
历史资产不得替换或重新发布。

The bundled seed remains pinned and does not force an update on startup.
Catalog updates activate only after the candidate starts successfully. Offline
recovery uses the pinned seed; existing release assets remain immutable.

## 最小仓库结构

```text
my-workshop-module/
├── .github/workflows/ci.yml
├── .github/workflows/release.yml
├── LICENSE
├── README.md
├── manifest.json
├── package.json
├── pnpm-lock.yaml
├── public/assets/icon.png
├── scripts/package.mjs
├── src/main.ts
└── test/
```

构建产物必须收敛为一个自包含 `ui/index.html`。JavaScript、CSS、worker 和运行所需
图像都应内联为脚本、样式、`data:` 或 `blob:`；运行时不能引用包内其他文件或外部
URL。

## Manifest v1

`manifest.json` 使用关闭式结构，未知字段、未知权限、重复权限和不完整 SemVer 都会
使安装失败：

```json
{
  "manifestVersion": 1,
  "id": "example.pattern-editor",
  "version": "1.0.0",
  "name": {
    "zh-CN": "图案编辑器",
    "en-US": "Pattern Editor"
  },
  "description": {
    "zh-CN": "读取图纸、校正网格并向 Lumina 交接图像。",
    "en-US": "Read a pattern, correct its grid, and hand an image to Lumina."
  },
  "publisher": "Example Studio",
  "workshopApi": {
    "min": "1.0.0",
    "maxExclusive": "2.0.0"
  },
  "luminaVersion": {
    "min": "2.0.0"
  },
  "entrypoints": {
    "ui": "ui/index.html"
  },
  "permissions": [
    {
      "name": "image.pick",
      "reason": "由用户选择一张图纸并读取其像素"
    },
    {
      "name": "project.storage",
      "reason": "保存和恢复本模块的编辑工程"
    },
    {
      "name": "handoff.image",
      "reason": "把用户确认的 PNG 交给 Lumina 转换器"
    }
  ]
}
```

模块 ID 是永久的全局身份，应使用小写分段名。版本、Release tag、包名和 manifest
版本必须精确一致。同一模块 ID 不能换仓库或改作另一种产品。

仓库更名或转移时，登记的仓库地址和历史签名记录保持不变。宿主只接受 GitHub API
从登记地址确认的当前仓库及其精确 Release 资产地址；模块 ID、发布者和审核身份的
变更仍需单独审核。不要用任意新仓库地址替换登记记录。

Repository redirects preserve the reviewed source identity. GitHub API metadata
must confirm the current repository before a changed asset URL is accepted;
publisher or trust changes still require separate review.

### v1 权限

| 权限 | SDK 调用 | 宿主边界 |
| --- | --- | --- |
| `image.pick` | `client.image.pick()` | 用户主动选择；类型、解码尺寸和 64 MiB 上限由宿主校验 |
| `project.storage` | `client.projects.*` | 只能访问本模块命名空间；单记录 64 MiB、模块总量 256 MiB |
| `color-library.read` | `client.colorLibrary.read()` | 只返回规范化色库，不暴露 LUT、耗材档案路径或私有状态 |
| `handoff.image` | `client.handoff.image()` | 重新校验 PNG、像素、物理尺寸、色库身份和 1 MiB 配方信封 |
| `material.import` | `client.materials.import()` | 每次调用都由宿主对话框确认；每次一个 Stage-A 耗材归档，最多 8 MiB；复用耗材库导入器校验与回滚；仅限本机或桌面宿主（Workshop API 1.2.0） |
| `stack-result.read` | `client.stackResult.read()` | 只读取主工作区**已提交**的叠色快照；未提交编辑返回 `stack-result-uncommitted`；不暴露 `session_id`、路径或磁盘位置（Workshop API 1.3.0） |
| `swatch-card.export` | `client.swatchCard.generate()` / `.download()` | 单卡最多 256 色、整套最多 256 卡；每模块同时只生成一张；下载由宿主顶层受信窗口触发（Workshop API 1.3.0） |

| Permission | SDK call | Host boundary |
| --- | --- | --- |
| `material.import` | `client.materials.import()` | A host dialog confirms every call; one Stage-A material archive per call, at most 8 MiB; validated and rolled back by the material-library importer; local or desktop hosts only (Workshop API 1.2.0) |
| `stack-result.read` | `client.stackResult.read()` | Reads only the main workspace's **committed** stack snapshot; uncommitted edits fail with `stack-result-uncommitted`; never exposes `session_id`, paths, or disk locations (Workshop API 1.3.0) |
| `swatch-card.export` | `client.swatchCard.generate()` / `.download()` | At most 256 colors per card and 256 cards per deck; one generation per module at a time; downloads are triggered by the trusted top-level host window (Workshop API 1.3.0) |

权限理由会显示给用户。更新新增权限时，宿主必须再次确认，拒绝后旧版本继续可用。
v1 没有一般网络权限。

## 连接宿主

模块入口只使用 SDK：

```ts
import {
  applyWorkshopUiState,
  connectWorkshop,
} from "@lumina/workshop-sdk";

const moduleId = "example.pattern-editor";
const moduleVersion = "1.0.0";

const client = await connectWorkshop({
  moduleId,
  moduleVersion,
});

const unsubscribeUiState = client.ui.subscribeState(applyWorkshopUiState);
applyWorkshopUiState(await client.ui.getState());
await client.lifecycle.ready();
```

模块关闭时调用 `unsubscribeUiState()`。SDK 1.0.2 的订阅会重放连接期间收到的最新状态，
并防止迟到的 `getState()` 返回值覆盖新状态；旧宿主不发送事件时仍可读取初始状态。

握手必须在 iframe load 后 10 秒内完成。普通请求默认 30 秒，图片交接 120 秒，
色卡生成 180 秒，原生图片选择器最多等待 5 分钟；控制消息不超过 1 MiB，单次二进制
不超过 64 MiB。
错误应使用稳定的 kebab-case 代码，用户消息不能包含堆栈、路径、令牌或原始项目内容。

## 项目、迁移与配方信封

项目记录必须带独立的 `schemaVersion`。读取后先完整验证，再按已知版本逐步迁移；遇到
未知新版本或迁移失败时保留原记录，不做部分写回。更新候选版本启动前，宿主会创建项目
快照；启动或迁移失败时可回滚代码和项目指针。

分享卡只保存重新编辑所需的 JSON：

```ts
const recipeSource = {
  manifestSchemaVersion: 1 as const,
  moduleId,
  moduleVersion,
  projectSchemaVersion: "example-project/v1",
  renderSchemaVersion: "example-render/v1",
  payload: {
    rows: 24,
    columns: 24,
    edits: [],
  },
};
```

信封总量不得超过 1 MiB。不要保存 `Blob`、图片字节、对象 URL、本机路径、GitHub
token、Registry 签名或桌面令牌。Lumina 导入分享卡时只校验通用信封；安装好的模块
负责验证和迁移自身 payload。模块缺失时，转换器图像和参数仍会恢复，并提示用户安装
精确模块版本。

## 图像交接

模块只能通过 `client.handoff.image()` 进入 Lumina 转换器。交接对象至少包含：

- 与当前 manifest 一致的模块 ID 和版本；
- 标准 PNG 的 `ArrayBuffer`、像素宽高与非空内容；
- 推荐物理宽高；
- 可选但自洽的方形网格行列和节距；
- 当前宿主色库 ID；
- 1 MiB 以内的配方信封。

如果转换器已有工作，第一次交接返回 `needs-confirmation`，模块应显示清楚的替换确认，
再由用户触发第二次交接。成功后仍走 Lumina 原有的 LUT/耗材档案、叠色预览和 3MF
生成路径。不要把辅助网格、编号、水印、选中框或诊断覆盖层写入最终 PNG。

## 单文件包

标准资产名是：

```text
<module-id>-<version>.lumina-workshop
```

它是一个 ZIP，但根目录只能包含：

```text
manifest.json
ui/index.html
assets/icon.png
assets/gallery/*     # 可选静态 PNG/JPEG/WebP，最多 20 张
README.md
LICENSE
```

不允许额外 JavaScript 文件、source map、符号链接、重复/大小写冲突路径、路径穿越、
加密成员、动画图片或压缩炸弹。`ui/index.html` 必须在第一个 `<script>` 前出现
`<head>`，不得使用 `eval`、动态 `import()` 或非内联资源。

本地构建应可复现，并先用宿主检查器验证：

```bash
python -m core.workshop.package_validator \
  dist/example.pattern-editor-1.0.0.lumina-workshop
```

## GitHub Release

每个版本发布一个非 draft、非 prerelease 的不可变 Release：

```text
tag:        v1.0.0
asset:      example.pattern-editor-1.0.0.lumina-workshop
checksum:   example.pattern-editor-1.0.0.lumina-workshop.sha256
```

Release workflow 应使用 Node 22、pnpm 10.33.2、冻结 lockfile，完整测试后只打包一次，
从最终资产计算小写 SHA-256。不要重用 tag、替换既有资产或提供可变 `latest` 下载。
Registry 收录时还会绑定 GitHub 仓库、Release tag、字节数、包摘要、manifest 摘要、
权限、兼容范围和审核状态。

## 本地测试 fixture

模块仓库测试不应启动真实 Lumina，也不应复制私有宿主代码。用实现
`WorkshopParentWindowLike` 的小型 harness：

1. 接收 `lumina.workshop.ready`；
2. 核对模块 ID、版本和 API 版本；
3. 通过 `MessageChannel` 发送 `lumina.workshop.connect`；
4. 对每个 RPC 返回固定、合成、无隐私的数据；
5. 覆盖握手超时、权限拒绝、超限 payload、保存/恢复、交接确认和稳定错误码。

主仓库提供的最小 fixture 用于验证宿主契约；模块自己的识别、编辑、渲染和迁移测试
仍留在独立仓库。

## 耗材导入（Workshop API 1.2.0）/ Material import (Workshop API 1.2.0)

生成 Stage-A 耗材归档的模块（例如校准模块）可以请求宿主把归档导入耗材库。公开契约
见 SDK 仓库的 `material.import`（提议中的 Workshop API 1.2.0）；在宿主锁定的 SDK
包含它之前，由宿主侧 `frontend/src/workshop/contracts.ts` 承接，与后端 RPC 的方式相同。

- manifest 声明 `material.import`，`workshopApi.min` 至少为 `1.2.0`（宿主安装时校验）；
  模块以 `features: ["materials.import"]` 连接并上报 API `1.2.0`。
- 每次调用只导入一个归档。宿主先校验载荷：`archiveBytes` 为 1 B 至 8 MiB 的
  `ArrayBuffer`，`fileName` 为以 `.zip` 结尾的安全文件名，`summary` 最多 16 个耗材、
  每项最多 8 条备注、每个字符串不超过 120 字符；不符合时返回 `rpc-payload-invalid`
  或 `rpc-binary-too-large`，不会弹窗。
- 宿主在 iframe 外弹出确认框，显示模块名称、ID、版本、发布者、审核等级、文件名与
  大小，并把模块提供的 `summary` 标为“由模块提供（Lumina 未核实）”。确认阶段最多等待
  5 分钟：用户取消返回 `{ status: "cancelled" }`；超时或关闭连接会结束请求，均不会上传。
  宿主确认后发送同一 `requestId` 的 `material-import-prepared` 控制消息；仅仍有效的 SDK
  请求回复 `material-import-commit` 后才上传，已超时的请求只发送 `material-import-cancel`。
  同一模块同时只能有一个待处理的导入，第二次调用返回 `material-import-busy`。
- 提交后关闭确认计时器，宿主通过耗材库页面使用的同一个前端客户端调用
  `POST /api/extractor/gradient-card-materials/import`，不新增服务器接口；校验与回滚
  仍在服务器完成。以 HTTP 返回为准报告结果；成功后异步刷新耗材库状态并立即返回
  `{ status: "imported", materials: [{ directoryName, name }] }`。
  提交后的取消或断联会中止 HTTP 等待，但不保证服务器未写入；结果未知时返回不可自动重试
  的错误，并提示先核对耗材库，避免重复导入。
- 错误码：`material-import-invalid`（HTTP 422，消息为服务器的安全说明）、
  `material-import-unavailable`（HTTP 403，耗材库只接受本机或桌面宿主的导入）、
  `material-import-failed`（其他失败，不可自动重试）、`material-import-outcome-unknown`
  （提交后取消或宿主关闭）。该调用只在耗材库本身允许导入的地方可用。
- 合成 fixture 处理器返回固定结果 `fixture-material`，不触碰耗材库。

A module that produces a Stage-A material archive, such as a calibration
module, can ask the host to import it. The manifest declares `material.import`
with `workshopApi.min >= 1.2.0`, and the module connects with
`features: ["materials.import"]`. Each call imports one archive. The host first
validates the payload (an `ArrayBuffer` of 1 B to 8 MiB, a safe file name ending
in `.zip`, and a `summary` of at most 16 materials, 8 notes each, strings of at
most 120 characters) and rejects anything else with `rpc-payload-invalid` or
`rpc-binary-too-large` before any dialog. It then asks the user in a dialog
outside the frame that shows the module name, id, version, publisher, review
level, file name and size, and the module's `summary` labelled as provided by
the module. The 5-minute deadline covers confirmation only. Declining returns
`{ status: "cancelled" }`; expiry or closing the connection ends the request
without uploading. After confirmation, the host sends `material-import-prepared`
for that request ID. Only a still-pending SDK request replies with
`material-import-commit`; an expired request sends `material-import-cancel`
instead. A second call while one is pending fails with `material-import-busy`.
Commit clears the confirmation deadline. The host uploads the archive through
the same client the material library page uses for
`POST /api/extractor/gradient-card-materials/import`; there is no new server
endpoint, and validation and rollback stay on the server. HTTP success returns
the imported materials immediately; library refresh runs independently.
Cancellation or disconnection after commit aborts the HTTP wait but does not
prove that the server did not import the archive. Unknown outcomes are not
automatically retryable: check the material library first. Errors are
`material-import-invalid` (HTTP 422, with the server's safe detail),
`material-import-unavailable` (HTTP 403: the material library accepts imports
only from a local or desktop host), `material-import-failed` (not automatically
retryable), and `material-import-outcome-unknown` (cancelled or closed after
commit). The call works
only where the material library itself accepts imports. Synthetic fixture
handlers return a fixed `fixture-material` result without touching the library.

## 叠色结果与色卡导出（Workshop API 1.3.0）/ Stack results and swatch cards

需要读取主工作区叠色配方并导出实体色卡的模块，可显式声明两项通用权限。它们与
`material.import` 一样由宿主侧契约承接，旧版 1.0.0–1.2.0 模块无需修改。

- manifest 声明 `stack-result.read`（`stackResult.read`）或 `swatch-card.export`
  （`swatchCard.generate`、`swatchCard.download`），`workshopApi.min` 至少为
  `1.3.0`；模块以 `features: ["converter.stackResult"]` 连接。
- `stackResult.read` 只读取**已提交**的转换会话。若主工作区仍有挂起、未知或失败的
  编辑，返回可重试的 `stack-result-uncommitted`。快照包含 `snapshotId`、
  `contentRevision`、PNG 预览、唯一 `(matchedRgb, layerStackTopToBottom)` 条目
  （含 CIE L\*a\*b\* / L\*C\*h° 坐标）和紧凑 `Uint16Array` 像素归属图；PNG 与索引
  合计受 64 MiB 二进制预算限制，超出返回 `rpc-binary-too-large`。返回的
  `snapshotId` 是宿主签发的模块作用域不透明令牌，不包含 `session_id` 或路径。
- `swatchCard.generate` 只接受封闭的 `card` 与 `bundle` 两种模式：`card` 的
  `entryIds` 为 1–256 个唯一 `e_` 条目，`cardIndex`/`totalCards` 为 1–256；
  `bundle` 的 `cardDownloadTokens` 为 2–256 个唯一 `dl_` 令牌。宿主将原始
  `Top2Bottom` 材质矩阵交给零重算管线导出 `.3mf`，多卡打包为 `.zip`，并注册
  `FileRegistry`（TTL 3600 秒）。每模块同时只允许一次生成，超出返回
  `swatch-card-busy`；未知条目返回 `swatch-card-entry-unknown`。
- 生成返回 `{ kind, artifact }`，其中 `artifact.downloadToken` 是宿主签发的
  模块作用域令牌。`swatchCard.download` 先校验归属、存活与资源可用性，再由宿主
  顶层受信文档通过 `<a download>` 触发下载（因此通过 Electron
  `isAllowedWorkshopDownload`）。跨模块、未知或过期令牌返回
  `swatch-card-download-expired`；快照过期/内容变更返回 `stack-snapshot-expired`
  或 `stack-snapshot-stale`。
- 瞬态快照句柄与下载令牌只存在于宿主内存，绝不进入诊断信息、Bug 报告或错误消息。
- 可选 `layout` 字段（Workshop API 1.3.0 的一部分）：`layout` 新增可选
  `separateBacking`（默认 `false`）、`enableCoating`（默认 `false`）与
  `coatingHeightMm`（`0.04..0.12`，默认 `0.08`）；未设置时请求体与旧版完全一致。
  `swatchCard.download` 新增封闭的客户端缓冲分支
  `{ fileName, mimeType, content }`，不可与 `downloadToken` 混用；仅允许纯 ASCII
  的 `.html`/`.png`/`.svg` 基名并与 `text/html;charset=utf-8`/`image/png`/
  `image/svg+xml` 严格配对，`content` 必须为 1 字节–16 MiB 的普通 `ArrayBuffer`
  （超限返回 `rpc-binary-too-large`，其余非法入参返回 `rpc-payload-invalid`）。
  宿主将字节拷贝到顶层同源 `blob:` URL 后触发受信 `<a download>`，并在 60 秒或
  桥 `dispose()` 时 `revokeObjectURL`；字节、blob URL 与令牌绝不写入日志或诊断。

A module that needs the main workspace's stack recipes and printable swatch cards
can declare two generic permissions. Like `material.import`, the host carries
the contract until the pinned SDK exports it, and 1.0.0–1.2.0 modules are
unaffected.

- The manifest declares `stack-result.read` (`stackResult.read`) or
  `swatch-card.export` (`swatchCard.generate`, `swatchCard.download`) with
  `workshopApi.min >= 1.3.0`, and the module connects with
  `features: ["converter.stackResult"]`.
- `stackResult.read` reads only a **committed** converter session; pending,
  unknown, or failed edits return the retryable `stack-result-uncommitted`. The
  snapshot carries `snapshotId`, `contentRevision`, a PNG preview, unique
  `(matchedRgb, layerStackTopToBottom)` entries with CIE L\*a\*b\* / L\*C\*h°
  coordinates, and a compact `Uint16Array` pixel map. PNG plus index buffer share
  the 64 MiB binary budget (`rpc-binary-too-large` above it). The returned
  `snapshotId` is a host-minted module-scoped opaque token with no `session_id`
  or path.
- `swatchCard.generate` accepts only the closed `card` and `bundle` modes. A card
  carries 1–256 unique `e_` entry IDs with `cardIndex`/`totalCards` in 1–256; a
  bundle carries 2–256 unique `dl_` tokens. The host feeds the exact
  `Top2Bottom` material matrix into the zero-requantization pipeline for `.3mf`
  output, packs multiple cards into `.zip`, and registers the result with
  `FileRegistry` (3600 s TTL). One generation per module runs at a time
  (`swatch-card-busy` otherwise); unknown entries return
  `swatch-card-entry-unknown`.
- Generation returns `{ kind, artifact }` where `artifact.downloadToken` is a
  host-minted module-scoped token. `swatchCard.download` checks ownership,
  liveness, and resource availability, then triggers `<a download>` in the
  trusted top-level host document (passing Electron
  `isAllowedWorkshopDownload`). Cross-module, unknown, or expired tokens return
  `swatch-card-download-expired`; expired or changed snapshots return
  `stack-snapshot-expired` or `stack-snapshot-stale`.
- Committed-session guard (still Workshop API 1.3.0, additive): `swatchCard.generate` rejects
  pending, unknown, or failed edits in both `card` and `bundle` modes with the
  same retryable `stack-result-uncommitted` as `stackResult.read`. A card
  request that keeps `useActiveConverterTarget` enabled forwards all seven
  active target fields — `printerId`, `slicer`, `nozzleSize`,
  `deviceProfileId`, `buildPlateId`, `custom3mfTemplateId`, and
  `enableWipeTowerAutoPlacement` — omitting only fields the host did not set.
  Requests still in flight across a bridge `dispose()`/`activate()` cycle are
  aborted and never publish snapshot/download tokens into the new lifecycle
  generation.
- Transient snapshot handles and download tokens live only in host memory and
  never enter diagnostics, bug reports, or error messages.
- Optional `layout` fields (part of Workshop API 1.3.0): `layout` also accepts
  optional `separateBacking` (default `false`), `enableCoating` (default
  `false`), and `coatingHeightMm` (`0.04..0.12`, default `0.08`); omitting them
  keeps the request body identical to earlier 1.3.0 requests. `swatchCard.download` adds a
  closed client-buffer branch `{ fileName, mimeType, content }` that cannot be
  combined with `downloadToken`: only ASCII `.html`/`.png`/`.svg` basenames
  paired with `text/html;charset=utf-8`/`image/png`/`image/svg+xml`, and
  `content` must be a plain `ArrayBuffer` of 1 byte–16 MiB (above the cap
  `rpc-binary-too-large`, otherwise malformed input `rpc-payload-invalid`). The
  host copies the bytes into a top-level same-origin `blob:` URL, clicks the
  trusted `<a download>`, and revokes the URL after 60 s or on bridge dispose.
  Bytes, blob URLs, and tokens never reach logs or diagnostics.
- 宿主侧实现位置（Workshop API 1.3.0）：HTTP 契约位于
  `frontend/src/api/swatchCard.ts`；已提交会话守卫（`editorRevision` /
  `previewCommitGuard`）、模块作用域 `snap_`/`dl_` 不透明令牌、每模块单代生成限制
  与顶层受信下载位于 `frontend/src/workshop/stackSwatchBridge.ts`；宿主回归测试为
  `frontend/src/__tests__/workshop-stack-swatch.test.ts`。原始 `session_id`、
  `/api/files/...` 地址与磁盘路径都不会暴露给沙箱。
- Host-side implementation (Workshop API 1.3.0): the HTTP contract lives in
  `frontend/src/api/swatchCard.ts`; the committed-session guard
  (`editorRevision` / `previewCommitGuard`), module-scoped opaque `snap_`/`dl_`
  tokens, one-generation-per-module limit, and trusted top-level download live in
  `frontend/src/workshop/stackSwatchBridge.ts`; host regression coverage is
  `frontend/src/__tests__/workshop-stack-swatch.test.ts`. Raw `session_id`
  values, `/api/files/...` URLs, and disk paths are never exposed to the sandbox.

## 模块后端（Workshop API 1.1.0–1.2.0）

需要本机 Python 处理的模块声明 manifest v2 后端。公开契约见 SDK 仓库的
`docs/backend-protocol.md`。新增下载声明和本地化权限说明要求 `workshopApi.min`
为 `1.2.0` 或更高，原有模块可继续使用 1.1.0 的声明。

仅依赖 Python 包的模块可省略 `backend.models`、`backend.artifacts` 和
`backend.downloadSources`。宿主从 `pylock.toml` 识别 wheel 原始 URL，并为支持的
站点匹配内置镜像。需由宿主下载的模型和附加文件应在相应清单字段中声明原始 URL、
大小和 SHA-256。若其他站点提供同一文件，模块作者可在该项的 `mirrors` 中声明 URL。

宿主行为：

- 安装只暂存代码；授权前只解析声明与 `pylock.toml`，不执行模块代码。管理界面展示
  来源、审核等级（官方 / 签名 `reviews-v1.json` 中按包摘要列出的已审核社区版本 /
  未审核）、声明的能力、预计新增与已共享的依赖/模型/Python 运行时。未审核代码需要
  用户勾选红色风险提示下的确认框。后端以用户账户权限运行，能力仅说明开发者声明的用途。
- 目录和 GitHub 安装显示扩展包的下载、校验与暂存阶段，本地安装显示传输与暂存。
  声明 API 1.2.0 或更高版本的目录更新在包通过校验后从清单读取翻译，用户批准新增
  权限后才开始准备或激活。
- 本地包与目录包都可选择 Python、wheel、模型和数据包来源。宿主识别 URL 所属站点，
  按选择优先尝试同站点的候选地址，并在失败时回退。选择原始地址时仅使用原始地址。
  自动模式优先尝试清华 PyPI 镜像上的锁定 wheel，以及模块声明的 ModelScope 镜像。
  PyTorch 专用 wheel 使用锁定地址和模块为该文件声明的镜像。
  安装前的下载与磁盘占用区按 Python、依赖包、模型和附加文件显示预计首选源、文件数量和下载大小。
  后端状态的 `download_plan` 按类别汇总待下载文件的原始站点、自动尝试顺序、文件数量、
  已知字节数和大小待确认的文件数量。已共享的文件不计入下载计划。
  镜像不会改变 wheel、模型或数据包的 SHA-256。Python 归档由 uv 校验。声明支持
  Windows 的模块须使用可在 Windows 创建的模型和附加文件名。
- 准备是可取消的后台任务，单独开启 GPU 加速时也可查看进度。界面显示来源、已下载量、
  总量、速度和经过滤波的预计剩余时间。界面分别显示安装总进度和当前阶段，安装与自检没有
  百分比时以动态进度条表示。
  估算时按 SHA-256 合并 CPU 与 GPU 都需要的 wheel。相同平台和锁可共用环境，不同锁
  可复用已经校验的 wheel、模型和数据包。存储页面单列下载缓存的实际占用。
  失败或取消会清除未完成的内容。已校验的下载会保留到存储清理，重试时可以复用。
  只有准备成功的版本才能激活。
  取消单独进行的 GPU 准备后，CPU 环境仍可用，可从状态卡片重试。
- 任务归宿主：落盘于 `runtime/tasks/<模块>/<任务>/`，切页、关闭 iframe 或停止后端都
  不取消任务；取消先协作、宽限期后终止整棵进程树（Windows Job Object；POSIX 进程组
  与进程树）。停用、卸载、退出程序会结束该模块的任务和进程。空闲（默认 5 分钟，模块
  界面打开时延长）后释放进程。
- 卸载默认保留工程、原图副本与结果，可分别选择删除；可选保留已下载模型。无人引用的
  环境、共享文件、Python 运行时与下载缓存按引用回收；结果在卸载报告的“已清理 / 仍共享
  / 已保留 / 未能删除”中列出。已完成任务数据默认保留 14 天，可在“存储”页删除。

开发与离线验证可用的宿主环境变量：`LUMINA_WORKSHOP_UV`（uv 路径）、
`LUMINA_WORKSHOP_PYTHON`（显式解释器，宿主不会安装或删除它）、
`LUMINA_WORKSHOP_WHEELHOUSE`（按文件名提供本地 wheel，仍按锁中哈希校验）、
`LUMINA_WORKSHOP_OFFLINE=1`、`LUMINA_WORKSHOP_WHEEL_MIRROR` 与
`LUMINA_WORKSHOP_PYTHON_MIRROR`（仅 HTTPS 镜像）。

## 发布前检查

```bash
pnpm install --frozen-lockfile
pnpm test
pnpm build
pnpm run package
```

同时确认：

- 包只含允许文件，且入口完全自包含；
- manifest、tag、资产名和实际版本完全一致；
- 权限理由准确，没有申请未使用权限；
- 浅色/深色、中文/英文均可用；
- 浏览器限制提示、桌面沙箱和离线已安装流程可复现；
- 项目迁移、权限扩张拒绝、启动失败和回滚不丢数据；
- 分享卡往返不保存图片字节、路径或凭据；
- README、LICENSE、图标和图库不含外部活动内容。
