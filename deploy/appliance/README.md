# Dockge 自动部署与运维

本文说明已完整验收的ADR-039自动设置码流程（AUTO-03/#587，layout dockge-auto-v3）。原ADR-037/AUTO-02A/#582→B/#583已完整签收，但v2包仍需手填设置码，不能当新版；准确下载与结果见[状态中心](../../PROJECT_STATUS.md)。ADR-036旧format1签收保留，不能用旧附件部署新模式。部署步骤见[根README](../../README.md)，唯一源模板是[Dockge Compose](../dockge/compose.yaml)，制品中的同源YAML已填精确镜像tag。旧四镜像运维保留为[历史说明](../dockge/README.md)，不要混用。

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

## 首次配置

- 端口映射：默认`127.0.0.1:8080:8000`，供同机代理连接；直接访问`http://服务器IP:8080`可改为`8080:8000`，宿主端口可按需选择。数据库和Redis不发布端口。
- 首次设置码：不填YAML。程序首次启动自动生成64字符码，在Dockge的prepare日志中查找`API_INITIAL_SETUP_CODE=`，将等号后的值填入首次管理员页面；它不是日常登录密码。
- API_FEATURES：模板显式启用data/claims/devices/presence/tasks；首次部署可按依赖删减。claims需要data，presence/tasks需要devices；程序全局默认false不变。

新部署不填写API_SETUP_CODE、公开域名、协议或可信代理IP。码在私有`data/control/setup-code.json`暂存，目录0700/文件0400，仅初始化期间保存；bootstrap和普通配置只保留摘要/绑定，不将码打入镜像。只允许本安装管理员查看prepare日志，不转发至公开日志平台。历史日志无法由程序撤回，但管理员创建确认后其中的码永久失效。

设置码成功消费后不再接受建号，临时文件会清理；再次输入不能重置账号。待初始化时重新运行prepare可显示同一码，普通app重启不显示；CREATING_ADMIN或结果未知时先核对数据库状态，不重新生成。后续同版本重建沿用相同功能组合和原data目录。更改访问地址不重新生成材料，但浏览器会话按源隔离，换源需重新登录；功能组合和版本变更另行处理。

## 外部代理与端口

程序提供一个HTTP内部端口8000，没有产品Nginx。可直接HTTP访问，也可使用外部代理提供HTTPS。代理只需保留浏览器原Host（包括非标准端口），应用按请求Host核对Origin；不学习或保存首次域名，不依赖Forwarded、X-Forwarded-For、X-Real-IP、X-Forwarded-Host或X-Forwarded-Proto作为身份依据。

同机代理使用127.0.0.1:8080。容器代理可将app的edge网络接入已有外部代理网络并使用独立别名`api-app:8000`（其他栈名使用`栈名-app`）；PG/Redis保持只在内部data网络。无需将整个data或Docker socket挂给app。项目不安装或管理代理、域名或证书。

外部Nginx的HTTP或HTTPS server中均可使用以下片段，上游按实际网络选择：

```nginx
location / {
    proxy_pass http://127.0.0.1:8080;
    proxy_set_header Host $http_host;
    proxy_connect_timeout 5s;
    proxy_read_timeout 30s;
    proxy_send_timeout 30s;
    client_max_body_size 2m;
}
```

浏览器应从同一个入口访问整个站点，不拆分API与页面域名。应用保留同源/CSRF、请求大小和超时限制、API no-store及未知API/在线文档404。限流按真实socket连接对端计数，代理后多用户共用该来源IP额度，可能更早收到429；伪造转发头不能改变分桶，不将对端地址当作真实终端IP。需要按真实终端IP限流时，只能使用显式公开地址路径（API_PUBLIC_ORIGIN + API_TRUSTED_PROXIES，旧format1）：此时入口只在直连对端属于可信代理时才从X-Forwarded-For右侧取第一个非代理地址，request_host模式按设计不信任任何转发头（ADR-049）。静态目录只提供编译产物，不公开data目录；`/healthz`不返回配置或秘密。

## HTTP与HTTPS登录

HTTPS保留原Secure/HttpOnly Cookie及Web Locks协调，不把刷新秘密返回页面；缺少所需能力时不会降级为HTTP方式。

