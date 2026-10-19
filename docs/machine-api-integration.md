# 机器接入入口与离线契约

本页面向管理员预建主体、受控发放凭据的已知团队程序/设备。ADR-028完整方案已于2026-10-19获用户批准，按P7-01A→B验收；A/#453与B/#454已完整签收，实际结果和限制仅见[状态中心](../PROJECT_STATUS.md)。制品存在不代表B行为验收、实际调用方联调、容量或上线已通过。

## 从哪里开始

1. 管理员确认主体和权限。程序复用现有API Token；设备必须使用独立台账/主体，任务/心跳凭据由超级管理员按既有边界发放。没有公众注册、程序自助签发、JWT刷新或新API Key体系。
2. 阅读[数据闭环指南](program-data-integration.md)或[设备任务指南](device-task-integration.md)。先可靠保存业务请求编号与受控恢复记录，再发送请求；不要把凭据和敏感载荷写入普通诊断日志。
3. 查阅仓库内[离线OpenAPI 3.1.0 JSON](contracts/machine-api-v1.openapi.json)，按operationId检索实际操作、请求/响应、精确scope、功能开关和恢复语义。21项操作、19路径、13scope不是默认全选授权包。

契约只覆盖现有机器能力。后台管理接口没有因此获得机器访问权；文档白名单也不是网络防火墙。默认功能开关仍关闭，/docs、/redoc、/openapi.json仍关闭，没有交互控制台、SDK或公开下载服务。P8生产规划和INT-01实际调用方仍独立待验。

## 读取契约时注意

- `security.ApiToken`为HTTP Bearer，`bearerFormat: apt1`只是提示；apt1是不透明API Token，不是JWT或OAuth2。有效期默认30天、1–90天，受控交付及撤销沿用既有流程，没有程序刷新协议。
- `x-required-scopes`中的全部动作必须同时具备；后端仍检查当前主体权限、Token scope和机器允许范围的交集。`x-principal-constraint`与`x-feature-gates`解释自身/设备边界和开关，不代替运行时鉴权。
- profile.read只是可选自省；任务专用Token访问/me可能403。数据原文权限独立，任务原文同时需要task.read和task.payload.read；任务核对证据不对机器开放。
- 业务JSON开放部分与固定元数据分开。独立原文可能记审计，不进通用缓存/日志；任务原文返回data.task_id/kind/payload，数据原文在data本身，不能通用解包。
- 源记录按created_at/id升序，领取与任务列表按降序；目录可能包含draft/paused。查询范围与写入资格由服务端判定，统计不是可用库存。
- 契约声明的格式/界限之外，UTF-8、重复键、JSON Pointer、类型判重、跨字段约束、JSON深度/节点和规范化字节上限仍由既有实现校验，不能只靠通用schema判断写入有效。
- 429的Retry-After=900是既有保守等待提示，不是自动重试写请求的授权。未知提交按submission_id核对；领取保留原request_id永久终态；任务保留原pull/delivery/instance/report编号，外部结果不明须人工核对。

## 契约维护与兼容门槛

`info.version=1.0.0`是制品修订号，不是新增路径版本或数据revision。删除/重命名、必填、字段类型/null、枚举、scope/范围、错误或恢复语义变化均须评估已知客户端；新增字段/枚举不能自动视为兼容，不放宽现有前端严格解析来迎合制品。

项目自检使用现有Python标准库，不访问服务或秘密。根目录可用现有运行时执行：

```powershell
uv run --directory backend --no-sync python ../ci/machine_contract.py
uv run --directory backend --no-sync python -m unittest discover -s ../ci -p test_machine_contract.py
```

检查覆盖操作/scope/开关、引用、固定结构、敏感样例、请求模型/元数据字段及相关源码AST快照。快照忽略行号和空白，但源码变化须先对照契约人工审查，再更新对应摘要；不提供自动刷新摘要绕过复核的命令。静态检查不证明授权/并发，也不是完整OpenAPI/JSON Schema标准认证；B已结合真实行为和原完整回归签收，后续变更仍须保持这些门槛。缺少外部工具时先说明并审查，不自动安装验证器或生成SDK。

B在原真实PG接口测试中校验机器响应，保留原业务断言，仅补缺少的读取、拒绝和原编号恢复检查。完整验收要求21操作均出现成功与403、13个必需scope分别在只缺一个时拒绝；覆盖不足会令CI失败。校验器对未实现的schema约束明确拒绝，测试只保留凭据摘要/scope集合和计数，不生成响应样本、原文或凭据报告。实际覆盖结果仍只见状态中心，不把检查代码当作已通过。

完整服务验收（CI及mise集成任务中的`--require-services`）同时要求这套完整覆盖；定向调试结果不能代替阶段签收。测试始终只使用获授权的隔离服务，不以缺少环境而跳过的结果宣称真实验证通过。

若制品错误，标记并修正契约版本、撤回错误推荐；已被调用方使用的历史承诺需保留。不删除业务事实或关闭安全断言。公众/合作方、委托授权、租户、管理API机器化、自动轮换、Webhook/SDK或在线文档需另审。
