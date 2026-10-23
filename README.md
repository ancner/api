# API

## Dockge 正式部署

正式配置为 [deploy/dockge/compose.yaml](deploy/dockge/compose.yaml)，使用 `production` 环境、已构建的四镜像离线包、HTTPS 和独立持久化目录。目标主机为已有 Docker Engine / Compose v2 的 Linux/amd64；本节提供上线操作方式，不表示已经在你的主机执行或通过生产容量验收。

全新部署采用三类数据库账户：`api_bootstrap` 仅负责 PostgreSQL 集群管理，`api_migrator` 仅供显式迁移，日常应用使用受限 `bundle` 账户。账户分离已按批准的 [ADR-035](docs/dockge-db-roles-plan.md)实现并通过隔离验收，真实权限与完整回归结果见[状态中心](PROJECT_STATUS.md)；实际主机的上线验收仍需完成。

按你提供的路径配置，**栈目录是 `/A/stacks/api`，数据目录是 `/A/stack/api/data`**，`stacks` 与 `stack` 的区别是有意保留的。PostgreSQL、Redis、密钥和证书均在后者；不是 Docker 默认匿名卷。Dockge 继续使用你现有的配置，不需要给 API 容器挂载 Docker socket，也不用增加 Dockge 对秘密目录的挂载。

### 1. 放置部署文件和离线镜像

以下复制命令在已下载的本项目仓库根目录执行，仅适用于全新部署。旧库迁移先读[备份与更新说明](deploy/dockge/README.md)，不要重新生成密钥。

```sh
set -eu
test ! -e /A/stacks/api/compose.yaml
install -d -m 755 /A/stacks/api/dockge /A/stacks/api/release
install -d -m 700 /A/stack/api/data /A/stack/api/data/tls
cp deploy/dockge/compose.yaml /A/stacks/api/compose.yaml
cp deploy/dockge/prepare.py deploy/dockge/run.py /A/stacks/api/dockge/
chmod 644 /A/stacks/api/dockge/*.py
```

从[项目状态中心](PROJECT_STATUS.md)选择已验收的 `image_build` 附件，下载并核对附件中的外层 `SHA256SUMS`；将其中 `api-bundle-…-linux-amd64.tar.gz` 解压到 `/A/stacks/api/release`。目录内应直接有 `images.tar`、`release.env`、`release.json`、`runtime.py`、`control.py`、`nginx.conf`、`mime.types`，不能多嵌套一级目录。外层部署包不是 `docker load` 的输入，实际导入的是解压后的 `images.tar`：

```sh
set -eu
cd /A/stacks/api/release
sha256sum -c SHA256SUMS
docker load -i images.tar
test ! -e /A/stacks/api/.env
cp release.env /A/stacks/api/.env
```

回到仓库根目录，将公开地址设置追加进去：

```sh
cat deploy/dockge/.env.example >> /A/stacks/api/.env
chmod 600 /A/stacks/api/.env
```

编辑 `/A/stacks/api/.env`：四个 `*_IMAGE` 保持同一包提供的精确版本；设置 `API_HOSTNAME` 为实际证书域名，`API_BIND_ADDRESS` 为主机提供访问的实际 IP，`API_HTTPS_PORT` 默认 `443`。绑定默认 `127.0.0.1` 时只可在本机访问，不能误当外网已经开放。若改端口，后续使用对应的 `https://域名:端口`。`.env` 只存这些公开参数，**不要把密码、Token 或私钥填进 Dockge 的环境变量编辑器**。

`API_FEATURES` 默认空，保持所有可选功能关闭。如本次部署明确启用已完成的数据、领取、设备、心跳与任务，首次准备前设置 `API_FEATURES=data,claims,devices,presence,tasks`；领取依赖数据，心跳/任务依赖设备。不要在初始化后只修改这一公开字段期待自动换键或开启功能。

### 2. 配置证书并一次性生成秘密

将实际证书完整链放到 `/A/stack/api/data/tls/server.crt`，未加密 PEM 私钥放到同目录 `server.key`，私钥权限先设为 `600`。证书 SAN 必须明确包含 `API_HOSTNAME`；使用私有 CA 时再放入 `ca.crt`。不会自动签发证书或关闭 TLS 校验。

在**宿主机终端**执行以下一次性准备；此时不在 Dockge 中点击启动。脚本使用包内后端已有 Python/密码库，离线创建独立密码及历史密钥，并设置服务 UID/文件权限。它拒绝已存在配置和非空数据库目录，不运行迁移、不创建管理员。

```sh
set -eu
cd /A/stacks/api
backend_image=$(sed -n 's/^BACKEND_IMAGE=//p' .env)
test -n "$backend_image"
docker run --rm --pull never --network none --read-only --tmpfs /tmp \
  --user 0:0 --cap-drop ALL --cap-add CHOWN --cap-add DAC_OVERRIDE \
  --security-opt no-new-privileges --memory 512m --cpus 1 \
  --mount type=bind,source=/A/stacks/api,target=/stack,readonly \
  --mount type=bind,source=/A/stack/api/data,target=/data \
  --entrypoint python "$backend_image" /stack/dockge/prepare.py
docker compose config --quiet
```

