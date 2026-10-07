# P3-02 身份模型与认证契约审查方案

日期：2026-10-07。状态：**已确认，分批实施中**。本方案落实已批准的 [ADR-014](../DECISIONS.md)，新增选择由 ADR-016 管理。实际进度只记入 [PROJECT_STATUS.md](../PROJECT_STATUS.md)，本文件不是第二个状态中心。

## 1. 范围与实施边界

覆盖内部单租户的用户、四个预置角色、动作权限、后台会话、刷新轮换、API Token、最小安全审计及受控初始化。保留既有分层单体、异步 SQLAlchemy/asyncpg、应用层工作单元和 Redis 辅助限流。

本方案经用户在具体批准请求后回复“继续项目的开发与推进”确认（2026-10-07），按小批次实施 P3-03/04；实际完成与测试证据见状态中心，不以本文设计内容当作全部已实现；P3-05 浏览器依赖与端到端工具届时另列清单，不提前安装。

不实现数据池、领取、团队模块、多租户、设备生命周期、Webhook、自定义角色编辑、公开注册、邮件找回密码、MFA 或第三方秘密托管。它们不能借身份建设进入本轮范围。

## 2. 主体、标识与权限

- 主体类型为 human/machine。human 使用超级管理员、管理员或普通用户角色，machine 仅使用 API 用户角色。首版每个主体一个预置角色，角色通过角色权限关系关联动作；日后多角色须单独审查迁移，不能随意把两种身份权限合并。
- 用户名采用 3–64 位 ASCII，规范值为小写，允许字母、数字、下划线、点、短横线，首位字母或数字；输入可按明确规则去除首尾空白并小写，密码不作这类处理。用户名唯一且首版创建后不可修改，禁用后不回收用户名；展示名独立、1–100 字符，不参与鉴权。
- 实体主键采用应用标准库生成 UUIDv4，数据库 UUID 类型；关联表使用复合主键。时间使用 timestamptz/UTC。暂不引入 UUID 扩展或 UUIDv7 依赖；UUID 的不可预测性不替代权限检查。
- 四个角色代码固定为 super_admin/admin/user/api_user；角色与权限由迁移维护，无任意角色或权限写接口。角色代码与展示名称分离。
- 身份动作目录包括 profile.read、profile.password.change、session.read、session.revoke、user.read、user.create、user.status.update、user.role.update、user.password.reset、token.read、token.issue、token.revoke、audit.read。不同角色的动作及目标范围严格按 ADR-014 §9.5 检查；user.role.update 不自动允许赋予特权角色。
- API Token 的机器动作目录单独约束：P3 仅允许 profile.read，即读取自身非敏感主体及权限摘要；其他身份管理动作全部禁止机器凭据调用。P4/P5 的接收/领取等新动作审查后再加入机器目录。
- 前端权限摘要同时包含允许动作和 self/non_privileged/all 等范围，页面/菜单/按钮共享判断；后端仍从当前数据库事实检查每次请求。请求体中任何 role、owner 或 scope 均不能绕过权限上界。

## 3. 最小持久化设计

以下是已确认的设计清单；具体迁移执行与验收结果见状态中心。所有必要字段默认 NOT NULL，明确标为可空的字段除外。索引按查找、列表及清理用途列出，不重复创建主键/唯一约束已带来的索引。

