# 程序数据闭环接入指南

本文将现有数据提交、查询、手动发布和永久领取契约串成接入流程，供团队内部设备或程序使用。不新增API、SDK、自动重试策略或设备身份体系；实际阶段、验收和限制唯一见[项目状态](../PROJECT_STATUS.md)。后台操作见[团队指南](team-data-workspace-guide.md)，完整规则见[数据说明](data-platform-usage.md)和[永久领取说明](permanent-claims-usage.md)。

## 1. 接入前准备

由授权人员在获准的隔离环境准备服务、迁移、数据密钥及绑定，显式启用数据能力；需要领取时还须显式启用领取能力。`API_DATA_ENABLED`和`API_DATA_CLAIMS_ENABLED`均默认false，本文不要求更改环境或部署生产。根目录普通Compose不等于已经启用这些能力，也不提供生产HTTPS。

管理员在后台创建、核对并激活类型，向调用方提供类型UUID和冻结规则。类型代码、显示名称不能代替请求中的`type_id`。数据可以是不同结构，但载荷必须符合对应类型；没有通用的预设业务字段。首次激活后定义不可修改，暂停不能解除冻结。

程序使用所属稳定用户主体的API Token。`api_user`机器账号没有交互登录密码；由有权限的人类操作者通过现有管理流程签发Token，经受控秘密渠道一次性交付。不要让程序模拟Cookie登录，也不要为每次请求创建用户或Token。

## 2. Token与最小调用范围

只为实际需要的调用选择scope。账号当前权限、Token签发scope及机器允许目录共同限制访问；有scope不等于拥有他人数据的读取权。

| 程序用途 | 所需scope | 范围 |
| --- | --- | --- |
| 自身身份核对 `GET /api/v1/me` | `profile.read` | 当前主体；不是所有数据调用的必选前置 |
| 类型目录 `GET /api/v1/data-types` /详情 `GET /api/v1/data-types/{type_id}` | `data.type.read` | 已授权类型目录；不能修改或激活类型 |
| 提交数据 | `data.submit` | 以当前主体提交，不能指定其他owner |
| 核对提交/查询源记录 | `data.read` | 仅所属主体的源记录 |
| 读取源记录原文 | `data.payload.read` | 独立于元数据读取，仍仅所属主体 |
| 领取一次 | `data.claim` | 以当前主体领取一条 |
| 核对领取/自身历史/详情 | `data.claim.read` | 仅所属主体的领取终态 |
| 读取已分配原文 | `data.claim.payload.read` | 独立权限，且必须是自身已分配结果 |
| 显式心跳（第9节） | `device.heartbeat` | 仅绑定设备自身观测，不含资料/数据/领取权 |

提交客户端通常需要`data.submit`加`data.read`以自行核对未知结果；领取客户端通常需要`data.claim`加`data.claim.read`，实际要消费原文才增加`data.claim.payload.read`。若调用方缺少核对权限，交由具备相应范围的人员核对，不临时绕过权限。旧Token不会随新功能自动扩权；Token撤销后不可恢复。

以下是HTTP请求模板，尖括号文字必须替换，不能原样发送。使用获准环境的HTTPS地址和常规证书验证，Bearer原文从受控秘密配置读取，不放在URL、命令参数、日志或版本库。数据接口不以Cookie代替Bearer；程序无需执行浏览器的CSRF/context/refresh流程。

```http
Authorization: Bearer <受控渠道取得的API Token>
Content-Type: application/json
```

`Content-Type`用于JSON写入。服务器正常JSON响应与错误采用统一envelope/no-store；调用方同时核对HTTP状态、`code`和结果内容，不能仅因收到JSON就判定成功。错误语义见`data.error_code`。诊断时保留响应头`X-Request-ID`，不记录敏感请求体或完整响应。

## 3. 提交数据并核对结果

发送前生成随机UUIDv4作为`submission_id`，与当前主体、`type_id`及本次操作建立可恢复关联；编号不能包含Token或业务原文。调用方如何可靠保留操作关联由自身受控系统负责，不要靠敏感请求日志恢复。

