# ADR-027：设备任务最小控制协议完整实施提案

日期：2026-10-19。状态：**用户已明确批准cc38229完整§1–13，按A→B→C分批实施；A/#423→B/78e629d/#440→C/251ef17/#444八项完整签收，本次最小任务控制范围全部完成**。需求来源与备选沿革见[需求草案](device-task-coordination-review.md)；本文件给出已批准设计基线，若与草案早期候选不同，以本文件为准。实际状态唯一见[PROJECT_STATUS.md](../PROJECT_STATUS.md)。

## 1. 已确认范围与本次提案

用户已确认五项需求：指定设备主动拉取；失联/超时保留归属、未知结果人工核对、不自动转派；先建任务类型/结构化输入与结果的最小控制协议；仅超级管理员管理；每设备最多一个在途任务。具体业务动作尚未确定，首版不建设设备执行程序或业务处理器。

推荐：分层单体、三个任务表与受控0006迁移，扩展既有密钥注册表的用途约束，六权限/十角色关系/四机器scope，十项HTTP操作，任务输入/结果/核对证据加密，默认关闭，按A→B→C实施验收。用户已对cc38229完整方案明确批准；下文为批准设计基线，不代表所有能力已实现，实际进度见状态中心。

排除：脚本/命令分发、任意URL调用、插件加载、远程停止、共享竞争任务池、自动转派/重试/重新打开、消息队列、调度器、进度/心跳历史、任务统计、批量、设备程序或SDK、P5数据自动领取、跨设备归属变化、生产部署/容量承诺。

## 2. 备选与推荐理由

| 选择 | 备选及代价 | 推荐 |
| --- | --- | --- |
| 执行事实 | 拉取即执行会混淆交付丢失；租约到期回收违背不自动转派 | 交付、唯一执行实例开始、结果回报分开核对 |
| 在途一致性 | 单进程内存/Redis锁无法保证重启或租约失效后的唯一性 | 设备行短事务串行裁决，加任务部分唯一索引 |
| 未知结果 | 超时直接failed或释放资格可能重复操作 | 服务器时间推导未知，保留资格；迟到证据须人工处理 |
| 密钥注册 | 新建独立注册表会拆散跨用途材料重复检查；直接用P4上下文会混淆身份与AAD | 在既有注册表新增独立task_encryption用途，任务密钥材料与旧用途不同 |
| 载荷存储 | 明文JSONB扩大秘密泄漏面；复用源记录将任务和P4/P5授权耦合 | 任务专用密文表，元数据与原文独立授权 |

平台只记录动作标识和版本。设备程序预先允许并解释动作；平台不执行或解释输入中的代码/URL。数据库只能保护平台状态，不能保证设备或外部副作用恰好一次。

## 3. 生命周期、期限与永久边界

任务创建后固定设备UUID、类型、类型版本、输入、timeout_seconds和创建者，不提供修改/删除/重绑/重试接口。不同任务编号的相同输入可形成不同工作；本次没有跨任务内容判重，不套用P5分发指纹。

任务编号task_id为客户端创建前保存的UUIDv4，全局唯一；重复创建始终409，不提供隐含覆盖或内容相同即成功。未知创建先按原编号读取元数据/独立原文核对，不能换编号盲目重建。

| status | 事实与允许动作 |
| --- | --- |
| queued | 已指定，尚未交付；可拉取或由超级管理员取消 |
| delivered | 已持久交付编号/首次交付时间/当时auth_epoch，尚未接受执行实例；占用在途资格 |
| running | 接受一个执行实例及开始时间；占用在途资格，不证明动作已经运行 |
| succeeded / failed | 接受及时且同启用周期的设备回报；不可覆盖，释放在途资格 |
| cancelled | 仅未交付取消；不可恢复，不承诺停止已交付动作 |
| reconciled | 超级管理员确认设备执行已停止并记录核对证据后关闭；保留设备原回报，释放资格 |