| 拟议表 | 字段与类型 | 约束和查询索引 |
| --- | --- | --- |
| roles | id UUID；code varchar(32)；principal_type varchar(8) | code 唯一；类型 human/machine；(id, principal_type) 唯一供类型匹配外键使用；四个角色固定 |
| permissions | id UUID；code varchar(64)；machine_allowed boolean | code 唯一；权限代码由迁移维护，机器允许目录不能由客户端更改 |
| role_permissions | role_id UUID；permission_id UUID | 复合主键；双外键 RESTRICT；permission_id 索引用于反向查找/迁移检查 |
| users | id UUID；username varchar(64)；display_name varchar(100)；principal_type varchar(8)；role_id UUID；status varchar(8)；password_hash text 可空；must_change_password boolean；password_expires_at timestamptz 可空；auth_epoch bigint；created_at/updated_at timestamptz | username 唯一且满足规范形式；status 为 active/disabled；(role_id, principal_type) 复合外键匹配 roles；auth_epoch ≥1；human 有哈希，machine 哈希/密码期限为空且不需改密；密码期限仅用于临时密码且 must_change_password=true；(role_id,status,id) 用于管理员可用性和列表，(created_at,id) 稳定分页 |
| auth_sessions | id UUID；user_id UUID；auth_epoch bigint；csrf_nonce bytea；created_at/last_refreshed_at/idle_expires_at/absolute_expires_at timestamptz；revoked_at/reauthenticated_at timestamptz 可空；revocation_reason varchar(32) 可空 | user_id 外键 RESTRICT；auth_epoch ≥1；nonce 长度 CHECK=32；created ≤ last_refreshed ≤ idle_expires ≤ absolute_expires；撤销时间/原因成对；(user_id,created_at,id) 自身会话列表，absolute_expires_at 到期清理 |
| refresh_credentials | id UUID；session_id UUID；secret_digest bytea；created_at/expires_at timestamptz；consumed_at timestamptz 可空 | session 外键 RESTRICT；摘要唯一、长度 CHECK=32；每个 session 最多一个 consumed_at IS NULL 的记录，由部分唯一索引保证；created < expires，消费时间不早于创建；session_id 索引用于重放核验和清理 |
| api_tokens | id UUID；user_id UUID；name varchar(100)；secret_digest bytea；created_at/expires_at timestamptz；created_by UUID；revoked_at timestamptz 可空 | 用户/签发者外键 RESTRICT；摘要唯一、长度 CHECK=32；created < expires，期限最多 90 天；(user_id,created_at,id) 范围列表；expires_at 清理；默认 30 天，不允许永不过期 |
| api_token_permissions | token_id UUID；permission_id UUID | 复合主键、外键 RESTRICT；服务端核验签发范围属于当前主体权限及机器目录；permission_id 反向索引 |
| security_audit_events | id UUID；actor_id UUID 可空；actor_type varchar(16)；action varchar(64)；target_id UUID 可空；outcome varchar(16)；occurred_at timestamptz；request_id varchar(64) 可空；details JSONB | 历史 actor/target 为非敏感标识，不用级联外键删除审计；(occurred_at,id) 稳定分页/保留清理；details 为有限允许字段，禁止任意输入/凭据；CLI 初始化 actor_type=bootstrap |
| identity_guard | id smallint；bootstrapped_at timestamptz 可空 | 主键且 CHECK id=1；迁移仅建立一条无账号的锁行。控制初始化与特权成员变更，不存配置/秘密 |

关系行不得自行提交；不硬删除用户、会话或 Token 来实现撤销。角色/主体类型一致性及单个当前刷新凭据由数据库约束承担；跨行“最后一个超级管理员”依靠第 4 节受控事务，不能写成跨表 CHECK。

用户角色和状态变更须更新 updated_at。可用超级管理员须 active/human/super_admin，持有非临时密码且不需强制改密；临时密码主体不计入，避免临时密码随时间过期导致无人可用。取得 guard 后检查，不能把可用数量从正数降为零；首次初始化是唯一从零开始的正常路径。唯一可用管理员可验证当前密码自行改为有效非临时密码，不允许把其重置为会过期的临时密码。

会话内所有旧刷新摘要保留到会话绝对期限+30 秒，避免过早清理而失去有效会话的重放检测。会话/刷新数据按会话整体过期清理；审计保留 180 天，主体标识不随历史清理消失。Token 历史清理不得让旧原文重新有效。清理作为受控维护任务，不添加后台内存定时器。

## 4. 事务、锁顺序与故障

普通只读鉴权查询使用独立短工作单元，完成后关闭；不把隐式事务传给业务工作单元。READ COMMITTED 配合明确行锁与条件更新，不全局改高隔离级别；P5 领取策略另行设计。

