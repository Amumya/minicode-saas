# minicode SaaS

把 [minicode](https://github.com/Amumya/minicode) 部署成多用户 Web 应用：

```text
浏览器
  → Caddy（HTTPS / 域名）
  → SaaS Gateway（登录、会话、用户→容器路由）
  → 每用户一个 tenant 容器
       ├─ minicode serve（未改动的核心服务）
       ├─ 独立 workspace volume
       └─ 独立 Redis DB
```

**这个仓库只做 SaaS 层**，不复制 minicode 的 agent 核心。tenant 镜像从固定版本的 minicode 源码构建；本地版 minicode 继续独立使用。

## 当前状态

这是一个可运行的 MVP 骨架，已经包含：

- 邮箱 + 密码注册/登录；
- SQLite 用户、session、tenant 映射；
- 每用户一个 Docker 容器；
- 每用户独立 workspace volume；
- 每用户独立 Redis DB（0–15，最多 16 用户）；
- 网关反向代理 HTTP/SSE；
- Caddy HTTPS + `flush_interval -1`；
- Docker Compose 一键起 gateway/redis/caddy。

还没做：邮箱验证、找回密码、计费、配额、空闲回收、备份、管理后台、每用户模型 key、Redis ACL/每租户 Redis。**不要把它直接当成生产级公开 SaaS。**

## 快速开始

### 1. 准备

- Docker Engine + Docker Compose；
- 一台有公网 IP 的云服务器；
- 域名 DNS A/AAAA 指向服务器；
- 模型 API Key。

### 2. 构建 tenant 镜像

tenant 镜像会从 GitHub 拉取并安装 minicode：

```bash
docker build \
  -f deploy/Dockerfile.tenant \
  --build-arg MINICODE_REF=main \
  -t minicode-tenant:latest \
  .
```

生产环境请把 `MINICODE_REF` 固定到 commit/tag，不要长期跟 `main` 漂移：

```bash
--build-arg MINICODE_REF=<commit-sha>
```

### 3. 配置

```bash
cp .env.example .env
# 编辑 .env：SAAS_DOMAIN、SAAS_PLATFORM_DEEPSEEK_API_KEY
```

### 4. 启动

```bash
docker compose up -d --build
```

打开 `https://你的域名`，注册账号后会自动创建该用户的 tenant 容器。

## 架构细节

### gateway

- 公开入口，只暴露 HTTP 给 Caddy；
- 登录后把请求代理到当前用户的 tenant 容器；
- 注入 tenant 内部 token，浏览器不直接接触容器；
- 代理 SSE（`text/event-stream`）不缓冲；
- 用户与容器映射存储在 SQLite。

### tenant

- 镜像基于 `python:3.12-slim`；
- `pip install` 固定 ref 的 minicode；
- 启动命令：

  ```text
  minicode serve --host 0.0.0.0 --port 8765 --workspace /data/workspace
  ```

- 使用平台注入的 `MINICODE_TOKEN`；
- 工作区是 Docker named volume；
- 历史存储指向独立 Redis DB。

### workspace / Redis

```text
minicode-ws-<user_id>          # Docker volume，挂到 /data/workspace
redis://redis:6379/<db>        # 每个用户一个 Redis DB
```

当前 Redis 隔离依赖 DB index，**不是 Redis ACL**。用户超过 16 个就需要改成每用户独立 Redis，或给 Redis 加账号权限。

## 本地开发

```bash
python -m venv .venv
.venv/Scripts/pip install -e ".[dev]"    # Windows
# .venv/bin/pip install -e ".[dev]"      # Linux/macOS
pytest
```

不启动 Docker 也可以跑网关单元测试（测试使用 FakeOrchestrator）。

启动网关本体需要 Docker socket，因为它要创建 tenant 容器；可以用 Compose 启动。

## 安全边界

这是 MVP，必须知道这些限制：

1. **Docker socket 很敏感**：gateway 能创建任意容器。不要把 gateway 暴露到公网；只允许 Caddy 访问。
2. **平台级 API Key**：所有用户共用 owner 的 key；公开注册前必须改成每用户 key/额度。
3. **tenant 内 bash 可执行命令**：容器隔离了主机文件，但没有做恶意代码沙箱；不要运行不受信任代码而不加额外限制。
4. **没有邮箱验证/密码找回**；适合小范围邀请测试。
5. **没有计费和配额**；资源限制目前只有容器 CPU/内存。
6. **没有备份**：workspace volume、Redis、SQLite 都要单独备份。
7. **会话 Cookie 需要 HTTPS**：生产设置 `SAAS_COOKIE_SECURE=true`。

## 常用运维命令

```bash
docker compose logs -f gateway
docker ps --filter label=minicode.saas.managed=true
docker volume ls | grep minicode-ws
docker compose down                 # 不删数据
docker compose down -v              # 删除所有数据（谨慎）
```

查看某个租户：

```bash
docker logs -f minicode-tenant-<user_id>
```

## 升级 minicode

1. 选一个通过 CI 的 commit/tag；
2. 用该 ref 重新构建 tenant 镜像；
3. 重启对应 tenant 容器（或滚动重建）；
4. 不要直接改 gateway 里的 core 逻辑。

```bash
docker build -f deploy/Dockerfile.tenant \
  --build-arg MINICODE_REF=<sha> \
  -t minicode-tenant:<sha> .
```

## 后续路线

- [ ] 邮箱验证 / 密码找回；
- [ ] 每用户模型 key 或平台额度；
- [ ] 每用户独立 Redis / ACL；
- [ ] 空闲停容器、按需启动；
- [ ] 管理后台、封禁、审计；
- [ ] workspace/Redis/SQLite 备份；
- [ ] 每用户资源配额与限流；
- [ ] 多 gateway 副本与共享 session；
- [ ] 邀请制注册。

## 与本地版的关系

- 本地版：`minicode` 仓库，`minicode run/serve/app`，工作区在用户本机；
- SaaS 版：本仓库，工作区在云端 volume，通过浏览器访问；
- 两者共享同一份 minicode 核心，但部署层完全分开。

## License

MIT