真实数据库口令、Redis ACL、JWT/CSRF 和数据/任务密钥写入 `/A/stack/api/data/config`，不会写进镜像、公开 `.env` 或终端。准备中断时保留现场，不能删除配置后盲目重试；[详细目录及恢复限制](deploy/dockge/README.md)适用于本配置。

### 3. 显式初始化数据库与管理员

仍在宿主机 `/A/stacks/api` 中，按顺序执行；任一步失败就停下核对，不继续后续步骤：

```sh
set -eu
docker compose up -d --wait --wait-timeout 180 postgres redis
docker compose run --rm --no-deps ops empty
docker compose run --rm --no-deps ops migrate
features=$(sed -n 's/^API_FEATURES=//p' .env)
case ",$features," in *,data,*) docker compose run --rm --no-deps ops bind-data ;; esac
case ",$features," in *,tasks,*) docker compose run --rm --no-deps ops bind-task ;; esac
docker compose run --rm --no-deps ops admin
docker compose run --rm --no-deps ops verify
```

首次空 PostgreSQL 目录会创建管理、迁移和应用账户，并设置默认对象权限。`ops migrate` 使用独立迁移凭据；`admin`、`bind-*`、`verify` 及后端使用普通应用账户，后端与自动 `verify` 不挂载管理或迁移凭据。已有数据库不会自动调整账户，不得删除数据目录来套用新配置。

`admin` 必须在交互终端输入管理员名称和隐藏密码，不提供默认账号密码，不把密码写入命令参数。上述迁移、绑定和建号都只由操作者显式执行；日常 Dockge 启动和重启不会再次运行。

### 4. 在 Dockge 中接管与启动

在 Dockge 中扫描磁盘上的栈，打开 `/A/stacks/api` 对应的 `api`，保留本文件内容并点击部署/启动。也可在宿主机该目录执行 `docker compose up -d`，Dockge 会管理同一项目。配置会先等待 PostgreSQL/Redis 健康，再由只读 `verify` 检查迁移头、初始化和历史密钥绑定，成功后才启动后端和 HTTPS 前端；`verify` 正常退出码为 `0`，它不是常驻服务。

```sh
cd /A/stacks/api
docker compose ps -a
docker compose run --rm --no-deps ops https
```

最后一项验证真实证书信任、Host、HTTPS Origin 和认证上下文；再在浏览器打开实际 HTTPS 地址并检查登录与已启用流程。仅看到容器运行或页面 `200` 不代表上线验收完成。数据库、Redis、后端均不映射宿主端口，API 项目只发布 HTTPS 入口。

日常使用 Dockge 启停即可；**不要点击自动拉取镜像来更新这个离线栈**。更新需要新验收包、停写备份、镜像导入、兼容迁移审查及显式版本切换。请阅读[运维、日志、备份与恢复](deploy/dockge/README.md)。

---

团队内部使用的单租户数据与开放 API 平台。工程包含身份/RBAC、API Token、可配置数据类型、加密接收与授权查询；实际验收与阶段进度见状态中心。

已批准的手动发布与永久领取后端契约、编号核对和独立原文使用方式见[永久领取说明](docs/permanent-claims-usage.md)，实际阶段与未完成项仍只见状态中心。

本次永久领取增量的验收对应与退出条件见[P5退出核对](docs/p5-exit-checklist.md)；测试清单和代码存在不代表实际验收通过。

P5本次必要增量已由#203完整签收，实际证据见状态中心。用户选择的下一增量见[现有数据管理体验与统计计划](docs/data-management-experience-plan.md)，具体授权与实际结果以状态中心最新记录为准。

UX-01列表体验已由#207签收，ADR-024统计增量已由#220完整验收。三个`GET /api/v1/data-statistics/{records|publications|claims}`接口复用既有读取/发布管理权限，仅提供源记录总数、发布状态及自身领取终态计数；参数必须包含含时区的`created_from`和`created_to`，UTC半开窗口最多31天。统计概览在原有页面显式查询，不代表实时可领取库存。具体范围见[统计契约](docs/data-statistics-review.md)，实际验收见状态中心。

后台操作、统计口径、原文清理及未知响应核对见[团队使用指南](docs/team-data-workspace-guide.md)。

组织团队内部人工试用时，使用[人工试用方案](docs/internal-team-trial-plan.md)：先核对隔离环境、人员和合成材料，再按角色走查现有数据闭环。方案准备完成不表示已经部署或开展试用；实际执行结果仍统一见状态中心。