timeout_seconds必须显式提供整数30–86400，无隐含默认；期限从首次delivered_at起算，排队不自动过期。重复拉取/开始/查询不延长。采用锁后数据库clock_timestamp，UTC；时钟早于既有updated_at时变更503且回滚，不倒写时间。

读取一条SQL使用公共checked_at推导observation：queued、in_progress、result_unknown、terminal。delivered/running遇到期限已到（等号包含）、设备停用、当前auth_epoch与交付epoch不同、checked_at早于已记录事实，或已持久review_required时，显示result_unknown及固定原因deadline_exceeded/device_disabled/identity_changed/clock_anomaly/review_required；其余为in_progress。终态始终terminal。未知不是清空事实的替代状态，不用心跳离线推导，不启动定时扫描。多个原因同时成立时优先clock_anomaly→device_disabled→identity_changed→deadline_exceeded→review_required；仅未决且观测为result_unknown时对外requires_manual_review=true，终态为false。

未知任务继续占用资格，不能开始新的执行实例。报告在锁后发现超期或交付epoch已变时，记录回报及密文结果，设置review_required=true，保留delivered/running而不释放资格；后续必须人工核对。无回报的未知任务也可人工核对。迟到回报与人工关闭按同一设备/任务锁裁决，关闭后不得新增或覆盖设备回报。

人工关闭只允许delivered/running，要求明确execution_stopped=true、有界证据、当前revision和近期复核；resolution为confirmed_success/confirmed_failure/stopped_unknown。它是管理者声明，不证明平台能够停止设备；设备未停止时不得确认关闭。没有转派、重开或自动复制入口。新的独立任务须重新明确创建，管理者仍须防止业务重复。

## 4. 交付、开始、回报与幂等

拉取前设备生成并可靠保存pull_id。服务器永久记录该设备本次拉取的delivered/existing/review_required/no_task结果；重复同pull_id仅返回原交付引用，不能因原任务已终结而取得下一项。空终态仍为空；下一正常轮询使用新pull_id。新拉取先核对已有在途任务，有则只返回其核对入口；否则按(created_at,id)升序取得本设备一项queued。没有新的候选并不表示其他设备无任务。

首次交付生成不可变delivery_id及delivery_epoch。设备独立读取输入，核对支持的类型/版本；读取不代表开始。设备开始前保存instance_id，显式提交delivery_id、instance_id和expected_revision；仅delivered、未超期且同交付epoch时接受一个实例。实例号在设备历史中唯一。同实例、同delivery_id的开始重放只核对既有事实；不授予第二次执行，也不延长时间。其他实例409。若已终态，只能只读核对，不能把旧开始200作为新的执行许可。

设备必须有可靠本地日志：开始响应丢失或进程重启后，平台running不能单独证明动作未执行。已有执行意图但外部结果不明、或日志丢失时停止自动执行，进入人工核对。复制凭据/日志或设备程序违规仍可能重复外部操作，平台不承诺识别物理克隆。

结果回报前保存report_id及完整结果。report_outcome为succeeded/failed/rejected；前两种必须是running且instance_id匹配。rejected仅允许未超期、同epoch的delivered，instance_id=null，表示设备不支持动作/版本或输入、从未开始；映射failed，保留report_outcome=rejected用于区分。它不是执行失败后的重试。结果必须是JSON对象，可为空对象。

首次回报冻结report_id、outcome、实例、reported_at和密文结果；同设备历史中report_id唯一。同编号同内容的回报重放在当前授权下返回200，不重复审计；同编号不同内容、换编号覆盖、不同实例或已人工关闭后新增回报均409。比较规范化JSON与持久结果须先锁外解密，再短事务重验全部快照；不存可字典猜测的明文内容哈希。正常及时回报终结任务；超期/epoch变化后的running回报仅保存证据并要求人工核对。rejected的时限/epoch不满足时409并保持原未决状态。

同epoch换Token可核对原任务，开始仍须原delivery_id/实例规则。停用后全部平台操作按现有身份拒绝；重新启用后新Token可读取自身旧任务，不能对旧交付开始新实例，但可凭原instance_id对running任务补报，必进入人工核对。撤销某份Token不更改历史或自动释放资格。

