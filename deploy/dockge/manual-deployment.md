# 历史四镜像手动部署说明

仅保留DOCKGE-02旧布局；新部署使用[自动部署入口](../../README.md)。不要将本说明的.env/显式迁移套入三镜像包。

# API

## Dockge 正式部署

正式配置为 [deploy/dockge/manual-compose.yaml](../../deploy/dockge/manual-compose.yaml)，使用 `production` 环境、已构建的四镜像离线包、HTTPS 和独立持久化目录。目标主机为已有 Docker Engine / Compose v2 的 Linux/amd64；本节提供上线操作方式，不表示已经在你的主机执行或通过生产容量验收。

全新部署采用三类数据库账户：`api_bootstrap` 仅负责 PostgreSQL 集群管理，`api_migrator` 仅供显式迁移，日常应用使用受限 `bundle` 账户。账户分离已按批准的 [ADR-035](../../docs/dockge-db-roles-plan.md)实现并通过隔离验收，真实权限与完整回归结果见[状态中心](../../PROJECT_STATUS.md)；实际主机的上线验收仍需完成。

按你提供的路径配置，**栈目录是 `/A/stacks/api`，数据目录是 `/A/stack/api/data`**，`stacks` 与 `stack` 的区别是有意保留的。PostgreSQL、Redis、密钥和证书均在后者；不是 Docker 默认匿名卷。Dockge 继续使用你现有的配置，不需要给 API 容器挂载 Docker socket，也不用增加 Dockge 对秘密目录的挂载。

### 1. 放置部署文件和离线镜像

以下复制命令在已下载的本项目仓库根目录执行，仅适用于全新部署。旧库迁移先读[备份与更新说明](../../deploy/dockge/README.md)，不要重新生成密钥。

```sh
set -eu
test ! -e /A/stacks/api/compose.yaml
install -d -m 755 /A/stacks/api/dockge /A/stacks/api/release
install -d -m 700 /A/stack/api/data /A/stack/api/data/tls
cp deploy/dockge/manual-compose.yaml /A/stacks/api/compose.yaml
cp deploy/dockge/prepare.py deploy/dockge/run.py /A/stacks/api/dockge/
chmod 644 /A/stacks/api/dockge/*.py
```

从[项目状态中心](../../PROJECT_STATUS.md)选择已验收的 `image_build` 附件，下载并核对附件中的外层 `SHA256SUMS`；将其中 `api-bundle-…-linux-amd64.tar.gz` 解压到 `/A/stacks/api/release`。目录内应直接有 `images.tar`、`release.env`、`release.json`、`runtime.py`、`control.py`、`nginx.conf`、`mime.types`，不能多嵌套一级目录。外层部署包不是 `docker load` 的输入，实际导入的是解压后的 `images.tar`：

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

真实数据库口令、Redis ACL、JWT/CSRF 和数据/任务密钥写入 `/A/stack/api/data/config`，不会写进镜像、公开 `.env` 或终端。准备中断时保留现场，不能删除配置后盲目重试；[详细目录及恢复限制](../../deploy/dockge/README.md)适用于本配置。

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

日常使用 Dockge 启停即可；**不要点击自动拉取镜像来更新这个离线栈**。更新需要新验收包、停写备份、镜像导入、兼容迁移审查及显式版本切换。请阅读[运维、日志、备份与恢复](../../deploy/dockge/README.md)。