尚无隔离环境时，参阅[隔离试用环境搭建方案](docs/internal-trial-environment-plan.md)与ADR-030。TRIAL-02A配置与隔离CI已完整签收，实现在[试用配置目录](deploy/trial/README.md)，实际证据见状态中心；TRIAL-02B实际搭建仍须具体环境及独立授权，不直接把本地HTTP Compose或CI短时栈当团队试用入口。

镜像交付已按用户指定的[ADR-032离线方案](docs/image-delivery-plan.md)完整签收：受保护main的原九项通过后，最终任务导出前后端Docker镜像tar.gz，重新导入/核对ID并附SHA-256与版本清单，作为GitLab流水线附件供直接下载，无需Container Registry。准确下载入口/版本及实际证据见[状态中心](PROJECT_STATUS.md)，操作见[镜像包说明](docs/image-delivery-usage.md)；交付不自动部署服务器。

用户已批准[ADR-033自包含部署方案](docs/self-contained-deployment-plan.md)，按A配置初始化→B四镜像完整包→C停写恢复演练推进；新增工具源码见[部署入口说明](deploy/bundle/README.md)。目标是一次初始化、单命令启动整套前后端/PG/Redis，真实秘密与数据保持独立持久化。源码存在不等于新包已交付，实际阶段只见状态中心；不自动搭建实际主机。

程序接入从[程序数据闭环接入指南](docs/program-data-integration.md)开始：涵盖Token范围、提交/领取编号、未知结果核对和独立原文读取。该指南只说明现有契约，不提供SDK或自动重试实现。

机器接入统一入口见[接入索引与离线契约](docs/machine-api-integration.md)，详细边界见[已批准ADR-028完整方案](docs/open-api-review.md)。沿用现有API Token和精确scope；本次离线契约与行为绑定已按A→B完整签收，在线文档保持关闭，实际证据及未覆盖的真实调用方/生产范围见状态中心。

开始协作先读 [AGENTS.md](AGENTS.md) 和 [PROJECT_STATUS.md](PROJECT_STATUS.md)，阶段计划见 [PROJECT_ROADMAP.md](PROJECT_ROADMAP.md)，架构依据见 [DECISIONS.md](DECISIONS.md)。本文件只说明工程使用方式，不重复维护状态。

## 工程结构

- `backend/`：Python src 布局，FastAPI 应用工厂、配置校验、资源生命周期、应用事务端口与 SQLAlchemy 实现、协议错误处理和测试。
- `frontend/`：React + TypeScript + Vite + TailwindCSS，包含身份、用户/Token管理及数据类型、接收、查询和显式原文页面。操作说明见[数据功能指南](docs/data-platform-usage.md)。
- `deploy/`：非 root 容器构建文件、Compose 与本地 Nginx 代理配置；当前不是生产可直接发布配置。
- `mise.toml`：项目范围内固定 Python 3.11.16、Node.js 20.20.2、uv 0.12.15 与质量检查任务。

后端只有 `backend/.venv` 一个项目环境。没有根目录 Python 环境，也没有全局依赖安装。npm 使用随指定 Node 安装的 10.8.2，依赖锁定在 `frontend/package-lock.json`。Node 20 的生命周期风险已记录，生产前仍需处理。

## 使用现有运行时

在项目根目录使用 `mise exec --no-deps -- <命令>`，或运行下面的 mise 任务。首次配置若提示信任，应检查 `mise.toml` 后仅信任本项目。不要使用自动安装运行时命令。

```powershell
mise exec --no-deps -- python --version
mise exec --no-deps -- node --version
mise exec --no-deps -- uv --version
mise exec --no-deps -- npm --version
```

预期分别为 3.11.16、20.20.2、0.12.15、10.8.2。若宿主终端默认命令解析到其他版本，不直接运行安装或构建，也不修改全局版本。受限 Agent 会话可以仅在该进程设置 `MISE_TRUSTED_CONFIG_PATHS` 为已审查项目、`MISE_STATE_DIR` 为项目 `.cache/mise-state`；这不是系统 PATH 或全局配置修改。

## 已授权环境中的依赖复现

以下安装命令仅在具备相应授权时执行。已有环境不要重复运行 `uv venv`。

```powershell
cd backend
mise exec --no-deps -- uv venv --python 3.11.16
mise exec --no-deps -- uv sync --locked
cd ../frontend
mise exec --no-deps -- npm ci --ignore-scripts
```

首次锁定依赖使用 npm install，后续使用 npm ci；不混用包管理器。前端启用 engine-strict，不忽略版本警告；安装默认不运行包生命周期脚本。Python 运行时不由 uv 自动下载，可在执行会话设置 `UV_PYTHON_DOWNLOADS=never`。

## 后端配置与启动

复制 `backend/.env.example` 为本地 `backend/.env`，通过安全渠道填写隔离测试服务连接。必填变量为 `API_DATABASE_URL` 和 `API_REDIS_URL`，均无真实凭据默认值。数据库 URL 必须使用 `postgresql+asyncpg` 驱动；Redis 使用 redis/rediss。不要把真实值写入源码、聊天记录或版本库。

