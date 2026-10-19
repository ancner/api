# P7 首批机器接入契约方案（ADR-028已批准）

日期：2026-10-19。**用户已对6f0abfe完整§1–12明确回复“批准完整方案，按 A→B 实施并验收”。P7-00已退出，A/52de4c9/#453与B/7392d4d/#454均已八项完整签收，本次A→B全部完成；实际证据仅见状态中心。** 当前功能基线为251ef17/#444及文档交接6f4754c。实际状态唯一见[PROJECT_STATUS.md](../PROJECT_STATUS.md)，规范见[AGENTS.md](../AGENTS.md)。

## 1. 已确认需求与边界

用户明确选择进入P7，随后确认：

1. 调用方是已知团队程序或设备，由管理员预先创建主体和发放凭据。
2. 范围是现有机器能力：数据提交/自身查询领取、设备心跳和任务，按精确scope分别授权。
3. 暂无第三方登录、委托授权或指定API Key格式的需求，优先评估复用现有API Token。

因此首批的“开放”是对已知调用方固化现有机器契约，**不代表开放公网、匿名访问、公众注册、合作方租户隔离或管理API机器化**。仍为单租户；设备必须独立台账/主体。后台管理继续使用原人类会话、RBAC、范围和近期复核。

本方案先经三项需求确认，再由用户对完整§1–12另行明确批准。授权包含本方案中的离线制品、兼容检查及CI验收，不包含新增接口、表、权限、依赖或部署。

## 2. 审查时源码现状与缺口（实施前基线）

| 核对项 | 审查时事实 | 本次P7补齐目标 |
| --- | --- | --- |
| 认证 | apt1不透明凭据；服务端保存完整凭据的SHA-256摘要，恒定时间比较；JWT用于原有人类会话 | 明确机器凭据说明，避免把apt1误写成JWT或OAuth2 |
| 生命周期 | Token默认30天，可选1–90天；新Token单次交付，存在撤销/主体启停/动态权限交集 | 固化签发前提、手动更替和撤销后的调用方行为，不增加刷新协议 |
| 授权 | 当前主体权限∩Token scope∩机器允许权限，任务/心跳还要求设备绑定；原文独立 | 操作级scope、资源边界、组合权限和功能开关矩阵 |
| 路由 | 下节21项已存在操作，部分路径兼供人类，机器能力受应用层独立检查 | 明确“机器契约子集”与管理面排除项，不误将路由存在当机器可用 |
| 运行时文档 | app工厂明确docs_url/redoc_url/openapi_url均为None | 保持在线文档关闭，先提供仓库内离线契约 |
| 描述方式 | Route大量手动解析Request并返回JSONResponse，未声明response_model | 不把未核对的自动生成结果当完整请求/响应契约；显式建模并对照行为 |
| 现有说明 | 已有程序数据指南和设备任务指南，分散描述了恢复与scope规则 | 提供一个机器入口索引及可自动检查的契约基线 |
| 兼容保障 | 既有HTTP/PG/HTTPS已验收；没有独立机器OpenAPI制品/契约漂移门槛 | 把已有承诺固定为可审查制品，并关联真实响应与拒绝场景 |

证据：[app工厂](../backend/src/api_platform/bootstrap/app.py)、[Token规则](../backend/src/api_platform/application/identity_tokens.py)、[凭据格式](../backend/src/api_platform/infrastructure/credentials.py)、[摘要适配](../backend/src/api_platform/infrastructure/token_security.py)、[机器限流](../backend/src/api_platform/infrastructure/token_limiter.py)、[传输层](../backend/src/api_platform/presentation/identity.py)、[数据指南](program-data-integration.md)、[任务指南](device-task-integration.md)。以上保留形成提案时的只读核对；后续A/B已经实施并签收，实际结果唯一见状态中心，不把历史缺口当成当前待办。

## 3. 首批操作白名单（21项／19条路径）

以下是拟纳入离线机器契约的现有操作，**不是新增网络防火墙或路由授权规则**。`I`=既有身份资源；`D`=数据功能；`C`=数据与领取功能；`H`=设备及心跳；`T`=设备及任务。所有功能开关仍保持原默认值，不因契约存在而开启。设备/任务仍要求身份资源；任务还需已注册独立密钥，但不依赖D或H。