统一锁顺序：初始化、用户状态/角色/密码变更（含他人重置）先 identity_guard FOR UPDATE；登录、刷新和 Token 操作不取此全局锁；随后按 UUID 排序锁参与的 users，再锁 auth_sessions，最后 refresh_credentials/api_tokens。所有修改路径遵循此顺序，避免管理/刷新/撤销形成相反锁序。Redis 操作及密码计算均在取得数据库行锁前完成。

| 操作 | 原子边界与并发规则 |
| --- | --- |
| 密码登录 | 无锁读取哈希及 auth_epoch 快照并结束读事务；有界执行密码验证；新写工作单元锁用户，再核对 active/human、同一哈希/epoch 与临时密码期限；建立会话/刷新摘要/成功审计，签名失败则不提交；提交成功才交付 JWT/Cookie |
| 刷新 | 只读查摘要定位 session/user；写事务按 user → session → credential 锁定并重新比较摘要、epoch、会话到期和撤销状态；有效会话内先检查是否已消费，再检查未消费凭据期限，避免过期旧凭据绕过重放撤销；消费旧凭据、插入新摘要、更新闲置期（不超过绝对期）、审计同事务；部分唯一索引兜底 |
| 已消费凭据重放 | 必须仍拥有该凭据秘密并通过 Origin/CSRF；确认重放后撤销整个 session、写审计并显式 commit；离开工作单元后返回 401。不得在 commit 前抛认证异常。随机未知凭据不撤销猜测的 session |
| 并发刷新/响应丢失 | 两个请求最多一个完成轮换，另一个可能触发整个会话族撤销；第一个已发的新 JWT/刷新 Cookie 随即不能继续使用。响应丢失重试也可能重新登录，不设宽限窗口、不自动重试刷新 |
| 密码修改/重置 | 验证/生成新哈希在锁外；事务重新核对主体、权限/近期复核、epoch；更改哈希、epoch+1，撤销全部登录会话并写审计。改密不默认撤销无关 API Token；禁用则显式撤销两类凭据 |
| 禁用/身份类型变更 | 同事务更新用户、epoch+1、撤销全部会话和 API Token、审计；重新启用不恢复旧凭据。human/machine 转换时按批准规则清空/建立密码，不保留可用旧凭据 |
| 特权角色变更 | guard → actor/target 用户锁，核对操作者当前权限/近期复核，再检查剩余可用超级管理员；变更与审计同事务。普通管理员不能通过多个请求把非特权目标逐级升级 |
| Token 签发/撤销 | 锁操作者/目标并复核当前权限和范围，随机原文只留内存；摘要、权限关系、审计同事务；提交后一次交付，提交结果不确定或响应丢失则查元数据并撤销/另签，不重发旧原文 |
| 高风险管理动作 | 同一写工作单元核验操作者的当前有效会话、auth_epoch、近期复核和目标范围；不能只信任之前 HTTP 鉴权快照。角色减少对下一次检查生效，不承诺中断已经完成检查的在途请求 |

旧 JWT 必须每次核验用户 active、人类类型、会话 user_id/sub 匹配、auth_epoch、临时密码期限与会话期限/撤销状态；不从 JWT 角色字段放行。API Token 每次核验 active、未撤销、到期、主体当前权限及允许机器动作交集；不存每请求 last_used_at，避免制造写热点。

锁等待沿用既有上限。死锁/序列化冲突在安全事务完成前可有界重试最多 2 次、短退避并重读授权；认证失败、未知提交结果、刷新/秘密签发响应丢失不得盲目重试。失败/取消释放资源，不依赖连接池回收代替回滚。

## 5. 凭据、CSRF 与临时密码

访问 JWT 的 header 固定 alg=RS256、typ=at+jwt、kid 来自受控映射；必需 claims 为 iss/aud/sub/sid/jti/iat/nbf/exp/token_use，token_use=access，aud 为单一预配置受众，时间为严格整数（拒绝布尔值/字符串）。校验签名、用途、UUID 标识、时间与 iat≤nbf<exp、exp-iat≤600 秒；允许 30 秒偏差。JWT 不携带角色、个人资料或秘密，私钥、公钥集、issuer/audience 均从环境配置读取；RSA 至少 2048 bit。