## 5. 精确权限与凭据变化

新增六项权限、十个固定角色关系，不新增角色：

| action | machine_allowed | 角色/范围 |
| --- | --- | --- |
| task.read | true | super_admin/all；api_user/self |
| task.manage | false | super_admin/all |
| task.reconcile | false | super_admin/all |
| task.payload.read | true | super_admin/all；api_user/self |
| task.pull | true | super_admin/machine（仅代签）；api_user/self |
| task.execute | true | super_admin/machine（仅代签）；api_user/self |

人类必须是正式超级管理员：元数据要求task.read/all及device.read/all；创建/取消追加task.manage/all、device.manage/all和同会话五分钟复核；人工核对追加task.reconcile/all、device.manage/all和复核；原文追加task.payload.read/all和复核。管理员、普通用户、临时会话和非绑定api_user不获得任务能力。

机器四个新scope为task.read、task.payload.read、task.pull、task.execute，均默认不勾选；原九项目录增至十三项。机器须绑定设备、当前active及既有apt1认证/限流，读取仅自身；pull/开始/回报另须task.read和对应动作，原文须task.read+task.payload.read。机器不得创建、取消、人工核对或读取核对证据；任务权不包含P4/P5数据或原文权。

沿用操作者∩目标∩机器允许权限交集。仅功能开启、设备绑定目标、超级管理员且device.manage及原Token管理权/近期复核齐全时可签发四scope；非绑定目标显式拒绝，认证对非绑定主体移除四动作，旧Token不扩权。/me只在功能开启时声明新动作，机器/me仍独立需要profile.read；task-only Token不要求能读取/me。禁用功能不删除旧scope或历史，但隐藏/me动作并禁止新scope签发，任务路径不注册。

## 6. REST与响应契约

统一/api/v1、Bearer、envelope、真实HTTP状态、no-store、X-Request-ID和严格JSON；拒绝重复/未知字段、非法Unicode、非UUIDv4、重复/未知query、GET请求体。完整请求16KiB，代理与应用一致；input/result/evidence各自规范化UTF-8最多8192字节。对象深度20、节点10000、有限安全范围JSON数字沿已有边界校验，不增加类型配置模块。

| 操作 | 严格参数/行为 |
| --- | --- |
| POST /device-tasks | 人类；task_id、device_id、task_type、task_version、timeout_seconds、input。类型ASCII `[a-z][a-z0-9_-]{2,63}`，版本整数1–2147483647；201只返回元数据，默认queued/revision=1；目标须启用 |
| GET /device-tasks | page默认1、page_size默认20/最大100，可选status。人类还必须提供device_id；机器禁止传device_id，由当前主体确定。按(created_at,id)降序稳定分页，标准分页格式，不提供跨设备全局任务列表 |
| GET /device-tasks/{task_id} | 元数据及当前服务器观测；无query；不可见目标404 |
| POST /device-tasks/{task_id}/cancellations | 人类；仅expected_revision；仅queued→cancelled，200；旧版本/已交付409，无自动重发 |
| POST /device-tasks/{task_id}/reconciliations | 人类；expected_revision、execution_stopped（必须true）、resolution、evidence非空对象；仅delivered/running→reconciled，200 |
| GET /device-tasks/{task_id}/payload | kind必须input/result/reconciliation；独立原文权限，返回task_id、kind、payload对象；缺少该结果404，机器请求reconciliation始终403；input仅交付后对机器可读，人类可核对queued输入 |
| POST /device-task-pulls | 机器；仅pull_id；新拉取结果201（含空终态），原编号重放200；不返回输入 |
| GET /device-task-pulls/{pull_id} | 机器自身原编号结果，未查到404；不推断未提交；无query |
| POST /device-tasks/{task_id}/starts | 机器；delivery_id、instance_id、expected_revision；首次开始200，原实例当前未决重放200，其他冲突409 |
| POST /device-tasks/{task_id}/reports | 机器；delivery_id、instance_id（UUIDv4或null）、report_id、outcome、expected_revision、result对象；首次或精确重放200，迟到新证据也200但requires_manual_review=true，禁止把它当终态 |

