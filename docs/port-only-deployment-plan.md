# ADR-037：仅配端口、HTTP刷新与新标签页自动登录（共享会话完整方案，已批准）

授权接续：2026-10-24用户明确批准7d113bd完整§1–10，按A→B实施并验收。下文待确认/仅方案措辞为提交时历史，不覆盖本授权；实施结果唯一见状态中心。

日期：2026-10-24。用户对4300f9a回复“还需要新标签页自动登录，请继续调整”。移除两项网络变量、HTTP/HTTPS后台登录、HTTP正常刷新保持与新标签页自动登录的需求均已明确；b00eca3、73dc4a3、4300f9a均未批准，本完整§1–10替代它们。[上一版固定快照](https://git.anid.cn/ancner/api/-/blob/4300f9a/docs/port-only-deployment-plan.md)保留。当前仅调整完整方案和治理记忆，未改程序/Compose、未运行新模式测试，不将需求选择当安全方案已批准。

## 1. 最终部署与使用体验

下载同一成功image_build的三镜像包/配套YAML，加载后仅选择网络端口映射。新模板删除两项网络变量，不换成另一组域名、协议或代理IP必填变量。前端使用相对API路径，外部Nginx正常upstream转发并保留原Host（含非标准端口）。允许从http://域名:端口和https://域名:端口访问后台，不绑定首次访问地址；程序不安装或管理用户的Nginx/证书。

首次管理员的一次性设置码仍保留，目录/权限/数据库/密钥仍自动准备；“只配端口”指网络参数，不引入默认管理员或移除首次设置授权。产品仍无内置Nginx，应用仅内部HTTP，PG/Redis不发布端口。默认映射127.0.0.1:8080:8000；操作者按其Nginx网络选择可达绑定地址/端口，不再向程序提供代理IP。

| 浏览器访问方式 | 自动选择的认证方式 | 用户体验 |
| --- | --- | --- |
| HTTPS | 现有Secure/HttpOnly/__Host- Cookie、CSRF及Web Locks | 保持现有刷新页面、同源标签页协调与登录恢复 |
| HTTP | 显式shared凭据传输，刷新秘密/CSRF受限存入同源IndexedDB，访问JWT仍只在各页内存 | 正常刷新、新标签页及复制标签页自动恢复同一会话；同源标签统一退出，服务端到期/撤销仍要求重登 |

HTTP登录页和后台显示简短明文连接提示，不增加每次操作的确认弹窗。唯一新增浏览器存储例外是§5精确定义的HTTP会话恢复记录；不存密码、访问JWT、预登录秘密或业务原文，不使用localStorage/sessionStorage/URL/history.state/window.name，也不把秘密放进Query/Mutation/Zustand快照或跨窗口消息。HTTPS不写这份HTTP记录，不启用不安全Cookie或伪造安全上下文。

HTTP会明文传输设置码、密码、凭据和数据，可能被网络中间人读取或篡改；IndexedDB也可被同源脚本读取，不具备HttpOnly保护。哈希数据库密码、CSRF或前端加密包装不能补足HTTP传输加密。本功能是HTTP兼容与同源共享会话能力，不宣称HTTP具备生产传输保密性；HTTPS仍推荐。用户确认的是使用需求，以下新增存储例外/协议/风险仍待完整方案确认。

## 2. 备选与推荐理由

| 方案 | 评估 |
| --- | --- |
| 固定Origin/代理IP，强制HTTPS | 原签收基线；与用户本次需求不符，不作为新模式 |
| 把Secure Cookie改成普通Cookie并绕过Web Locks | HTTP页面无法沿用现有安全上下文/跨标签页机制，容易产生共享Cookie竞争；不采用 |
| HTTP只用页面内存 | 上一版推荐，但用户要求刷新保持登录，故不再作为本版方案 |
| HTTP使用sessionStorage | 4300f9a支持刷新，但不能满足新标签共享，已由本方案替代 |
| HTTP使用localStorage加读后写锁 | 缺少原子比较与更新，多个标签可能同时消费旧刷新凭据，不采用 |
| HTTP普通共享Cookie并绕过Web Locks | Cookie响应可能迟到覆盖且HTTP不能沿用原Web Locks，不采用 |
| HTTPS原Cookie + HTTP显式shared协议、IndexedDB短事务协调 | 推荐；同源标签共用一份恢复记录，先原子占用再发请求，成功后条件提交；代价是JS可读且可落盘的刷新秘密、共享退出及中断重登边界 |

不使用首次请求自动绑定地址、信任任意转发头、通配CORS、Math.random编号或在HTTP强行打开浏览器安全能力。新方式明确放弃程序固定域名/代理白名单；域名接入和未知虚拟主机拒绝由外部Nginx管理，内部端口保持受控访问。

## 3. Host、Origin和请求范围策略

新appliance受控装配采用request_host策略，不要求新用户变量：

1. 每个请求只接受一个合法Host，严格解析ASCII域名、IPv4或带括号IPv6及1–65535端口。拒绝空/重复、多值、逗号、空白/控制字符、用户信息、路径/查询等歧义。域名大小写统一；根据Origin的HTTP/HTTPS分别规范化默认80/443，其他端口精确匹配。不做前缀/后缀匹配。
2. 存在Origin时，只接受单一合法http或https origin，其主机/端口须与Host一致；null、多值、路径/查询、非法协议/端口或跨源拒绝。首次管理员及所有原来要求Origin的认证/敏感操作仍要求它，缺失拒绝，不降级为相信Referer或SameSite。
3. 无Origin的静态、健康及原允许无Origin的Bearer请求不因此获得Cookie认证能力；机器仍受原凭据/scope/资源授权。不同合法域名可分别同源访问同一实例，不学习或持久化Host/Origin。请求Host不是代理身份或TLS证明。
4. 忽略并在入口移除Forwarded、X-Forwarded-For、X-Real-IP、X-Forwarded-Host、X-Forwarded-Proto，不用它们确定来源IP、协议、公共域名或权限；Uvicorn保留no-proxy-headers。外部代理只须保留Host，不要求这些转发头。
5. 同源及传输上下文为请求范围，经明确依赖/端口传递，禁止改app.state共享白名单、首次GET落盘绑定或随请求扩大全局Origins。两个Host或HTTP/HTTPS并发不得串扰。旧常规后端/format1固定Origins仍严格验证；request_host只由新appliance配置和受控装配启用，不让空静态清单等价于允许任意Origin。
6. 重定向/资源链接采用相对路径，不根据任意Host构建外部回调。保留无跨域CORS、no-store、请求体/超时上限、API/私有路径404、错误脱敏、RBAC和未知业务写入只读核对。

依据：[OWASP同源判定](https://cheatsheetseries.owasp.org/cheatsheets/Cross-Site_Request_Forgery_Prevention_Cheat_Sheet.html#identifying-the-target-origin)讨论Host识别目标源及代理保留原Host；SameSite不能普遍替代CSRF。本方案保留原令牌校验，转发身份头不被自动信任；这些是设计依据，不是新实现证明。

## 4. 两种认证传输的精确契约

只扩展既有路径的表示方式，不新增业务路由/权限/scope。HTTP方法、既有请求体及响应envelope保持。新appliance公开的GET /api/v1/setup/status增加非敏感authentication描述：policy="origin_scheme_v1"、https_transport="cookie"、http_transport="shared"、installation_id（原安装UUID）。前端先完成能力协商，再按该能力及自身location.protocol初始化认证；不能在协商前创建Cookie协调器而提前拒绝HTTP入口。旧格式/明确不支持的布局继续原Cookie方式，能力读取失败不得静默猜测或降级。

HTTPS默认Cookie方式不变，也可显式X-Session-Transport: cookie；必须HTTPS Origin，保留__Host-/Secure/HttpOnly/SameSite=Strict/Path=/、无Domain及原Web Locks十秒等待。HTTPS缺Web Locks仍按原规则拒绝，不回退shared，不把代理内部HTTP当公网HTTP，不开启development_cookie_insecure。

HTTP认证及需要刷新凭据的敏感操作必须显式X-Session-Transport: shared且Origin=http同源；静态/健康和首次设置不靠此标识获得身份，首次设置仍校验原设置码。选择依据是浏览器实际location.protocol与服务端已验证Origin，不是转发头。所有新秘密头单值、长度/规范校验；未知、重复、与Origin不匹配的传输标识返回400/AUTH_TRANSPORT_INVALID，绝不同时读取两种凭据来源。HTTP shared模式不消费、设置或清除任何认证Cookie，即使请求因同源浏览器行为附带旧Cookie；不声称Axios withCredentials=false即可彻底阻止同源Cookie发送。

| 既有操作 | shared请求与响应变化 |
| --- | --- |
| POST /api/v1/auth/context | 保留X-CSRF-Bootstrap: 1及空JSON；未登录返回data.transport="shared"、prelogin_token（原43字符）、csrf_token、expires_in；已有页面会话可用X-Refresh-Token取回原CSRF上下文，此时不签发新prelogin_token |
| POST /api/v1/auth/login | 原账号/密码JSON；X-Prelogin-Token携带原预登录秘密，X-CSRF-Token保持；成功原字段外增加transport="shared"、refresh_token（原rfr1格式85字符）及refresh_expires_at（原服务端刷新到期UTC时间），CSRF仍返回；不设置/清除Cookie |
| POST /api/v1/auth/refresh | 空JSON、X-Refresh-Token和X-CSRF-Token；保持原单次轮换/撤销与有效期，成功响应原字段外增加transport="shared"、新refresh_token及refresh_expires_at；不改变CSRF轮换语义 |
| POST /api/v1/auth/logout | 空JSON、X-Refresh-Token和X-CSRF-Token；原服务端会话撤销，data={}，不设置/清除Cookie |
| 改密、近期密码复核、撤销当前自身会话（含管理入口撤销自己） | 保留原Bearer/JSON/CSRF/资源权限；需要刷新凭据时仅从X-Refresh-Token读取，沿用原用例/同会话/未消费/有效期核对，不因shared模式跳过任何检查 |

X-Prelogin-Token仅登录读取；X-Refresh-Token仅明确需要凭据的操作读取；Cookie传输拒绝这些shared秘密头而不回显，shared传输不从Cookie补缺。缺秘密、无效或已撤销凭据、错CSRF、限流及依赖故障分别保持现有401/403/429/503和稳定错误语义。新AUTH_TRANSPORT_INVALID只表达协议选择问题，不泄露凭据或内部模式材料。原Cookie响应不得出现refresh_token/prelogin_token；现有机器离线OpenAPI范围不因浏览器扩展增加操作。

原refresh秘密本身仍使用现有随机生成、摘要存储与单次轮换，不发明自制加密包装或新Token种类；Cookie与显式头只是秘密的传输来源，不宣称数据库已有“会话传输类型”绑定。不新增会话列/表。服务端不得通过shared上下文把Cookie中的HttpOnly秘密转换成JSON，必须先显式提供对应秘密，所有原校验照常。

## 5. HTTP共享登录：存储、协调及中断协议

### 5.1 共享范围与唯一存储例外

同一浏览器配置、同一存储分区、同一origin（协议、主机、端口相同）的普通顶层标签页共享HTTP登录。正常刷新、新标签页及复制标签页读取同一记录后，通过原服务器刷新取得各自内存访问JWT，保持同一session UUID，不重复POST login。不同浏览器/配置、域名、端口及HTTP与HTTPS不跨源共享，不实现跨站单点登录。共享意味着同源HTTP标签使用同一账号，退出及切换账号影响全部标签。

只新增一个IndexedDB数据库`api-platform-http-auth-v1`（版本1），一个对象仓库`auth`，一个键`current`；记录按JSON编码最多4096字节，严格字段与类型检查。公共字段为version=1、installation_id、origin、generation（安全随机UUIDv4）、revision（有界非负安全整数）、phase。按phase使用精确可区分结构：

| phase | 额外字段 | 含义 |
| --- | --- | --- |
| ready | refresh_token、csrf_token、refresh_expires_at | 可由服务器验证的恢复候选；refresh仍为原rfr1格式85字符，CSRF为原43字符，到期是服务器返回UTC时间 |
| working | owner_id、operation_id（页面/操作UUID）、operation_kind；非login操作还含上述三个恢复字段 | 某一页面已原子占用；kind限login/restore/refresh/context/reauth/password/revoke_self；login不含旧恢复秘密 |
| signed_out | 无秘密字段 | 退出/失效墓碑；保留代次围栏，阻止旧响应复活会话 |

密码、预登录秘密、访问JWT、用户/角色/权限、业务原文不持久化；访问JWT及正在执行的秘密副本只在私有闭包，不放入Query/Mutation/Zustand、URL、localStorage、sessionStorage或跨窗口消息。HTTPS不读写此HTTP记录。存储不决定身份或权限，后端仍独立检查用户/会话/撤销/过期/RBAC与资源范围。此为新的HTTP持久秘密例外，不假称JS加密具有HttpOnly保护。

字段/版本/长度/安装ID/源/到期不匹配的记录不可恢复；在受控事务内替换为无秘密的新代次signed_out，仅操作本应用数据库，不清空同源其他应用数据。原空闲24小时/绝对7天规则保持，refresh_expires_at来自原SessionTokens，不延长期限。浏览器关闭时不会主动全局退出，重新打开可在服务器会话有效期间恢复；浏览器关闭、磁盘保留或自动清理行为不作保证，到期记录在下次访问时清理，不承诺关机期间定时擦除。

### 5.2 原子占用与条件发布

所有会使用刷新秘密的认证操作共用一个协调器，不仅是refresh。使用短IndexedDB readwrite事务读取当前状态、核对代次/版本并写入working；等待事务complete后才发网络请求。网络请求绝不在事务内等待。已有working时其他标签等待，最多10秒；用约250毫秒有界轮询或非秘密通知唤醒，不重复消费秘密。请求严格持有generation/revision/owner_id/operation_id，只有返回时仍全部匹配，才可在另一短事务内提交ready并在事务完成后启用访问JWT。

原会话刷新沿用generation，revision递增；明确新登录、退出或失效创建新generation。到revision上限时拒绝继续轮换并要求明确重登，不溢出或循环复用。旧响应不得覆盖新登录/退出，提交失败不得先把访问JWT交给界面。支持时请求strict durability，但不将事务完成宣传为所有浏览器/系统断电下绝不回退；本地持久状态丢失或回退仍由原服务器单次消费裁决，不放宽重放检测。

context/近期密码复核等非消费操作也需占用，防止与刷新并发使用旧秘密。已知成功后可还原同一秘密为ready；改密或撤销当前会话成功则写无秘密墓碑。明确失效、未知结果和无法确认的错误不自动释放旧秘密用于重试。原401/403/429/503分类、密码失败限制及服务器撤销/重放规则保持，不把错误包装成成功。

### 5.3 新标签页、登录与跨页同步

新页先读能力和安装ID，读取ready后原子占用restore，调用原刷新用例；多个新页/刷新页按同一协调器串行使用最新秘密，均取得各自私有JWT，复用一个服务器会话。不能只凭浏览器记录先展示管理员内容。已有标签定时续期走同一流程；无Web Locks的真实HTTP环境也必须有效。

显式账号密码登录先占用kind=login（无持久密码/预登录秘密）；只有占用页面执行原context/login流程，其他页面等结果后恢复已提交的会话，不重复发送用户密码。若旧表单提交前已出现另一页确认的新身份，则先同步当前身份并清除旧表单，不静默以旧表单覆盖它；主动切换账号需明确登录动作与新代次。

BroadcastChannel名`api.auth.http.shared.v1`，只发送`{type:"changed"}`，无Token/CSRF/用户资料；通知不是授权或事实。接收方始终回读IndexedDB；不支持或丢通知时，活动页面约1秒检查和visibility恢复检查，并在每次受保护请求前及采纳响应前核对generation。代次变化先清除旧JWT、Query/Mutation缓存、原文和操作确认，再恢复当前身份或显示登录；旧账号迟到业务响应不得渲染到新账号页面。已发出的业务写入仍遵守原未知结果只读核对，不自动重发。

普通pagehide清本页内存/中止在途请求，不删除共享ready或执行全局logout；BFCache恢复先核对共享状态与服务器，不直接复用冻结前JWT。刷新同一会话不换generation，已有效JWT不因另一页正常续期而被误当新账号，但所有服务端有效性检查保持。

### 5.4 超时、页面关闭与未知消费

working不是可按时间抢占的租约。占用页关闭、请求超时、响应丢失、服务器已消费但新ready未保存时，其他页面最多等10秒后显示“登录恢复结果未知，请重新登录”，不自动偷锁、不回滚ready、不重发可能已消费的refresh。要恢复只能明确用账号密码开始新generation登录；旧响应即使随后到达，也不能通过旧操作号/代次发布。

读取/占用/发布/清理失败、版本升级阻塞、额度限制、数据库被驱逐/损坏或能力不可用时，显示固定不含原始材料的恢复错误，不静默转普通Cookie、localStorage、sessionStorage或绕过协调。刷新请求返回成功但存储失败不宣称可恢复；新登录服务器可能已建立会话但客户端未收到结果时，不宣称它已撤销，可重新登录后通过原会话管理核对。正常刷新/新标签自动登录是目标；异常、过期、撤销和存储故障允许要求重登。

### 5.5 退出、账号切换和服务端撤销边界

正常退出先按协调器等当前操作完成，捕获最新refresh/CSRF；在事务内提交新generation、无秘密的signed_out并通知其他页，再清本页JWT/缓存，用仅内存捕获的秘密执行原服务端logout。旧退出响应不得删除更新的登录。所有页在通知/轮询/请求前后核对代次，旧账号内容清理后，新标签和刷新页面均不自动恢复已退出会话。

若在途操作10秒后仍结果未知，允许用户明确清除此浏览器共享登录：写新代次无秘密墓碑，不再发送可能已消费的旧秘密。必须告知“本机已退出，服务端会话撤销结果未知”，不能等同服务端已撤销；重新登录后使用原会话管理核对，原服务器到期限制保持。不得新增跳过CSRF的撤销入口或延长有效期来掩盖问题。无法提交墓碑时仅清本页并显示共享退出未完成，不虚称所有标签已退出。

账号停用、改密、全局/自身撤销及明确认证失效按当前代次清秘密；清理不得删掉另一页更新的登录。退出统一影响同源HTTP标签；不同浏览器/源仍由原服务器撤销与期限控制，不承诺即时跨浏览器消息同步。

### 5.6 HTTP编号与能力依据

HTTP不能依赖crypto.randomUUID或Web Locks。三个现有编号入口（提交、领取、建任务）以及本协调器UUID统一使用工具：优先randomUUID，否则crypto.getRandomValues取16字节并设置UUIDv4版本/变体位；无安全随机源拒绝，不使用Math.random/时间戳，无新依赖。

[MDN IndexedDB](https://developer.mozilla.org/en-US/docs/Web/API/IndexedDB_API)说明事务存储、同源边界及浏览器额度/驱逐；[事务接口](https://developer.mozilla.org/en-US/docs/Web/API/IDBDatabase/transaction)提供readwrite与durability选项，本方案将原子占用和网络执行分开。[BroadcastChannel](https://developer.mozilla.org/en-US/docs/Web/API/Broadcast_Channel_API)受同源/存储分区限制，所以只用无秘密通知和数据库回读。[Web Locks](https://developer.mozilla.org/en-US/docs/Web/API/Web_Locks_API)、[安全随机值](https://developer.mozilla.org/en-US/docs/Web/API/Crypto/getRandomValues)与[Cookie规则](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Set-Cookie)说明HTTP能力及Secure/__Host-边界。以上是能力依据，不能替代真实HTTP专项验收，也不代表IndexedDB能防XSS。

## 6. 来源IP、限流与部署配置

client_address只用真实socket peer，格式无效拒绝。保持原所有阈值/时间窗口、用户名失败、机器主体、刷新及首次设置安装级限制；代理后的IP额度会汇总，多用户可能更早触发429。不从Host/Origin/假XFF分桶或关闭限流；日志来源只标连接对端，不声称真实终端IP。未来精确IP或阈值调整另审。

新安装format=2只保存策略/功能及安装/设置事实，不保存/学习域名、协议、代理地址；bootstrap及运行配置仍核对并仅生成一次。状态能力字段只是公开描述，不包含配置/秘密。新Compose移除两项变量，首次设置码及原功能组合保留。README给出HTTP/HTTPS访问示例，HTTP同源共享登录/正常刷新与新标签恢复/统一退出及异常重登边界、明文提示；不要求填写协议开关、代理IP或额外端口。

三镜像及schema_version=4保持，新布局dockge-auto-v2，清单绑定版本、三个实际ID、原归档/YAML字节及SHA；原Maintainer/仅成功/7天请求保留不变。旧format1保留原HTTPS严格模式及测试，不自动改变既有bootstrap/域名绑定、密钥或数据库。新模板用于新format2实例，误用/混合状态拒绝且保留目录；既有实例向新策略的自动转换另审，不能通过清目录实现升级。

## 7. 验证与完整退出门槛

集中实现后执行原全部本地检查及十项隔离CI，原安全时间窗口/业务断言保持。新增检查至少包括：

| 范围 | 必须证明 |
| --- | --- |
| 配置/同源 | 无两项变量可初始化；Host/Origin HTTP/HTTPS、默认/非标准端口、IP/IPv6、重复/非法/null/跨源拒绝；双Host/双协议并发不串扰，无首次绑定 |
| 传输 | HTTPS Cookie响应绝不返回刷新/预登录秘密；HTTP shared绝无Set-Cookie、忽略Cookie；无显式头不回退Cookie；Cookie模式不消费shared头，错误模式/重复头拒绝，无依赖/CSRF/密码复核绕过 |
| 生命周期 | 两传输原预登录消费、刷新轮换/失效、改密、复核、撤销自己/管理自己、全局撤销/停用、依赖故障和限流；HTTP刷新丢响应/重复/竞争不自动重试，不污染HTTPS上下文 |
| 真实HTTP浏览器 | 使用非localhost域名经HTTP代理入口，实际isSecureContext=false、不启用insecure-origin-as-secure标志；无Web Locks仍首次设置/登录/页面内刷新/改密/复核/数据拒重/永久领取/设备与任务可用；正常F5/页面内续期后F5恢复同一session且不重新POST login；新标签/复制标签/多页同时打开均自动登录同一session，协调只消费最新秘密，UUID备用实际运行 |
| 真实HTTPS浏览器 | 原Cookie/Web Locks/双标签页/安全Cookie/自然过期/迟到响应/未知写入与原全部身份兼容；HTTPS缺能力不降级；两协议同Host不同端口、独立登录和凭据隔离 |
| 秘密/存储 | HTTP只允许精确IndexedDB恢复记录；密码/访问JWT/预登录/业务原文不存，HTTPS无该记录，其他缓存/日志/存储/跨窗口无秘密；严格字段/长度/安装与源校验、额度/禁用/驱逐/升级阻塞/写失败/清理失败均不静默降级 |
| 重载/故障 | 验证ready正常重载/新标签，working请求前/消费后/提交前实际关闭页面及中断；等待10秒不抢占/重放，明确新登录旧响应不得覆盖；多页退出/切换、旧业务响应、BFCache、禁用/丢失Broadcast仍靠事务/回读正确；失效重登，最终SQL会话/旧refresh消费核对 |
| 限流/转发 | 假Forwarded/XFF/Host/Proto不能改变peer或绕过原阈值，同代理额度汇总且故障拒绝 |
| 原业务/旧格式 | 原format1严格策略、全部数据/永久归属/心跳/任务及20表旧事实、普通PG账户、原32浏览器/全部SQL与清理继续通过；旧断言按旧模式保留，不用新模式删断言 |
| 最终制品 | 删除tag后加载原三镜像归档、ID/平台一致；只用制品YAML无两项变量，从空目录通过HTTP和HTTPS两入口验证首次设置/业务/同目录重建；原八处硬中断/材料不换保持 |
| 下载 | 原成功屏障/包秘密扫描/清理、四小文件实际下载、layout v2及精确版本/原包/YAML字节SHA绑定；不以#571旧v1包当新模式证明 |

使用已有隔离PG17/Redis/rootless DinD/TLS及测试镜像类别。CI外部代理可增加HTTP监听，但产品仍无Nginx；无本机浏览器/Docker安装、无Runner或系统库变更。新协议正负例必须真实HTTP验证，localhost安全例外或mock通过不能替代。新测试不采集原文DOM/截图/视频/trace或包含凭据的原始异常。

## 8. 风险、兼容和回退

HTTP无法保密/防MITM，IndexedDB刷新秘密可被页面脚本读取和外传；HTTPS仍保留HttpOnly，不将二者宣传等价。新HTTP数据读取/原文/管理操作的授权仍完整，但实际链路内容可以被截获；页面提示并不能消除该风险。外部代理须保留Host，固定域名/代理白名单取消后的虚拟主机与网络边界由Nginx管理。

HTTP正常刷新与新标签自动登录是本次目标；working未知消费、失效或存储故障仍需重登。共享记录会跨标签并可能跨浏览器重启保留，读取面与生命周期大于sessionStorage，且同源XSS可获取秘密；仅限制字段不能消除此风险。一个HTTP源共用一个账号，退出/切换影响同源全部标签，不能同时保留每页不同账号。原单次轮换、24小时/7天窗口不改；中断时优先不重放而非承诺永不掉线。旧客户端/旧格式不自动获得HTTP认证。代理汇总额度、事务未知与请求隔离按§7验证；原权限/UUID/历史业务键/永久归属/任务核对不变。

未部署可撤回新制品，#571原format1包保持历史可用。新format2不能直接交给旧镜像；故障保留目录/密钥，关闭入口向前修复，不清库、改777、换键或破坏性降级。无业务数据库结构迁移，不操作已有库；旧实例策略转换不夹带实施。

## 9. 实施批次

AUTO-02A集中实现新配置/同源策略与双传输后端、前端HTTP共享恢复/事务协调/代次与退出/能力协商/UUID工具及本地与真实HTTP/HTTPS专项；保留原全部CI。A完整通过后AUTO-02B更新最终三镜像布局/成品YAML/README，运行原完整门槛和原归档冷导入/双入口/重建/下载核对后交付。不得把A源代码或旧附件当B完成。

本次只做架构方案，未安装依赖、生成业务代码/接口、建表或运行新测试；确认后按A→B推进，不为每个小断言单独重复全套构建。

## 10. 本次完整确认范围

完整确认覆盖本§1–10，替代b00eca3、73dc4a3、4300f9a三个未批准版本：取消两项网络参数、request_host策略、HTTP shared头/响应及HTTPS原Cookie双传输、请求范围装配、实际peer汇总原限流、能力/安装ID和HTTP refresh_expires_at字段、单条受限IndexedDB持久秘密、事务占用/条件发布/无抢占/代次围栏、正常刷新与新标签自动登录/统一退出及异常重登、HTTP明文和JS可读风险、UUID备用、format2/layout v2、旧格式保护、A→B原全部验收与回退。

不新增依赖/业务表/业务路由/RBAC权限/机器scope，不改本机/Runner，不操作真实主机/旧库、不部署生产。身份既有路径的shared传输扩展是新安全契约；HTTP共享持久秘密是§5限定例外，不新增无限期记住登录、普通HTTP Cookie、跨域/跨浏览器SSO、旧实例自动转换、真实客户端IP恢复、OAuth/多租户或BACKUP实现。

用户要求的移除变量、HTTP登录、刷新保持、新标签自动登录已明确，不再重复询问需求；待确认的是本完整替代安全方案及持久化/明文/共享退出/未知消费边界。未确认前保留原签收实现。