拟新增环境配置为 API_AUTH_JWT_PRIVATE_KEY、API_AUTH_JWT_PUBLIC_KEYS（kid→PEM 映射）、API_AUTH_JWT_ACTIVE_KID、API_AUTH_JWT_ISSUER、API_AUTH_JWT_AUDIENCE、API_AUTH_CSRF_KEY（至少 32 随机字节的编码值）、API_AUTH_ALLOWED_ORIGINS 和明确开发 Cookie 例外开关；私钥/CSRF 密钥不写入仓库。启动验证算法、密钥长度、活动 kid、映射/issuer/audience/Origin，生产必须 HTTPS 且禁用开发例外。后续 CI 在任务内生成测试密钥并只传入隔离容器，不打印或上传密钥；生产值由部署方受控注入。配置、Compose 与 CI 随获准批次推进，实际结果见状态中心，不以设计描述代替已验证结果。

不透明凭据格式带明确版本/用途前缀、公开 UUID 和 32 字节密码学随机秘密；refresh 与 api_token 分别使用独立前缀。摘要为完整凭据规范字节的 SHA-256；查找 UUID 后仍须恒定时间比较摘要，不能仅凭 ID 认证。拒绝混合/重复 Authorization 头、歧义格式和超长输入；JWT/API Token 使用同一 Bearer 通道但按明确格式分发到独立验证器。

生产 Cookie 使用 __Host-api_refresh 与 __Host-api_prelogin，Secure/HttpOnly/SameSite=Strict、Path=/、无 Domain；刷新 Max-Age 不超过剩余闲置/绝对期限。清除使用完全相同名称和路径。Path=/ 是 __Host 前缀要求；除 auth 流程外，接口不使用 Cookie 作为身份，仍要求 Authorization。开发 HTTP 仅 localhost 显式模式允许 api_refresh/api_prelogin 名称及 Secure=false，生产不得启用该例外。

CSRF 引导是专门的 POST context 动作：无 Authorization 也须严格匹配 Origin、application/json 和 X-CSRF-Bootstrap: 1，不接受跨域 CORS。这个请求尚无 CSRF 值，因此 Origin 与自定义头是引导保护，不能扩展为其他写操作的豁免。

- 无刷新 Cookie：Redis 创建 256 bit 随机 prelogin 上下文，Cookie 放原文、服务端键为其摘要；保存随机 CSRF 值的摘要，有效 5 分钟。返回 CSRF 值给浏览器内存。登录原子消费该上下文；密码失败或请求响应丢失需要重新取得上下文。Redis 故障返回 503，不能绕过预登录保护。
- 有刷新 Cookie：数据库校验当前未消费凭据与会话有效状态，不做轮换；返回稳定的会话 CSRF 值。该值采用标准 HMAC-SHA256，独立环境密钥，对固定长度的用途版本、session UUID 字节与 csrf_nonce 计算；不存可恢复 Token，不因跨标签引导覆盖另一标签的 CSRF。实现使用标准库 hmac 与恒定时间比较，不自写算法。
- 登录/刷新/登出/密码复核等 Cookie 参与的写操作都核验 Origin 和 X-CSRF-Token。会话 nonce 在整个会话内固定；密钥更换可使旧 CSRF 失效，需重新 context 或重新登录。context 不接受已消费/过期/撤销的刷新凭据，401 时清除无效刷新 Cookie 以便重新引导登录，但不会因此触发撤销；重放撤销只在通过防伪校验的 refresh 动作进行。
- 客户端 JWT/CSRF 仅存内存，JWT 不写 localStorage/sessionStorage；页面重新载入先 context，再 refresh。当前标签仅一个刷新请求，跨标签不设重放豁免；收到 401 清理状态要求重新登录，不能形成自动刷新循环。