HTTP通过单条受限IndexedDB记录保存刷新/CSRF凭据及必要协调元数据，密码、访问JWT、预登录秘密和业务原文不持久保存。正常刷新、同源新标签和复制标签恢复同一服务器会话；多个页面串行消费最新刷新凭据。BroadcastChannel只传无秘密通知，不支持通知时仍以数据库事务和回读协调。没有无限期“记住登录”，原24小时空闲和7天绝对期限保持。

同一浏览器配置/存储分区、同一HTTP源共用一个账号，退出或切换影响全部同源标签；不同协议、主机或端口不共用浏览器凭据。HTTP明文可能被截获，页面脚本可读取持久恢复凭据，不能提供与HTTPS/HttpOnly相同的保护；页面会提示，建议正式访问使用HTTPS。

恢复过程中页面关闭、响应丢失或未能确认新凭据保存时，不抢占/重发可能已消费的旧凭据。其他页最多等待10秒后要求重新登录，明确密码登录再按协议等待后建立新代次。过期、撤销、存储被禁用/驱逐/损坏也可能要求重登，不能保证异常情况下永不掉线。正常退出先清共享状态，再调用服务器撤销；未知结果会明确提示，不能把本地清理当作服务器撤销证明。存储清理失败只确认本页退出，不虚称全部标签已退出。

## 新旧布局兼容

本模板的自动设置码仅用于全新request_host/format2实例（新增generated_v1内部标记）。旧format1或无自动标记的format2实例沿用原设置码；旧format1的域名/可信代理绑定和严格HTTPS规则不自动转换。显式变量的旧路径继续只保存摘要，不输出码；不能删除config/control、换密钥或套新模板强行升级。新format2也不能直接交给旧镜像运行。已有实例策略转换和版本升级另行审查；故障时保留全部目录和密钥，关闭入口并向前修复，不清库或改777。

## 浏览器首次设置与中断恢复

初始化任务成功后，HTTP或HTTPS入口页面显示首次设置，填写设置码、管理员账号、显示名和密码，无默认账号密码。密码沿用现有策略：15–128字符、不能包含账号或api、避开常见弱口令。成功后进入原登录页，不自动创建登录会话。

若提交结果未知，页面清空秘密并阻止再提交，先点击“核对初始化状态”。服务会核对数据库单例及完成的事务，而不是再次创建管理员。并发设置只允许一个执行者；错误码有限流，Redis故障不会绕过检查。切换后台标签页或离开页面清除输入秘密，不保存到浏览器持久存储或Query缓存。

若首次初始化被中断，在Dockge重新部署会按持久阶段核对并补齐可证明安全的步骤；失败时查看prepare/initialize/app中哪个服务未完成。安全诊断仅显示固定源文件/行号，不打印口令或SQL参数。不要删PG/Redis/config来解决未知结果。业务数据正确性、永久领取和任务人工核对规则保持不变。

| 看到的情况 | 应如何核对 |
| --- | --- |
| prepare或initialize退出码非0 | 保留原data，在对应任务日志核对失败阶段；不手动建表、不重新生成密钥 |
| 应用未启动，外部代理返回502 | 先看准备/初始化是否成功，以及PG/Redis健康状态，再检查代理上游；不将502当成管理员密码错误 |
| 页面来源被拒绝 | 检查代理是否保留浏览器原Host及端口、页面与API是否同源；不要添加公开地址或代理IP变量绕过 |
| HTTP正常刷新后要求重登 | 核对浏览器存储是否可用、原会话是否过期/撤销或发生未知消费；不要手工修改恢复记录或重放旧Token |
| 同目录重建仍进入登录页 | 已有管理员与材料被保留，属于正常结果；设置码不用于日常登录或重置管理员 |
| backups或restore/incoming没有页面功能 | 本批仅准备目录，后台全量备份与恢复仍在独立设计阶段 |

本目录使用的独立控制代码未新增Python/npm依赖；正式主机尚未操作。全量备份/恢复另见[设计审查](../../docs/full-backup-restore-review.md)，不能用本批创建的空目录冒充可恢复备份。
