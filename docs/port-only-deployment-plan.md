# ADR-037：仅配端口与HTTP/HTTPS后台登录（修订完整方案，待确认）

日期：2026-10-24。用户明确要求移除API_TRUSTED_PROXIES、API_PUBLIC_ORIGIN等网络配置；对b00eca3原§1–8回复“还需要支持外部HTTP后台登录，先调整方案”。因此原HTTPS-only提案未获批准，由本完整§1–10替代；[原提案固定快照](https://git.anid.cn/ancner/api/-/blob/b00eca3/docs/port-only-deployment-plan.md)保留。当前只调整方案，未修改程序、Compose、认证或已有安装，没有新模式测试通过结论。

## 1. 最终部署与使用体验

下载同一成功image_build的三镜像包/配套YAML，加载后仅选择网络端口映射。新模板删除两项网络变量，不换成另一组域名、协议或代理IP必填变量。前端使用相对API路径，外部Nginx正常upstream转发并保留原Host（含非标准端口）。允许从http://域名:端口和https://域名:端口访问后台，不绑定首次访问地址；程序不安装或管理用户的Nginx/证书。

首次管理员的一次性设置码仍保留，目录/权限/数据库/密钥仍自动准备；“只配端口”指网络参数，不引入默认管理员或移除首次设置授权。产品仍无内置Nginx，应用仅内部HTTP，PG/Redis不发布端口。默认映射127.0.0.1:8080:8000；操作者按其Nginx网络选择可达绑定地址/端口，不再向程序提供代理IP。

| 浏览器访问方式 | 自动选择的认证方式 | 用户体验 |
| --- | --- | --- |
| HTTPS | 现有Secure/HttpOnly/__Host- Cookie、CSRF及Web Locks | 保持现有刷新页面、同源标签页协调与登录恢复 |
| HTTP | 显式memory凭据传输，只存在当前页面JS私有内存 | 正常登录/页面内续期；整页刷新、关闭或新开标签页须重新登录，各标签页会话独立 |

HTTP登录页和后台显示简短明确的明文连接提示，不增加每次操作的确认弹窗。HTTP模式不会把密码、访问JWT、刷新秘密或CSRF放进localStorage、sessionStorage、IndexedDB、URL、history.state、window.name或Query/Mutation/Zustand可观察快照；不借助不安全Cookie或伪造安全上下文。

HTTP会明文传输设置码、密码、凭据和数据，可能被网络中间人读取或篡改；哈希数据库密码、CSRF、RBAC及前端处理不能补足传输加密。本功能是用户明确要求的HTTP兼容能力，不宣称HTTP具备生产传输保密性；HTTPS仍是推荐入口。该风险和内存会话体验随完整方案确认，不自动解释为用户已接受所有新增协议细节。

## 2. 备选与推荐理由

| 方案 | 评估 |
| --- | --- |
| 固定Origin/代理IP，强制HTTPS | 原签收基线；与用户本次需求不符，不作为新模式 |
| 把Secure Cookie改成普通Cookie并绕过Web Locks | HTTP页面无法沿用现有安全上下文/跨标签页机制，容易产生共享Cookie竞争；不采用 |
| HTTP凭据存sessionStorage/localStorage以保留刷新登录 | 会持久暴露可读凭据，改变既有秘密存储边界；本次不采用 |
| HTTPS原Cookie + HTTP仅页面内存的显式协议 | 推荐；保留原HTTPS强保护，HTTP不共享Cookie，代价是刷新重登及JS可接触HTTP刷新秘密 |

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

只扩展既有路径的表示方式，不新增业务路由/权限/scope。HTTP方法、既有请求体及响应envelope保持。新appliance公开的GET /api/v1/setup/status增加非敏感authentication描述：policy="origin_scheme_v1"、https_transport="cookie"、http_transport="memory"。前端先完成能力协商，再按该能力及自身location.protocol初始化认证；不能在协商前创建Cookie协调器而提前拒绝HTTP入口。旧格式/明确不支持的布局继续原Cookie方式，能力读取失败不得静默猜测或降级。

HTTPS默认Cookie方式不变，也可显式X-Session-Transport: cookie；必须HTTPS Origin，保留__Host-/Secure/HttpOnly/SameSite=Strict/Path=/、无Domain及原Web Locks十秒等待。HTTPS缺Web Locks仍按原规则拒绝，不回退memory，不把代理内部HTTP当公网HTTP，不开启development_cookie_insecure。

HTTP认证及需要刷新凭据的敏感操作必须显式X-Session-Transport: memory且Origin=http同源；静态/健康和首次设置不靠此标识获得身份，首次设置仍校验原设置码。选择依据是浏览器实际location.protocol与服务端已验证Origin，不是转发头。所有新秘密头单值、长度/规范校验；未知、重复、与Origin不匹配的传输标识返回400/AUTH_TRANSPORT_INVALID，绝不同时读取两种凭据来源。HTTP模式不消费、设置或清除任何认证Cookie，即使请求因同源浏览器行为附带旧Cookie；不声称Axios withCredentials=false即可彻底阻止同源Cookie发送。

| 既有操作 | memory请求与响应变化 |
| --- | --- |
| POST /api/v1/auth/context | 保留X-CSRF-Bootstrap: 1及空JSON；未登录返回data.transport="memory"、prelogin_token（原43字符）、csrf_token、expires_in；已有页面会话可用X-Refresh-Token取回原CSRF上下文，此时不签发新prelogin_token |
| POST /api/v1/auth/login | 原账号/密码JSON；X-Prelogin-Token携带原预登录秘密，X-CSRF-Token保持；成功原字段外增加transport="memory"及refresh_token（原rfr1格式85字符），CSRF仍返回；不设置/清除Cookie |
| POST /api/v1/auth/refresh | 空JSON、X-Refresh-Token和X-CSRF-Token；保持原单次轮换/撤销与有效期，成功响应原字段外增加transport="memory"及新refresh_token；不改变CSRF轮换语义 |
| POST /api/v1/auth/logout | 空JSON、X-Refresh-Token和X-CSRF-Token；原服务端会话撤销，data={}，不设置/清除Cookie |
| 改密、近期密码复核、撤销当前自身会话（含管理入口撤销自己） | 保留原Bearer/JSON/CSRF/资源权限；需要刷新凭据时仅从X-Refresh-Token读取，沿用原用例/同会话/未消费/有效期核对，不因memory跳过任何检查 |

X-Prelogin-Token仅登录读取；X-Refresh-Token仅明确需要凭据的操作读取；Cookie传输拒绝这些memory秘密头而不回显，memory传输不从Cookie补缺。缺秘密、无效或已撤销凭据、错CSRF、限流及依赖故障分别保持现有401/403/429/503和稳定错误语义。新AUTH_TRANSPORT_INVALID只表达协议选择问题，不泄露凭据或内部模式材料。原Cookie响应不得出现refresh_token/prelogin_token；现有机器离线OpenAPI范围不因浏览器扩展增加操作。

原refresh秘密本身仍使用现有随机生成、摘要存储与单次轮换，不发明自制加密包装或新Token种类；Cookie与显式头只是秘密的传输来源，不宣称数据库已有“会话传输类型”绑定。不新增会话列/表。服务端不得通过memory上下文把Cookie中的HttpOnly秘密转换成JSON，必须先显式提供对应秘密，所有原校验照常。

## 5. 前端内存生命周期与HTTP功能可用性

HTTP客户端将prelogin/refresh/CSRF/access仅放在不可观察的私有闭包；公共store只含状态/到期时间。扩展现有Axios适配器以严格白名单携带新秘密头，错误仍不保留config/response/cause，秘密不进入查询缓存、日志/截图/trace或跨窗口消息。

同标签页用现有串行队列/单飞处理登录、刷新、退出和携带刷新凭据的操作，不调用跨标签页Cookie锁。前端以代次隔离取消/迟到响应；关闭/刷新页面后秘密自然丢失，HTTP初始化直接进入未登录，不尝试从Cookie/浏览器存储恢复。HTTP标签页独立登录，退出本页只撤销本页会话；改密/停用/全局撤销仍按原数据库规则使其他会话失效。HTTPS继续原跨标签页机制，不用HTTP兼容能力作为降级后门。

登录/刷新响应未知时不自动重发已可能消费的秘密；清除本页凭据并提示重新登录。可能已建成但未交付的会话按原绝对期限/现有会话管理处理，不虚构客户端已成功撤销；重新登录后可核对并撤销旧会话。业务请求编号/未知结果仍按原规则保留供核对，不能因重新登录自动重发提交/领取/任务。

HTTP下crypto.randomUUID和Web Locks不能作为可用前提。三个现有业务编号入口（数据提交、领取、建任务）统一使用UUIDv4工具：优先原randomUUID，否则用crypto.getRandomValues生成16随机字节并设置标准版本/变体位；无安全随机源明确拒绝编号操作，不使用Math.random/时间戳。这不改变后端UUID/判重/幂等协议，不新增依赖。

依据：[MDN Web Locks](https://developer.mozilla.org/en-US/docs/Web/API/Web_Locks_API)标记安全上下文要求；[MDN getRandomValues](https://developer.mozilla.org/en-US/docs/Web/API/Crypto/getRandomValues)说明该随机能力可用于非安全上下文；[MDN Cookie规则](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Set-Cookie)说明Secure及__Host-限制。本方案因此单独设计HTTP内存传输，而非关闭原Cookie保护。HTTP下JS可读刷新秘密及明文网络风险均明确接受审查，不能宣称与HttpOnly/HTTPS等价。

## 6. 来源IP、限流与部署配置

client_address只用真实socket peer，格式无效拒绝。保持原所有阈值/时间窗口、用户名失败、机器主体、刷新及首次设置安装级限制；代理后的IP额度会汇总，多用户可能更早触发429。不从Host/Origin/假XFF分桶或关闭限流；日志来源只标连接对端，不声称真实终端IP。未来精确IP或阈值调整另审。

新安装format=2只保存策略/功能及安装/设置事实，不保存/学习域名、协议、代理地址；bootstrap及运行配置仍核对并仅生成一次。状态能力字段只是公开描述，不包含配置/秘密。新Compose移除两项变量，首次设置码及原功能组合保留。README给出HTTP/HTTPS访问示例，HTTP内存会话/刷新重登和明文提示；不要求填写协议开关、代理IP或额外端口。

三镜像及schema_version=4保持，新布局dockge-auto-v2，清单绑定版本、三个实际ID、原归档/YAML字节及SHA；原Maintainer/仅成功/7天请求保留不变。旧format1保留原HTTPS严格模式及测试，不自动改变既有bootstrap/域名绑定、密钥或数据库。新模板用于新format2实例，误用/混合状态拒绝且保留目录；既有实例向新策略的自动转换另审，不能通过清目录实现升级。

## 7. 验证与完整退出门槛

集中实现后执行原全部本地检查及十项隔离CI，原安全时间窗口/业务断言保持。新增检查至少包括：

| 范围 | 必须证明 |
| --- | --- |
| 配置/同源 | 无两项变量可初始化；Host/Origin HTTP/HTTPS、默认/非标准端口、IP/IPv6、重复/非法/null/跨源拒绝；双Host/双协议并发不串扰，无首次绑定 |
| 传输 | HTTPS Cookie响应绝不返回刷新/预登录秘密；HTTP memory绝无Set-Cookie、忽略Cookie；无显式头不回退Cookie；Cookie模式不消费memory头，错误模式/重复头拒绝，无依赖/CSRF/密码复核绕过 |
| 生命周期 | 两传输原预登录消费、刷新轮换/失效、改密、复核、撤销自己/管理自己、全局撤销/停用、依赖故障和限流；HTTP刷新丢响应/重复/竞争不自动重试，不污染HTTPS上下文 |
| 真实HTTP浏览器 | 使用非localhost域名经HTTP代理入口，实际isSecureContext=false、不启用insecure-origin-as-secure标志；无Web Locks仍首次设置/登录/页面内刷新/改密/复核/数据拒重/永久领取/设备与任务可用；整页刷新/新标签需重登；UUID备用路径实际运行 |
| 真实HTTPS浏览器 | 原Cookie/Web Locks/双标签页/安全Cookie/自然过期/迟到响应/未知写入与原全部身份兼容；HTTPS缺能力不降级；两协议同Host不同端口、独立登录和凭据隔离 |
| 秘密 | 请求/响应模式字段严格验证，memory Token仅私有内存、错误/缓存/日志/存储/跨窗口无秘密，能力获取失败不静默降级；HTTP提示明确且无额外确认弹窗 |
| 限流/转发 | 假Forwarded/XFF/Host/Proto不能改变peer或绕过原阈值，同代理额度汇总且故障拒绝 |
| 原业务/旧格式 | 原format1严格策略、全部数据/永久归属/心跳/任务及20表旧事实、普通PG账户、原32浏览器/全部SQL与清理继续通过；旧断言按旧模式保留，不用新模式删断言 |
| 最终制品 | 删除tag后加载原三镜像归档、ID/平台一致；只用制品YAML无两项变量，从空目录通过HTTP和HTTPS两入口验证首次设置/业务/同目录重建；原八处硬中断/材料不换保持 |
| 下载 | 原成功屏障/包秘密扫描/清理、四小文件实际下载、layout v2及精确版本/原包/YAML字节SHA绑定；不以#571旧v1包当新模式证明 |

使用已有隔离PG17/Redis/rootless DinD/TLS及测试镜像类别。CI外部代理可增加HTTP监听，但产品仍无Nginx；无本机浏览器/Docker安装、无Runner或系统库变更。新协议正负例必须真实HTTP验证，localhost安全例外或mock通过不能替代。新测试不采集原文DOM/截图/视频/trace或包含凭据的原始异常。

## 8. 风险、兼容和回退

HTTP无法保密/防MITM，内存刷新秘密可被页面脚本接触；HTTPS仍保留HttpOnly，不将二者宣传等价。新HTTP数据读取/原文/管理操作的授权仍完整，但实际链路内容可以被截获；页面提示并不能消除该风险。外部代理须保留Host，固定域名/代理白名单取消后的虚拟主机与网络边界由Nginx管理。

HTTP刷新重登和多标签页独立会话是有意行为；不以持久化秘密或不安全Cookie补体验。旧客户端/旧格式不自动获得HTTP认证，新header/响应模式显式区分。代理共享IP额度及并发请求上下文隔离风险按§7验证。新模式不改变权限、UUID、历史业务键、永久归属和任务人工核对。

未部署可撤回新制品，#571原format1包保持历史可用。新format2不能直接交给旧镜像；故障保留目录/密钥，关闭入口向前修复，不清库、改777、换键或破坏性降级。无业务数据库结构迁移，不操作已有库；旧实例策略转换不夹带实施。

## 9. 实施批次

AUTO-02A集中实现新配置/同源策略与双传输后端、前端HTTP内存会话/能力协商/UUID工具及本地与真实HTTP/HTTPS专项；保留原全部CI。A完整通过后AUTO-02B更新最终三镜像布局/成品YAML/README，运行原完整门槛和原归档冷导入/双入口/重建/下载核对后交付。不得把A源代码或旧附件当B完成。

本次只做架构方案，未安装依赖、生成业务代码/接口、建表或运行新测试；确认后按A→B推进，不为每个小断言单独重复全套构建。

## 10. 本次完整确认范围

完整确认覆盖本§1–10，替代b00eca3未批准的HTTPS-only版本：取消两项网络参数、request_host策略、HTTP memory头/响应及HTTPS原Cookie双传输、请求范围装配、来源IP汇总限流、能力字段、前端内存/刷新重登及HTTP明文提示、UUID备用实现、format2/layout v2、旧格式保护、A→B全部验收与回退。

不新增依赖/业务表/业务路由/RBAC权限/机器scope，不改本机或Runner，不操作真实主机/旧库、不部署生产。身份既有路径的memory传输扩展是明确的新安全契约，并非“无接口变化”；不包含浏览器持久凭据、HTTP普通Cookie、旧实例自动转换、真实客户端IP恢复、OAuth/多租户或BACKUP实现。

用户已确认HTTP登录和移除变量的需求，不再重复询问需求；待确认的是上述完整替代认证设计、明文风险、刷新重登体验与实施范围。未确认之前保留原签收实现。