创建后台用户/管理员重置密码由服务端生成至少 256 bit 随机临时密码，原文仅向获授权操作者一次返回，哈希持久化，24 小时失效且 must_change_password=true。通过团队已有受控渠道交付，不写邮件/日志/聊天或落磁盘；渠道可用性是实际用户开户前置条件。响应丢失再次重置，不恢复旧原文。

临时密码登录的会话只允许自身资料、改密与退出，不允许管理、Token 签发或数据动作；改密成功撤销该会话并要求用新密码重新登录。临时密码到期拒绝登录；最后一个管理员保护计入密码期限，管理员不能靠重置最后一个可用超级管理员造成无人可登录。首个受控初始化使用操作者提供的非临时密码而非公开生成响应。

## 6. REST 契约与错误

统一前缀 /api/v1。成功响应保留 code/message/data，code 与 HTTP 成功状态一致（200 或 201）；不采用 204，以便保持 JSON 契约。错误保持真实 HTTP 状态、code 为对应 HTTP 数值，data 内仅可公开的 error_code；message 为稳定通用消息。不返回输入、堆栈、SQL 或凭据。

列表 page 从 1 开始、默认 page_size=20、上限 100，稳定排序为 created_at+id（审计为 occurred_at+id）；返回 items/total/page/page_size。total 必须与调用者可见范围一致，不能泄漏被过滤的特权主体数量。

| 方法与路径 | 认证/防护 | 请求与结果摘要 |
| --- | --- | --- |
| POST /auth/context | Origin、JSON、自定义引导头；已有 Cookie 再核验摘要 | 无身份写入；返回 csrf_token、expires_in，必要时设置 prelogin Cookie；200 |
| POST /auth/login | 预登录 Cookie/CSRF、登录限流 | username/password；返回 access_token/token_type/expires_in/csrf_token/must_change_password，设置刷新 Cookie；200 |
| POST /auth/refresh | 刷新 Cookie/会话 CSRF、刷新限流 | 不接收原文到请求体；轮换 Cookie，返回新 JWT 与有效期；200；客户端禁止自动重试 |
| POST /auth/logout | 当前刷新 Cookie/CSRF；不依赖 Redis | 撤销当前会话、清 Cookie；已经撤销但摘要/CSRF 可验证时幂等 200；未知凭据 401 |
| POST /auth/reauthenticate | 用户 JWT+同一 sid 的会话 Cookie/CSRF，密码计算/登录限流 | password；仅更新当前会话 reauthenticated_at，200；不签发长期复核凭据 |
| GET /me | 用户 JWT 或 API Token | 最小主体、当前角色/动作/范围，禁止返回哈希/摘要/Cookie；200 |
| PUT /me/password | 人类 JWT、Origin/CSRF；当前密码复核 | current_password/new_password；改密、撤销所有会话、清 Cookie，200 后重新登录；临时会话可调用 |
| GET /me/sessions | 人类 JWT | 自身会话元数据分页，200 |
| DELETE /me/sessions/{id} | 人类 JWT、自身范围；当前 Cookie 清除时加 CSRF | 撤销自身会话，范围内已撤销幂等 200 |
| GET /roles | 人类 JWT，按可见范围 | 固定角色摘要，200；管理员不可把特权角色列为可授予选项 |
| GET/POST /users | 人类 JWT、矩阵范围；创建重新核验写事务权限 | 列表 200；创建 username/display_name/role_code，201；human 一次返回临时密码，machine 不设置密码 |
| GET /users/{id} | 人类 JWT、目标范围 | 非敏感用户资料，200；不可见目标 404 |
| PUT /users/{id}/status | 人类 JWT、目标范围，特权对象近期复核 | active/disabled，200；禁用事务撤销所有凭据 |
| PUT /users/{id}/role | 人类 JWT、目标范围，特权授予近期复核 | role_code，200；涉及 human/machine 切换严格按第 4/5 节处理 |
| POST /users/{id}/password-reset | 人类 JWT、近期复核、允许目标 | 一次返回临时密码，200；强制改密并撤销目标会话 |
| GET/DELETE /users/{id}/sessions[/{sid}] | 人类 JWT、目标范围 | 列表 200；DELETE 仅用于带 sid 的路径且核对会话属于目标，200 |
| GET/POST /users/{id}/tokens | 人类 JWT、自身/机器目标的矩阵规则，代签近期复核 | 列表 200；创建 name/scopes/expires_in_days，201 一次返回 token 原文；至少一个 scope，不允许通配符；额外/不可授范围拒绝 |
| DELETE /users/{id}/tokens/{tid} | 人类 JWT、目标范围 | 核对 token 主体属于 id，200；合法范围内已撤销幂等成功 |
| GET /security/audit-events | 超级管理员 JWT | 最小审计分页，200；不可编辑或删除 |

