# ADR-038：前端现有依赖精确安全修补（完整方案，已批准）

授权接续：2026-10-24用户明确批准658bbe8完整§1–7，按精确补丁/复现/完整复验执行。下文待确认为提案历史；实施及验收结果唯一见PROJECT_STATUS.md。

日期：2026-10-24。背景是已批准的ADR-037/AUTO-02A验收被现有依赖审计阻断；本提案不扩大HTTP安全方案。完整确认范围为本§1–7，仅项目内精确安全补丁与必要复现/全部验收，未安装或修改任何依赖。

## 1. 已观察到的问题及影响

[流水线#578](https://git.anid.cn/ancner/api/-/pipelines/578)源d0c01c8488a67a29630107220acd2822b721cff8；[frontend_check/2177](https://git.anid.cn/ancner/api/-/jobs/2177)在既有npm audit --audit-level=high处失败，报告4个受影响包节点（3 moderate、1 high），不是4条独立漏洞：@vitest/mocker含两个公告、fast-uri含四个公告，vitest为受传递依赖影响的直接包，Zod为高危直接运行依赖。本机只读npm audit --json独立复现同一结论；审计是当时结果，不保证未来公告数据库不变。

目前没有本批可交付的新镜像或完整浏览器/隔离后端签收，AUTO-02A不能退出，B未开始。原#571是原format1版本，不能宣称包含HTTP/端口优化。没有证据表明本项目或实际主机已被攻击；不把开发依赖公告描述成已发生生产入侵。

## 2. 精确更新清单及依据

| 范围 | 当前 | 推荐修补 | 目的及证据 |
| --- | --- | --- | --- |
| 运行依赖zod | 4.6.5 | **4.6.6** | [GHSA-mrhx-c7xc-m3w5](https://github.com/advisories/GHSA-mrhx-c7xc-m3w5)列出4.6.6为修补版本，处理集合验证资源消耗；选最小补丁，不追随audit建议的4.6.7 |
| 开发依赖vitest | 4.1.11 | **4.1.12** | [手工mock注入](https://github.com/advisories/GHSA-qxg6-89mg-rqv8)、[Windows路径绕过](https://github.com/advisories/GHSA-xp26-3454-mjgp)均列出mocker4.1.12修补；Vitest精确依赖同版组件，不能只替换其一个内部包 |
| Vitest必要锁节点 | @vitest/expect、mocker、pretty-format、runner、snapshot、spy、utils均4.1.11 | 上述七项均**4.1.12** | 只读npm元数据核对vitest4.1.12声明；其余传递包保持现有版本 |
| 已锁定Ajv的传递依赖fast-uri | 3.1.8 | **3.1.9** | [协议解码](https://github.com/advisories/GHSA-w74x-v6f9-j3xg)、[相对路径等价](https://github.com/advisories/GHSA-xhq7-xmqj-769h)、[主机规范化](https://github.com/advisories/GHSA-wjr9-j795-jxcr)、[首段冒号](https://github.com/advisories/GHSA-333x-w4r6-6crp)；现有Ajv8.20.0的^3.0.1范围允许该补丁，不新增直接依赖 |

只读npm view确认三个目标版本存在，Vitest4.1.12声明支持Node ^20.0.0，包括固定20.20.2；未安装新版本，不将元数据兼容当实际运行通过。Zod/fast-uri未通过此次元数据查询声明额外Node engines门槛，实际兼容仍需本机及CI验证。

允许改frontend/package.json中的两项精确版本及package-lock.json根记录/上述十个包节点的必要version/resolved/integrity/关联版本元数据；十个节点=Zod、Vitest、七个@vitest组件及fast-uri。不得引入新包、改变锁树其他包版本、升级Vite7.3.7/Ajv8.20.0/ESLint/React/TypeScript/Playwright等，或新增override/直接fast-uri依赖。若发现目标包声明要求上述范围以外的变化，停止解算并报告，不静默扩大授权。

## 3. 备选与推荐理由

推荐上述同版本系列最小补丁：解决已确认公告，保留技术栈、运行时、既有依赖图边界及测试工具。仅修Zod虽可解除当前high阈值失败，但留下已知开发工具问题，故集中修补同一审计发现。升级Vitest5/所有最新包、npm audit fix --force、放宽审计阈值、仅审生产依赖或删除审计任务均不采用。没有必要为本问题修改Node/Python、浏览器资源或Runner。

## 4. 实施与项目内安装边界

获得完整批准后，先用随Node20.20.2的npm10.8.2更新两项精确声明，并以package-lock-only/ignore-scripts方式生成候选锁；fast-uri仅更新传递锁记录至3.1.9。先对比所有锁节点，确认恰好上述十项版本变化及必要根记录、无新增/移除/无关版本变化。不要手写integrity或伪造锁文件摘要；解算无法保持精确范围时停止并说明。

候选锁核对通过后，仅在frontend执行npm ci --ignore-scripts复现项目依赖，用于类型/校验/测试/构建及浏览器验收。保留engine-strict；不全局安装、不运行任意包生命周期脚本，不改mise、Node20.20.2、npm10.8.2、Python3.11.16、uv、后端锁、宿主、Runner或实际服务。原ADR-037批准的实现/修复保留，不因安装而改业务语义。

## 5. 验证与退出标准

先复核锁树及npm ls/固定运行时，再运行原npm audit --audit-level=high和完整只读JSON审计；确认本次四个受影响节点的已知公告均消除。不得把audit响应失败当零漏洞；若新增其他公告则记录并评估，不顺便升级未知范围。

运行完整前端类型/ESLint/Prettier/Vitest/生产构建、现有浏览器资源检查，以及原全部后端/部署/机器契约检查；本地隔离服务未提供的测试仍据实跳过。随后以一个完整提交运行原十项隔离CI及已批准ADR-037真实HTTP/HTTPS、刷新/新标签/退出、存储故障/未知消费、原业务/SQL/重建验收。既有自然过期/密码复核/限流/所有时间窗口保持，不缩短等待或删断言。

AUTO-02A仍须全部门槛成功后退出，之后才能按原已批准范围推进B的三镜像/layout v2/成品YAML/README/原归档冷导入/双入口/重建/下载证明。依赖安装、编译成功或单项测试不能替代完整验收；修补批准不等于上线授权。

## 6. 风险与回退

Zod是运行依赖，需关注严格模型/时间格式/枚举及错误处理的兼容；Vitest组件更换需验证测试发现、mock/计时及Windows/Linux一致；fast-uri为已锁定Ajv传递包，复现npm ls同时显示解析器可选peer引用；不能仅凭依赖树认定是否进入生产bundle，需验证完整前端/ESLint和锁树复现。不以新增XSS豁免、扩大HTTP存储范围或弱化协议修复兼容问题。

若补丁出现不兼容，保留已验证旧制品和项目数据，停止新镜像发布；可在项目内撤回本补丁声明/锁至安装前记录以分析，但旧版本仍有已知公告，不能因此关闭审计或作为新版本签收。必要时另提向前修复，不修改真实部署或已有数据库。复现仅限现有frontend/node_modules，不执行破坏性清理其他目录。

## 7. 本次完整确认范围与后续

完整确认本§1–7即允许：两项直接依赖精确补丁、七项Vitest必要组件和fast-uri3.1.9锁更新、必要根/锁元数据、项目内npm ci --ignore-scripts复现，并执行原全部本地/隔离验收，随后继续原已批准AUTO-02A→B。没有其他依赖/工具/环境升级授权；若超出这十个节点，停止报告。

不新增依赖或业务表/接口/权限，不改Runner/宿主/实际主机，不部署生产，不实施BACKUP。当前仅提交可审查方案，等待用户明确确认；依据AGENTS.md §2–3，ADR-037明确“不新增依赖”及现有精确安装授权不覆盖此次安全补丁，不能自行安装。
