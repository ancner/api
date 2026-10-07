# P3-05 前端身份交互实施方案

日期：2026-10-08。状态：ADR-018已确认，按批次实施；确认依据见DECISIONS.md，实际安装、实现及验收进度仅在PROJECT_STATUS.md维护。

## 1. 范围与前置条件

P3-03/04 后端已验收，契约见 [身份设计](identity-design.md)，证据索引见 [后端验收](identity-backend-acceptance.md)。沿用 ADR-014/016 已批准的单租户、JWT 内存存储、HttpOnly 刷新 Cookie、Origin/CSRF、严格刷新重放及 RBAC 范围策略，不改后端协议或数据库。

本阶段交付登录、首次改密、个人资料、会话、范围内用户管理、API Token 管理与只读审计交互。机器主体不登录后台，后台不使用 API Token 代替人类登录。不开数据接收/领取页面、不实现多租户、动态角色编辑或生产部署。

前端仍为空根节点，已有 React 19.3.0、Vite、TypeScript、TailwindCSS、Shadcn 配置、Vitest 与两个工具测试。2026-10-08 使用 Node 20.20.2 / npm 10.8.2 复验 `npm run check`、`npm run build` 通过（2 项测试）；这只证明现有基线，不证明下表新依赖可安装。

## 2. 项目内依赖安装请求

仅在 `frontend` 使用既有 npm 添加下列精确版本，保留 package-lock.json、engine-strict 和既有运行时。2026-10-08提案准备时只读核对官方npm元数据中的直接engines、peerDependencies、弃用标记，当时未解算完整树或执行安装/审计；确认后的实际结果统一见状态中心。表中“未声明”不能证明完整依赖树兼容。

