# API

## 本地开发（SQLite，免装 PostgreSQL / Redis）

本地调试时后端使用 SQLite 与进程内 Redis 替身，一条命令即可看到完整界面；**打包 Docker 镜像和线上部署仍然使用 PostgreSQL 17 与 Redis**，SQLite 代码路径只在 `API_ENVIRONMENT=development` 且数据库 URL 为 `sqlite+aiosqlite://` 时启用。

```sh
# 终端 1：后端（首次运行自动建库、写入角色权限、创建管理员，端口 8000）
cd backend
uv sync
uv run python -m api_platform.dev            # 加 --reset 可清空本地数据库重来

# 终端 2：前端（自动代理 /api 到 127.0.0.1:8000，端口 5173）
cd frontend
npm ci
npm run dev
```

打开 <http://127.0.0.1:5173>，账号 `admin`，密码 `ChangeMe-Dev-2026`（可用环境变量 `API_DEV_ADMIN_PASSWORD` 覆盖）。本地数据与自动生成的开发密钥都在 `backend/.dev/`（已被 git 忽略）。也可以用 mise：`mise run backend:dev-local` 与 `mise run frontend:dev`。

本地模式已开启数据与领取功能，设备/心跳/任务默认关闭。SQLite 没有行锁，**不能代替 PostgreSQL 的并发/一致性验收**（高并发领取不重复等仍以 CI 的真实 PG 集成测试为准）。

## 数据流程：状态、领取规则与访问权限

- **字段类型**：文本、长文本、数字、是/否、JSON（对象或数组）。数据模型启用后字段与去重规则不可再改，需要调整请“复制为新模型”。
- **四种状态**：未使用、已使用、已禁用、已成功。新数据默认“未使用”（**不再需要单独发布**）；领取只从“未使用”里取，取走后变“已使用”；领取方经接口回报 `succeeded`（已成功）或 `released`（放回未使用）；管理员可禁用、放回或批量改状态。
- **领取规则（每个模型单独设置）**：是否允许重复领取（开启则不改状态、按“领得最少的优先”轮转）、默认领取顺序（先进先出/后进先出/随机，领取时可临时覆盖）。
- **谁可以调用（每个模型、每个接口分别设置）**：仅成员；访问密钥（成员 + 持该模型专属密钥的游客）；公开（任何人，无需认证，可设每来源每分钟限流，默认仅成员，建议公开时开启限流）。在“数据模型”详情里设置；旧的公开接口 `POST /api/v1/public/data/{模型代码}/records`、`/claims`、`/claims/{id}/result` 仍可用，按提交/领取两项旧设置判断。
- **路由 → 方法 → 数据模型（推荐）**：最外层是“接口路由”（后台“接口路由”页创建，如 `open`、`leads`），路由上绑定方法，每个方法一个地址 `POST /api/v1/{路由}/{方法}`；路由下面才是数据模型，用请求里的 `model`（模型代码）指定。创建路由先选预设：账号/卡密池（有状态、可领取）、任务队列（待处理/处理中/失败/已完成，领取超时自动放回）、收集箱（只存数据）、自定义（数据表见下）。路由的能力开关决定保留字段和可绑定的方法：自增 `id` 始终有；开启“状态”才有 `status` 并能绑定 `updateState`、`stateStats`、`batchUpdateState`；再开启“可领取”才能绑定 `claim`、`release`；没满足条件的方法在界面置灰并说明原因，调用未绑定的方法返回 404。已提供的基础方法：`create`、`batchCreate`、`get`、`list`、`count`、`schema`、`stateStats`、`updateState`、`release`、`batchUpdateState`、`claim`（`search`（列表显示字段里关键字搜索）、`export`（按编号分批导出完整数据，`after`/`next_after` 翻页）、`import`（仅管理员，最多 200 条）；开启“可修改”能力（预设“数据表”）后另有 `update`（局部修改，可带 `version` 防覆盖）、`upsert`（按去重字段有则改无则增）、`increment`（数字字段加减）、`exists`、`delete`、`batchDelete`、`clear`。修改会重新加密并按去重规则检查；成员只能改自己提交的数据，管理员和路由放开的游客可改任意一条，删除类方法永远只有管理员能调用。`list`/`count` 可用 `where` 按列表显示字段做等值过滤。
  - 状态可以按路由改叫法：存储里是固定四种状态，路由给每种起自己的代码和名称（如 pending/processing/failed/done），接口和界面都用这套名字，用存储原名会被拒绝；开启“领取超时自动放回”（`lease_seconds`）后，领走超时没回报的数据会在下一次读取或领取前自动回到初始状态，且只有最近一次领取的人能回报结果。任意数量的状态和转换矩阵暂未提供。
  - 请求都是 JSON，例如 `POST /api/v1/leads/create` 体 `{"model":"lead_items","data":{…}}` 返回 `{"code":201,"message":"success","id":100}`；`POST /api/v1/open/claim` 体 `{"model":"assets"}` 返回 `{"code":200,"message":"success","data":{"id":7,字段…}}`，没有可领取时 `message` 为 `no_data`；读取类返回的行把保留字段和字段键值平铺在一起。
  - 谁可以调用在**数据模型**里按接口逐个设置（仅成员/访问密钥/公开，默认仅成员；删除、批量删除、清空、批量改状态、导入固定仅管理员；每个接口还可以“关闭”，关闭后任何人调用都得 404），路由里不设权限。带 `Authorization: Bearer` 按成员/访问密钥调用，不带则走公开权限。数据编号每个模型独立自增，创建模型时可设起始数字。数据模型详情里的接口示例按所属路由和已绑定方法生成，并随权限即时更新。旧调用名 `submit`、`result` 仍作为别名可用。
