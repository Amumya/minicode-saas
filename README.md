# minicode SaaS

把 [minicode](https://github.com/Amumya/minicode) 部署成多用户 Web 应用。

```text
浏览器
  → Caddy（HTTPS / 域名）
  → SaaS Gateway（登录、会话、账户、管理、用户→容器路由）
  → 每用户一个 tenant 容器
       ├─ minicode serve（未改动的核心服务）
       ├─ 独立 workspace volume
       └─ 独立 Redis 容器
```

**这个仓库只做 SaaS 层**，不复制 minicode 的 agent 核心。tenant 镜像从固定版本的 minicode 源码构建；本地版 minicode 继续独立使用。

> 当前是演示 MVP：注册页会提示数据定期清理；不要存放重要内容。

## 已实现

- 邮箱 + 密码注册/登录；
- SQLite 用户、session、tenant 映射；
- 每用户一个 Docker tenant 容器；
- 每用户独立 workspace volume；
- **每租户独立 Redis 容器**，不再共享 Redis DB；
- 网关反向代理 HTTP/SSE；
- **每用户模型 key**：`/account` 配置，未配置时使用平台演示 key；
- **空闲停容器**：超时后停 tenant + Redis，下次访问自动唤醒；
- **管理后台** `/admin`：查看用户/租户，启动、停止、删除；
- Caddy HTTPS + `flush_interval -1`；
- Docker Compose 一键起 gateway/caddy。

还没做：邮箱验证、找回密码、计费、配额、备份、每用户 key 的 KMS 加密（当前是 0600 文件）。

## 快速开始

### 1. 准备

- Docker Engine + Docker Compose；
- 云服务器 + 域名；
- 模型 API Key（平台演示 key 可选）。

### 2. 构建 tenant 镜像

```bash
docker build \
  -f deploy/Dockerfile.tenant \
  --build-arg MINICODE_REF=main \
  -t minicode-tenant:latest \
  .
```

生产环境请固定 `MINICODE_REF` 到 commit/tag。

国内服务器如果 apt/PyPI 慢，可以覆盖构建源：

```bash
docker build -f deploy/Dockerfile.tenant \
  --build-arg MINICODE_REF=main \
  --build-arg DEBIAN_MIRROR=mirrors.tencentyun.com \
  --build-arg PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple \
  -t minicode-tenant:latest .
```

海外服务器用默认的 `deb.debian.org` / `pypi.org` 即可。

> 2C2G 服务器建议 `SAAS_TENANT_MEMORY=1g`，并加 2GB swap；不要同时跑多个租户。

### 3. 配置

```bash
cp .env.example .env
nano .env
```

至少填：

```dotenv
SAAS_DOMAIN=minicode.example.com
SAAS_PLATFORM_DEEPSEEK_API_KEY=平台演示key
SAAS_ADMIN_TOKEN=管理后台密码
SAAS_COOKIE_SECURE=true
```

说明：

- `SAAS_DOMAIN`：正式域名，不带 `http://`；
- 第一次调试可先写 `SAAS_DOMAIN=http://服务器IP` + `SAAS_COOKIE_SECURE=false`；
- `SAAS_ADMIN_TOKEN`：管理后台密码，用户名随意；
- 用户可以在 `/account` 保存自己的模型 key，保存后优先于平台 key。

### 4. 启动

```bash
docker compose up -d --build
```

打开 `https://你的域名`，注册账号。

## 页面入口

| 地址 | 用途 |
|---|---|
| `/` | minicode Web 应用 |
| `/login` `/signup` | 登录/注册（含演示站声明） |
| `/account` | 配置/删除自己的模型 key |
| `/admin` | 管理后台（HTTP Basic，密码是 `SAAS_ADMIN_TOKEN`） |
| `/_saas/healthz` | 网关健康检查（免登录） |

管理后台用户名随便填，密码填 `SAAS_ADMIN_TOKEN`。

## 架构

### gateway

- 公开入口，只暴露 HTTP 给 Caddy；
- 登录后把请求代理到当前用户的 tenant 容器；
- 注入 tenant 内部 token，浏览器不直接接触容器；
- 代理 SSE（`text/event-stream`）不缓冲；
- 记录租户最近活跃时间，空闲时停止容器；
- 管理用户、账户 key、租户生命周期。

### tenant

- 镜像基于 `python:3.12-slim`；
- `pip install` 固定 ref 的 minicode；
- 启动命令：

  ```text
  minicode serve --host 0.0.0.0 --port 8765 --workspace /data/workspace
  ```

- 使用租户内部 token；
- 工作区是 Docker named volume；
- Redis 是独立容器：`minicode-redis-<user_id>`。

### 数据隔离

```text
minicode-ws-<user_id>              # workspace volume
minicode-redis-data-<user_id>      # Redis volume
minicode-redis-<user_id>           # Redis 容器
minicode-tenant-<user_id>          # minicode 容器
/data/secrets/user-<user_id>.key   # 用户模型 key（0600）
```

每个用户的 Redis 完全独立，不再受共享 DB index 限制。

## 空闲停容器

`.env`：

```dotenv
SAAS_IDLE_TIMEOUT_MINUTES=30
SAAS_IDLE_CHECK_SECONDS=60
```

行为：

```text
无请求 + 无活动 SSE + 超过 30 分钟
  → 停止 tenant 容器和 Redis
  → 标记 idle
下次请求
  → 自动启动 tenant + Redis
```

容器停止不会删除 workspace/Redis volume。长时间后台任务在无 SSE 连接时也可能被停，演示环境可接受；生产应结合 run 状态做保护。

## 管理后台

`.env`：

```dotenv
SAAS_ADMIN_TOKEN=一串强密码
```

访问：

```text
https://你的域名/admin
```

浏览器的 Basic Auth 弹窗：

```text
用户名：admin（随意）
密码：SAAS_ADMIN_TOKEN
```

可执行：

- 启动租户；
- 停止租户；
- 删除租户（含容器和数据卷，谨慎）。

## 升级已有部署

从旧版（共享 Redis）升级：

```bash
cd ~/minicode-saas
git pull
docker compose up -d --build --remove-orphans
```

旧 tenant 容器会被检测到 Redis 环境变量不匹配，下次请求时自动重建：

- workspace volume 保留；
- 新架构使用独立 Redis；
- 旧共享 Redis 历史不会迁移（演示站声明允许清理）。

清理旧共享 Redis：

```bash
docker rm -f minicode-saas-redis-1 2>/dev/null || true
docker volume rm minicode-saas_redis-data 2>/dev/null || true
```

## 本地开发

```bash
python -m venv .venv
.venv/Scripts/pip install -e ".[dev]"    # Windows
.venv/bin/pip install -e ".[dev]"       # Linux/macOS
pytest
```

不启动 Docker 也可以跑网关单元测试（测试使用 FakeOrchestrator）。

## 安全边界

这是演示级 MVP：

1. **Docker socket 很敏感**：gateway 能创建任意容器。不要暴露 gateway；只允许 Caddy 访问。
2. **平台 key 是共享的**：用户可配置自己的 key，但未配置时仍会消耗平台 key。
3. **用户 key 存在 0600 文件**：不进 SQLite/Tenant 环境，但仍是本机文件权限保护，不是 KMS。
4. **没有邮箱验证、密码找回、计费、配额**。
5. **注册数据会被定期清理**：不要当正式存储。
6. **tenant 内 bash 有容器隔离，但没有恶意代码沙箱**。
7. **没有备份**：workspace、Redis、SQLite、secret 目录都要备份。
8. **生产必须 HTTPS**：`SAAS_COOKIE_SECURE=true`。

## 常用运维

```bash
docker compose logs -f gateway
docker compose logs -f caddy
docker ps --filter label=minicode.saas.managed=true
docker volume ls | grep -E 'minicode-(ws|redis-data)'
docker compose down
```

查看某用户：

```bash
docker logs -f minicode-tenant-<user_id>
docker logs -f minicode-redis-<user_id>
```

## 升级 minicode

1. 选一个通过 CI 的 commit/tag；
2. 重新构建 tenant 镜像；
3. 删除对应 tenant 容器，下次请求自动用新镜像重建；
4. workspace/Redis volume 保留。

```bash
docker build -f deploy/Dockerfile.tenant \
  --build-arg MINICODE_REF=<sha> \
  -t minicode-tenant:<sha> .
```

## 后续路线

- [ ] 邮箱验证 / 密码找回；
- [ ] 邀请码注册；
- [ ] 每用户额度/计费；
- [ ] KMS/加密存储模型 key；
- [ ] 备份与恢复脚本；
- [ ] 多 gateway 副本和共享 session；
- [ ] 更严谨的“运行中任务不空闲停”判断。

## License

MIT
