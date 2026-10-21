# Vite 7.3.7 精确安全修补方案

日期：2026-10-21。状态：**用户已明确批准d7b76e2完整§1–7，精确补丁17397ab由#511原八项完整验收通过并签收**。
当前验收状态唯一见 [PROJECT_STATUS.md](../PROJECT_STATUS.md)，授权规则见 [AGENTS.md](../AGENTS.md)，决定索引为 ADR-029。

## 1. 背景与实际证据

UX-15 的 5640fa6 / GitLab #509 在 frontend_check/#1809 的 `npm audit --audit-level=high` 失败，尚未执行该任务的类型、规范、测试或构建。报告 Vite 7.0.0–7.3.6 的一项 high，关联三份 launch-editor 公告；不能说成新业务测试失败，也不能用本地429项通过覆盖审计失败。原高危门槛保持。

提案核验时，本地 package.json、package-lock.json 与已安装包均为 Vite 7.3.6，锁中仅一个 Vite 副本。未声明独立 launch-editor；旧版 Vite 7.3.6 的 dist/node/chunks/config.js 内打包了 launch-editor 2.14.1。因此新增或 overrides 一个外部 launch-editor 不能据此认定修复了 Vite 内置代码。

## 2. 公告与影响边界

已只读核验以下官方维护者公告及 GitHub 审核条目：

- [Windows 文件存在检查绕过，high](https://github.com/vitejs/launch-editor/security/advisories/GHSA-587h-7wmj-h5pm)：影响 Windows 的相关编辑器启动路径，组合其他缺陷可能命令注入；列出 Vite 7.3.7 为该支线修复版本。
- [Windows 百分号转义，moderate](https://github.com/vitejs/launch-editor/security/advisories/GHSA-698v-4r3x-3vcv)。
- [编辑器参数误解释，moderate](https://github.com/vitejs/launch-editor/security/advisories/GHSA-r825-w8mm-5pxw)：具体编辑器/WSL等前置条件按公告判断。

CI 的 high 是对 Vite 包的审计结论，不能把三份公告都称为 high。项目使用 Windows，不能只因 CI 是 Linux 就忽略；但当前没有实际命令执行或凭据泄漏证据。问题位于开发工具/编辑器启动能力，不据此宣称已有生产事故。现有开发绑定127.0.0.1、生产静态构建方式和默认关闭规则不变。

## 3. 备选与推荐

| 方案 | 判断 |
| --- | --- |
| 固定 Vite 7.3.7，保留其他包与运行时 | 推荐：同一7.3支线精确补丁，修复版本可核验，变更面最小 |
| 降低审计等级、忽略公告或强制通过 | 不采用：绕过既有质量门槛，未修复组件 |
| 单独装 launch-editor 或添加 overrides | 不采用：Vite包含打包代码，外部版本不等于替换内置代码 |
| 升级 Vite 8 / Node / 其他整套依赖 | 不在本方案范围：扩大兼容及环境变更 |

## 4. 已核验的精确版本与允许范围

- 推荐唯一直接版本变更：frontend 的开发依赖 `vite: 7.3.6 → 7.3.7`，保持精确固定，不用范围、latest 或 `audit fix --force`。
- [官方版本源码](https://raw.githubusercontent.com/vitejs/vite/v7.3.7/packages/vite/package.json)和[官方包源元数据](https://registry.npmjs.org/vite/7.3.7)均声明 Node `^20.19.0 || >=22.12.0`，允许本项目20.20.2。与本地7.3.6逐键对照，dependencies、optionalDependencies、peerDependencies、engines均无差异；这只是元数据核验，不等于安装/构建兼容已通过。
- 官方元数据发布的包为 `https://registry.npmjs.org/vite/-/vite-7.3.7.tgz`，integrity 为 `sha512-AHEzTORMbi7/7aXp7w7KZ5+DCUdSeLsJz0grY8xHpc9DHdYb0vQu6DqJfm2tOw3gDExNgPgnJTXxM6syYFHaCA==`。提案核验时未下载/执行该包；实施时由npm按锁文件校验，保持默认TLS，实际安装与验证见状态中心。
- 只允许前端项目内更新 package.json、package-lock.json 中的 Vite 根声明/包节点及其必要元数据；其他包的版本、resolved、integrity 不应改变。若解算引入其他包变化，停止安装，先报告精确差异，不能扩大解释为批量升级授权。
- Python3.11.16、Node20.20.2、npm10.8.2、uv、后端、其他直接/传递包、浏览器资源、镜像基础版本、Runner权限与生产环境全部保持。

## 5. 确认后的实施顺序

1. 保存当前 Git 基线并核对工作区，使用已核验 mise Node20.20.2 配套 npm10.8.2，仅在 frontend 执行精确锁定更新，禁用生命周期脚本。推荐精确操作为 `npm install --save-dev --save-exact --package-lock-only --ignore-scripts vite@7.3.7`；此命令仅在用户确认后执行，实际结果见状态中心。先更新锁文件再比较全部包节点；不混用包管理器，不改全局配置或使用其他运行时。
2. 节点差异符合§4后，在 frontend 用 npm ci --ignore-scripts 复现项目依赖；默认包源/TLS和既有项目缓存不变。没有安装新服务或本机浏览器/Docker。
3. 运行原高危审计门槛、完整前端质量/429项及构建，核对实际测试数和原文清理/未知状态/迟到身份断言。不得减少断言或延长安全时间窗。
4. 提交精确包/锁变更与状态，运行原完整八项CI，包含真实PG/Redis、原30浏览器、最后管理员/复核期限/未知写入/跨标签、最终SQL及资源清理。
5. 全部通过后才能签收UX-15及修补；本地/CI任何新增问题按证据定位。若仍有其他审计项，记录包、严重度与公告，不无界升级或隐瞒。

## 6. 风险、验证与回退

同支线补丁仍可能影响开发服务器、打包输出或测试集成，因此元数据兼容不能替代Windows及Linux完整验证。重点核对锁文件无无关漂移、精确版本生效、原审计通过及原全部流程/事实保持；不运行攻击利用代码来验证。

出现不兼容时停止后续签收，保留失败证据；可撤回本次包/锁提交供定位，不回滚UX-15修复、不动数据库。回到7.3.6只表示恢复调查基线，仍带已知漏洞，不能以降低审计等级、风险豁免或生产部署作为回退完成。需要其他版本/依赖、环境变更时另审。

## 7. 本次请求确认的完整范围

仅批准§4–6的 Vite 7.3.7 项目内精确补丁、锁文件更新与依赖复现、原全部本地/隔离CI验收及状态同步。没有新增库、运行时/全局升级、宿主/Runner修改、审计放宽或生产部署。既有Git和CI授权不扩大为依赖安装授权；确认后按此方案实施，不重复询问同一批准。
