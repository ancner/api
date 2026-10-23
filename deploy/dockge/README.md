# 历史四镜像 Dockge 运维约定

本文件仅对应[manual-compose.yaml](manual-compose.yaml)和[历史手动步骤](manual-deployment.md)。新部署使用[根README](../../README.md)与[自动运维](../appliance/README.md)，不能混用两种布局。以下为已签收旧版 `production` 配置，复用已交付应用、离线镜像和现有显式迁移/密钥绑定/隐藏密码管理员流程，不启动测试夹具或合成账号。

## 路径与权限

```text
/A/stacks/api/
  compose.yaml
  .env                      # 同一包的精确镜像版本、域名、绑定地址、端口与首次功能选择
  dockge/prepare.py
  dockge/run.py
  release/                  # 完整离线包解压目录；保留原 SHA256SUMS
/A/stack/api/data/           # root:root 700，注意这里是 stack，不是 stacks
  postgresql/               # 999:999 700，PG17实际数据
  redis/                    # 999:999 700，完整AOF目录
  tls/                      # 101:101 700，证书链、私钥、准确server_name
  config/                   # root:root 700
    app/                    # 10001:10001 700，environment.json、可选ca.crt
    migration/              # 10001:10001 700，database_url；仅ops挂载
    postgres/               # 999:999 700，管理password
      init/                 # 999:999 700，首次空库角色初始化SQL
    redis/                  # 999:999 700，redis.conf、users.acl、password
    nginx/                  # 101:101 700，公开nginx配置与mime.types
```

秘密文件为各自服务 UID 所有且 `400`，只读挂载；不要对整个 data 目录做递归 `chmod 777` 或统一 `chown`。实际 Docker 管理员仍可读取秘密，Dockge 本身已有宿主 socket 权限，应只交给可信管理员。API 服务没有 socket 挂载、特权模式或宿主网络。

