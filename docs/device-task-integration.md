# 设备任务控制接入指南

本指南对应[ADR-027完整方案](device-task-implementation-plan.md)及已实现的任务协议，实际批次验收见[状态中心](../PROJECT_STATUS.md)。它只说明平台控制协议，不提供设备执行程序、SDK、具体业务动作或生产部署。任务功能默认关闭；仅在获授权且已受控迁移、注册独立任务密钥的环境显式开启。不要为联调自行修改宿主、Runner或生产。

## 1. 前置与职责

- 超级管理员在设备资料页进入“管理此设备的任务”。先确认设备程序已经支持相应任务类型、类型版本及输入/结果约定；平台不会下发或执行脚本，也不会解释输入中的URL或命令。
- 设备使用既有专属主体和 API Token，不新增设备登录体系。管理员通过原 Token 页显式签发；四个任务 scope 均默认不勾选。
- 最小完整设备流程需 `task.read`、`task.payload.read`、`task.pull`、`task.execute`。只查询可单独授予 `task.read`。它们不包含数据提交、永久数据领取、心跳或个人资料权限；task-only Token 的 `/me` 返回403可以是预期行为。
- 当前绑定、启用状态、角色、Token有效性及精确scope交集始终由后端核对。管理员、非绑定 API 用户、其他设备无权借任务编号越权。Token只在签发时交付一次，不能写日志、URL或版本库。
- 人类查看需 `task.read/all` 和 `device.read/all`；创建/取消另需 `task.manage/all`、`device.manage/all`；人工结案另需 `task.reconcile/all`、`device.manage/all`；原文另需 `task.payload.read/all`。写入及人类原文读取都要同会话五分钟内密码复核。

所有下述路径前缀为 `/api/v1`，经受信任的 HTTPS 入口访问，使用 `Authorization: Bearer <受控凭据>`。响应采用统一 envelope，HTTP状态表达真实结果；`data.error_code` 为稳定错误码。原文不在列表/详情/拉取回执中，响应 `Cache-Control: no-store`。

## 2. 必须可靠保存的编号

| 编号 | 生成者与保存时点 | 用途 |
| --- | --- | --- |
| task_id | 管理端在创建前生成并保存UUIDv4 | 创建结果不明时只读查询；重复创建409，不能换编号盲目重建 |
| pull_id | 设备在发起一次拉取前生成并可靠保存UUIDv4 | 永久查询本次交付或空终态；旧编号永远不消费下一项 |
| delivery_id | 平台首次交付生成；设备保存回执 | 固定这次任务交付，开始/回报必须携带 |
| instance_id | 设备在请求开始前生成并保存UUIDv4及执行意图 | 唯一执行实例；开始响应丢失后用于核对，不能改号重复执行 |
| report_id | 设备回报前生成并保存UUIDv4和完整不可变回报 | 相同编号/相同内容核对；换号或改内容覆盖409 |

以上编号均使用规范的小写UUIDv4字符串。设备的可靠日志还应保留任务类型/版本、delivery、实例状态、外部操作自身幂等依据及原始回报。不能只在内存中保存。不要把平台 `running` 作为“外部动作尚未执行”的证明；日志丢失或外部结果不明时停止自动执行，转人工核对。

这里的可靠日志指设备端受控的持久恢复记录，区别于诊断/访问日志。恢复所需的输入或完整回报含敏感内容时必须加密保护、限制访问；Token放入受控秘密存储。诊断日志只记必要编号和安全结果，不输出凭据或载荷原文；本指南不实现设备端存储或执行器。

## 3. 管理端创建与查询

`POST /device-tasks` 严格接收：

```json
{
  "task_id": "<创建前保存的UUIDv4>",
  "device_id": "<已启用设备UUIDv4>",
  "task_type": "<设备程序已支持的类型代码>",
  "task_version": 1,
  "timeout_seconds": 300,
  "input": {}
}
```