| 方法 | 完整路径 | 最小机器scope（逗号表示同时需要） | 事实范围／开关 |
| --- | --- | --- | --- |
| GET | /api/v1/me | profile.read | 当前主体；I；不是其他调用的强制前置 |
| GET | /api/v1/data-types | data.type.read | 已授权类型目录，非业务原文；D |
| GET | /api/v1/data-types/{type_id} | data.type.read | 类型详情；D |
| POST | /api/v1/data-records | data.submit | 当前主体提交；D |
| GET | /api/v1/data-records | data.read | 自身源记录及原提交编号核对；D |
| GET | /api/v1/data-records/{record_id} | data.read | 自身元数据；D |
| GET | /api/v1/data-records/{record_id}/payload | data.payload.read | 自身原文，独立权限；D |
| GET | /api/v1/data-statistics/records | data.read | 自身有界只读统计；D |
| POST | /api/v1/data-claims | data.claim | 自身永久领取终态；C |
| GET | /api/v1/data-claims | data.claim.read | 自身历史/原请求编号核对；C |
| GET | /api/v1/data-claims/{claim_id} | data.claim.read | 自身终态详情；C |
| GET | /api/v1/data-claims/{claim_id}/payload | data.claim.payload.read | 自身已分配原文；C |
| GET | /api/v1/data-statistics/claims | data.claim.read | 自身有界统计；C |
| POST | /api/v1/device-heartbeats | device.heartbeat | 绑定设备自身，仅观测；H |
| GET | /api/v1/device-tasks | task.read | 绑定设备自身，禁止传device_id；T |
| GET | /api/v1/device-tasks/{task_id} | task.read | 自身任务元数据；T |
| GET | /api/v1/device-tasks/{task_id}/payload | task.read, task.payload.read | 自身已交付input或已有result；reconciliation始终不对机器开放；T |
| POST | /api/v1/device-task-pulls | task.read, task.pull | 自身永久拉取回执；T |
| GET | /api/v1/device-task-pulls/{pull_id} | task.read | 自身原pull_id核对；T |
| POST | /api/v1/device-tasks/{task_id}/starts | task.read, task.execute | 原交付、同实例规则；T |
| POST | /api/v1/device-tasks/{task_id}/reports | task.read, task.execute | 原实例/不可覆盖报告；T |

共13个现有scope：profile.read、data.type.read、data.submit、data.read、data.payload.read、data.claim、data.claim.read、data.claim.payload.read、device.heartbeat、task.read、task.payload.read、task.pull、task.execute。它们不是一个默认全选权限包；读取、写入和原文仍分别授予。数据原文scope不被擅自附加data.read前置；任务原文则按既有规则同时要求task.read。

明确排除机器契约：登录/刷新/退出/密码复核/密码修改，会话、用户/角色/权限/Token管理、安全审计，类型创建/修订/激活/暂停，数据发布/撤回/发布统计，设备创建/改名/启停、在线快照，以及任务创建/取消/人工核对。不要按URL前缀整组导出，例如task GET可纳入但同组人类POST不能混入。排除契约不改变人类既有访问，也不是删除内部路由。

## 4. 认证推荐与备选

**推荐复用既有API Token，保持运行时认证/授权不变。** 机器使用Authorization中的Bearer apt1，不模拟Cookie登录，不调用JWT刷新；不增加X-API-Key、query token、cookie或其他令牌入口。Token格式和摘要算法、有效期、scope交集、绑定和撤销规则都不改。

| 备选 | 当前代价／结论 |
| --- | --- |
| 现有apt1 | 已有单次交付、摘要验证、精确scope、撤销和完整验收；符合本次明确需求，推荐 |
| 另建API Key体系或更名apt1为新凭据 | 重复签发/撤销/存储与安全评估；当前没有格式兼容需求，不纳入首批 |
| OAuth2／OIDC | 用户暂无委托授权/第三方登录需求；额外引入授权服务器或协议边界，不纳入首批 |
| 让程序复用后台Cookie/JWT流程 | 混淆人类会话及近期复核边界，不作为机器接入方式 |

签发仍由有权限的人类通过既有管理流程操作，不新增程序自助签发/刷新。更替为人工签发同一稳定主体的新Token、受控交付、确认切换后撤销旧Token；不规定新的自动轮换服务或重叠窗口。撤销/停用不更换数据/任务归属，设备重启用不恢复旧凭据。

当前机器限流为每Token每分钟120次，加容量20、每秒补充2的突发桶；Redis故障拒绝，不降为无限制。现有429提供保守Retry-After=900秒，首批照实描述，不改为理论补桶时间。这个每Token规则不是全局容量、客户配额或1000设备SLA；网络暴露和生产边界仍由P8另审。

## 5. 推荐契约制品及文档方式

批准后新增仓库内 **docs/contracts/machine-api-v1.openapi.json**，使用OpenAPI 3.1.0；完整路径保留/api/v1，servers只用相对根路径，不嵌入真实主机、连接串或凭据。`info.version`拟为1.0.0，代表契约修订，不新增运行时版本前缀。另加一份简短的机器接入索引，链接现有两份详细指南，不重复维护另一套业务说明。