```http
POST /api/v1/data-records
```

```json
{
  "type_id": "<管理员提供的类型UUID>",
  "submission_id": "<本次提交的UUIDv4>",
  "payload": {}
}
```

这里的空`payload`只标明JSON对象位置，不保证能通过类型校验；实际内容按冻结规则填写。完整请求UTF-8上限64KiB，拒绝重复JSON键、非法Unicode、非有限数字和不安全整数。不要用浮点承载必须精确保存的长编号。

成功HTTP 201，`data`为源记录元数据，含`id`、`type_id`、`owner_id`、`submission_id`、`created_at`和`projection`；不会在此交付原文。记录`data.id`供后续查询或授权发布使用。

遇到网络中断、超时、503或损坏的成功响应，结果未知。用同一主体和原编号只读核对：

```http
GET /api/v1/data-records?submission_id=<原提交UUIDv4>&page=1&page_size=20
```

成功HTTP 200，`data.items`与`data.total`是当前可见结果。查到后核对类型、主体和编号；未查到不能证明旧写入已回滚或不会稍后提交。不要自动换编号或重发POST。源记录提交不提供“相同编号重放返回原成功”的保证：重复编号返回409 `DATA_SUBMISSION_CONFLICT`；相同业务身份按类型规则返回409 `DATA_DUPLICATE`，不覆盖、不透露已有记录编号。

普通元数据详情使用`GET /api/v1/data-records/{record_id}`。确有独立原文权限时使用`GET /api/v1/data-records/{record_id}/payload`；其成功`data`就是业务JSON对象，不能当成普通元数据写入通用缓存。

## 4. 发布是单独的人工动作

提交成功不会自动成为可领取数据。超级管理员按既有后台流程核对并手动发布；机器Token不能发布，也不能代替管理员的近期密码复核。