尖括号内容是待替换说明，不是可以直接调用的有效编号或类型。类型为3–64位ASCII小写字母/数字/下划线/短横线、以字母开头；版本整数1–2147483647。期限必须显式提供30–86400秒，从首次交付起算，排队不计时，重读或重放不延长期限。完整请求最多16 KiB，各载荷规范化UTF-8最多8192字节；只接收受限JSON对象，拒绝重复/未知字段和非法数字/Unicode。

成功201返回 `queued`、revision=1元数据；写后重新GET核对。任务设备、类型/版本、输入及期限不提供修改、删除或转派。同内容的不同任务编号可以是不同工作，不使用数据池内容去重替代任务编号规则。

- 人类列表：`GET /device-tasks?device_id=<设备UUIDv4>&page=1&page_size=20`，可选 `status`，最大每页100；必须指定设备，不提供全局任务列表。
- 机器列表：`GET /device-tasks?page=1&page_size=20`，只返回自身设备，禁止传device_id。
- 详情：`GET /device-tasks/<task_id>`，无query。查询返回服务器 `checked_at`、`deadline_at`、`observation`、`observation_reason`、`requires_manual_review` 等；元数据不含输入、结果、证据、密钥或epoch。

创建超时/503/响应损坏，或返回编号冲突：保留原task_id，只读GET核对创建者、设备、类型/版本、期限，必要时独立权限核对输入。404不证明旧请求未提交，不自动换号重建。页面在一次尝试后保留编号和只读核对入口，离开前务必保存编号。

## 4. 设备主动拉取

可靠保存新pull_id后，`POST /device-task-pulls`，正文仅 `{"pull_id":"<UUIDv4>"}`。首次201，原编号重放200。`data`包含pull_id、outcome、task_id、delivery_id、created_at，不含输入。

| outcome | 设备应如何处理 |
| --- | --- |
| delivered | 首次持久交付一项；保存引用，另读当前元数据和输入 |
| existing | 已有在途任务；核对原任务和本地日志，不能当作新执行许可 |
| review_required | 原在途任务结果未知；仍占资格，停止自动执行，转人工核对 |
| no_task | 本pull_id永久空终态；下一正常轮询另存新pull_id，不能重复消费本编号 |

丢失响应时先 `GET /device-task-pulls/<原pull_id>`。没有query。未查到404不是确定失败，不改号绕过未知请求；可以继续只读核对或人工处理。同一设备所有Token共用一个在途资格；不同设备隔离。原回执在任务终结后仍指向原任务，不能用旧回执取得下一任务。

## 5. 读取输入和显式开始

设备先GET当前任务，再 `GET /device-tasks/<task_id>/payload?kind=input`；要求task.read和task.payload.read，且输入已交付才可读取。返回 `{task_id,kind,payload}`。确认设备端预置程序支持类型/版本、验证输入后才能请求开始。

开始前可靠保存instance_id和执行意图，`POST /device-tasks/<task_id>/starts`：

```json
{
  "delivery_id": "<原交付UUIDv4>",
  "instance_id": "<开始前保存的实例UUIDv4>",
  "expected_revision": 2
}
```

expected_revision使用刚核对的真实版本，不固定为示例2。首次200记录running/实例；同实例未决重放只核对原事实，其他实例409。开始前已超期、周期变化或已终态不能创建新实例。

只有本地日志与本次确认都证明尚未执行时，设备程序才可执行其预置动作。平台不执行动作；开始200或running既不证明外部动作已成功，也不证明尚未执行。响应丢失、进程重启、执行后断网，必须结合原实例日志和外部可核对结果恢复，禁止仅凭平台状态再次执行。

若类型/版本/输入不支持且从未开始，可在有效期限/同启用周期的delivered状态回报rejected、instance_id=null；其含义是拒绝执行，不是失败后自动重试。

## 6. 不可覆盖的结果回报