共十项HTTP操作/九条路径；没有删除、自动重试、转派或续租API。全新开始/回报检查revision；精确重放先核对已有实例/回报及内容，再判断是否只是读取既有事实，不能因为版本已前进而误接受其他变更。

任务元数据固定字段：id、device_id、task_type、task_version、timeout_seconds、status、revision、created_by、created_at、updated_at、delivery_id/delivered_at、instance_id/started_at、report_id/report_outcome/reported_at、terminal_at、reconciled_by、resolution、has_result、has_reconciliation、deadline_at、observation、observation_reason、requires_manual_review、checked_at；未发生的事实为null。没有输入/结果/证据原文、密文、密钥、nonce或auth_epoch。分页项共用一个checked_at。

拉取结果固定pull_id、outcome、task_id、delivery_id、created_at；no_task时两个引用null，其余非null。重放保留原引用和created_at，调用者另取当前元数据，不把历史拉取结果当当前执行授权。

错误沿HTTP code和data.error_code：401/403沿身份契约；422 TASK_INVALID_REQUEST；409 TASK_ID_CONFLICT、TASK_REVISION_CONFLICT、TASK_REVISION_EXHAUSTED、TASK_STATE_CONFLICT、TASK_INSTANCE_CONFLICT、TASK_REPORT_CONFLICT；404 TASK_NOT_FOUND（不可见亦如此）；依赖/锁超时/时钟异常/提交不明/保护不可用503 TASK_UNAVAILABLE；413/405沿代理和统一协议。错误不回显正文、SQL或密钥；不把依赖失败伪装为空任务。

## 7. 敏感载荷与密钥字节协议

复用已有cryptography==50.0.2、rfc8785==0.1.4和标准库，不新增依赖。任务使用新的TaskKeyRing/保护适配器，不更改P4的KeyRing用途分支或PayloadContext/AAD。配置API_TASK_ENCRYPTION_KEYS（受控环境中的base64映射）及API_TASK_ACTIVE_ENCRYPTION_KEY_ID；编号ASCII `[A-Za-z0-9_-]{1,64}`，材料32字节，映射内不同编号不得复用材料。

data_key_bindings沿用(purpose,key_id)和全局verification_digest唯一，0006把purpose允许值增加task_encryption。任务绑定摘要沿现有公共材料域：SHA256(`api-data-key-binding-v1`的ASCII字节、一个NUL、32字节密钥)，保持跨用途材料复用可检测；不是载荷哈希，不存密钥原文。新受控注册命令仅从环境读任务密钥，单事务插入/核对不可变绑定并验证历史需要的任务键；不接受CLI密钥参数，不在启动时注册或改表。原数据命令只管其两种既有用途，原键与历史密文不改。

AES-256-GCM，随机12字节nonce、16字节tag，格式aes256gcm-1；全部任务载荷共用同一张任务密文表的(key_id,nonce)唯一约束。独立task_encryption密钥材料不允许兼作旧encryption/dedup，所以与旧表不共用nonce空间。显式注册后的全局摘要唯一同时防止不同进程/用途先后误复用；重复注册只核对，不覆盖。

明文是已验证对象的RFC8785规范化UTF-8，最多8192字节；input/result可为空对象，人工evidence必须非空，但其真实性仍由核对者负责。AAD是RFC8785编码的对象，键精确为purpose、task_id、device_id、task_type、task_version、kind、instance_id、report_id、key_id、format；purpose固定api-task-payload-v1，format固定aes256gcm-1，UUID统一小写带连字符；kind=input/result/reconciliation。input的实例/回报均null；result绑定任务冻结实例（rejected为null）及report_id；reconciliation绑定关闭时已有实例或null，report_id=null。task_version为JSON整数。不存在浮动时间、用户自报身份或P4指纹。