同类型按冻结判重规则，跨提交者也只能固定一条代表记录。源入库`owner`范围允许不同提交者各自保留同业务内容，不代表它们能分别发布或重复分配。发布或撤回不更换代表；已分配数据不可撤回。具体发布版本与冲突语义见[永久领取说明](permanent-claims-usage.md#发布管理)。

## 5. 领取、核对与取回原文

发送前独立生成并保留随机UUIDv4的`request_id`，不要把HTTP诊断响应头`X-Request-ID`当作领取编号。一次请求只领取一条，不能传owner、数量或代领主体。

```http
POST /api/v1/data-claims
```

```json
{
  "type_id": "<类型UUIDv4>",
  "request_id": "<本次领取的UUIDv4>"
}
```

完整请求最多16KiB。新终态HTTP 201，`data`含`id`（领取结果编号）、`request_id`、`type_id`、`outcome`、`record_id`、`created_at`：

- `allocated`：永久分配成功，`record_id`非空；本响应不交付原文。
- `no_candidate`：本次没有分配，`record_id`为null，也是永久终态。跳锁可能使本次没有候选，不代表全局库存为空。

同主体、同编号和同类型的已确认结果重放返回HTTP 200及原终态；换类型会返回409 `DATA_CLAIM_REQUEST_CONFLICT`。这项服务端幂等契约不是客户端对未知结果自动重发的许可：网络异常时仍先只读核对。

```http
GET /api/v1/data-claims?request_id=<原领取UUIDv4>&page=1&page_size=20
GET /api/v1/data-claims/{claim_id}
GET /api/v1/data-claims/{claim_id}/payload
```

前两个入口返回自身结果元数据，最后一个独立授权并显式交付原文。`claim_id`使用领取响应的`data.id`，不是`request_id`、源`record_id`或类型编号；成功原文位于响应`data`本身。只有`allocated`且属于自身的结果才可取回，没有独立原文权限时不能借源记录路径绕过。

未查到旧请求时继续保留未知状态，不自动生成新编号。确认`no_candidate`后，下一次主动尝试才使用新编号；原编号重放始终保持空终态。原文读取成功不会再产生一次领取。

永久归属绑定稳定用户UUID，而不是某个Token。P6设备台账为每台设备生成独立专属机器用户（设备id=subject_id），因此不同台账设备有独立历史；同一主体签发的多个Token仍共享归属，不能只按Token名称区分设备。Token轮换不释放已分配数据；响应丢失、账号停用、撤销或功能关闭也不会自动重新分配。原提交者和超级管理员既有源记录读取权仍保留。

## 6. 分页、统计与故障处理

列表页码从1开始，默认20、上限100；不能根据当前页长度推算全部数量。源记录列表支持类型、提交者、提交编号及时间筛选；机器不能借`owner_id`扩大范围。领取历史只接受page/page_size/request_id/type_id，不支持源记录的时间筛选参数。类型目录目前只支持page/page_size，不支持按代码远程搜索。

需要统计时，使用现有`GET /api/v1/data-statistics/{records|claims}`，分别要求`data.read`或`data.claim.read`，显式提供带时区的`created_from`和`created_to`，UTC含开始/不含结束、最多31天。发布统计仅供超级管理员人类会话，机器不能请求。统计不是库存接口，多个响应也不构成同一时刻快照。精确字段见[统计契约](data-statistics-review.md)。

| 情况 | 客户端应如何处理 |
| --- | --- |
| 401/403 | 检查Token有效期、撤销、主体状态及精确scope；机器Token不执行JWT刷新 |
| 404 | 可能入口未启用、记录不存在或不可见，不能据此推断他人数据或全局库存 |
| 409 | 按明确error_code区分重复内容、提交编号冲突或领取编号改类型，先核对原操作 |
| 413/415/422 | 检查完整字节数、Content-Type、JSON/UUID/类型规则及参数，不把错误请求包装成重试 |
| 429 | 尊重Retry-After；若此前写入结果未知，仍先核对，不能直接套用通用重试中间件 |
| 断线/超时/503 | 写入可能已提交；保留原业务编号并只读核对，不换号重发 |
| 原文交付丢失 | 用原源记录或自身已分配结果及对应权限重新显式读取，不重新领取 |

默认不要给POST/PUT或认证刷新配置通用自动重试。服务端领取的有限事务恢复仅处理已确认中止的特定数据库错误，不能推导出网络“恰好一次”保证。原文、Token和密钥不进入日志或通用缓存；必要诊断只交付时间、HTTP状态、公开错误码与响应关联编号。

## 7. 联调核对清单

由获准环境中的接入人员执行；下列是检查要求，不代表本文执行过外部服务或生产操作。

1. 明确提交与领取使用的稳定主体、各自最小scope、类型编号及冻结规则；核对两项功能开关与受控前置配置。
2. 提交一份符合规则的合成数据，确认201元数据；按原提交编号GET能定位，不打印秘密。重复内容按既有规则拒绝，不能覆盖。
3. 在可控故障中验证调用方不会因响应丢失自动换号；只读核对未知提交，未查到保持未知。
4. 由超级管理员明确发布代表记录；领取得到固定终态，通过自身结果编号读取原文；同业务内容不因跨提交者再次分配。
5. 验证空终态、同编号同类型原结果、同编号改类型409，以及未知领取只读恢复；没有原文scope时原文入口拒绝。
6. 核对Token撤销/权限不足、分页/时间窗口和429处理，确认日志、错误报告及缓存没有敏感内容。并发样本不能直接转化为1000+设备或生产容量结论。

契约依据为现有presentation/data_records.py、data_claims.py、data_types.py、data_statistics.py，以及application/data_queries.py、data_claims.py和data_types.py；重要业务与安全规则沿用ADR-022/023/024。未在本文新增接口或修改任何重试、权限、归属和密钥策略。

## 8. 按独立设备接入

P6本批设备台账、凭据和停用范围的实际验收见[状态中心](../PROJECT_STATUS.md)；此节只串联已有契约，不表示已执行实际调用方联调或生产部署。ADR-025首批不含心跳；后续显式心跳按第9节和ADR-026接入，不含自动注册或任务分发。

1. 超级管理员在受控启用的设备管理中创建新代码，记录设备id/subject_id；不复用已有机器账号，也不将两台设备绑定到同一主体。代码永久唯一，创建没有附带Token。
2. 从设备资料打开原Token页，完成近期密码复核，按第2节明确勾选精确scope；默认不授予数据权限。原文只交付一次，通过受控渠道交给对应程序并清除页面；不要写入仓库、日志或聊天。
3. 程序继续按第3–6节调用数据/领取接口，无需另一个设备认证协议。设备专属UUID就是现有授权与永久归属主体；设备代码不是Token、业务请求编号或领取结果编号。
4. 停用会使该设备全部旧凭据失效，另一设备仍独立；重新启用不会恢复旧Token。管理员显式签发同一设备的新Token后，可以按原请求/结果编号核对和取回原有归属，不能为了换凭据重新领取或重新分配。
5. 管理入口默认关闭；关闭API_DEVICES_ENABLED不等于停止已有设备的数据调用，要停止调用应明确停用或撤销。普通管理员不能通过旧用户状态/角色或代签设备Token旁路。

实际联调时还应确认两台程序各持独立主体凭据、彼此源记录/领取历史与原文不可读，跨提交者相同业务内容仍只分配一次。已通过的隔离合成B21不能替代程序自身对编号持久保留、未知结果和敏感信息清理的验证。调用方尚未准备时保留待办，不提交真实凭据或自行连接生产。

## 9. 显式心跳与服务器观测

实际批次验收见[状态中心](../PROJECT_STATUS.md)。管理员受控迁移0005并启用设备及心跳功能后，超级管理员可为绑定设备明确选择`device.heartbeat`；默认不勾选。只需遥测时可签发仅此scope的apt1，它能上报但不能读取`/me`、数据或领取；需要其他功能必须分别授予原精确scope。非绑定机器、普通账号和人类JWT不能代替设备上报。

设备程序使用受控凭据的Bearer Authorization，发送`POST /api/v1/device-heartbeats`，Content-Type为application/json，完整请求不超过16KiB，正文严格为`{}`。不得附带device_id、客户端时间、查询参数或业务载荷；设备主体来自凭据。200返回device_id、数据库last_heartbeat_at及heartbeat_interval_seconds/offline_after_seconds，采用统一响应；并发下返回最近已接受时间，不是事件编号或物理发送时间。

默认建议每60秒独立上报，180秒未收到即超时；以响应中的受控参数为准（间隔10–600秒、阈值30–3600秒且至少3倍间隔）。不通过业务提交、查询、领取或登录自动刷新心跳。一次响应丢失时不要立即重发原心跳，可在下一个主动计划周期发送新的遥测；这项安排仅适用于本接口，不能套用于任何业务写入、领取、Token或管理操作。

401核对到期、撤销或停用，403核对设备绑定和精确scope；不对apt1执行JWT刷新。429遵循Retry-After和现有限流，503/断网表示观测服务暂不可用，不能推断设备离线或业务写入失败。禁止把凭据、原始请求头或响应中的一次性秘密写入日志/仓库；使用现有受控交付方式，不另造SDK或本地定时服务。

正式人类超级管理员同时具备device.read/all与device.presence.read/all，可GET /api/v1/device-presence，以重复`device_id`键传1–20个不同UUIDv4，无方括号、其他键或请求体。结果按输入顺序，含公共checked_at、建议间隔/阈值，以及每台state、当前周期last_heartbeat_at和reason；任何编号不存在则整批404。机器不能读取这个管理快照。新接口关闭时404，不影响原数据scope调用。

状态仅说明截至服务器checked_at的观测：unreported是本次启用后尚未上报；online是阈值内最近收到心跳；offline是达到阈值未收到；unknown及device_disabled/clock_anomaly是不作在线判断。启停状态、调用权限、领取库存和永久归属均独立。停用/重新启用递增epoch并使旧凭据失效，新凭据第一次上报前为unreported；同一epoch只撤销或替换Token不会伪造离线或清空历史。不得因观测超时自动重新分配已领取内容。

实际程序及隔离环境尚未准备，当前只能验证合成协议；无需提前提供真实Token，后续INT-01再验证程序自身周期、故障和敏感信息清理。
