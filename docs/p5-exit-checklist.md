# P5 本次必要增量退出核对

本清单将已批准ADR-023 §1–13映射到现有验收，不新增业务、策略或退出门槛。实际结果、提交及流水线证据唯一记入[PROJECT_STATUS.md](../PROJECT_STATUS.md)，推进顺序见[路线图](../PROJECT_ROADMAP.md)。本清单存在不等于P5通过。

## 范围与证据对应

| 必须保持的行为 | 主要实现与验收入口 | 核对重点 |
| --- | --- | --- |
| 按已配置规则跨提交者唯一、固定首代表 | `test_claim_foundation.py`、`test_publications_integration.py`、B19 | 字段/内容规则和类型边界；非判重秘密不同不产生第二分发身份；撤回/再发布不替换代表 |
| 明确发布且发布权与原文权独立 | `test_data_publications.py`、`test_publications_http_integration.py`、前端claims测试、B19 | 超级管理员、近期密码复核、全局原文权限；版本精确匹配；禁止撤回已分配数据 |
| 每个业务身份至多一条永久分配 | `test_claim_persistence.py`、`test_claims_integration.py`、B19/B20及最终SQL | 发布/记录/类型复合约束；跨主体竞争；候选只锁发布别名并跳锁；分配数不超过身份数 |
| 原请求编号对应唯一终态 | `test_data_claims.py`、`test_claims_http_integration.py`、B19/B20 | 同编号并发和重放不产生新分配/审计，参数改变409；稳定主体而非某个Token持有归属 |
| 空结果永久保存且语义保守 | `test_claims_integration.py`、前端claims测试、B19/B20 | 跳锁或本次无候选不表示全局库存；不重试已有空终态；新尝试需用户明确使用新编号 |
| 仅已知中止事务有界重试 | `test_claim_error_mapping.py`、`test_claims_integration.py` | 真实40P01/40001、完整事务回滚/关闭后分类；原编号/逐次重鉴权；最多3次且总尝试5秒；未知提交不进入自动重试 |
| 故障后不重新分配 | `test_claim_faults_integration.py`及测试子进程、B19 | 真实提交前/后进程死亡、撤回竞争、真实查询取消、审计失败；按原编号恢复并核对持久化 |
| 读取仅限自身且原文独立 | `test_claims_http_integration.py`、`test_data_claims.py`、B19 | 列表/详情不含原文；外人和超级管理员跨主体404；空结果无原文；当前权限/复核重验、读取审计提交后交付 |
| 既有读取权与永久归属兼容 | `test_claims_integration.py`、B19 | 原提交者/超级管理员P4权利保留；源owner停用、类型暂停或Token替换不释放已分配数据 |
| 精确机器scope且旧Token不扩权 | `test_claim_persistence.py`、`test_claims_http_integration.py`、前端claims测试、B19/SQL | 三个scope各自独立；前端默认不选；撤销失败拒绝；新同主体凭据恢复旧结果；原Token及scope未被改写 |
| 原文生命周期和未知结果恢复 | 前端`claims.test.tsx`、B19 | 无Query/Mutation/持久存储/URL秘密；显式隐藏、导航、已观察到的失效与迟到响应；未知写入只读核对，查不到不推断回滚 |
| 默认关闭与受控迁移/回退 | `test_claim_foundation.py`、`test_claim_persistence.py`、HTTP/容器测试 | 功能关闭不暴露路由或动作；0003仅受控迁移；存在发布/请求/审计或新增scope引用时拒绝破坏性降级；保留归属和密钥 |
| 真实HTTPS与代理限制 | 原B17/B18、B19、应用容器验收 | 发布/领取16KiB、JSON/no-store错误、认证和权限拒绝；沿用可信CA、非root及TLS/rootless隔离 |
| 有限竞争结果与最终事实一致 | B20、`claim-metrics.ts`、`claims-browser-fixture.py` | 64身份、32同主体调用者；96–192新终态；8重放/1冲突不增加终态；报告资源/池/nearest-rank延迟，最终SQL守恒 |
| 原回归与清理完整 | 全部质量任务、原23身份、原数据SQL、追加SQL、清理断言 | 不删原断言；原记录/配置/会话/Token/审计哈希均保留；容器/卷/网络清除；不得以跳过或测试收集代替执行 |

后端测试文件均位于`backend/tests`，前端测试位于`frontend/src/features/claims`，浏览器用例位于`frontend/e2e/claims.spec.ts`。完整浏览器方法与样本限制见[客户端验收](claim-browser-acceptance.md)。

## 判定方法

1. 先核对01基础/发布和02永久领取/故障补验各批实际签收证据；既有已通过项保留原证据，不无依据增加重复验收任务。
2. 对03最终提交核对前端与后端质量、完整真实服务、原数据及新增领取HTTPS、测量、精确SQL、应用容器、原23身份及最终清理。失败按固定phase/行号或固定SQL检查码定位；修复后复验受影响场景与规定回归。
3. 将实际样本数、请求结果分组、延迟分位、资源/池、请求/记录/分配/审计总量及未覆盖项写入状态中心。不保存完整日志、响应、秘密或截图。
4. 全部满足后只签收本次手动发布/永久领取必要增量。资源池、账号池、任务池、设备、批量、回收/转让、自动发布、外部开放均不是本批完成项。

## 边界与后续

浏览器核心HTTPS闭环与本地分支测试分别记录：原文后台可见性事件已有本地状态事件测试，未做原生窗口切换实测时必须继续明确该限制，不能包装成已验证的浏览器/操作系统兼容承诺。真实导航、主动清除、凭据失效及迟到交付的覆盖也不能据此遗漏。

32调用者的有限正确性样本不等于1000设备、持续QPS、容量SLO或生产可用性。2026-10-16用户明确“暂时不考虑这些”，暂停收集P8服务器规格、设备请求负载及RPO/RTO；这不取消本批已批准的有限样本一致性验收，也不授权部署。P5功能验收与生产发布门槛独立，后续上线规划等用户恢复考虑时再推进，不擅自填入生产资源或恢复承诺。
