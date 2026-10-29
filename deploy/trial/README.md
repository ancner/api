# 隔离人工试用配置

依据已批准的[ADR-030方案](../../docs/internal-trial-environment-plan.md)实现TRIAL-02A，配置与隔离CI已完整签收。此目录提供配置与运维步骤，不是生产部署包；实际证据唯一见[项目状态](../../PROJECT_STATUS.md)。TRIAL-02B具体主机操作仍需独立授权，以下步骤当前不会自动执行。

## 范围与前置

- 仅供独立获准Linux/Docker/Compose位置使用；不改造Windows，不在公用Runner宿主常驻，不接管生产数据库。
- 核对固定提交及镜像ID/摘要，应用镜像按现有Dockerfile构建；没有自动拉取latest、推镜像或远程部署步骤。固定PG17.11/Redis7.4.7沿已验收基线，不表示无需后续安全审查。
- 首批只开数据与永久领取；设备/心跳/任务及不安全Cookie被配置强制关闭。模板仍默认关闭数据功能，不能以单纯up跳过迁移/绑定。
- 环境负责人先提供独立项目名、私网绑定地址、团队能访问的HTTPS名称/端口、受信任证书、获准操作窗口和受控秘密注入方式。没有这些前置就停止，不猜地址、不安装工具或修改防火墙。
- frontend只连接edge网络，PG/Redis只连接internal数据网络；backend/显式ops连接两者。仅frontend发布一个HTTPS端口，PG/Redis/backend不发布宿主端口。资源限制只是有界小样本起点，不是生产容量建议。

## 配置准备（仅在实际环境操作已授权后）

从项目根目录使用本文件所述路径。把本目录.env.example复制到仓库外的受限文件，以受控方式填入；不要提交、打印或上传填充文件。后续命令中的`$TRIAL_ENV_FILE`表示操作者已经设置好的绝对路径，不是凭据或内容本身；不要使用命令行参数传密码，不开启shell追踪。

1. `TRIAL_PROJECT_NAME`必须独立且符合Compose项目名规则。`TRIAL_BACKEND_IMAGE`、`TRIAL_FRONTEND_IMAGE`使用验收版本及已核对镜像；记录其ID/摘要，不使用默认tag。
2. `TRIAL_BIND_ADDRESS`明确填获准私网地址（CI仅用loopback），不接受0.0.0.0或公网地址。`TRIAL_HOSTNAME`为证书中的单一名称；`API_AUTH_ALLOWED_ORIGINS`只含精确HTTPS Origin，端口与TRIAL_HTTPS_PORT一致。名称解析、路由与浏览器信任由环境负责人核对，不关闭TLS验证。
3. `TRIAL_CONFIG_DIR`是仓库外绝对目录。其下postgres/password为独立PG密码；redis/redis.conf与users.acl为独立Redis设置；tls/server.crt、server.key和site.conf为试用证书/私钥及`server_name 实际试用名称;`。TLS私钥只允许容器UID101读取，Redis ACL与PG密码只给所需服务用户；目录可遍历权限与文件读取权限分别核对，不使用777。Redis /data卷需事先由受控操作准备为UID999可写；PG数据卷遵循固定镜像专用用户初始化行为。
4. Redis配置须包含`dir /data`、`aclfile /run/trial/users.acl`、`appendonly yes`、`appendfsync everysec`、`maxmemory 64mb`、`maxmemory-policy noeviction`；禁用快照save。ACL只给该环境独立凭据，不能把密码写在启动参数或健康检查。backend的API_REDIS_URL使用对应认证URL；PG连接必须指向本项目postgres/trial，用户名trial、密码与密码文件对应，不填外部服务地址。
5. JWT签名材料/公钥映射/kid/issuer/audience、独立CSRF键、数据加密/去重键及活动ID按已有格式由环境负责人提供。不要复用CI/生产材料；保留历史键及受控恢复副本。PEM/JSON按Compose env文件语法编码（双引号中的换行用`\n`），通过预检/实际启动核对，不打印完整展开结果。

Docker管理员可查看容器环境；环境变量不隔离宿主管理员。PG/Redis/代理原始日志关闭，backend沿既有结构化安全日志与轮换；不要为了定位问题打开原始请求/SQL/环境全量输出。

## 预检与显式启动顺序

逐步执行并核对结果，禁止合并为无人确认的安装/部署脚本。下面仅说明已经获得TRIAL-02B环境授权后的操作；TRIAL-02A不会运行这些命令到实际主机。

```sh
docker compose --env-file "$TRIAL_ENV_FILE" -f deploy/trial/compose.yaml --profile ops config --quiet
```

还应将`config --format json`通过管道交给`ci/test_trial_config.py --validate`，只输出固定通过/失败，不能直接输出到屏幕或持久文件。若宿主没有Python，可用已验收backend镜像、network none、log-driver none、只读挂载该检查脚本并从标准输入接收JSON；不安装宿主依赖。检查器验证独立服务地址、私网入口/Origin、默认安全开关、暴露端口和网络；它不检查证书真实可用或取代环境负责人授权。

