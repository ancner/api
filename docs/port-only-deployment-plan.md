# ADR-037：仅配端口、HTTP刷新保持登录（再次修订完整方案，待确认）

日期：2026-10-24。用户已明确移除两项网络变量、支持HTTP后台登录；对73dc4a3方案回复“HTTP刷新页面也要保持登录，请继续调整方案”。因此73dc4a3仅页面内存/刷新重登版本与b00eca3 HTTPS-only版本均未批准，由本完整§1–10替代。[上一版固定快照](https://git.anid.cn/ancner/api/-/blob/73dc4a3/docs/port-only-deployment-plan.md)保留。当前只调整方案，未修改程序、Compose、认证或已有安装，没有新测试通过结论。

## 1. 最终部署与使用体验

下载同一成功image_build的三镜像包/配套YAML，加载后仅选择网络端口映射。新模板删除两项网络变量，不换成另一组域名、协议或代理IP必填变量。前端使用相对API路径，外部Nginx正常upstream转发并保留原Host（含非标准端口）。允许从http://域名:端口和https://域名:端口访问后台，不绑定首次访问地址；程序不安装或管理用户的Nginx/证书。

首次管理员的一次性设置码仍保留，目录/权限/数据库/密钥仍自动准备；“只配端口”指网络参数，不引入默认管理员或移除首次设置授权。产品仍无内置Nginx，应用仅内部HTTP，PG/Redis不发布端口。默认映射127.0.0.1:8080:8000；操作者按其Nginx网络选择可达绑定地址/端口，不再向程序提供代理IP。

| 浏览器访问方式 | 自动选择的认证方式 | 用户体验 |
| --- | --- | --- |
| HTTPS | 现有Secure/HttpOnly/__Host- Cookie、CSRF及Web Locks | 保持现有刷新页面、同源标签页协调与登录恢复 |
| HTTP | 显式tab凭据传输，刷新秘密/CSRF受限存入本标签页sessionStorage，访问JWT仍只在内存 | 登录后正常整页刷新可恢复同一会话，页面内自动续期；不承诺新标签自动登录或跨浏览器长期记住登录 |

HTTP登录页和后台显示简短明文连接提示，不增加每次操作的确认弹窗。唯一新增浏览器存储例外是§5精确定义的HTTP会话恢复记录；不存密码、访问JWT、预登录秘密或业务原文，不使用localStorage/IndexedDB/URL/history.state/window.name，也不把秘密放进Query/Mutation/Zustand快照或跨窗口消息。HTTPS不写这份HTTP记录，不启用不安全Cookie或伪造安全上下文。

HTTP会明文传输设置码、密码、凭据和数据，可能被网络中间人读取或篡改；sessionStorage也可被同源脚本读取，不具备HttpOnly保护。哈希数据库密码、CSRF或前端加密包装不能补足HTTP传输加密。本功能是HTTP兼容与刷新保持能力，不宣称HTTP具备生产传输保密性；HTTPS仍推荐。用户确认的是使用需求，以下新增存储例外/协议/风险仍待完整方案确认。

## 2. 备选与推荐理由

| 方案 | 评估 |
| --- | --- |
| 固定Origin/代理IP，强制HTTPS | 原签收基线；与用户本次需求不符，不作为新模式 |
| 把Secure Cookie改成普通Cookie并绕过Web Locks | HTTP页面无法沿用现有安全上下文/跨标签页机制，容易产生共享Cookie竞争；不采用 |
| HTTP只用页面内存 | 上一版推荐，但用户要求刷新保持登录，故不再作为本版方案 |
| HTTP使用localStorage或普通共享Cookie | 前者超出标签页生命周期并扩大长期读取面；后者引入共享Cookie竞争，仍不采用 |
| HTTPS原Cookie + HTTP明确tab协议及sessionStorage恢复 | 推荐；能满足正常刷新保持，HTTP不共享Cookie；代价是JS可读的恢复秘密、存储故障和复制标签页边界需明确处理 |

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

只扩展既有路径的表示方式，不新增业务路由/权限/scope。HTTP方法、既有请求体及响应envelope保持。新appliance公开的GET /api/v1/setup/status增加非敏感authentication描述：policy="origin_scheme_v1"、https_transport="cookie"、http_transport="tab"、installation_id（原安装UUID）。前端先完成能力协商，再按该能力及自身location.protocol初始化认证；不能在协商前创建Cookie协调器而提前拒绝HTTP入口。旧格式/明确不支持的布局继续原Cookie方式，能力读取失败不得静默猜测或降级。

HTTPS默认Cookie方式不变，也可显式X-Session-Transport: cookie；必须HTTPS Origin，保留__Host-/Secure/HttpOnly/SameSite=Strict/Path=/、无Domain及原Web Locks十秒等待。HTTPS缺Web Locks仍按原规则拒绝，不回退tab，不把代理内部HTTP当公网HTTP，不开启development_cookie_insecure。

HTTP认证及需要刷新凭据的敏感操作必须显式X-Session-Transport: tab且Origin=http同源；静态/健康和首次设置不靠此标识获得身份，首次设置仍校验原设置码。选择依据是浏览器实际location.protocol与服务端已验证Origin，不是转发头。所有新秘密头单值、长度/规范校验；未知、重复、与Origin不匹配的传输标识返回400/AUTH_TRANSPORT_INVALID，绝不同时读取两种凭据来源。HTTP tab模式不消费、设置或清除任何认证Cookie，即使请求因同源浏览器行为附带旧Cookie；不声称Axios withCredentials=false即可彻底阻止同源Cookie发送。

| 既有操作 | tab请求与响应变化 |
| --- | --- |
| POST /api/v1/auth/context | 保留X-CSRF-Bootstrap: 1及空JSON；未登录返回data.transport="tab"、prelogin_token（原43字符）、csrf_token、expires_in；已有页面会话可用X-Refresh-Token取回原CSRF上下文，此时不签发新prelogin_token |
| POST /api/v1/auth/login | 原账号/密码JSON；X-Prelogin-Token携带原预登录秘密，X-CSRF-Token保持；成功原字段外增加transport="tab"及refresh_token（原rfr1格式85字符），CSRF仍返回；不设置/清除Cookie |
| POST /api/v1/auth/refresh | 空JSON、X-Refresh-Token和X-CSRF-Token；保持原单次轮换/撤销与有效期，成功响应原字段外增加transport="tab"及新refresh_token；不改变CSRF轮换语义 |
| POST /api/v1/auth/logout | 空JSON、X-Refresh-Token和X-CSRF-Token；原服务端会话撤销，data={}，不设置/清除Cookie |
| 改密、近期密码复核、撤销当前自身会话（含管理入口撤销自己） | 保留原Bearer/JSON/CSRF/资源权限；需要刷新凭据时仅从X-Refresh-Token读取，沿用原用例/同会话/未消费/有效期核对，不因tab模式跳过任何检查 |

X-Prelogin-Token仅登录读取；X-Refresh-Token仅明确需要凭据的操作读取；Cookie传输拒绝这些tab秘密头而不回显，tab传输不从Cookie补缺。缺秘密、无效或已撤销凭据、错CSRF、限流及依赖故障分别保持现有401/403/429/503和稳定错误语义。新AUTH_TRANSPORT_INVALID只表达协议选择问题，不泄露凭据或内部模式材料。原Cookie响应不得出现refresh_token/prelogin_token；现有机器离线OpenAPI范围不因浏览器扩展增加操作。

原refresh秘密本身仍使用现有随机生成、摘要存储与单次轮换，不发明自制加密包装或新Token种类；Cookie与显式头只是秘密的传输来源，不宣称数据库已有“会话传输类型”绑定。不新增会话列/表。服务端不得通过tab上下文把Cookie中的HttpOnly秘密转换成JSON，必须先显式提供对应秘密，所有原校验照常。

## 5. HTTP刷新保持：存储、恢复及中断协议

### 5.1 唯一存储例外

新format2的HTTP tab模式使用单个sessionStorage键`api.auth.http.tab.v1`，JSON记录最大4096字节，严格限定字段：version=1、installation_id、origin、revision、phase、operation_id、refresh_token、csrf_token。revision为有界非负安全整数，operation_id为安全随机UUIDv4；phase仅ready/refreshing/closing。refresh_token仍是原rfr1格式85字符，csrf_token仍是原规范43字符；安装UUID来自setup/status的authentication.installation_id公开字段，origin取浏览器实际location.origin。缺字段、未知字段/版本、超长、歧义JSON、格式错误或安装/源不匹配均不得用来恢复身份。

这是对原“秘密不进入浏览器存储”的明确HTTP专用例外，必须随本完整方案批准；不得悄悄应用到HTTPS。记录不包含密码、预登录秘密、访问JWT、显示名/权限、业务原文或无限期记住登录标志。不要宣称用JS可读取的密钥加密sessionStorage后具有HttpOnly效果。

HTTP访问JWT、预登录秘密及正在执行的凭据副本仍只在私有闭包，公共store只含状态/到期时间。扩展原Axios适配器严格白名单携带秘密头，错误不保留config/response/cause；存储解析错误不回显记录或原始异常。只读写/删除本应用精确键，不执行sessionStorage.clear()破坏同源其他应用数据。

### 5.2 正常登录与整页刷新

HTTP登录成功后，先校验完整响应并将新refresh/CSRF写成ready记录，再读回核对，最后把访问JWT交给内存会话并显示登录成功。写入失败不能显示已完成可恢复登录。新页面必须先取得匹配的能力/安装ID，再读取ready记录；恢复期间显示加载态、清空旧身份缓存，不能只凭浏览器记录显示管理员权限。

正常刷新时使用记录内原refresh/CSRF，调用现有刷新用例重新取得访问JWT并轮换刷新秘密；服务器验证原用户/会话/撤销/过期事实，成功后更新记录，保持同一个session UUID，不重复登录或创建管理员。不延长原空闲/绝对期限规则，不根据本地时间或存储中的角色认定授权。记录缺失、已过期、被撤销或损坏时转回登录。

### 5.3 消费前标记与未知结果

每次可能消费refresh的请求（包括页面内定时刷新和加载恢复）都须在发出请求前，用一次setItem把整个记录写为refreshing，携带新的operation_id/revision，并读回核对；无法落下标记则不发消费请求。成功收到并验证新secret后，只有当前代次、operation_id及存储快照仍匹配，才以一次setItem提交下一ready记录并启用新访问JWT。禁止迟到响应覆盖新登录/退出产生的记录。

刷新请求超时、响应丢失、页面关闭/重载或写入新ready失败时，refreshing不能回滚成旧ready。下次加载遇到refreshing/closing一律不重发旧秘密，清除本键并提示重新登录，避免把未知已消费凭据当安全重试。正常无在途刷新的F5应保持登录；在途未知结果、凭据撤销/过期或存储故障允许安全地要求重登，不承诺任何时刻都永不掉登录。

HTTP同标签页仍用串行队列/单飞处理刷新与需要refresh的敏感操作；不依赖Web Locks。pagehide取消在途、清除内存秘密但不删除已确认的ready记录；不在普通刷新/离开时发送服务端logout。BFCache恢复先丢弃旧内存身份并重新核对记录/服务器，不把冻结页面的旧JWT直接当有效身份。

### 5.4 退出与其他失效

明确退出须先将当前记录置closing并核对，再删除本键、清内存和缓存，随后使用已捕获的秘密执行原服务端logout。删除失败时closing仍不得用于恢复；写标记/清理受限须显示明确错误，不能声称已清除恢复凭据。退出响应未知不把旧记录恢复为ready，也不自动再次登录。改密成功、当前会话撤销、账号停用、明确认证失效及用户重新登录前，清除本应用记录；每个清理只针对原代次/操作，不删除新登录记录。

存储读取/写入异常或不可用时，HTTP保持登录能力明确不可用，不悄悄切到普通Cookie、localStorage或“成功但刷新即掉线”的另一模式。登录已提交但客户端无法保存或收到结果的会话不能宣称已撤销；保持原服务端绝对期限及现有会话管理，重新登录后可核对并撤销旧会话。不得提高有效期、跳过撤销或在429后无界重试以补体验。

### 5.5 标签页复制与恢复边界

普通新标签无恢复记录时独立登录，不通过跨窗口消息传递秘密；应用创建的新窗口使用noopener，避免opener复制sessionStorage。浏览器“复制标签页”及部分恢复行为可能复制已有记录，不能保证它们拥有不同秘密；若同一refresh在复制页竞争，仍由原单次轮换/重放检测裁决，失败页需重登，相关会话可能按原规则失效。不得放宽重放检测、共享新secret或宣称所有复制标签页都能自动恢复。

关闭/恢复浏览器的行为受浏览器控制，不承诺关闭时服务端立即撤销或一定擦除磁盘；真正退出使用原logout，服务端期限/停用/撤销始终生效。业务编号/未知结果规则保持，恢复登录或重登绝不自动重发数据提交、领取、任务或人工结案。

### 5.6 HTTP业务编号与技术依据

HTTP不能依赖crypto.randomUUID或Web Locks。三个现有编号入口（提交、领取、建任务）统一使用UUIDv4工具：优先原randomUUID，否则用crypto.getRandomValues取16随机字节并设置版本/变体位；无安全随机源明确拒绝，不使用Math.random/时间戳。后端UUID/判重/幂等协议不变，无新依赖。

[MDN sessionStorage](https://developer.mozilla.org/en-US/docs/Web/API/Window/sessionStorage)说明其按源/标签页划分、跨刷新保留、opener可能复制及存储受策略限制；因此本方案限定恢复记录并单列复制/故障边界。[MDN Web Locks](https://developer.mozilla.org/en-US/docs/Web/API/Web_Locks_API)与[安全随机值](https://developer.mozilla.org/en-US/docs/Web/API/Crypto/getRandomValues)说明HTTP下相关能力差异；[Cookie规则](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Set-Cookie)解释Secure/__Host-限制。以上只是能力依据，真实HTTP及重载恢复仍须专项验收。

## 6. 来源IP、限流与部署配置

client_address只用真实socket peer，格式无效拒绝。保持原所有阈值/时间窗口、用户名失败、机器主体、刷新及首次设置安装级限制；代理后的IP额度会汇总，多用户可能更早触发429。不从Host/Origin/假XFF分桶或关闭限流；日志来源只标连接对端，不声称真实终端IP。未来精确IP或阈值调整另审。

新安装format=2只保存策略/功能及安装/设置事实，不保存/学习域名、协议、代理地址；bootstrap及运行配置仍核对并仅生成一次。状态能力字段只是公开描述，不包含配置/秘密。新Compose移除两项变量，首次设置码及原功能组合保留。README给出HTTP/HTTPS访问示例，HTTP标签页恢复/正常刷新保持及异常重登边界、明文提示；不要求填写协议开关、代理IP或额外端口。

三镜像及schema_version=4保持，新布局dockge-auto-v2，清单绑定版本、三个实际ID、原归档/YAML字节及SHA；原Maintainer/仅成功/7天请求保留不变。旧format1保留原HTTPS严格模式及测试，不自动改变既有bootstrap/域名绑定、密钥或数据库。新模板用于新format2实例，误用/混合状态拒绝且保留目录；既有实例向新策略的自动转换另审，不能通过清目录实现升级。

## 7. 验证与完整退出门槛

集中实现后执行原全部本地检查及十项隔离CI，原安全时间窗口/业务断言保持。新增检查至少包括：

| 范围 | 必须证明 |
| --- | --- |
| 配置/同源 | 无两项变量可初始化；Host/Origin HTTP/HTTPS、默认/非标准端口、IP/IPv6、重复/非法/null/跨源拒绝；双Host/双协议并发不串扰，无首次绑定 |
| 传输 | HTTPS Cookie响应绝不返回刷新/预登录秘密；HTTP tab绝无Set-Cookie、忽略Cookie；无显式头不回退Cookie；Cookie模式不消费tab头，错误模式/重复头拒绝，无依赖/CSRF/密码复核绕过 |
| 生命周期 | 两传输原预登录消费、刷新轮换/失效、改密、复核、撤销自己/管理自己、全局撤销/停用、依赖故障和限流；HTTP刷新丢响应/重复/竞争不自动重试，不污染HTTPS上下文 |
| 真实HTTP浏览器 | 使用非localhost域名经HTTP代理入口，实际isSecureContext=false、不启用insecure-origin-as-secure标志；无Web Locks仍首次设置/登录/页面内刷新/改密/复核/数据拒重/永久领取/设备与任务可用；正常F5/页面内续期后F5恢复同一session且不重新POST login；新标签独立/复制竞争边界及UUID备用实际运行 |
| 真实HTTPS浏览器 | 原Cookie/Web Locks/双标签页/安全Cookie/自然过期/迟到响应/未知写入与原全部身份兼容；HTTPS缺能力不降级；两协议同Host不同端口、独立登录和凭据隔离 |
| 秘密/存储 | HTTP只允许精确sessionStorage恢复记录；密码/访问JWT/预登录/业务原文不存，HTTPS无该记录，其他缓存/日志/存储/跨窗口无秘密；严格字段/长度/安装与源校验、额度/禁用/写失败/清理失败均不静默降级 |
| 重载/故障 | 验证ready正常重载、refreshing请求前/服务器消费后/保存新ready前真实重载或进程退出；旧秘密绝不重发；退出后F5不恢复、迟到响应不覆盖新记录、BFCache/复制页竞争及撤销/过期后重登，最终SQL会话/旧refresh消费核对 |
| 限流/转发 | 假Forwarded/XFF/Host/Proto不能改变peer或绕过原阈值，同代理额度汇总且故障拒绝 |
| 原业务/旧格式 | 原format1严格策略、全部数据/永久归属/心跳/任务及20表旧事实、普通PG账户、原32浏览器/全部SQL与清理继续通过；旧断言按旧模式保留，不用新模式删断言 |
| 最终制品 | 删除tag后加载原三镜像归档、ID/平台一致；只用制品YAML无两项变量，从空目录通过HTTP和HTTPS两入口验证首次设置/业务/同目录重建；原八处硬中断/材料不换保持 |
| 下载 | 原成功屏障/包秘密扫描/清理、四小文件实际下载、layout v2及精确版本/原包/YAML字节SHA绑定；不以#571旧v1包当新模式证明 |

使用已有隔离PG17/Redis/rootless DinD/TLS及测试镜像类别。CI外部代理可增加HTTP监听，但产品仍无Nginx；无本机浏览器/Docker安装、无Runner或系统库变更。新协议正负例必须真实HTTP验证，localhost安全例外或mock通过不能替代。新测试不采集原文DOM/截图/视频/trace或包含凭据的原始异常。

## 8. 风险、兼容和回退

HTTP无法保密/防MITM，sessionStorage刷新秘密可被页面脚本读取和外传；HTTPS仍保留HttpOnly，不将二者宣传等价。新HTTP数据读取/原文/管理操作的授权仍完整，但实际链路内容可以被截获；页面提示并不能消除该风险。外部代理须保留Host，固定域名/代理白名单取消后的虚拟主机与网络边界由Nginx管理。

HTTP正常刷新保持是本次目标；refreshing未知结果、存储故障或失效时要求重登。sessionStorage为明确限缩的凭据存储例外，不扩展为localStorage长期记住登录或普通共享Cookie。复制标签页不承诺无竞争恢复。旧客户端/旧格式不自动获得HTTP认证，新header/响应模式显式区分。代理共享IP额度及并发请求上下文隔离风险按§7验证。新模式不改变权限、UUID、历史业务键、永久归属和任务人工核对。

未部署可撤回新制品，#571原format1包保持历史可用。新format2不能直接交给旧镜像；故障保留目录/密钥，关闭入口向前修复，不清库、改777、换键或破坏性降级。无业务数据库结构迁移，不操作已有库；旧实例策略转换不夹带实施。

## 9. 实施批次

AUTO-02A集中实现新配置/同源策略与双传输后端、前端HTTP标签页恢复/消费前标记/能力协商/UUID工具及本地与真实HTTP/HTTPS专项；保留原全部CI。A完整通过后AUTO-02B更新最终三镜像布局/成品YAML/README，运行原完整门槛和原归档冷导入/双入口/重建/下载核对后交付。不得把A源代码或旧附件当B完成。

本次只做架构方案，未安装依赖、生成业务代码/接口、建表或运行新测试；确认后按A→B推进，不为每个小断言单独重复全套构建。

## 10. 本次完整确认范围

完整确认覆盖本§1–10，替代b00eca3的HTTPS-only及73dc4a3的仅页面内存两个未批准版本：取消两项网络参数、request_host策略、HTTP tab头/响应及HTTPS原Cookie双传输、请求范围装配、来源IP汇总限流、能力/安装ID字段、HTTP精确sessionStorage记录、正常刷新恢复/未知消费与退出标记/故障重登、HTTP明文提示、UUID备用实现、format2/layout v2、旧格式保护、A→B全部验收与回退。

不新增依赖/业务表/业务路由/RBAC权限/机器scope，不改本机或Runner，不操作真实主机/旧库、不部署生产。身份既有路径的tab传输扩展是明确的新安全契约，并非“无接口变化”；除§5精确HTTP sessionStorage记录外，不包含其他浏览器持久秘密、长期记住登录、HTTP普通Cookie、旧实例自动转换、真实客户端IP恢复、OAuth/多租户或BACKUP实现。

用户已确认移除变量、HTTP登录及正常刷新保持需求，不再重复询问需求；待确认的是上述完整替代认证/存储例外、明文与JS读取风险、故障/复制标签页边界及实施范围。未确认之前保留原签收实现。