其他配置见示例文件。池大小、超时与资源预算只是本地起点，不是 1000+ 并发的已验证生产配置。应用不会隐式加载 .env；本地启动任务由 uv 明确注入，容器直接读取环境变量。

在根目录运行：

```powershell
mise run backend:dev
```

当前应用按批准契约接入身份路由；数据路由仅在数据功能显式启用且密钥绑定校验通过时注册，默认关闭。文档和 OpenAPI 路由暂未开启。数据库/Redis 客户端在生命周期内创建，实际连接按需建立。**应用可启动不代表数据库或 Redis 已通过就绪验证。** 应用不会建表或执行迁移。数据启用与故障核对见[数据功能指南](docs/data-platform-usage.md)。

启动任务禁用 Uvicorn 原始访问日志并使用 JSON 日志配置。日志只保留明确允许的事件、级别、环境、关联 ID、耗时、状态与异常类型，不序列化任意消息、异常值、请求路径、查询参数或输入。身份与数据安全审计已按批准契约实现；受控堆栈诊断与完整生产可观测性仍待后续方案。

## 质量检查

HTTP 生命周期现在要求完整 `API_AUTH_` 配置：私钥、公钥 JSON 映射、活动 kid、issuer/audience、独立 CSRF 密钥与 Origin JSON 列表。私钥为 PEM，公钥映射中的 PEM 换行按 JSON 编码；通过受控环境变量或本地已忽略的 .env 注入，不在命令参数、示例或镜像层中保存实际值。CSRF 密钥为至少 32 个独立随机字节的规范带填充 base64url 编码。缺项、密钥不匹配、弱 RSA 或错误 Origin 会使启动失败，应用不会生成默认密钥。

生产 Origin 必须为 HTTPS，不含路径、查询、凭据或通配符；默认不接受 HTTP。仅本地 localhost/127.0.0.1/::1 开发可显式启用 `API_AUTH_DEVELOPMENT_COOKIE_INSECURE`，生产永远拒绝该开关。四个身份HTTP入口已接入；生产Cookie为__Host-api_prelogin/__Host-api_refresh，Secure/HttpOnly/SameSite=Strict/Path=/；显式本地开发使用api_prelogin/api_refresh。

CI 容器任务在建好的应用镜像中离线生成一次性 RSA/CSRF 密钥，关闭生成容器日志及命令展开追踪，内存捕获后注入验收容器；不保存文件、提交、打印或上传密钥，也不生成生产配置。

在根目录执行：

```powershell
mise run backend:check
mise run frontend:check
```

后端包括 Ruff 检查与格式、mypy、Pytest；前端包括 TypeScript、ESLint、Prettier、Vitest 与构建。前端开发使用 `mise run frontend:dev`，现已接入登录、个人资料和改密界面；只有前端时会显示服务未连接。同源接入与验证边界见 [身份界面说明](docs/frontend-identity-usage.md)。

默认后端测试使用合成配置，不接触真实服务。真实集成检查需要操作者明确设置 `TEST_DATABASE_URL`、`TEST_REDIS_URL`（仅限隔离测试实例），之后在 backend 下运行：

```powershell
mise exec --no-deps -- uv run --locked pytest -m integration
```

缺少连接变量时会显示 skipped，不能记为集成通过。基础探测执行 PostgreSQL `SELECT 1` 与事务结束、Redis PING。身份迁移测试会在明确提供的测试 PostgreSQL 17 上创建随机 `test_identity_<UUID>` schema，运行迁移/约束/并发索引与行锁测试，只清理自身 schema。因此 TEST_DATABASE_URL 必须指向允许创建测试结构的隔离实例，禁止提供生产连接。完整刷新与业务领取正确性另外验收。

真实服务集成验收使用根目录任务 `mise run backend:integration`。该入口要求两个 TEST_ 连接变量齐全，缺项直接失败，并检查实际 PostgreSQL 主版本为 17；不会以 skipped 代替验收。`--tb=no` 避免失败堆栈在普通终端输出连接上下文，不能替代受控诊断或日志脱敏。基础Redis探测为PING；身份集成与浏览器验收另覆盖限流、撤销和依赖故障语义，具体证据见状态中心，不能将基础探测等同完整验收。

## GitLab runner 探测

远程仓库为自建 GitLab `ancner/api`。根目录 `.gitlab-ci.yml` 包含 runner/容器工具探测、前后端质量与后端真实服务任务，通过 GitLab 页面手动创建流水线（来源 web）或推送 main 分支执行；合并请求及定时来源不触发本配置。上传与远程验证的实际结果见状态中心。

`container_capability` 按用户明确批准的 ADR-015 方案，使用标签 ancner、固定 Docker CLI 和固定摘要 rootless DinD 服务，通过独立任务网络/TLS 2376 验证引擎与最小构建，执行 Compose 必填配置正反校验。普通任务保持非特权，不绑定宿主 socket；引擎不可达时验收失败，不能以探测退出成功代替构建通过。