回报前保存report_id及完整内容，`POST /device-tasks/<task_id>/reports`：

```json
{
  "delivery_id": "<原交付UUIDv4>",
  "instance_id": "<原执行实例UUIDv4>",
  "report_id": "<回报前保存的UUIDv4>",
  "outcome": "succeeded",
  "expected_revision": 3,
  "result": {}
}
```

outcome为succeeded/failed/rejected；前两种必须匹配running实例，rejected只允许未开始的delivered且instance_id=null。expected_revision来自当前事实。result是JSON对象，可为空。

首次200冻结编号和结果；原编号同内容重放200不重复写审计，同号不同内容或换号覆盖409。**200不总是任务终结**：必须GET并检查status、requires_manual_review及has_result。及时/同周期的成功或失败回报终结任务；迟到或换周期补报只留证据，仍running/delivered并占资格。has_result=true不是已经结案的证明。

回报响应丢失先GET任务/按独立权限读取result核对；若需核对原回报，只能保留原report_id、实例及完整内容，不能盲目换编号覆盖。平台不会重派、回收或自动重跑任务。

## 7. 超时、停用、换Token与人工核对

服务器观测为result_unknown的固定原因包括期限已到、设备停用、交付身份周期已变、时钟异常或待核对证据。心跳离线不改变任务事实或授权；刷新页面不延长期限。未知任务仍占一个在途资格，不会因为轮询而释放。

同周期换Token可读取同设备历史；撤销单份Token不改变任务归属。停用撤销全部旧凭据；重启用不会恢复旧Token。新周期新Token可核对旧任务，不能重新开始旧交付；对既有running原实例的补报必须人工核对。

超级管理员在平台外核实执行已停止后，才可在详情填入非空JSON证据、选择confirmed_success/confirmed_failure/stopped_unknown并确认当前版本。`POST /device-tasks/<task_id>/reconciliations` 严格接收expected_revision、execution_stopped=true、resolution、evidence，成功200转reconciled，保留原报告/结果。管理者声明不等于平台能够远程停止或证明物理设备停止。

只在queued时可 `POST /device-tasks/<task_id>/cancellations`，正文仅expected_revision。取消不能停止已交付动作。两类写入发生冲突/未知结果后重新GET，核对当前版本/事实，不自动重发；未知同版本仍等待核对，更高版本也需重新确认当前操作，不把任意版本前进当作原操作成功。

独立原文读取kind=input/result/reconciliation；机器永远不得读reconciliation。人类查看会审计，未授权或未近期复核拒绝。后台页面的输入/结果/证据不得复制到缓存、浏览器存储、URL或诊断日志；页面隐藏/离开/权限变化时清除，迟到原文不再显示。设备端受控恢复记录遵循§2的敏感数据保护要求。

## 8. 错误与联调检查

| 结果 | 恢复方式 |
| --- | --- |
| 401/403 | 核对当前凭据/精确权限/设备状态，禁止绕过或借他人编号 |
| 404 TASK_NOT_FOUND | 资源不可见或暂未查到；不据此认定旧写未提交 |
| 409 TASK_ID_CONFLICT | 原task_id只读核对，不换号盲建 |
| 409版本/状态/实例/报告冲突 | 读当前事实及本地日志，不覆盖、不自动重执行 |
| 422 TASK_INVALID_REQUEST /413 | 修正格式/限额；不能忽略服务器校验 |
| 503 TASK_UNAVAILABLE /网络或响应不明 | 停止新写，以原编号只读核对；依赖故障不是空队列 |

实际调用方准备好后，INT-01还需在获授权隔离环境验证其自身可靠日志、外部动作幂等、丢失响应、重启恢复、精确scope、停用/换Token和人工核对。当前合成双设备及数据库/浏览器测试不能代替这些验证，也不代表1000设备容量或生产就绪。生产发布仍须独立P8门槛及授权。