合同中同一单元格合并方法只为便于审查，实现时使用独立请求/响应模型和 Route；POST /users 不允许传 password_hash、status、auth_epoch、created_by 等服务器字段，所有写模型拒绝未知字段。认证请求体最大 16 KiB、Authorization 最大 8 KiB；用户名/密码/凭据仍单独校验长度，不能靠代理默认上限替代。初始化/用户创建的角色必须在服务端允许集合中。

| HTTP / code | 可公开 error_code | 行为 |
| --- | --- | --- |
| 401 | AUTH_INVALID | 登录不存在/密码错误/禁用/到期/撤销/刷新重放均不披露内部原因；受保护接口含通用 WWW-Authenticate: Bearer |
| 403 | AUTH_FORBIDDEN / AUTH_CSRF_INVALID / AUTH_REAUTH_REQUIRED / AUTH_PASSWORD_CHANGE_REQUIRED | 权限、来源/CSRF、近期复核或临时会话限制；不披露目标资料 |
| 404 | RESOURCE_NOT_FOUND | 不存在或在不可见范围；有效但无此动作权限优先 403 |
| 409 | IDENTITY_CONFLICT / LAST_ADMIN_REQUIRED | 允许创建范围中的用户名冲突、最后管理员约束；不允许借批量查询枚举不可见资料 |
| 422 | VALIDATION_FAILED | 合法身份/防护后公开有限字段名与规则；密码内容、哈希和 Token 不回显 |
| 429 | RATE_LIMITED | Retry-After；不能泄漏用户名是否存在 |
| 503 | AUTH_UNAVAILABLE / SERVICE_BUSY | DB/Redis/签名配置运行故障、计算容量/短暂锁超时；不返回底层错误 |
| 500 | INTERNAL_ERROR | 未分类故障保持通用信息，关联 X-Request-ID |

所有携带 JWT、Token、临时密码或 CSRF 的响应加 Cache-Control: no-store，认证错误及用户/审计资料同样禁缓存。不将 JSON 凭据写入 HTTP 访问/错误日志。跨域与 OpenAPI 文档不在此轮自动开放。

## 7. 初始化、迁移与恢复

1. 获准实施后用 Alembic 显式 revision 建立身份结构、命名约束/索引、固定角色/权限及 guard 行；不建立用户或密码，不在应用启动时自动迁移。
2. 初始化运维命令使用既有 uv 项目与交互隐藏输入读取用户名/密码；禁止将密码作为 CLI 参数、示例或提交文件。先做密码策略/哈希校验，再锁 guard、确认 bootstrapped_at 为空且不存在用户，创建第一位超级管理员与审计并设置标记，一次事务提交；两个初始化进程最多一个成功。
3. 首个管理员丢失凭据后的紧急恢复不自动重跑初始化；另行审查恢复流程，不提供绕过身份状态的通用默认账号。初始化标记不能靠清空表自动复位。
4. 测试使用 GitLab 一次性 PostgreSQL 17/Redis，显式隔离库及批准后新建测试表；本地现有实例未经提供 TEST_DATABASE_URL 不接入，不访问生产数据。CI 验证从空库 upgrade、迁移头一致、固定种子与约束、应用重启不建表。
5. 无数据的测试库可演练 downgrade/upgrade；已承载用户/审计的数据库禁止自动 destructive downgrade。生产结构回退优先关闭入口、撤销凭据、向前修复或使用加密备份恢复并再次撤销旧会话/Token，不能让恢复把已撤销凭据重新启用。生产迁移与恢复始终单独授权。