`API_DATA_DIR` 默认固定为用户指定的 `/A/stack/api/data`；若另行改目录，必须在停写维护窗口同步迁移全部数据、秘密、证书并核对挂载，且准备命令中的宿主挂载源也要一致。不能只改变量后以空目录启动。Docker 守护进程解析这些绝对 bind 路径；`.env` 在 Dockge 可见的栈目录，秘密在应用容器内读取，所以当前 Dockge 的 `/A/stacks:/A/stacks` 映射可以保持。[Dockge 官方路径说明](https://github.com/louislam/dockge#how-to-install)、[Compose bind 配置](https://docs.docker.com/reference/compose-file/services/#volumes)。

## 版本与启动

镜像来自同一已验收包的 `release.env`，全部 `pull_policy: never`，不使用 `latest`、仓库现场构建或依赖 Docker Hub 在线下载。当前支持 Linux/amd64。`prepare.py` 会核对 `.env` 四镜像引用与包内版本一致；操作者须先核对包 SHA，不能把校验值当来源签名。

此配置不调用离线包 `apictl` 管理同一项目：后者有不同的配置元数据、命名卷和路径绑定规则。禁止交叉初始化或把旧 `apictl` 的 state 直接粘贴到这里。已有部署迁入本布局属于维护迁移，不能运行新安装的 `prepare.py` 生成替代密钥。

全新部署按已批准的[ADR-035](../../docs/dockge-db-roles-plan.md)分离账户，三个口令独立生成，文件均为受限UID所有、`400`，不写入公开`.env`：

| 账户 | 权限与使用范围 | 秘密挂载 |
| --- | --- | --- |
| api_bootstrap | 集群初始化管理；不用于普通应用或迁移 | 仅PostgreSQL容器 |
| api_migrator | 普通角色，拥有应用库/schema/迁移对象，执行既有Alembic迁移 | 仅显式ops；只有固定migrate动作切换此连接 |
| bundle | 普通应用角色，仅CONNECT、schema USAGE、表SELECT/INSERT/UPDATE/DELETE及序列USAGE/SELECT；无建表、TRUNCATE、角色管理或转授权 | backend、只读verify与业务初始化ops |

初始SQL仅由官方PG镜像在空数据目录执行；普通Dockge启动不执行账户修复或迁移。已有库/旧bundle布局不在本方案转换范围，禁止删除目录、重新生成秘密或自动切回超管。真实权限测试与完整CI事实见状态中心，不等于实际主机的访问、备份、监控和容量门槛已验收。

默认资源上限沿用已验证的有限资源基线：PG/后端各512MiB与1CPU，Redis/前端各128MiB与0.5CPU；Redis maxmemory64MiB、AOF everysec、noeviction。运维和只读核对容器运行时还占用资源。这些是防无界占用的配置，不是千设备容量结论；实际主机余量、磁盘持久性、并发和连接数仍需上线前核实。

日常启动不会迁移、重绑密钥、建管理员或回收永久归属。数据库和 Redis 认证由 `verify` 实际检查，`pg_isready` 明确检查TCP `127.0.0.1`，避免把官方入口仅本地套接字的临时初始化服务当作完成；它仍只用于依赖等待。前端 `nginx -t` 只验证配置，真实 HTTPS 与认证要用 `ops https` 及浏览器核对。Docker 重启策略并非故障自动修复，依赖故障时仍按现有拒绝策略处理。

## 日志与操作边界

后端及运维容器保留现有结构化日志，json-file每份10MiB、最多3份。PG/Redis/Nginx原生日志保持已有受限边界，防止SQL、完整URL或秘密进入Dockge日志；不是已提供完整生产日志采集与告警。需要变更原生日志策略时先审查脱敏、访问权和保留期。

查看 `docker compose logs --tail 100 backend verify`；不要把 `config/app/environment.json`、Redis ACL、私钥或数据库备份上传聊天、Issue、Git或流水线附件。调整功能不是只改公开 `.env`：需要保留全部原键，校验依赖和注册绑定后受控修改实际秘密配置；当前准备工具仅支持全新部署，不提供自动重配或升级。

## 停写备份、恢复与更新

1. 记录准确包版本/SHA、镜像ID、原管理员、领取请求/回执和待核对任务编号，不记录秘密内容。停止前后端写入；按原规则保留未知任务与永久分配。
2. 使用当前 `compose.yaml` 和原配置，只启动PG，核对其他写事务为0。以管理账户 `api_bootstrap` 的受控连接执行 `pg_dump -Fc --no-owner --no-privileges`；密码只在PG容器内从 `/run/bundle/password` 读取，不放在命令参数/日志。按需保留无口令角色元数据和 `ops snapshot` 的全表摘要。
3. 完全停止Redis后备份**整个** `data/redis`，不能只拿某个AOF文件；同时受控备份 `data/config`、`data/tls`、公开 `.env` 与精确部署工具。备份包含可恢复秘密，应限制管理员访问并异地保存；运行中的PG目录不能直接复制作为一致性备份。
4. 只能向明确空目标、同一应用/PG/Redis版本恢复。保留所有历史密钥和同一HTTPS Origin，受控恢复角色、对象归属与授权，再以迁移账户恢复无owner/privileges的PG dump及完整停止的Redis目录；保持分服务UID。恢复必须核对bundle仍非对象所有者、默认DML授权有效，不执行 `prepare.py`、`empty`、`migrate`、`bind-*` 或 `admin` 来冒充恢复。
5. 应用开放前比较全部表数量/摘要，运行只读 `ops verify`；确认源保持停止后再启动目标，验证可信HTTPS、原用户/会话撤销、原领取回执与任务投递/原文。出现不一致就停止核对，禁止双活、自动重派或删除原卷。
6. 新版本升级另评估迁移兼容、单执行者、备份与回退，导入新四镜像后精确切换 `.env` 和配套工具。Dockge“拉取/更新镜像”不是本项目的离线发布流程。回退不得丢失已提交永久事实或盲目执行数据库降级。

上述是运维门槛，不表示这套Dockge布局已经做过真实主机迁移；历史BUNDLE-01C证明的是原布局在隔离同引擎的恢复。生产RPO/RTO、备份介质、恢复演练和容量仍需实际环境验收。删除Dockge栈不会删除这些bind目录，但人工删除data会丢失数据与密钥；禁止把清目录当重装步骤。
