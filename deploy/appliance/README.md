# Dockge 自动部署与运维（AUTO-01A→B已完整交付）

这是ADR-036的新自动布局。AUTO-01A/#567→B/#571全部验收通过，三镜像直载/同源YAML及冷导入/重建已交付；准确下载与结果见[状态中心](../../PROJECT_STATUS.md)。部署步骤见[根README](../../README.md)，唯一源模板是[Dockge Compose](../dockge/compose.yaml)，制品中的同源YAML已填精确镜像tag。旧四镜像运维保留为[历史说明](../dockge/README.md)，不要混用。

## 启动后由程序完成什么

prepare使用应用镜像短时准备目录、UID/权限、私有口令与历史密钥，然后退出。PostgreSQL17.11/Redis7.4.7就绪后，initialize以独立迁移账户运行首次Alembic迁移，再用普通账户绑定密钥；以后的同版本重建只核对。最后app以UID10001提供同源React/FastAPI，一个内部HTTP端口；产品不运行Nginx。

在Dockge中，prepare和initialize成功后显示`Exited (0)`属于正常状态；app、postgres和redis才需要持续运行并通过健康检查。不需要反复启动两个已成功退出的准备任务，也不要求五个服务都保持Running。

数据根是栈目录下的`./data`。例如Dockge的DOCKGE_STACKS_DIR为`/A/stacks`、栈名api，则为`/A/stacks/api/data`；由Dockge/Docker建立根，程序建立全部子目录。不会自动读取或搬迁历史`/A/stack/api/data`。不得把旧PGDATA直接放进新布局或删除config/control后尝试重装。

持久数据就在栈目录内，迁移或清理前不要删除整个`/A/stacks/api`。停止或重建容器应保留这份目录；镜像包与当前数据不是同一份备份。GitLab整个任务附件为ZIP，先解开后加载其中的`api-images-…tar.gz`；外层ZIP不能交给`docker load`。长期保管时保存同一成功任务的全部五个文件。

| 路径 | 用途 |
| --- | --- |
| data/config | 本机三类PG账户、Redis口令、JWT/CSRF及业务历史密钥；不进入通用镜像 |
| data/control | 安装身份、设置码摘要、初始化阶段和文件锁 |
| data/postgresql、data/redis | 持久数据库与缓存/AOF |
| data/files | 程序管理的持久文件 |
| data/backups、data/restore/incoming、data/restore/work | 为后续备份恢复准备；当前没有后台备份/恢复功能 |

根/私有目录700、秘密文件400，按服务UID分离。普通app只挂载应用配置/control/files，不挂管理或迁移口令，不挂整个data或Docker socket。初始化材料一旦落盘，不因响应丢失或重新部署换密钥。已有库版本、历史密钥、控制标记或权限不符会拒绝启动；保留原目录，不要用清目录或放宽到777处理。

## 首次填写的公开参数

- API_PUBLIC_ORIGIN：实际公开HTTPS地址，必须与浏览器一致，无末尾斜线，例如`https://api.example.com`；非标准端口要明确包括端口。
- API_TRUSTED_PROXIES：真正连接app的代理IP或受控专用代理网段，逗号分隔，禁止`0.0.0.0/0`；不要把所有不受信任容器所在网段当可信代理。
- API_SETUP_CODE：密码管理器生成的独立随机设置码，至少32字符，拒绝模板/弱值；不用管理员密码，不发送到聊天或放进URL。
- API_FEATURES：完整模板显式启用data/claims/devices/presence/tasks；首部署可按依赖删减。claims需要data，presence/tasks需要devices；全局程序默认false不变。

建议设置码只使用随机英文字母、数字、`-`和`_`，避免Compose/YAML特殊字符解释；不能把示例占位文字当真实设置码。

首批仅支持全新实例及原公开参数/功能组合的同版本重建，不能通过修改参数让已有实例重新初始化。设置码成功消费后不再接受建号，可以从prepare环境中移除该码；修改或重新填写码不会重置账号。域名、代理范围和功能组合的后续受控变更，以及旧实例迁移，要按相应方案处理，不能重新生成材料覆盖。

## 外部HTTPS代理

同机代理可使用YAML发布的127.0.0.1:8080。若代理在其他容器中，应在YAML将app的edge改为已有外部代理网络，并使用独立别名`api-app:8000`（其他栈名对应`栈名-app`）；PG/Redis始终只在内部data网络。只编辑YAML即可选择这些网络/端口，项目不会安装或管理用户的代理/域名/证书。没有TLS时管理Cookie/Web Locks不构成可用登录环境。

外部Nginx已有HTTPS server内的代理位置可参考下列片段；上游地址按实际网络选择。可信代理配置必须匹配实际来源，不是浏览器IP。宿主代理通过Docker发布端口进入时，应用看到的来源可能是桥接网关而非127.0.0.1，不能直接沿用回环CIDR；容器代理应使用仅受信任代理所在的受控网络范围。不得为省事信任所有来源。

```nginx
location / {
    proxy_pass http://127.0.0.1:8080;
    proxy_set_header Host $http_host;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_connect_timeout 5s;
    proxy_read_timeout 30s;
    proxy_send_timeout 30s;
    client_max_body_size 2m;
}
```

应用独立检查代理/Host/Origin、16KiB/64KiB/常规1MiB限制、API no-store及未知API/在线文档404；外部代理不能用任意客户端传入的转发头冒充HTTPS。静态目录只有编译产物，不提供data目录的通用文件访问。`/healthz`只返回依赖是否就绪，不返回配置或秘密。

## 浏览器首次设置与中断恢复

初始化任务成功后，公开HTTPS页面显示首次设置，填写设置码、管理员账号、显示名和密码，无默认账号密码。密码沿用现有策略：15–128字符、不能包含账号或api、避开常见弱口令。成功后进入原登录页，不自动创建登录会话。

若提交结果未知，页面清空秘密并阻止再提交，先点击“核对初始化状态”。服务会核对数据库单例及完成的事务，而不是再次创建管理员。并发设置只允许一个执行者；错误码有限流，Redis故障不会绕过检查。切换后台标签页或离开页面清除输入秘密，不保存到浏览器持久存储或Query缓存。

若首次初始化被中断，在Dockge重新部署会按持久阶段核对并补齐可证明安全的步骤；失败时查看prepare/initialize/app中哪个服务未完成。安全诊断仅显示固定源文件/行号，不打印口令或SQL参数。不要删PG/Redis/config来解决未知结果。业务数据正确性、永久领取和任务人工核对规则保持不变。

| 看到的情况 | 应如何核对 |
| --- | --- |
| prepare或initialize退出码非0 | 保留原data，在对应任务日志核对失败阶段；不手动建表、不重新生成密钥 |
| 应用未启动，外部代理返回502 | 先看准备/初始化是否成功，以及PG/Redis健康状态，再检查代理上游；不将502当成管理员密码错误 |
| HTTPS入口被拒绝 | 检查公开地址、真实代理来源与转发头；标准443地址填写`https://域名`，不额外写`:443`或末尾斜线 |
| 同目录重建仍进入登录页 | 已有管理员与材料被保留，属于正常结果；设置码不用于日常登录或重置管理员 |
| backups或restore/incoming没有页面功能 | 本批仅准备目录，后台全量备份与恢复仍在独立设计阶段 |

本目录使用的独立控制代码未新增Python/npm依赖；正式主机尚未操作。全量备份/恢复另见[设计审查](../../docs/full-backup-restore-review.md)，不能用本批创建的空目录冒充可恢复备份。