密文长度16–8208字节；每任务每kind最多一行，不覆盖旧载荷。任务开关开启时只读校验任务映射绑定及历史引用键齐全，缺键/材料不符则启动失败；新写用活动键，旧读按保存键。不提供自动重加密或删旧键。用途/nonce冲突、解密失败或提交不明503且回滚，没有新的自动事务/加密重试。

创建/回报/核对在锁外校验/规范化/加密；短事务内重验身份、固定任务上下文、版本与状态并同提交载荷/元数据/审计。原文读取先授权取得密文快照，锁外解密，再短事务重验当前身份/任务/密文一致，审计提交后交付；权限失效/快照变化不交付。回报精确重放按相同的锁外解密、锁内快照重验比较规范化结果与outcome/编号，不新写载荷或审计。

## 8. 三表与0006约束

迁移0006_device_tasks，前置0005_device_presence。批准后由A编写映射/迁移，不在启动建表。下述为已批准结构要求；文件实现、实际迁移及验收分别以状态中心的证据为准，不代表本机或生产数据库已变更。

### 8.1 device_tasks

| 字段 | 约束/含义 |
| --- | --- |
| id | 客户端UUIDv4任务主键，全局唯一，不由调用者指定历史设备归属 |
| device_id / created_by | UUID，分别FK devices.id/users.id，RESTRICT |
| task_type / task_version | varchar64及integer，按§6校验；版本≥1 |
| timeout_seconds / revision | integer，30–86400；revision初始1、1–2147483647，每次首次状态/报告写入加一 |
| status / review_required | varchar10及boolean，状态按§3，review_required初始false |
| created_at / updated_at | 非空timestamptz，created_at≤updated_at |
| delivery_id / delivered_at / delivery_epoch | UUID/timestamptz/bigint，三者同空或同非空；epoch≥1 |
| instance_id / started_at | UUID/timestamptz，同空或同非空 |
| report_id / report_outcome / reported_at | UUID/varchar9/timestamptz，三者同空或同非空，outcome为succeeded/failed/rejected |
| terminal_at / reconciled_by / resolution | timestamptz、FK users UUID、varchar24；核对字段仅reconciled非空，resolution按§3 |
| input_kind / result_kind / reconciliation_kind | 固定input、条件result/条件reconciliation，作为下文载荷存在性外键，不暴露给API |

CHECK冻结结构组合：queued无交付/实例/报告/终态且review=false；cancelled无交付/实例/报告、有终态；delivered有交付无实例，running有交付与实例，两者无terminal_at；报告若存在于未决状态须review=true；succeeded/failed有报告/终态且review=false、状态与回报对应（rejected映射failed且无实例）；reconciled有交付/终态/核对者/结论，保留关闭前已有实例/报告及review标记。rejected不能带实例，其余报告须带实例。所有事实时间在created_at与updated_at之间，开始/报告不早于交付，执行回报不早于开始，terminal_at非空时等于updated_at；记录不倒写。设备当前epoch/期限判断由锁内应用规则负责，跨表CHECK不能证明外部执行。

索引/唯一：delivery_id全局唯一；(device_id,instance_id)、(device_id,report_id)非空历史唯一；**device_id WHERE status IN ('delivered','running')部分唯一**保证全部Token共享一个未决资格。索引(device_id,created_at,id)支持历史，(device_id,status,created_at,id)支持指定设备队列/状态查询。另有(id,device_id,delivery_id)复合唯一用于拉取记录的严格FK，不另建无依据全局/统计索引。

### 8.2 device_task_payloads

task_id UUID FK device_tasks.id、kind varchar16组成主键，kind=input/result/reconciliation；key_purpose固定task_encryption、key_id varchar64复合FK data_key_bindings，nonce bytea12、ciphertext bytea16–8208、created_at timestamptz非空；(key_id,nonce)唯一。无明文JSON/明文哈希/投影。