## 8. 验收矩阵与交付顺序

| 验收组 | 必须证明的结果 |
| --- | --- |
| 模型与迁移 | 重复用户名/摘要、错类型角色、无密码 human、有密码 machine、两个当前刷新凭据被约束拒绝；可复现迁移与恢复；不自动建表 |
| 签名与密码 | 错算法/用途/issuer/audience/kid、缺 claims、布尔时间、到期、密钥轮换均拒绝；哈希无明文、参数下限、密码边界/阻止列表；线程计算有界及取消不会放大并发 |
| 刷新/撤销 | 独立连接并发核对最多一个轮换及会话族最终撤销；重放拒绝不会回滚撤销；丢失响应/取消/提交失败不重发秘密；禁用后再启用旧凭据仍无效 |
| 特权与范围 | ADR-014 矩阵每个拒绝项；API Token 不能管理身份；角色变化实时生效；越权列表无 total 泄漏；两个超级管理员并发降级/禁用不会留下零可用者 |
| CSRF/浏览器 | 缺/错 Origin、伪造引导头、CSRF、Cookie 属性、开发例外泄漏均拒绝；页面重载/多标签/重复刷新/临时改密有正确交互；长期秘密不进浏览器持久化存储 |
| 故障与审计 | DB/Redis 故障拒绝；Redis 故障仍可合法退出；审计写失败回滚业务；日志/响应没有秘密、允许字段有限、请求关联完整 |
| 容器与生产限制 | Linux 构建与非 root/只读运行、关闭测试保持通过；真实 TLS/容量/备份/完整日志采集及 Node 生命周期留 P8，不用单元测试作生产承诺 |

实施分三批：先身份模型/迁移/密码与 JWT 适配，再登录/刷新/撤销与 Token，最后矩阵授权/审计/管理接口。每批测试和状态同步后提交；领域/应用规则不依赖 FastAPI/ORM，Route 只适配协议，Repository 不 commit。浏览器交互随后进入 P3-05，阶段闭环在 P3-06 验收，不能在第一批结束标记 P3 完成。

## 9. 精确依赖与弱密码清单

2026-10-07 只读核验官方 PyPI JSON 发行元数据；下列版本的 requires_python 覆盖 3.11.16，pure Python 或 CPython/abi3 安装包覆盖 Windows amd64 与 Linux Debian bookworm amd64。相应版本漏洞字段均为空，仅代表当次元数据未报告条目，不是完整安全审计或已安装/测试。

| 包 | 拟锁版本 | 用途/关系 |
| --- | --- | --- |
| argon2-cffi | 25.1.0 | 新增直接依赖，Argon2id 密码验证与更新 |
| PyJWT[crypto] | 2.15.1 | 新增直接依赖，RS256/JWT 标准验证 |
| cryptography | 50.0.2 | 为 crypto 支持精确约束版本，不自写 RSA |
| argon2-cffi-bindings | 26.1.0 | 原生 Argon2 传递依赖 |
| cffi | 2.1.1 | 两类原生库传递依赖，CPython 3.11 平台安装包 |
| pycparser | 3.0 | cffi 传递依赖 |

推荐批准后在 backend/pyproject.toml 增加两个直接依赖并对其余四项设置解析约束，uv 更新既有锁文件再 uv sync；不使用 pip、不新建环境、不安装编译器。先确认解析只增加本清单而不升级无关锁项，核验安装包哈希及平台选择，再执行 Windows/Linux 的哈希/签名实测。发现缺少安装包或兼容冲突时先说明，不静默退回本地源码编译或运行时升级。