nginx_check 使用固定 Nginx 基础镜像和一次性 Python HTTP 服务，在 UID 101 下验证仓库配置、静态响应、代理 404 与优雅退出。它没有构建应用镜像，也没有验证 Compose 的只读文件系统和资源限制。

其他质量任务不设置 tags，因此需要可接受无标签任务的 runner；若持续 pending，先查询真实 tags 后配置，不能使用 `#1` 或 `7_rylc2J` 代替 tags。容器执行器使用固定 Node 20.20.2 镜像，Shell 执行器使用宿主环境；探测结果描述任务内部可用工具，不代表宿主所有已安装软件。

`ci/runner-probe.sh` 只查询工具版本、Compose 命令及 Docker 引擎连通性，不安装工具、构建镜像、启动服务或输出完整环境。执行器类型查看任务日志中的 `Preparing the ... executor`。探测成功仅表示信息采集完成，不能记为测试或容器验收通过；收到结果后再配置质量、真实服务和镜像验收任务。

## 数据库迁移边界

后端 GitLab CI 使用一次性 PostgreSQL 17.11 与 Redis 7.4.7 服务，任务内配置 TEST_ 变量，运行全部测试且要求连接配置齐全。合成数据库密码仅用于该隔离任务，不复用于开发或生产。uv 二进制从固定官方 wheel 提取前校验 SHA-256，仅落在项目 `.cache/ci-tools`，不使用全局 pip 或自动下载 Python；bootstrap 限定 Linux x86_64 CI。测试只在隔离schema/服务内迁移身份、数据与领取结构，结束后清理，不连接或修改生产数据库。

Alembic已包含`0001_identity`、`0002_data_foundation`、`0003_claim_foundation`、`0004_device_foundation`、`0005_device_presence`及`0006_device_tasks`迁移链，覆盖身份、数据/密钥、发布/永久领取、设备基础台账、最近心跳及任务事实结构；`migrations/env.py`已接入metadata。可以离线查看仓库历史：

```powershell
cd backend
mise exec --no-deps -- uv run --locked alembic history
```

查看离线历史不等于实际数据库已升级。执行upgrade/current前须确认连接指向获授权的隔离实例；迁移由受控步骤执行，应用启动始终不建表、不自动迁移。有数据时不得盲目downgrade，数据及永久领取迁移的回退保护见对应方案；生产迁移/恢复须独立授权。

## 容器验证与限制

Compose 仅包含后端和前端 Nginx，不启动或初始化数据库、Redis，也不安装 Docker。使用用户已有隔离服务；容器中的 localhost 指向容器自身，不能直接照搬本机连接地址。

已有 Docker/Compose 且验证环境获准后，从根目录先执行不输出配置内容的校验，再构建和运行：

```powershell
docker compose --env-file backend/.env -f deploy/compose.yaml config --quiet
docker compose --env-file backend/.env -f deploy/compose.yaml build
docker compose --env-file backend/.env -f deploy/compose.yaml up -d
docker compose --env-file backend/.env -f deploy/compose.yaml ps
```

这些命令未作为本轮本机验证执行。镜像固定 Python 3.11.16、Node 20.20.2、uv 0.12.15 与 Nginx 1.28.3；标签存在性检查不能替代实际拉取、构建及漏洞验证。

- 后端以非 root 用户运行，不向主机发布端口；前端仅绑定本机 127.0.0.1:8080。
- 后端健康检查只验证 HTTP 进程返回当前预期 404，前端检查静态入口；都不证明外部依赖就绪或业务可用。新增路由后需同步重新设计检查。
- Compose 使用只读文件系统、临时目录、限制资源、退出宽限与日志轮换。数值为工程验证起点，不能直接用于生产容量承诺。
- 当前代理 `/api/` 转发已实现的身份与数据接口；数据/领取入口仍受后端默认关闭的功能开关控制。此本地Compose没有TLS配置，不得暴露公网或认定生产就绪；真实HTTPS验收使用独立CI配置，不能直接代替生产证书、代理信任和发布方案。
- Nginx 原始访问与错误日志暂不采集，避免未经脱敏的请求 URL 进入日志；生产前需设计受控诊断与代理监控，不能把当前日志设置当作完整可观测性方案。
- 没有配置数据库备份恢复、生产部署或自动迁移；远程 CI 已建立，这些仍按路线图推进。

## 设备基础与当前启用边界

ADR-025已获完整批准，P6-01基础已由#316签收；P6-02已接入设备创建、目录、详情、改名和启停接口，完整验收状态见状态中心，P6-03设备页面与双设备流程已由#375完整签收。`API_DEVICES_ENABLED`仍默认false，显式开启须具备已批准的身份资源及0004迁移；不会自动迁移或签发凭据。用户元数据的`device_managed`必须为布尔值；设备绑定主体禁止通过通用用户入口更改状态/角色，Token写操作追加设备管理权限，保护不随新入口开关关闭而失效。名称/状态以users为唯一事实，版本冲突明确拒绝，停用撤销凭据与审计同事务，重启用不恢复旧Token；未知写入只读核对，不自动重发。普通账号保持原权限规则，无本机/生产迁移或部署。