device_tasks的(id,input_kind)、(id,result_kind)、(id,reconciliation_kind)分别以DEFERRABLE INITIALLY DEFERRED、NO ACTION FK引用(task_id,kind)，并CHECK input_kind始终input，result_kind在有report_id时为result否则null，reconciliation_kind在reconciled时为reconciliation否则null。事务先插任务后插input；提交时保证必需载荷存在。后两种同事务插载荷再更新任务。载荷指向任务的FK阻止孤立行；应用只允许对应首次写入，无删除/额外载荷入口。不能把这种外键当成每条业务权限的数据库实现。

### 8.3 device_task_pull_requests

(device_id,pull_id)两个UUID组成主键，device_id FK devices；outcome varchar16为delivered/existing/review_required/no_task；task_id/delivery_id可空，created_at timestamptz非空。no_task必须两个引用均null，其余均非空；(task_id,device_id,delivery_id)复合FK任务对应唯一，RESTRICT，永久保留原交付归属。按主键核对，不加未使用的列表索引，不清理空终态以免原pull_id被重新消费。

三个新表和拉取终态会长期积累；首版不提供清理/TTL，后续须经兼容与保留方案才能压缩，不以本次样本证明长期容量。没有任务历史事件大表，审计沿已有security_audit_events。

## 9. 事务、锁序、审计与错误

既有apt1摘要验证/Redis限流在锁外。任务变更使用：相关用户按UUID排序FOR SHARE → 操作者会话或机器Token FOR SHARE → 指定devices行FOR UPDATE → 目标任务FOR UPDATE → 载荷/拉取记录及审计；机器仅自身用户。与设备管理的用户→台账顺序保持一致，不持任务锁后回头锁用户，不锁全局identity_guard。每设备行将拉取/开始/回报/取消/核对串行化；数据库部分唯一索引作为最终兜底。

任务读取在短事务重验当前身份，设备行FOR SHARE，SQL过滤自身/指定设备并使用公共数据库时间。拉取先按原pull_id查结果，再核对已有在途，最后按稳定顺序取queued；同设备已串行，不使用SKIP LOCKED制造假空。跨设备可独立并行。元数据/状态/载荷和必要审计同一工作单元提交，Repository不commit。

每次锁后重验active/绑定/当前角色与精确scope、当前凭据、同会话复核、任务设备/状态/版本及时间。不在锁内解密或等待设备执行；锁外加密计算所得上下文必须锁内再次核对。不跨任务共享数据库会话。

原有连接池与3秒锁/10秒语句等配置上限保持；不新增任务锁配置、Redis设备锁或任务事务自动重试。精确命名约束映射已知409；死锁/序列化中止/查询取消、未知提交及依赖不可用503，先回滚释放再响应。未知结果只按原编号核对，前端/客户端不自动更换编号或重发执行。

新增审计action固定task.create/task.deliver/task.start/task.report/task.cancel/task.reconcile/task.payload.read；没有每次轮询、空结果或幂等重放审计。已有审计字段只记真实actor/目标task UUID/动作/服务器时间/关联编号，证据保存在加密载荷，不扩为原文审计或打印执行输入。首次成功审计失败则整体回滚、原文不交付。

## 10. 开关、注册、迁移及回退

API_DEVICE_TASKS_ENABLED默认false；开启必须API_DEVICES_ENABLED=true、身份/PG/Redis资源及完整任务密钥绑定就绪，不依赖API_DATA_ENABLED或心跳开关。任务只使用已存在的密钥元数据表，不开启P4写入；任务开关不能解除旧设备/Token防绕过。A未完成用例组装时，强开明确失败；B完成后才注册任务路由；各批/me和Token目录只声明实际可用能力。

Compose后续仅转发批准的任务开关/密钥配置；Nginx任务两组路径扩展16KiB/API JSON/no-store拒绝；秘密不写镜像或仓库。受控注册命令与迁移在CI隔离环境执行，不在本机/生产注册或迁移。已有浏览器/镜像版本、TLS、rootless DinD/网络、非root/资源边界不变，不修改Runner。