首次先保持数据/领取false，准备独立持久卷/受限文件，核对目标是空的试用数据库：

```sh
docker compose --env-file "$TRIAL_ENV_FILE" -f deploy/trial/compose.yaml up -d --wait postgres redis
docker compose --env-file "$TRIAL_ENV_FILE" -f deploy/trial/compose.yaml run --rm --no-deps ops python -m alembic upgrade head
docker compose --env-file "$TRIAL_ENV_FILE" -f deploy/trial/compose.yaml run --rm --no-deps ops python -m api_platform.bootstrap.register_data_keys
```

Redis启动本身不证明已认证就绪，PG的pg_isready也不是凭据验证。环境负责人须用受控backend会话实际执行有界SQL SELECT1/认证Redis PING且只报告固定结果；错误不得回显连接串或堆栈。CI已包含这类真实探测，不能把其结果冒充当前主机就绪。

确认迁移/绑定/服务核验后，在受控文件显式设置API_DATA_ENABLED、API_DATA_CLAIMS_ENABLED为true，再单独启动应用：

```sh
docker compose --env-file "$TRIAL_ENV_FILE" -f deploy/trial/compose.yaml up -d --wait backend frontend
```

backend健康检查仅为进程响应，frontend检查仅为Nginx配置/证书可读；二者都不证明真实HTTPS/依赖或数据闭环可用。浏览器须实际验证证书、入口、Cookie/同源与授权页面；错误Host应拒绝，不存在HTTP备用入口。

首次管理员仅在已确认空库、已获准初始化时由交互终端执行：

```sh
docker compose --env-file "$TRIAL_ENV_FILE" -f deploy/trial/compose.yaml run --rm --no-deps ops python -m api_platform.bootstrap.initialize_admin
```

密码隐藏输入；初始化不自动迁移，已有用户/初始化标记拒绝。响应未知先核对事实，不删用户/标记后重试；没有默认密码或匿名初始化页面。随后按[人工方案](../../docs/internal-team-trial-plan.md)准备角色、合成材料和受控交付，凭据不发聊天或工单。

## 真实客户端地址（可选）

后端默认只看到反向代理的地址，公开访问限流、开放字段规则里的 IP 依据和登录/刷新限流会把所有访客当作同一个人。需要按真实访客区分时，在 `.env` 里把 `API_TRUSTED_PROXIES` 设为**只包含前面那层代理**的地址或网段（例如 Docker 默认私有网段 `172.16.0.0/12`，更精确更好），后端才会采信 `X-Forwarded-For`（从右向左取第一个不在名单内的地址）。留空表示不信任任何代理；`0.0.0.0/0`、`::/0` 会被拒绝启动。多层代理需让每层都**追加**而不是覆盖该头。

## 保留式停止与恢复

```sh
docker compose --env-file "$TRIAL_ENV_FILE" -f deploy/trial/compose.yaml stop --timeout 30
```

停止不删除卷/密钥，不恢复已领取数据、不清表、不downgrade。禁止对团队试用执行`down --volumes`或全局prune。结束时由获准操作者清点会话/Token，退出不等同撤销机器凭据；不得停用最后可用超级管理员。

恢复前核对相同项目、卷、版本、历史密钥及绑定，再启动并实际检查原编号/终态与解密；不重新初始化。Redis AOF everysec与CI重启检查都不是不丢状态或备份/灾备承诺，故障后按现有认证/限流规则核对，不能跳过验证继续调用。

恢复顺序应先启动并认证核实PG/Redis，再分别启动backend/frontend；需要重建容器时使用保留既有命名卷的force-recreate，不附加删除卷选项。CI通过停止后重建容器验证原卷，且在应用启动前先只读核对原SQL/Redis证据；不把重新写入测试状态伪装成恢复成功。

## CI与已知覆盖边界

新增trial_acceptance复用原rootless DinD/TLS与固定镜像边界，原八项任务保持。只在该任务内合成秘密、head迁移、受控初始化、HTTPS数据/拒重/发布/领取、保留式重启/解密及清理，最后故意失败验证相同清理trap；不对实际主机部署或生成团队凭据。

远程DinD看不到job文件系统的bind源，因此CI只将配置/证书bind源替换为该任务私有卷，复制相同Nginx文件并保留镜像、环境、网络和服务命令；ops额外挂载仅CI恢复记录。原bind配置先经过Compose与安全检查。CI不会证明未来主机的实际bind路径、UID、证书信任、网络或备份可用，这些仍须TRIAL-02B核对。CI私有展开JSON含合成秘密，只存任务.cache受限文件并在成功/失败后删除，不作为artifact/日志。