## 身份迁移与后续接入

身份具体设计见 [docs/identity-design.md](docs/identity-design.md)，确认依据见 ADR-016。应用启动不执行迁移，也不创建默认用户。只有在获授权的隔离实例上配置 API_DATABASE_URL 后，才可在 backend 执行 `uv run --locked alembic upgrade head`；初始迁移仅创建身份结构与角色/动作种子，没有账号或秘密。已有身份/审计数据时禁止自动运行破坏性的 downgrade，生产迁移与恢复单独授权。

密码/JWT/摘要凭据已接入资源生命周期，登录、刷新、身份管理和浏览器页面均已实现；初始化仍仅作为显式运维命令，不能通过应用启动触发。离线密码清单、许可及来源随 Python 包交付，启动使用该适配时验证固定 SHA-256，不联网下载。

### 显式初始化首个管理员

经授权对空的已迁移隔离数据库初始化时，在 backend 的交互终端运行：

```powershell
mise exec --no-deps -- uv run --env-file .env --locked python -m api_platform.bootstrap.initialize_admin
```

该命令不接受任何命令参数，用户名/展示名通过提示输入，密码与确认通过隐藏输入读取；非交互终端或隐藏输入不可用时拒绝执行。连接配置来自环境（此命令仅使用基础数据库/Redis 配置，不需要 JWT 私钥）。应用用例先验证/哈希密码，再锁定 guard，核验没有初始化标记且没有用户，用户/审计/标记同事务提交。两个实例最多一个成功，初始化不会自动迁移，也不在 HTTP 启动执行。

重复初始化、已有用户、或清空用户后仍有初始化标记均拒绝。已有系统丢失管理员密码的恢复另行审查；提交或网络错误后不得盲目重试，应核对持久化结果。此命令不会打印密码，不提供匿名 HTTP 初始化接口。浏览器登录方式见[身份操作说明](docs/frontend-identity-usage.md)，初始化不代表上线验收。

## 公用 runner 镜像构建能力检测

ci/container-probe.sh 检查当前任务的 Docker 连接类型、TLS 配置存在性、默认 socket 权限、docker 服务别名和引擎访问。引擎可达时只构建唯一标签的 scratch 探测镜像并检查标签，随后清理；不运行应用容器或部署。BUILD_CAPABILITY=unknown 表示未接入引擎，不能推断 runner 不支持 DinD 或其他构建方式。

管理员需在 runner 的 config.toml 中仅确认 executor、privileged、services_privileged、allowed_privileged_services、allowed_services 及 Docker socket/TLS 证书卷是否配置；不要发送完整文件、runner token、环境变量、证书或私钥。若 runner 自身运行在容器中，应查看其配置挂载来源，而不是误查宿主上另一个 config.toml。Docker executor 不自动向任务暴露其宿主引擎。已有 DinD 支持、socket 绑定或远程引擎方式确认后再编写匹配任务；安全配置变更另行审批。
## 应用容器 CI 验收

container_acceptance 在引擎探测及质量任务通过后运行，沿用固定摘要 rootless DinD/TLS 配置；只针对该任务的独立引擎，项目名包含项目、流水线和任务编号。构建两个应用镜像、启动既有 Compose，验证实际用户、只读根文件系统/临时目录、健康、静态响应、代理 404、正常退出码和后端关闭事件。结束时只删除该任务 Compose 项目及其应用镜像，不进行全局 prune。

应用使用合成且不可连接的配置地址，基础工程客户端按需连接，进程健康不代表数据库可用；真实 PostgreSQL/Redis 基础探测由 backend_check 隔离服务另行完成。容器基础验收不会执行身份迁移或创建账号，真实身份迁移由 backend_check 隔离 schema 验证，不发布生产。执行器准备阶段含首次服务镜像拉取，探测时限为 15 分钟；镜像网络失败不代表权限或应用代码失败，实际结果以状态中心为准。

### 身份 HTTP 接入

四个POST路径为 /api/v1/auth/context、/api/v1/auth/login、/api/v1/auth/refresh、/api/v1/auth/logout。均严格核验配置Origin，使用application/json；context另需X-CSRF-Bootstrap: 1及空对象，其余动作需相应HttpOnly Cookie及X-CSRF-Token。login接收username/password；refresh/logout接收空对象。身份响应统一envelope/no-store，不支持CORS。context返回csrf_token/expires_in；login返回访问JWT、有效期、稳定CSRF与临时标记；refresh返回新JWT。刷新原文仅在Cookie传输。客户端不得自动重试refresh，JWT/CSRF仅存内存。