| 依赖 | 固定版本及官方元数据 | 用途 | 直接兼容要求 |
| --- | --- | --- | --- |
| react-router | [7.18.4](https://registry.npmjs.org/react-router/7.18.4) | SPA 路由、登录和权限入口 | Node >=20；React >=18 |
| @tanstack/react-query | [5.104.1](https://registry.npmjs.org/@tanstack%2Freact-query/5.104.1) | 服务端查询、更新后失效 | React 18/19；Node 未声明 |
| axios | [1.20.0](https://registry.npmjs.org/axios/1.20.0) | 同源协议和错误适配 | Node 未声明 |
| zustand | [5.0.15](https://registry.npmjs.org/zustand/5.0.15) | 不持久化的会话生命周期状态 | Node >=12.20；React >=18 |
| react-hook-form | [7.89.0](https://registry.npmjs.org/react-hook-form/7.89.0) | 表单提交、字段错误、重复提交保护 | Node >=18；支持 React 19 |
| zod | [4.6.5](https://registry.npmjs.org/zod/4.6.5) | 表单及传输边界校验 | Node 未声明 |
| @hookform/resolvers | [5.9.1](https://registry.npmjs.org/@hookform%2Fresolvers/5.9.1) | React Hook Form 与 Zod 连接 | RHF ^7.55；Zod 3.25/4 |
| @radix-ui/react-slot | [1.4.0](https://registry.npmjs.org/@radix-ui%2Freact-slot/1.4.0) | Shadcn 按钮组合基础 | 支持 React 19；Node 未声明 |
| class-variance-authority | [0.7.1](https://registry.npmjs.org/class-variance-authority/0.7.1) | Shadcn 组件样式变体 | clsx ^2.1.1；Node 未声明 |
| @testing-library/react（开发） | [16.3.3](https://registry.npmjs.org/@testing-library%2Freact/16.3.3) | 按可访问名称验证交互 | Node >=18；React/DOM 18/19；DOM ^10 |
| @testing-library/dom（开发） | [10.4.2](https://registry.npmjs.org/@testing-library%2Fdom/10.4.2) | 测试查询和必要 peer 依赖 | Node >=18 |
| @testing-library/user-event（开发） | [14.6.7](https://registry.npmjs.org/@testing-library%2Fuser-event/14.6.7) | 键盘、输入与点击测试 | Node >=12；DOM >=7.21.4 |
| jsdom（开发） | [27.4.0](https://registry.npmjs.org/jsdom/27.4.0) | Vitest 模拟 DOM | Node ^20.19 / ^22.12 / >=24 |

已确认的项目安装方式（工作目录为frontend，实际执行和审计结果见状态中心）：

```powershell
npm install --save-exact --ignore-scripts react-router@7.18.4 @tanstack/react-query@5.104.1 axios@1.20.0 zustand@5.0.15 react-hook-form@7.89.0 zod@4.6.5 @hookform/resolvers@5.9.1 @radix-ui/react-slot@1.4.0 class-variance-authority@0.7.1
npm install --save-dev --save-exact --ignore-scripts @testing-library/react@16.3.3 @testing-library/dom@10.4.2 @testing-library/user-event@14.6.7 jsdom@27.4.0
```

请求范围含上述包的必要传递依赖及声明/锁文件更新；不升级现有直接依赖，不安装可选的其他表单校验器、图表库、图标库、Shadcn CLI 或浏览器。class-variance-authority 的声明许可为 Apache-2.0，其余候选直接包声明 MIT；安装后还需审查传递依赖许可和审计结果。

React Router 当前 latest 8.4.0 要求 Node >=22.22.0，jsdom latest 30.1.2 要求 Node ^22.22.2 / ^24.15 / >=26，因此不采用 latest。依据分别为 [Router 元数据](https://registry.npmjs.org/react-router/8.4.0)、[jsdom 元数据](https://registry.npmjs.org/jsdom/30.1.2)。不得通过升级 Node、`--force` 或关闭 engine-strict 绕过问题。完整依赖树不兼容或高危审计失败时保留错误、提出替代版本，不静默改变安装范围。

## 3. 前端职责与恢复流程

采用已有 Vite SPA，React Router 的 [Declarative 模式](https://reactrouter.com/7.18.4/start/declarative/installation)，不引入 SSR、BFF 或新框架。建议目录职责：`app` 组装路由和 Provider；`lib/http` 适配协议；`features/auth` 管理认证生命周期；`features/identity` 承载既有身份用例交互；`components/ui` 为必要的 Shadcn 基础组件。目录只在有实际代码时建立。

1. Axios 限于同源 `/api/v1`。正常身份操作使用人类 JWT，Cookie 操作按现有契约携带 CSRF；浏览器自己设置 Origin，不手工伪造。禁止把认证头发送到调用方提供的外部 URL。错误转换仅输出公开 message、error_code、request_id，禁止直接记录 AxiosError/config、密码和请求体。
2. Zustand 只保存内存中的认证状态（初始化、未登录、已登录、必须改密、服务不可用）及必要 JWT/CSRF。不使用 persist、localStorage、sessionStorage、IndexedDB 或 URL 保存凭据。TanStack Query 管理服务端资料，不复制角色/权限事实到多个长期状态来源。
3. 首次打开/刷新页面按已批准 context → refresh 流程恢复。刷新 401 清理旧身份，再建立新的预登录 context；失败登录消耗的预登录上下文不能复用。临时会话仅进入资料、改密和退出，改密成功后全部登录会话已被后端撤销，前端清理并要求重新登录。
4. 同一标签页所有刷新共用一个进行中的 Promise，初始化亦合并，以覆盖 React StrictMode 重复挂载。依据服务端有效期协调主动刷新；不得对每个 401 分别刷新或递归重发。跨标签页仍遵循已批准的严格重放拒绝，不新增持久化凭据或更改后端宽限策略。
5. 退出、认证失败、身份切换增加会话代次，取消相关请求并清空查询缓存。晚到的登录、刷新、资料和管理响应只能更新其发起时的代次，不能恢复退出后的身份或混入另一用户的数据。
6. 401 终止当前身份并要求重新登录；403 区分权限拒绝和后端明确要求的近期密码复核；503 显示服务不可用。刷新网络失败/提交结果未知时不得自动再次消费旧 Cookie，提供重新认证恢复。具体恢复必须按后端契约测试，不把不确定写入显示为成功。
7. 显式禁用认证及写操作自动重试；查询也需明确配置，不沿用 [TanStack Query 的默认重试和自动重新获取](https://tanstack.com/query/latest/docs/framework/react/guides/important-defaults) 影响会话动作。写请求超时后先核对元数据，不能自动重签 Token、再次创建用户或重置密码。
8. `/me` 的当前动作及范围驱动页面、菜单、按钮和目标选择，角色名称不替代后端动作/归属判断。服务端仍逐次鉴权；权限变更后失效相关查询，拒绝结果不能被缓存的可见按钮掩盖。
9. 近期密码复核绑定当前会话，密码仅存在当前输入和请求生命周期。API Token 原文、临时密码仅在成功后的局部一次性交付视图短暂展示；不放入 Query 缓存或全局 store，不日志化，关闭、导航或退出时清除。结果丢失时不能重新展示原文，应核对元数据并按受控撤销/重签或重置流程恢复。

## 4. 分批交付及验收

| 批次 | 交付目标 | 依赖 | 退出条件 |
| --- | --- | --- | --- |
| P3-05A | 获准后锁定依赖、HTTP 边界、认证协调器和状态清理 | 本方案与安装范围确认；后端契约已验收 | 完整依赖树兼容、质量/构建/高危审计通过；单次刷新、StrictMode 初始化、晚响应、401/503和禁止自动重发有测试 |
| P3-05B | 登录、首次改密、个人资料、退出及近期密码复核 | A | 必填/错误/加载/重复提交、临时会话限制、改密后重新登录；秘密不持久化；真实服务接入证据与模拟测试分开记录 |
| P3-05C | 用户/角色摘要、会话、Token、只读审计交互 | B；既有管理契约 | 普通用户自身范围、管理员授予上界、超级管理员审计、机器后台拒绝；当前会话撤销清理、一次交付、未知提交处理、最后管理员冲突有交互验证 |
| P3-05D | 权限和故障回归、交接 P3-06 | A–C | 类型/代码/格式/组件测试/构建/审计和 Linux CI 通过；未覆盖浏览器项明确登记，不以 jsdom 宣称 Cookie/TLS 验收 |

建议前端路径：`/login`、`/password`、`/account`、`/sessions`、`/users`、`/users/:id`、`/tokens`、`/audit`；这些是 SPA 导航，不是新增后端接口。采用中文非技术标签、现有 Shadcn 中性色体系、可访问字段/错误提示及键盘交互，明确加载、空结果、禁用、拒绝和服务故障状态，不添加无数据的示例仪表盘。

Vitest 增加 `.test.tsx` 和 jsdom 测试环境，已有纯工具测试继续保留；使用 [Testing Library](https://testing-library.com/docs/react-testing-library/intro/) 按用户可见行为断言。jsdom 不是真实浏览器，不能验证 HttpOnly/SameSite、跨标签页 Cookie 竞争、实际导航与生产 HTTPS。P3-06 必须补真实服务和浏览器验证，若需安装浏览器工具则另列环境/依赖方案，本次不包含下载授权。

本地接入保持同源：后续按需配置 Vite `/api` 到本地后端的开发代理；仅沿用后端已批准且显式开启的 localhost 开发 Cookie/Origin 例外，不扩大 CORS、允许来源或生产代理信任。生产依旧由 Nginx 同源反代，HTTPS、发布密钥、受控开户、备份和容量归 P8。

## 5. 风险与回退

实施细化（2026-10-08，沿用既有协议）：JWT/CSRF仅在认证协调器闭包内，Zustand只暴露状态和到期时间。所有Cookie参与动作通过同一队列串行；显式重新登录先context→logout（401表示没有有效旧会话）→新context→login，避免刷新结果不确定时拿旧会话CSRF尝试预登录。失败/未知结果不自动重发；此流程不是后台自动重试。退出先清内存再等待旧Cookie操作结束，context后撤销当前Cookie；失败保留服务不可用状态，不声称服务端撤销成功。A只建立可测试基础和组装工厂，暂不挂载空入口或实现页面。

- 固定 Node 20 已有生命周期风险，此方案不豁免 P8 的运行时决策。直接包元数据核验不足以承诺传递依赖兼容或安全；安装后检查完整树、许可、审计和 Windows/Linux 构建。
- 单次刷新仅限单标签页，跨标签页严格重放可能要求重新登录；不能把便利性修复变成未经批准的安全宽限。
- 未知提交、缓存权限、退出后晚响应和一次性交付丢失必须有针对性测试，不以普通成功页面代替。
- 未实施时修订提案即可；实施后可通过聚焦 Git 回退恢复前端声明/锁文件和界面，服务端认证策略不倒退、不恢复已撤销凭据、不操作生产数据。

确认范围：ADR-018上述前端组合及9个运行依赖、4个开发依赖的项目内安装和必要传递依赖已获准，按A→B→C→D小批次实现与验收。方案确认不等于所有页面或浏览器验收完成。