离线密码阻止列表建议采用 SecLists 的 Common-Credentials/10k-most-common.txt，固定提交 913b327317496d062bcc7cace524aaad8a693be2；本轮只读取得内容和元数据计算 SHA-256 为 68782d6a4a19a4768d5f15dd66bd534e7a33055cc755411e33f16d18c50fdcce，UTF-8 文件 73026 bytes。批准后带 MIT 版权/许可和来源清单纳入包资源，启动验证固定文件哈希，缺失则密码创建/重置失败而非忽略；不在启动自动下载。它仅是小型常见密码列表，不能宣称完整泄漏库覆盖；再拒绝包含用户名/平台名的常见弱组合，且不把这些检查用于区分登录失败原因。列表更新需固定来源/校验/许可与回归证据，不读取在线提交的用户密码。

## 10. 备选、风险与回退

- 拆分人类与机器主体表、预先建立多角色/多租户可增加灵活度但扩大本阶段模型与查询复杂度；推荐统一 users+类型匹配约束和单角色。未来需求出现后再迁移。
- 存一个刷新摘要会失去旧凭据重放证据；保留轮换历史增加写入和清理成本，推荐按会话期限有界保留。Redis 锁或仅进程内锁不能代替数据库约束。
- PostgreSQL advisory lock 可减少 guard 表，但带来隐蔽的全局锁键/连接语义；推荐一个明确的低频 guard 行，仅初始化/身份管理写操作使用，不让每次 API 调用争抢全局锁。
- HMAC 会话 CSRF 增加独立密钥配置，但便于无明文凭据持久化时页面重载；每次引导覆盖随机值会使其他标签请求失效，故本方案选择稳定会话值。此具体 CSRF/临时密码交付选择已随 ADR-016 确认，按验收矩阵验证后才完成。
- 新模型和实时校验增加数据库负载，当前没有 1000+ 并发性能证据；哈希/限流参数须测量，机器吞吐预算随 P4/P5/P8 评估。
- 本方案分批实施；调整安全或结构选择需重新审查。回退按第 7 节停入口/撤销/向前修复，不恢复明文或移除权限检查；重新开放前复验。审批范围不含生产部署、宿主权限、全局环境修改或第三方秘密托管。

## 11. 官方核验来源

以下资料支持机制与发行依据，具体字段、接口、参数和流程组合为项目提案。

- [PostgreSQL 17 行锁与锁序](https://www.postgresql.org/docs/17/explicit-locking.html)、[约束及部分唯一索引](https://www.postgresql.org/docs/17/ddl-constraints.html)。
- [uv 依赖管理与锁定](https://docs.astral.sh/uv/concepts/projects/dependencies/)、[RSA 密钥](https://cryptography.io/en/latest/hazmat/primitives/asymmetric/rsa/)。
- [PyJWT 签名与 claims 验证](https://pyjwt.readthedocs.io/en/stable/usage.html)、[Argon2 明确参数](https://argon2-cffi.readthedocs.io/en/stable/api.html)。
- [Cookie 前缀与属性](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Set-Cookie)、[OWASP CSRF](https://cheatsheetseries.owasp.org/cheatsheets/Cross-Site_Request_Forgery_Prevention_Cheat_Sheet.html)。
- [Argon2 发行元数据](https://pypi.org/pypi/argon2-cffi/25.1.0/json)、[PyJWT](https://pypi.org/pypi/PyJWT/2.15.1/json)、[cryptography](https://pypi.org/pypi/cryptography/50.0.2/json)、[bindings](https://pypi.org/pypi/argon2-cffi-bindings/26.1.0/json)、[cffi](https://pypi.org/pypi/cffi/2.1.1/json)、[pycparser](https://pypi.org/pypi/pycparser/3.0/json)。
- [固定常见密码清单](https://raw.githubusercontent.com/danielmiessler/SecLists/913b327317496d062bcc7cace524aaad8a693be2/Passwords/Common-Credentials/10k-most-common.txt)、[SecLists MIT 许可](https://github.com/danielmiessler/SecLists/blob/913b327317496d062bcc7cace524aaad8a693be2/LICENSE)。