0006升级新增三表、六权限十关系及扩大现有purpose CHECK；不重写旧键/密文/归属，不改0002–0005。purpose约束替换有DDL锁，迁移作为单一受控步骤，设置有界锁等待；生产数据量/迁移窗口留给获授权的P8评估，不自行在线迁移。

回退先关闭任务入口并停止隔离栈任务写入/注册，用READ COMMITTED单一事务锁住三新表、共享键表和权限引用后重新核对；无法及时取得锁或引用变化则拒绝并回滚。任一任务/拉取/载荷、task_encryption绑定、Token对新权限的引用或额外角色引用存在，均拒绝降级，不清表凑回退；只有完全未使用基础才删除精确种子/新表并收窄purpose约束。已用环境保留事实、向前修复，关开关不释放在途资格、不撤销已经交付内容。

## 11. 最小管理体验与设备接入说明

复用现有设备目录/详情入口、Token页和服务器状态管理，不新建独立设备认证。新增指定设备任务列表/详情、创建、未交付取消、人工核对、独立输入/结果/证据读取；无任务统计/批量/自动刷新/浏览器执行器。task_id创建前展示并由操作者保存；写成功重新GET，冲突/未知写入锁定到只读核对，不能自动换编号。输入/结果/证据不进Query/Mutation或持久存储，离开/失去权限/隐藏时取消并清理，迟到原文丢弃。

未知任务醒目标明仍占用资格，显示服务器checked_at/期限及原因；has_result不等于已结案，迟到证据必须仍显示待核对。人工关闭需显式确认停止、填写证据及新版本确认；不得把框选当作平台已验证物理停止。四个scope按绑定和动作范围显示，默认未选。

接入指南给出任务/交付/实例/回报编号持久保存和丢失响应核对顺序；不交付设备程序、SDK或真实业务动作。实际调用方INT-01仍未准备，不以合成客户端代替真实外部副作用验证。

## 12. 批次与验收矩阵

| 批次 | 交付及退出门槛 |
| --- | --- |
| P6-05A | 完整§1–13批准后：纯规则/配置/保护协议、三表/0006/用途/权限、密钥注册/校验、Token与/me兼容；真实PG约束/迁移/受控回退及原全部兼容通过；默认关闭，不冒充任务可用 |
| P6-05B | A完整退出：事务/Repository、十项HTTP/代理/开关组装、锁外保护与二次重验；真实PG/独立进程竞争/故障/退出、身份和原全部兼容通过 |
| P6-05C | B完整退出：最小管理、四scope/指南、原B22及精确SQL后追加B23任务双设备/HTTPS、旧20表事实保护及最终SQL/资源清理；原全部质量/身份/数据/领取/心跳/容器通过，才签收本次任务控制范围 |

必要专项：

- 多Token/独立连接同设备竞争、跨设备隔离、每设备一个在途/一个实例和全部持久事实，不仅检查响应。
- 原pull_id空/非空结果永久核对；终态后重放旧pull不领取下一项；开始/结果同编号与内容冲突、版本/编号跨任务复用、类型拒绝分支。
- 交付/开始/回报提交前后真实子进程退出、取消与未知提交；响应丢失恢复不重复创建、执行或转派；本地日志丢失明确停止自动恢复。
- 期限等号/边界、时钟倒退、迟到回报仅留证据、人工核对与回报/取消竞争、审计失败回滚、版本耗尽。
- 停用/撤销两个锁序方向、重启用/换Token只核对及补报需人工、心跳不参与任务授权或状态更新。
- 精确六权限/十关系/四scope；非绑定/临时/管理员/缺原文/越权拒绝，已知权限失效与锁外解密后撤销不泄漏。
- 任务键跨用途重复、注册竞争/错绑/历史缺键、旧AAD不变、任务各kind/实例/设备篡改拒绝、全表nonce唯一和载荷原子性。
- 新HTTPS受控缩短任务期限只用允许范围，真实等待超时，不缩短原5分钟复核/10分钟JWT；先保持原全部SQL，再追加新合成设备/任务与精确增量核对；秘密报告规则及任务栈清理保持。