- **数据列表筛选**：后台“数据列表”顶部是筛选栏：按路由、数据模型（随路由收窄）、提交时间（含自定义起止）、状态（带计数的按钮）、关键字（在列表显示字段的内容里搜索，针对全部数据）、列表显示字段的等值条件（可叠加，最多 4 个）筛选，可选“最新在前”和每页 20/50/100 条。所有条件都在地址栏里，复制链接即可分享同一个视图；已选条件显示为标签，点标签移除，或“清除全部筛选”。对应接口 `GET /api/v1/data-records` 的参数：`type_id`、`route_id`、`status`、`created_from`、`created_to`、`q`、`where`（JSON 对象）、`order=asc|desc`、`page`、`page_size`。
- **完全公开存取**：打开模型详情，在“谁可以调用（按接口）”里把需要公开的接口设为“公开”（或点“全部公开”）并保存，草稿也可预设。之后任何人无需 Authorization 即可调用上面的统一开放接口（旧公开接口 `/api/v1/public/data/{模型代码}/…` 仍可用）。建议同时设置每来源每分钟限流。
- **模型管理**：在“数据模型”页可多选后批量启用/暂停/删除，行内“编辑/删除”；点开模型可“重命名”（任意状态，只改名称，字段与去重规则启用后仍不可改）或“删除模型”。没有数据的模型直接删除；仍有数据的会列出条数，需手输“删除”二次确认才会连同数据、领取记录、访问密钥永久删除，无法恢复（ADR-044）。
- **接口调用示例**：在“数据模型”里点开任一模型，即可看到提交、领取、游客公开三类示例（curl/Python/JavaScript）。
- **API Token 原文**：新签发的 Token 可由超级管理员在 Token 页“查看原文”（加密保存、仅超级管理员、每次读取写审计，ADR-041）；旧 Token 不可找回。
- **敏感操作复核**：默认仍要求“5分钟内验证过密码”；本地开发脚本关闭，线上如需关闭设环境变量 `API_REAUTH_REQUIRED=false`（会少一道防盗用确认，需自行评估）。
- 迁移新增 `0007_token_vault`、`0008_record_status_and_access`、`0009_record_numbers`、`0010_data_routes`、`0011_editable_records`、`0012_route_states_lease`、`0013_method_access`；并发领取与这两个迁移须由 CI 的真实 PostgreSQL 验证，本地 SQLite 只用于预览。详细决定见 [DECISIONS.md](DECISIONS.md) 的 ADR-041/042 与[方案](docs/data-status-claim-plan.md)，实际状态与遗留项见 [PROJECT_STATUS.md](PROJECT_STATUS.md)。
- 限流：每个模型可声明“开放字段”（请求体里与 model 同级的自定义字符串，如 openid，不保存）并配置限流规则——按 IP、字段或组合、任意秒数窗口、可限定接口；缺字段返回 422，超限返回 429。字段由调用方填写、可伪造，务必同时配 IP 规则。没有规则时沿用“公开访问限流”。方案见 [docs/rate-limit-fields-plan.md](docs/rate-limit-fields-plan.md)。
- 经反向代理部署时，设置 `API_TRUSTED_PROXIES`（只写前面那层代理的地址/网段，默认空=不信任；`0.0.0.0/0`、`::/0` 会拒绝启动）后，后端才会采信 `X-Forwarded-For` 得出真实访客地址，公开限流、开放字段规则的 IP 依据和登录/刷新限流才能区分访客。方案见 [docs/trusted-proxy-plan.md](docs/trusted-proxy-plan.md)；一键部署用固定来源模式时自带该能力，离线包暂未开放。离线包已内置该设置（内置 nginx 所在私有网段），旧包不受影响；Dockge 一体机默认不信任转发头，需要真实终端 IP 时见 deploy/appliance/README.md。
- 浏览器验收（Playwright，`frontend/e2e`）按新界面编写：登录后落在概览页，数据套件覆盖建模型、提交、查看原文与游客公开接口；`claims/devices/presence/tasks` 阶段待改写，在 `ci/browser-acceptance.sh` 由 `BROWSER_STAGES` 显式开启。

