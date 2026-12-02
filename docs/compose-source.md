# Docker Compose 源码部署 / Deploy from source with Docker Compose

[简体中文](#简体中文) · [English](#english)

## 简体中文

此 fork 维护的部署方式面向 Linux x86-64（amd64），包括使用 Intel 或 AMD 处理器的群晖 NAS。需要 Docker Engine、BuildKit 和支持 `docker compose` 命令的 Compose 插件。Windows 上请确认 Docker Desktop 使用 Linux 容器。首次构建需要访问 Docker Hub、GHCR、Debian 软件仓库、npm Registry 和 PyPI 或配置的软件包镜像。

### 构建和启动

在包含 `compose.yaml` 的仓库根目录运行：

```sh
docker version
docker compose version
docker compose config -q
docker compose up -d --build
docker compose ps
```

默认访问地址为 [http://127.0.0.1:8000](http://127.0.0.1:8000)。如果宿主机的 8000 端口已被占用，在仓库根目录的本地 `.env` 中设置 `LUMINA_PORT=8001`（或其他空闲端口），再运行上述 Compose 命令。访问地址随宿主端口变化。容器内部端口始终为 8000。

默认绑定宿主机回环地址 `127.0.0.1`。宿主机上的反向代理可以连接该地址。仅在需要从受信任的内网直接访问时，才将 `LUMINA_BIND_IP` 设为宿主机的内网 IP。后端没有面向公网部署的用户认证，请避免直接暴露服务。

通过局域网访问时，在「LUT 管理 → 云端 LUT 库」下载所需的 LUT，再在「图像转换」中选择「经典 LUT」进行预览和下载 3MF。耗材档案选择、本地设置和桌面切片器功能仍受本机访问规则限制。

### 验证部署

1. 等待 `docker compose ps` 显示 `healthy`，再打开 [健康检查](http://127.0.0.1:8000/api/health)，确认返回 HTTP 200。若改过宿主端口，请同步替换链接中的端口。
2. 在首页打开「图像转换」。如果本地耗材库为空，打开「选择耗材 → 去云端找耗材」，下载所需档案。可用爱丽兹 PLA 的 Basic 白色和 Basic 深咖色复现实测。
3. 上传 `test_images/simple_shapes.png`，选中已下载的耗材，点击「预览」。
4. 点击「生成并下载」。用切片软件打开下载的 `.3mf`，确认其中有实际模型网格。
5. 运行 `docker compose images` 查看最终镜像的 `SIZE`。启动失败时，运行 `docker compose logs --tail=100 lumina` 查看容器日志。

### 更新和数据

前端由 Node 22 和仓库固定版本的 pnpm 构建。FastAPI 在同一端口提供前端和 API。后端基于 Python 3.14，通过 uv 读取 `pyproject.toml` 安装运行依赖。仓库未提交 `uv.lock`，重新解析时未锁定的依赖可能更新。

更新源码后运行 `docker compose up -d --build`。如需同时拉取新的基础镜像，先运行 `docker compose build --pull`。桌面切片器启动、本地设置和创意工坊的部分功能仍受上游运行环境限制。

`lumina-data` 保存服务端设置、耗材、自定义 LUT 和缓存，`lumina-output` 保存输出目录。普通 `docker compose down` 会停止服务并保留卷。`docker compose down -v` 会删除数据卷。请及时下载成品，旧下载链接可能在重启后失效。使用 NAS 绑定目录时，确保 UID/GID 10001 可写并备份数据。

## English

This fork maintains a source deployment for Linux x86-64 (amd64), including Intel and AMD Synology NAS models. It requires Docker Engine, BuildKit, and a Compose plugin that provides the `docker compose` command. On Windows, make sure Docker Desktop uses Linux containers. The first build needs access to Docker Hub, GHCR, the Debian package repositories, npm Registry, and PyPI or your configured package mirrors.

### Build and start

Run these commands from the repository root, where `compose.yaml` is located.

```sh
docker version
docker compose version
docker compose config -q
docker compose up -d --build
docker compose ps
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000) on the host. If port 8000 is in use, set `LUMINA_PORT=8001` (or another free port) in a local `.env` file at the repository root and run the Compose commands again. Use that host port in the browser. The container always listens on port 8000.

The service binds to the host loopback address `127.0.0.1` by default. A reverse proxy on the host can connect to it. Set `LUMINA_BIND_IP` to the host's private IP only when it needs to accept direct connections from a trusted LAN. The backend has no user authentication for public deployments. Keep it off the public internet.

When connecting from the LAN, download a LUT from the cloud LUT library, then select **Classic LUT** in the image converter to preview and download a 3MF. Material profile selection, local settings, and desktop slicer features remain subject to local-access rules.

### Verify the deployment

1. Wait for `docker compose ps` to show `healthy`. Open the [health endpoint](http://127.0.0.1:8000/api/health) and confirm HTTP 200. Use your configured host port if you changed it.
2. Open the image converter. If the local material library is empty, open the material picker and use the cloud library to download profiles. To reproduce the tested setup, use the white and dark brown Basic PLA profiles from 爱丽兹.
3. Upload `test_images/simple_shapes.png`, select the installed profiles, and click **Preview**.
4. Generate and download the `.3mf` file. Open it in a slicer and confirm it contains a model mesh.
5. Run `docker compose images` to read the final image's `SIZE`. If the container fails to start, check `docker compose logs --tail=100 lumina`.

### Updates and data

Node 22 and the repository-pinned pnpm version build the frontend. FastAPI serves the frontend and API on the same port. The backend runs on Python 3.14. uv installs runtime dependencies from `pyproject.toml`. The repository does not track `uv.lock`, so unlocked dependencies can change when resolved again.

After updating the source, run `docker compose up -d --build`. To refresh the base images as well, run `docker compose build --pull` first. Launching a desktop slicer and some local settings and Workshop features still depend on the upstream runtime environment.

`lumina-data` stores server settings, materials, custom LUTs, and caches. `lumina-output` stores the output directory. `docker compose down` stops the service and preserves both volumes. `docker compose down -v` deletes the volumes. Download finished files while their links are active, since links can expire after a restart. If you use NAS bind mounts, give UID/GID 10001 write access and back up the data.