本节列出验收要求；A之后的实际测试、隔离迁移及注册证据统一见状态中心，不将要求当作已通过结果。有限并发样本不是1000设备容量；平台控制协议通过也不等于具体业务执行上线。

## 13. 完整批准范围与排除项

用户已明确批准本文件cc38229版本完整§1–13的推荐方案：五项已确认业务边界下，固定生命周期与30–86400秒显式期限、未知/迟到回报须人工处理；六权限十关系/四机器scope及原交集防绕过；十操作/九路径与严格限额；任务独立AAD/密钥材料、既有注册表新增task_encryption及三表/0006/复合约束索引；短事务/无新自动重试、敏感原文二次重验/成功审计交付；默认关闭、最小UI/接入指南和A→B→C完整验收/回退保护。

不新增依赖、运行时、服务种类、消息队列或任务执行程序；不改变既有数据/永久领取/心跳规则、本机开发环境、宿主/Runner配置或生产；仅在项目文件和既有CI隔离栈使用批准的任务配置、随机测试密钥及显式迁移/注册用于验收。不含具体任务业务、远程代码/停止、自动重试/转派、任务历史清理或容量/恢复承诺。需求确认不替代本次完整架构/数据库/安全批准；未经明确确认仅可继续审查文档，不进入A。

授权接续（2026-10-19）：用户对cc38229完整§1–13确认请求明确回复“批准完整方案，按 A→B→C 实施并验收”。上文提案/待批准是审查沿革，不再等待同一确认；A先实现并完整验收基础，B/C后置。批准不扩大依赖、宿主环境/Runner或生产边界，实际实现/测试证据唯一见PROJECT_STATUS.md。

A退出接续（2026-10-19）：任务规则/保护/三表及0006/用途/精确权限与旧Token兼容已由7c8a047/#423八项完整签收。真实PG约束/注册/保护回退、原全部HTTPS/最终SQL/旧20表事实和资源清理满足门槛；A默认关闭，无任务HTTP或页面。下一批按本方案进入B事务/十HTTP及真实故障/竞争，不重复确认；C页面及新B23须B完整退出，实际计数与时间唯一见状态中心。

B实施接续（2026-10-19）：A/#423完整退出后已实现§3–10的事务/Repository、十HTTP/严格协议、默认关闭组装、任务密钥启动只读校验及Compose/代理转发。新增真实PG/独立进程竞争/故障与退出专项；本地通过、完整CI待验，不将测试清单当通过结果，不提前进入C页面/B23。原规则/三表/0006和授权范围未扩大，实际证据只见状态中心。

B退出接续（2026-10-19）：#431两处测试夹具失败修正后，78e629d/#440八项完整复验签收。任务事务/十HTTP、真实PG/独立进程/故障/退出及原全部兼容/最终SQL/旧20表事实和清理满足§12的B门槛。下一批按§11–12进入C最小管理/接入指南及原B22之后的新B23，不重复确认；C须独立真实任务HTTPS和全部验收，B不包含任务页面或实际调用方/容量/生产证明。具体计数与UTC时间唯一见状态中心。

C实施接续（2026-10-19）：B/#440退出后已按§11接任务工作空间及device-task-integration.md指南，按§12在原B22最终SQL之后追加新B23和20表全字段摘要/精确增量核对；本地交互/质量通过、真实HTTPS及完整CI待验。原批准的默认关闭、独立原文、永久编号与未知人工核对不变，无新依赖/迁移或环境/Runner/生产操作；未将代码或测试要求当实际通过。

C及本次范围退出（2026-10-19）：251ef17/#444八项首轮全部通过，§11工作空间/接入指南/独立原文和未知只读核对、§12新B23双设备及20表旧事实/最终SQL与原全部兼容/资源清理满足门槛；ADR-027本次A→B→C全部完成。设备程序、实际外部动作/容量或生产不因此验收；默认关闭与排除项不变。实际计数及UTC时间唯一见状态中心，不重复等待本批。