认证JSON最大16KiB，Authorization最大8KiB，重复JSON字段/歧义凭据/额外输入拒绝；401/403/429/503仅泛化error_code，429含Retry-After。用户/RBAC管理及浏览器页面均已实现，实际验收见状态中心；没有生产迁移或自动创建真实用户。健康检查仍是进程根路径404，容器另检查缺Origin身份请求403/no-store，不能证明外部依赖或生产容量。

### API Token 应用基础

已实现Token签发、独立鉴权、幂等撤销与存储/限流适配，使用既有身份表。apt1随机原文提交后一次交付，数据库仅摘要与权限关系；默认30天、最多90天。每次验证当前主体和Token状态，有效权限为签发范围、当前主体权限与机器允许目录的交集。除profile.read外，现有数据目录/提交/元数据/原文和领取/自身结果/领取原文scope按需独立授予，具体见[程序接入指南](docs/program-data-integration.md#2-token与最小调用范围)；旧Token不自动扩权。机器代签及代撤销要求操作者同会话5分钟内密码复核；写事务重验权限与范围。Redis按Token维度实行固定自然分钟120上限和20容量/每秒2个补充的突发桶，120秒闲置TTL，故障拒绝。

Token HTTP已接入：GET/POST /api/v1/users/{id}/tokens、DELETE /api/v1/users/{id}/tokens/{tid}，仅接受人类JWT。创建接收name/scopes/expires_in_days（默认30），201仅本次返回token；列表page从1开始、默认page_size=20、上限100，按created_at/id稳定排序，只含元数据，不含原文/摘要。主体和会话标识从验证后的JWT获取，写事务重新鉴权；API Token不能用于身份管理。

GET /api/v1/me接受JWT或apt1 API Token，返回id/principal_type/role/actions/ranges/must_change_password。API Token动作仅当前机器权限交集，范围为self；临时密码JWT仅自身资料、改密和退出动作。所有身份响应及错误no-store。

POST /api/v1/auth/reauthenticate要求人类JWT、同一sid的有效刷新Cookie、Origin和X-CSRF-Token，JSON仅password。复用登录限流/有界密码工作，关闭读事务后验证密码，再按用户→会话→刷新凭据锁序重验，当前会话复核时间与审计原子提交；不轮换Cookie，不返回新凭据。旧刷新凭据、跨会话混用、临时密码、密码变化和失败审计均不能建立复核。机器代签/代撤销仍要求同会话5分钟复核。浏览器在个人资料中提供密码复核；实际验收证据以状态中心为准，没有生产迁移或默认凭据。

### 自身改密与会话管理

PUT /api/v1/me/password要求人类JWT、同sid刷新Cookie、Origin及X-CSRF-Token，JSON为current_password/new_password。新密码沿用15–128码点及离线阻止列表规则；有效临时密码会话允许改密。成功更新密码并撤销全部登录会话、清Cookie，需要重新登录；API Token不因此默认撤销。失败不清Cookie，也不返回密码或新凭据。

GET /api/v1/me/sessions使用人类JWT，返回自身会话元数据与is_current，采用相同分页规则，不能用于临时会话。DELETE /api/v1/me/sessions/{id}只撤销自身会话；其他会话范围内已撤销幂等200，当前会话需同sid Cookie/Origin/CSRF且成功后清Cookie，之后旧JWT拒绝。临时会话仅可撤销当前会话。所有响应及协议错误no-store，缺服务或实际验证结果见状态中心。

### 用户查询与受控创建

GET /api/v1/roles返回固定角色摘要items（code/principal_type/assignable/requires_reauthentication）。GET /api/v1/users和GET /api/v1/users/{id}仅返回调用者可见的用户元数据，列表沿用page/page_size规范；不可见目标404，不返回哈希或凭据。

POST /api/v1/users仅接受人类JWT及JSON username/display_name/role_code，201。管理员只能创建user/api_user，超级管理员创建admin/super_admin需同会话5分钟密码复核。human仅本次返回temporary_password/password_expires_at，24小时内须首次登录改密；machine不设置密码。创建失败或响应丢失不能查询旧原文，先只读核对账号是否已创建；已创建但密码交付丢失时，使用已有POST /api/v1/users/{user_id}/password-reset及其权限/复核流程，不盲目重建账号。真实开户前须准备受控交付渠道，不把秘密写入日志、聊天或文件。身份管理错误及方法错误统一no-store。

### 设备工作空间

P6-03新增最小设备目录、创建、详情、改名和启停页面及原Token页双向入口；完整验收状态见[状态中心](PROJECT_STATUS.md)，使用流程见[团队指南](docs/team-data-workspace-guide.md#9-设备管理p6-03完整验收进度见状态中心)。API_DEVICES_ENABLED仍默认false。仅正式超级管理员及精确动作/all范围可管理，写入需同会话近期复核；创建不自动发Token、停用撤销全部凭据、重新启用不恢复旧Token，未知写入只读核对。已有通用身份入口防绕过不依赖开关。该03批次不含心跳/在线；后续已批准增量见下文，任务、生产部署及容量未作承诺。

### 心跳与在线观测基础（P6-04A）

ADR-026完整方案已获批准，A加入状态/配置规则、0005最近心跳事实表和权限/scope兼容；实际验收见[状态中心](PROJECT_STATUS.md)。API_DEVICE_PRESENCE_ENABLED默认false，A签收时尚未组装HTTP；B实际组装已由#391完整验收，缺身份资源启动失败，不再以A历史护栏阻止已实现组装。建议间隔默认60秒（10–600），离线阈值180秒（30–3600且至少3个间隔），只用于展示，不参与调用权限或永久领取。旧Token不扩权，非绑定机器不能使用heartbeat；新接口已由B/#391完整验收，快照页面/新HTTPS已由C/#402完整验收。无本机/生产迁移、依赖或环境变更。

P6-04B（311a0c0/#391八项完整签收）：`API_DEVICE_PRESENCE_ENABLED=false`默认关闭；开启需`API_DEVICES_ENABLED=true`及身份资源。两项显式观测协议为`POST /api/v1/device-heartbeats`（绑定设备apt1、device.heartbeat、严格空JSON）与`GET /api/v1/device-presence`（正式人类超级管理员双读取权限、1–20个不同device_id）。默认建议60秒/离线180秒；只作观测，不影响启停、数据或永久领取。当前批次与实际验收以PROJECT_STATUS.md为准；页面及完整新HTTPS已由C/#402签收，不用于生产可用性声明。

P6-04C（b0f12db/#402八项完整签收）：现有设备目录/详情加入独立心跳快照，只向具备双读取权限的正式超级管理员展示；当前页最多20台、显式刷新、读取中隐藏旧结果，故障不当离线，不轮询或发送心跳，不解除管理写入锁定。重复device_id在原同源Axios边界按明确数组契约发送，原标量筛选不变；指南见[团队说明](docs/team-data-workspace-guide.md#10-心跳快照p6-04c实际验收见状态中心)与[程序接入](docs/program-data-integration.md#9-显式心跳与服务器观测)。新的B22在原B21/SQL后追加两台合成设备，测试栈10/30秒验证自然离线及17表旧事实保护；新B22、最终SQL及原全部身份/容器/清理均已通过，本次心跳A→B→C完成；实际计数/证据只见状态中心，默认关闭，不代表生产或真实调用方验收。

### 设备任务控制基础（P6-05A，已完整验收）

ADR-027/cc38229完整方案已明确批准。A由7c8a047/#423八项完整验收，接入任务规则、独立加密/密钥注册校验、三表/0006及注册表task_encryption用途、精确权限与Token兼容；API_DEVICE_TASKS_ENABLED仍默认false，A验收时任务用例/HTTP尚未组装，强开明确失败；B后续组装状态见下节。任务键只从API_TASK_ENCRYPTION_KEYS/API_TASK_ACTIVE_ENCRYPTION_KEY_ID受控环境读取，独立注册命令模块为api_platform.bootstrap.register_task_keys，不能在未获授权的本机/生产执行。已使用的任务/键/scope拒绝破坏性降级，不清表恢复。完整批准范围见[方案](docs/device-task-implementation-plan.md)，实际证据只见[状态中心](PROJECT_STATUS.md)；B协议前置已满足，C体验须B完整退出。

### 设备任务协议（P6-05B，已完整验收）

78e629d/#440八项完整复验通过，已接入指定设备任务创建/列表/详情、独立原文、取消/人工核对、永久编号拉取/核对、显式开始及不可覆盖回报。API_DEVICE_TASKS_ENABLED默认false；开启需设备/身份资源、0006和显式注册的独立任务密钥，启动只校验、不注册或改表；不依赖数据或心跳开关。Compose仅转发批准的开关/密钥环境变量。超时、启用周期变化或迟到结果均须核对，不自动释放在途资格；人工关闭是操作者确认设备已经停止，不是平台远程停止能力。接口/恢复/精确scope见[已批准方案](docs/device-task-implementation-plan.md)，本批实际验证见[状态中心](PROJECT_STATUS.md)；B签收时C尚待交付，当前C工作空间/指南/新B23已由#444完整签收，见下节；合成客户端不替代实际设备联调。

### 设备任务工作空间（P6-05C，已完整验收）

具备任务读取权限的超级管理员可从设备资料进入指定设备任务列表/详情，显式创建、取消未交付任务或在平台外核对停止后人工结案。任务编号须创建前保存，写后重读，冲突/未知结果只读核对，不自动换号重发；原文独立授权并在隐藏/离开时清除。使用与机器完整流程见[任务接入指南](docs/device-task-integration.md)。新增B23在原B22和最终SQL之后追加双设备任务及20表旧事实保护；251ef17/#444八项首轮完整通过，ADR-027本次A→B→C全部完成，具体签收证据唯一见状态中心。无设备执行器、自动转派、任务统计或生产部署，开关仍默认false。
