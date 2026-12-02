# 从源码用 Compose 启动（fork 自维护）

这套配置不属于上游官方支持。目标是 **Linux x86_64（amd64）**，包括常见的 Intel / AMD 群晖；不把 ARM 群晖作为受支持目标。需要 Docker Compose v2 和 BuildKit。首次构建需要访问 Docker Hub、GHCR、PyPI、npm registry 和 GitHub Release。

## 启动

在本分支源码根目录运行：

```sh
docker compose up -d --build
docker compose ps
docker compose logs -f lumina
```

本机地址为 `http://127.0.0.1:8000`，健康检查为 `/api/health`。默认只把端口发布到宿主机回环地址。宿主机上的反代可以连接该地址；若要直接在信任的内网访问，可在本地 `.env` 中将 `LUMINA_BIND_IP` 设为 NAS 的内网 IP，按需用 `LUMINA_PORT` 改宿主端口。源码自带的后端没有为公网部署提供用户认证，不要直接暴露给公网。桌面启动切片器、部分本地设置和创意工坊模块后端仍受上游本机限制；这套配置不绕过那些限制。

## 构建与更新

- 前端使用 Node 22 和仓库指定的 pnpm，在构建时生成静态文件，由 FastAPI 在同一端口提供；运行时没有 Node、Vite 开发服务器或独立数据库。
- 后端用 `python:3.14-slim-trixie`、uv 0.13.7 和仓库的 `pyproject.toml` 在构建时安装默认运行依赖。不提交 `uv.lock`，所以未固定的传递依赖在重新解析时可能更新。容器启动不执行 Git 拉取，也不在线安装依赖。
- 拉取本分支新提交后执行 `docker compose up -d --build`。如需同时拉取基底镜像的安全更新，先运行 `docker compose build --pull`，再运行 `docker compose up -d`。不启用自动更新。
- `lumina-data` 保存服务端设置、耗材、自定义 LUT 和缓存；`lumina-output` 保存输出目录。升级和普通 `docker compose down` 不移除卷；`down -v` 会删除它们。旧下载链接不保证跨重启有效，请及时下载成品。若改用 NAS 绑定目录，让容器用户 UID/GID 10001 可写，并备份数据卷。