## Dockge 正式部署

离线包包含三个镜像：**应用（React + FastAPI）、PostgreSQL 17.11、Redis 7.4.7**，适用于已有 Docker/Compose v2 的 Linux/amd64。产品提供一个 HTTP 端口，没有内置 Nginx；可以直接 HTTP 访问，也可以通过你自己的代理提供 HTTPS。

新版不需要填写公开地址、域名或代理 IP。HTTP 正常刷新及同源新标签会自动恢复登录，HTTPS 沿用安全 Cookie。自动设置码版本已完整验收，[下载三镜像和配套 YAML](https://git.anid.cn/ancner/api/-/jobs/2232/artifacts/download)（`dockge-auto-v3`）；准确版本、校验值与证据见[项目状态](PROJECT_STATUS.md)。旧#583/v2仍需手填设置码，不要与本包混用。

### 1. 下载附件并加载镜像

在 GitLab **成功流水线**的 `image_build` 任务下载附件。保存同一任务的五个文件：镜像包、`compose.yaml`、`manifest.json`、`SHA256SUMS`、`README.md`。上传服务器，按**附件 README 已填好精确文件名的命令**校验和加载：

```sh
sha256sum -c SHA256SUMS
docker load -i api-images-版本号-linux-amd64.tar.gz
```

整个任务附件是 ZIP，先解开 ZIP 再加载其中的 `api-images-…tar.gz`；不能将外层 ZIP 交给 `docker load`。上面的“版本号”需换成完整文件名，附件命令已填写。镜像压缩包可直接加载，不用解压、不用服务器拉取，不用复制源码、初始化脚本或安装 Python/Node。附件请求保留 7 天，长期留存请保存配套五文件，或由有权限人员在 GitLab 选择保留。

### 2. 在 Dockge 编辑 YAML

建立 `api` 栈，粘贴**同一附件的 compose.yaml**；三个镜像标签已经填写。根目录 [deploy/dockge/compose.yaml](deploy/dockge/compose.yaml) 是源模板，含 `RELEASE_TAG` 占位符，不能原样部署。

只需要选择入口端口，设置码由程序首次启动生成：

| 配置 | 使用方式 |
| --- | --- |
| services.app.ports | 在 YAML 的 `services` → `app` → `ports` 下设置；默认 `127.0.0.1:8080:8000` 供同机代理访问；需要直接访问 `http://服务器IP:8080` 时改成 `8080:8000`，按需选择其他宿主端口 |
| 首次设置码 | 不填写 YAML；部署后在 Dockge 的 `prepare` 日志中查看 `API_INITIAL_SETUP_CODE=` 后的值，用于首次创建管理员 |

**无需填写 `API_SETUP_CODE`、`API_PUBLIC_ORIGIN`、`API_TRUSTED_PROXIES` 或额外协议开关。** 初始化日志中的设置码属于管理凭据，只允许本安装管理员查看，不要公开、转发或发送到聊天。

已有 Nginx 只需转发整个站点并保留原 `Host`（包括非标准端口），不依赖转发身份头。代理在其他容器时，可将 app 的 edge 网络接入既有代理网络，使用独立别名 `api-app:8000`；详见[外部代理说明](deploy/appliance/README.md#外部代理与端口)。PG/Redis 不发布端口。

你的栈目录为 `/A/stacks/api`，数据目录为 **`/A/stacks/api/data`**。Dockge/Docker 创建根目录，程序自动准备全部子目录和权限，不需手工 chmod/chown。旧 `/A/stack/api/data` 不会自动读取或搬迁，旧实例不能直接套入新布局。

完整模板显式开启数据、领取、设备、心跳和任务能力；全局程序默认关闭不变。首次部署可按依赖删减功能，已有实例的功能组合和版本变更另行处理，不能通过删除密钥重新初始化。

### 3. 点击部署并设置管理员

程序自动准备目录、权限、随机口令和密钥，等待 PG/Redis 就绪，执行首次数据库迁移和密钥绑定，再启动页面。`prepare`、`initialize` 显示 **Exited(0)** 正常；`app`、`postgres`、`redis` 应健康运行。

在 Dockge 查看 `prepare` 初始化日志，复制 `API_INITIAL_SETUP_CODE=` 后的64字符设置码；打开所选 HTTP 或 HTTPS 入口，输入该码并建立超级管理员，再正常登录。**没有默认账号密码，无需手工建表、迁移或绑定密钥。** 同版本同目录重建保留原账号、密钥和永久领取归属；首次设置经数据库确认后，码永久失效并清理临时文件；日志中的旧码不能重置管理员。待初始化时重新运行prepare可显示同一码，普通app重启不打印；不要删文件让程序重新生成。

HTTP 会将有限的恢复凭据保存在同源浏览器 IndexedDB 中，使刷新和新标签自动登录；同一浏览器同源共用一个账号，退出会影响全部标签。密码和访问 JWT 不持久保存。HTTP 为明文传输，且页面脚本可以读取恢复凭据，建议正式访问使用 HTTPS。过期、撤销、未知消费或存储故障仍需重新登录；原 24 小时空闲和 7 天绝对期限不变。HTTPS 保留 Secure/HttpOnly Cookie 和原跨标签协调，两协议不共享浏览器凭据。

不要点击“拉取”更新离线栈，不要删除 config/control 或数据库目录解决失败。旧 format1 实例保留原严格 HTTPS 策略，本包不自动转换其材料；format2 不能直接降级到旧镜像。异常核对、代理、限流和持久目录见[运维指南](deploy/appliance/README.md)。`data/backups`、`data/restore/incoming` 已准备，**后台全量备份/恢复仍在独立方案设计中，暂不能通过页面使用**。

历史四镜像/显式初始化流程见[旧手动部署](deploy/dockge/manual-deployment.md)。隔离验收不能代替实际主机、人工试用或生产容量验收。

---

团队内部使用的单租户数据与开放 API 平台。工程包含身份/RBAC、API Token、可配置数据类型、加密接收与授权查询；实际验收与阶段进度见状态中心。

领取语义已由 ADR-042 改为“记录状态驱动”（见上文“数据流程”）；[永久领取说明](docs/permanent-claims-usage.md)中的“先发布、每条永久只领一次”部分已过时，仅作历史参考，实际阶段与未完成项仍只见状态中心。

本次永久领取增量的验收对应与退出条件见[P5退出核对](docs/p5-exit-checklist.md)；测试清单和代码存在不代表实际验收通过。

P5本次必要增量已由#203完整签收，实际证据见状态中心。用户选择的下一增量见[现有数据管理体验与统计计划](docs/data-management-experience-plan.md)，具体授权与实际结果以状态中心最新记录为准。

UX-01列表体验已由#207签收，ADR-024统计增量已由#220完整验收。三个`GET /api/v1/data-statistics/{records|publications|claims}`接口复用既有读取/发布管理权限，仅提供源记录总数、发布状态及自身领取终态计数；参数必须包含含时区的`created_from`和`created_to`，UTC半开窗口最多31天。统计概览在原有页面显式查询，不代表实时可领取库存。具体范围见[统计契约](docs/data-statistics-review.md)，实际验收见状态中心。

后台操作、统计口径、原文清理及未知响应核对见[团队使用指南](docs/team-data-workspace-guide.md)。

组织团队内部人工试用时，使用[人工试用方案](docs/internal-team-trial-plan.md)：先核对隔离环境、人员和合成材料，再按角色走查现有数据闭环。方案准备完成不表示已经部署或开展试用；实际执行结果仍统一见状态中心。

尚无隔离环境时，参阅[隔离试用环境搭建方案](docs/internal-trial-environment-plan.md)与ADR-030。TRIAL-02A配置与隔离CI已完整签收，实现在[试用配置目录](deploy/trial/README.md)，实际证据见状态中心；TRIAL-02B实际搭建仍须具体环境及独立授权，不直接把本地HTTP Compose或CI短时栈当团队试用入口。

镜像交付沿用用户指定的GitLab离线附件方式，无需Container Registry。[ADR-032离线方案](docs/image-delivery-plan.md)及[原镜像包说明](docs/image-delivery-usage.md)记录历史交付；当前三镜像自动布局使用本文顶部步骤，准确可下载版本及实际证据见[状态中心](PROJECT_STATUS.md)。交付不自动部署服务器。

[ADR-033自包含部署方案](docs/self-contained-deployment-plan.md)的四镜像/显式初始化及停写恢复演练已完整签收，[旧部署入口](deploy/bundle/README.md)保留历史。新交付按ADR-036改为三镜像、自动首次初始化及本文顶部的Dockge操作；旧恢复演练不代表后台全量备份恢复已经实现。真实秘密与数据保持独立持久化，不自动搭建实际主机。

程序接入从[程序数据闭环接入指南](docs/program-data-integration.md)开始：涵盖Token范围、提交/领取编号、未知结果核对和独立原文读取。该指南只说明现有契约，不提供SDK或自动重试实现。

机器接入统一入口见[接入索引与离线契约](docs/machine-api-integration.md)，详细边界见[已批准ADR-028完整方案](docs/open-api-review.md)。沿用现有API Token和精确scope；本次离线契约与行为绑定已按A→B完整签收，在线文档保持关闭，实际证据及未覆盖的真实调用方/生产范围见状态中心。

开始协作先读 [AGENTS.md](AGENTS.md) 和 [PROJECT_STATUS.md](PROJECT_STATUS.md)，阶段计划见 [PROJECT_ROADMAP.md](PROJECT_ROADMAP.md)，架构依据见 [DECISIONS.md](DECISIONS.md)。本文件只说明工程使用方式，不重复维护状态。

## 工程结构

- `backend/`：Python src 布局，FastAPI 应用工厂、配置校验、资源生命周期、应用事务端口与 SQLAlchemy 实现、协议错误处理和测试。
- `frontend/`：React + TypeScript + Vite + TailwindCSS，包含身份、用户/Token管理及数据类型、接收、查询和显式原文页面。操作说明见[数据功能指南](docs/data-platform-usage.md)。
- `deploy/`：容器构建、Dockge自动部署源模板及运维说明；旧手动布局、本地/试用与CI代理配置分别保留，不与新产品交付混用。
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

Alembic已包含`0001_identity`、`0002_data_foundation`、`0003_claim_foundation`、`0004_device_foundation`、`0005_device_presence`、`0006_device_tasks`、`0007_token_vault`及`0008_record_status_and_access`迁移链，覆盖身份、数据/密钥、发布/领取（旧）、设备基础台账、最近心跳、任务事实、Token 加密副本及记录状态/模型规则/访问密钥结构；`migrations/env.py`已接入metadata。可以离线查看仓库历史：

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