认证描述采用`type: http`、`scheme: bearer`、`bearerFormat: apt1`，security引用使用空数组；不声明JWT、OAuth2流程或不存在的tokenUrl。项目用`x-required-scopes`列出必须同时具备的既有动作，`x-principal-constraint`描述设备绑定/自身范围，`x-feature-gates`描述必要开关；这些扩展不代替后端鉴权。`bearerFormat`只是格式提示，扩展的工具支持可能不同；依据[OpenAPI 3.1.0官方规范的Security Scheme、Security Requirement与Specification Extensions](https://spec.openapis.org/oas/v3.1.0.html#security-scheme-object)。项目选择空数组不是声称其他取值被标准一律禁止。

每个operationId显式、唯一、稳定，不用Python函数名自动推导；纳入精确请求/query/path、成功和错误envelope、真实HTTP状态、响应头、范围/开关、敏感性和恢复语义。不同接口的原文结构分别建模：数据原文在data本身，任务原文为data.task_id/kind/payload，不统一改DTO。GET原文可能产生审计，不能描述成完全无副作用或任意自动重试。

固定元数据响应不混入原文/密钥/nonce；业务JSON对象的内容边界仍由类型规则/服务端校验决定，不造预设业务字段。字段required/null、UTC时间、枚举、整数、页码/上限、数字安全范围、UUID规范按现有各接口逐项核对；不把所有UUID入参一刀切为UUIDv4，不把每条路径的未知query/GET body行为一刀切改为拒绝。

保持/docs、/redoc、/openapi.json在线入口关闭；不在Nginx挂载制品，不提供交互Try it out、SDK生成、下载接口或公开发布包。制品在现有私有仓库版本管理，无真实凭据示例或私有Generic包上传。

## 6. 已批准兼容与版本政策

- `/api/v1`现有路径、方法、字段、大小、成功/错误码、资源归属、scope与恢复语义作为首个基线，不借契约建设整理或改变它们。
- 删除/重命名、必填新增、范围/权限或幂等变化、字段类型/null变化、错误语义变化以及枚举扩展，必须先分析全部已知调用方和前端严格解析，再走审查；不能把新增字段或枚举自动当成兼容。
- 请求保持服务端现有严格校验。固定响应元数据按当前结构冻结并防止混入敏感字段；不要求本轮放宽现有前端strict schema。业务JSON/受控投影等开放对象须和固定元数据明确区分。
- 文档纠错可修订契约版本但必须说明对照证据；行为未实现不能靠修改文档宣称已支持。制品版本与业务revision、task_version、迁移号不同。
- 将来需要破坏性行为时另提交版本与迁移方案；不在本轮生成v2、不虚构弃用日期、兼容天数、SDK或客户SLA。真实调用方未就绪，不宣称已完成外部兼容认证。

## 7. 恢复语义不能被文档或工具弱化

| 类别 | 必须沿用的语义 |
| --- | --- |
| 数据提交 | 创建前保存submission_id；重复编号/业务重复拒绝；未知结果先按原编号只读核对，404不证明未提交 |
| 永久领取 | request_id固定原终态，空终态也永久；不换号追补或重新分配；原文丢失只取回原结果 |
| 任务 | task/pull/delivery/instance/report编号持久保存；未知和迟到证据保留在途；外部动作不明时停止自动执行、人工核对 |
| 心跳 | 显式遥测、仅展示；丢响应可等下一计划周期发送新的心跳，不扩展为业务POST自动重试 |
| 原文 | 独立scope、当前授权重验及审计，显式读取；不进入通用缓存/日志、制品样例或报告 |

不新增Idempotency-Key头、自动重试包装、租约回收、转派或Webhooks。契约扩展属性可标注“只读核对／显式原文／下一遥测周期／禁止自动写重试”，但不提供通用重试实现。数据请求64 KiB、领取/心跳/任务16 KiB及任务载荷8 KiB等既有限额按各路径表达，不统一改成一个上限。

## 8. 依赖、实现边界与验收方法

推荐首批不新增依赖、表、索引、缓存、权限、路由、后台页面或运行时配置。制品显式建模，以现有Python/Node标准库及已安装测试工具检查；不增加OpenAPI生成服务或全局命令。静态检查至少覆盖有效JSON、内部引用、operationId唯一、21操作/19路径白名单、13scope及AND组合、feature gates、敏感字段、错误/头部描述、源码路由和声明模型字段的漂移。

通用OpenAPI/JSON Schema验证器不在本方案授权安装范围。项目自检只保证约定的结构/类型/必填/枚举/界限等已实现子集，**不得称为完整OpenAPI标准认证**；如后续外部工具兼容需要新依赖，先单独说明并审查。静态JSON/schema不能证明RBAC、并发、不重复或未知结果，必须关联现有真实行为验收。

行为核对复用现有HTTP/真实PG及B17–B23合成流程的脱敏断言，按21操作逐项核对成功返回与关键拒绝；确需新增覆盖时集中补同一批，不重复复制整个设备/领取生命周期。至少覆盖所有scope缺失、非绑定设备、跨主体404/范围拒绝、task-only Token不能/me、关闭入口、失效/撤销、限流/不可用、无原文scope、敏感字段不出元数据，以及编号重放/冲突/未知结果规则。

CI仅在原既有任务内增加契约检查和必要测试资产，不变镜像、网络、TLS、权限、资源与安全等待，不新增Runner服务或制品公开上传。原数据→领取→设备→心跳→任务的顺序、每批原事实/最终SQL与20表摘要、最后身份/容器及资源清理必须继续通过；实际调用方INT-01和容量仍独立待验。

## 9. 分批与退出门槛

| 批次 | 前置 | 交付及退出标准 |
| --- | --- | --- |
| P7-00审查 | P6-05/#444完整退出、用户选择P7 | 三项需求确认、源码盘点、完整本方案含范围/备选/风险/兼容/验证/回退；6f0abfe完整方案已明确批准，P7-00退出 |
| P7-01A离线契约 | 用户明确批准ADR-028完整§1–12 | 21操作制品/13scope与精确限制、接入索引、离线漂移/秘密检查；项目质量及所需完整CI通过；不开放在线入口 |
| P7-01B行为绑定 | A完整退出 | 操作覆盖与真实响应/拒绝/恢复核对、原全部HTTP/PG/HTTPS/SQL/容器/清理通过；才签收本次机器契约范围 |
| INT-01 | 实际调用方及获授权隔离环境就绪 | 验证真实程序自身凭据管理、持久恢复记录与外部执行行为；不以合成测试代替 |

文档审查阶段只运行源码/结构/链接/授权一致性检查，不为此启动全套服务CI。A/B的完整实际计数只在状态中心记录，不能把矩阵当已通过结果。

## 10. 风险与控制

| 风险 | 控制与剩余限制 |
| --- | --- |
| 文档白名单被误当网络隔离 | 明确仅契约子集，不改变后端人类入口或网络；真实暴露/P8另审 |
| apt1被误当JWT／OAuth2／无期限Key | 固化真实格式、1–90天、管理员签发/撤销和不刷新规则，不新造体系 |
| 漂移检查只验证自己写的schema | 同时核对源码/请求字段及真实HTTP响应、权限拒绝、原事实；不宣称静态检查证明并发正确 |
| 统一schema消除业务差异 | 保留独立原文、每路径限额、scope组合、UUID和未知结果规则；有差异先记录，不改运行时凑文档 |
| “新增字段必兼容”破坏严格客户端 | 已知前端和调用方一起评估；不静默放宽解析或扩scope |
| 凭据或敏感样例进仓库/报告 | 无真实Token、密钥、域名连接信息或业务载荷；固定安全诊断，原秘密报告限制保持 |
| 机器契约被当生产就绪 | 开关默认关闭，实际调用方未就绪，P8指标/生产仍暂缓，不承诺QPS或SLA |

## 11. 回退与重审

制品/检查不改数据库或认证行为。若制品不正确，撤回其作为当前接入基线的推荐、标记受影响契约版本并修正，再恢复检查；不删除既有业务事实，不回退已用迁移，不关掉权限断言让CI变绿。已有调用方使用后仍保留历史制品和变更说明，不能删除旧承诺代替兼容评估。

出现公众/外部合作方、多租户隔离、自助注册、委托授权/OIDC、指定Key格式、凭据刷新/自动轮换、新scope、管理API机器化、Webhook交付、SDK自动生成、网络公开或在线文档等需求时重审，不由本批准自动覆盖。

## 12. 完整批准范围与接续

推荐批准§1–11所述：对已知团队程序/设备，以现有apt1及精确scope，固化21操作/19路径、13scope的机器契约；仅新增仓库内OpenAPI 3.1.0 JSON制品、接入索引和现有工具下的漂移/秘密/真实行为验收，按P7-01A→B分批退出。保持所有原认证、授权、DTO、限流、幂等、永久归属、任务未知人工核对、默认开关与完整兼容门槛。

不新增依赖、表、索引、缓存、权限、HTTP接口、前端或配置；不改变宿主/Runner/镜像权限/TLS/生产，不实现OAuth2/OIDC、新API Key体系、Webhook、SDK、执行器、通用重试、在线文档或公网发布。用户三项回复先确认需求与评估方向，随后已对6f0abfe完整§1–12明确回复**“批准完整方案，按 A→B 实施并验收”**。A已由52de4c9/#453八项完整验收，B已由7392d4d/#454完整签收，本次范围全部完成，不重复请求确认；实际结果唯一见状态中心。
