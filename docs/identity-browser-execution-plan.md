# P3-06 浏览器验收执行与安装方案

日期：2026-10-08。方案已按cf06500确认请求后的用户继续指示批准，按ADR-019分批实施；以下保留审查时的安装命令、候选证据与授权范围，实际执行结果仅见PROJECT_STATUS.md。真实验收矩阵见[identity-browser-acceptance.md](identity-browser-acceptance.md)。

## 1. 缺口和推荐方案

P3-05A–D已通过#81，前端149项/后端370项及容器基线具备。当前进程没有TEST_DATABASE_URL/TEST_REDIS_URL，本机没有已验证的隔离Redis/Docker；现有CI容器验收使用不可连接的依赖占位地址，只检查启动/静态/拒绝行为，不能拿来直接做登录。现有frontend也没有真实浏览器测试依赖。

推荐沿用公用Linux runner及已批准的rootless DinD/TLS，在任务内启动一次性完整测试栈，新增Playwright Chromium浏览器验收。所有下载和Linux系统依赖安装都发生在测试镜像构建中，不安装本机Docker、浏览器、Redis或更改mise/Python/Node。现有应用镜像与产品协议不变；新增测试专用Compose、TLS配置、fixture及验收任务。

备选一：用户提供隔离PostgreSQL/Redis和HTTPS后台，复用桌面已有浏览器手工验收；需要提供环境和管理测试数据，故障/竞争复现及自动回归成本较高。备选二：独立runner或长期测试主机；隔离/资源控制更灵活，但当前没有必要新增维护成本。备选三：直接使用官方Playwright镜像；其内置运行时未核验为指定Node20.20.2/npm10.8.2，因此推荐从已使用的固定Node镜像构建，不用镜像内的其他Node运行工程。

## 2. 精确新增依赖和安装授权

本次只读核验官方元数据，未执行npm安装、依赖树解算或浏览器下载。曾检查1.58.2候选，最终推荐官方当前文档对应的**1.64.0精确版本**；固定版本可兼容Node20要求，并使用其配套浏览器，不引入旧候选或latest浮动安装。

| 范围 | 固定候选 | 用途与当前只读证据 |
| --- | --- | --- |
| frontend开发依赖 | @playwright/test 1.64.0 | 真浏览器测试、断言、上下文/多标签页；官方engines >=20，Apache-2.0 |
| 必要传递依赖 | playwright 1.64.0、playwright-core 1.64.0 | 上述包声明的精确依赖；均engines >=20、Apache-2.0，本版本无optionalDependencies声明 |
| CI浏览器资源 | chromium-headless-shell revision 1248，版本156.0.8078.4；ffmpeg revision 1013 | 由1.64.0官方browsers.json与`--only-shell chromium`选择，限制Chromium，不下载Firefox/WebKit或本地浏览器；禁止录像 |
| CI基础镜像 | node:20.20.2-bookworm-slim | 现有固定Node/npm组合；不采用包含其他Node的测试镜像运行工程 |
| CI镜像系统依赖 | Playwright1.64.0 Debian12-x64 tools/chromium清单及必要Debian传递库；ca-certificates、libnss3-tools | 浏览器运行、字体及任务内测试CA信任；仅镜像内apt安装，不在宿主/Windows安装，不执行apt upgrade |

官方Debian12 tools清单为xvfb、fonts-noto-color-emoji、fonts-unifont、libfontconfig1、libfreetype6、xfonts-scalable、fonts-liberation、fonts-ipafont-gothic、fonts-wqy-zenhei、fonts-tlwg-loma-otf、fonts-freefont-ttf；Chromium清单为libasound2、libatk-bridge2.0-0、libatk1.0-0、libatspi2.0-0、libcairo2、libcups2、libdbus-1-3、libdrm2、libgbm1、libglib2.0-0、libnspr4、libnss3、libpango-1.0-0、libx11-6、libxcb1、libxcomposite1、libxdamage1、libxext6、libxfixes3、libxkbcommon0、libxrandr2。实际安装版本和传递库通过构建记录核对；固定Playwright版本不保证Debian仓库内容永久不变。

请求确认后，在frontend用既有npm进行**项目内**安装并更新package.json/package-lock.json：

```powershell
$env:PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD = '1'
npm install --save-dev --save-exact --ignore-scripts @playwright/test@1.64.0
```

安装只新增这一直接开发依赖及必要传递项，不升级现有直接依赖；核对完整树、许可、高危审计、engine-strict和指定运行时。环境变量仅用于该安装过程，结束恢复原值。与ADR-018不同，本次请求明确包含下列**CI镜像内**安装和浏览器资源下载：

```sh
npm ci --ignore-scripts
./node_modules/.bin/playwright install --with-deps --only-shell chromium
```

另在同一测试镜像安装ca-certificates/libnss3-tools，镜像构建完成后核验Node/npm/Playwright和浏览器版本。上述命令当前仅为审查材料，未执行。完整兼容、漏洞和浏览器启动尚待实际验收，不能由engines声明替代。

来源：[test包元数据](https://registry.npmjs.org/@playwright%2ftest/1.64.0)、[playwright元数据](https://registry.npmjs.org/playwright/1.64.0)、[core元数据](https://registry.npmjs.org/playwright-core/1.64.0)、[固定浏览器资源](https://github.com/microsoft/playwright/blob/v1.64.0/packages/playwright-core/browsers.json)、[固定Linux系统依赖](https://github.com/microsoft/playwright/blob/v1.64.0/packages/playwright-core/src/server/registry/nativeDeps.ts)、[官方CI说明](https://playwright.dev/docs/ci)、[官方Docker说明](https://playwright.dev/docs/docker)。网页示例不是本项目授权：不照搬浮动Node、host IPC或SYS_ADMIN建议。

## 3. 一次性拓扑与安全边界

新增任务拟为identity_browser_acceptance，复用.rootless_docker配置与ancner标签。仅使用任务独立引擎/网络，唯一Compose project含项目/流水线/任务编号；普通任务和测试容器非特权，不改runner服务允许列表、宿主socket、全局privileged或TLS配置。现有六项CI保持，新增第七项作为P3-06分批验收门槛。

栈包含：PostgreSQL17.11-bookworm、Redis7.4.7-alpine、现有backend/frontend应用镜像、测试专用HTTPS入口及浏览器测试镜像。数据库/Redis与浏览器只加入该任务网络，无宿主或公网端口，无真实环境连接。每任务全新数据库/Redis和测试主体，迁移由单一步骤执行已有revision，应用启动不建表。

测试HTTPS入口拟使用`https://api.test:8443`，Compose网络别名仅任务内解析，签发SAN匹配的任务专用服务器证书。复用已安装cryptography生成一次性CA/服务器证书，私钥在任务临时目录/受控容器内生成，通过临时文件/卷注入，禁止进入镜像层、日志、仓库或CI产物。浏览器测试容器的OS/NSS信任库导入该CA；任务结束销毁，不导入宿主或用户浏览器。禁止ignoreHTTPSErrors、忽略证书错误参数或关闭产品TLS校验；若信任无法生效，先修复测试链路，不把HTTPS项改为通过。

保持精确允许Origin、生产式Secure/HttpOnly/SameSite/Path Cookie属性，开发不安全Cookie开关为false。TLS仅终止在测试Nginx入口，内部反代沿用HTTP应用端口与同源/api；不放宽产品CORS/代理信任/CSRF/刷新宽限，不修改生产部署配置。

浏览器以镜像内非root用户运行，只访问本任务可信应用。为兼容rootless容器，方案包含**测试浏览器沿用Playwright默认chromiumSandbox=false**，这是明确的测试执行边界，未批准前不实施；不是产品认证/TLS降级，也不允许访问外部/不可信页面。Docker非特权、默认seccomp、no-new-privileges、无额外capability和私有共享内存作为容器隔离，不使用host IPC或SYS_ADMIN。若要求启用Chromium内部sandbox，作为备选验证现有内核支持，不自行放宽容器安全配置。

仅一个测试worker、测试重试为0、设置单例/全局及任务超时，浏览器拟限制2GB内存、1CPU、512MB私有shm；实际runner容量未测量，不承诺能同时满足所有资源。如启动/内存/网络不足，记录失败再调整项目内测试资源或提出方案，不改变宿主配置。仍按已有“哪个镜像/下载失败就处理哪个”方式报告准确缺失资源，不预先下载整套镜像到本地。

## 4. 测试主体、证据与故障注入

初始化步骤限定新建CI数据库，使用已审查迁移及应用初始化用例建立一次性超级管理员，再通过实际认证/管理契约建立其他角色、临时密码与机器主体。密码/Token/签名材料随机生成，不通过聊天提供；fixture不能将原文写入pytest/Playwright通用断言错误、命令行参数或日志。fixture记录只供同任务受控进程/临时卷读取。

成功路径必须由真实浏览器对真实HTTP服务执行；禁止用路由mock成功响应替代身份闭环。故障项可在隔离代理或浏览器网络控制层丢弃真实服务已提交的响应，之后用受控查询核对最终持久化。数据库/Redis故障只操作本任务服务；审计和撤销以持久化断言与浏览器行为共同验收。

关闭trace、录像、截图、storageState落盘、HAR和默认HTML报告。采用自定义脱敏报告只输出用例编号、通过/失败、公开错误类别、版本/非敏感断言；禁止原始失败DOM、定位器输入值、网络响应体/认证头或完整异常输出到公共日志。需要详细诊断时先做脱敏，不把凭据留在CI artifact。

任务EXIT清理自身Compose容器/网络/卷和临时凭据目录；正常/失败/取消均考虑清理，保留明确脱敏结果。公用runner中断可能导致任务内残留，必须核对本任务资源并在受控范围清理；不触及其他流水线或生产资源。

## 5. 分批实施与验收

| 批次 | 交付 | 验收/退出条件 |
| --- | --- | --- |
| P3-06A | 获准后锁定依赖、测试镜像/Compose/CA/隔离fixture、首个真实登录/刷新/退出闭环 | 指定运行时和锁树兼容/审计、可信HTTPS及真实Cookie、隔离迁移与浏览器启动成功；现有六项CI回归；尚不宣称完整P3-06 |
| P3-06B | 角色/目标/临时会话、生命周期、会话/Token及只读审计 | 对应B02/B06–B10/B15真实交互及持久化，秘密仅一次交付；所有角色越权由后端独立拒绝 |
| P3-06C | Cookie/Origin/CSRF、过期/禁用、跨标签竞争、响应丢失、依赖故障及布局 | B01–B16未覆盖项补齐，实际故障/恢复与请求计数/最终状态核对；脱敏与清理验证 |
| P3-06退出 | 汇总实际用例、环境/版本、失败修复和遗留项 | 必测项全部真实通过，不能用清单/静态/模拟替代；同步状态/路线图/决策后才进入P4规则与契约审查 |

拟新增文件：frontend/playwright.config.ts、frontend/e2e身份测试及脱敏reporter、deploy/test-browser.Dockerfile、ci/browser-compose.yaml、ci/browser-nginx.conf、ci/browser-acceptance.sh、ci/browser-fixture.py。命名可随最小实现调整；这些文件当前未生成，不让待批准工具进入现有类型/CI检查。既有backend/frontend产品结构、应用接口和数据库revision不改变。

## 6. 风险、回退与本次确认范围

主要风险是CI浏览器/apt下载可达性、公用runner资源、Chromium/NSS测试CA链、敏感失败报告、故障注入可靠性和所选浏览器维护状态。首批先验证这些可执行性，再扩大用例；发布前运行时生命周期与生产TLS/备份/容量仍属P8门槛，不因测试通过豁免。

未确认时仅维护方案/状态，不安装或执行浏览器。确认后可按A→B→C自主提交、测试和推送；首次失败如需改变包版本、放宽容器安全、跳过TLS、接入外部主机或产品安全策略，先提出新方案。回退通过聚焦提交移除新增测试任务/工具与锁文件变更，不恢复撤销凭据、不回退产品安全政策、不操作生产数据。

**请求确认**：第2节一项项目开发依赖及必要传递依赖、CI镜像内系统库/指定Chromium资源下载；第3节隔离HTTPS栈和任务内CA信任、非root且chromiumSandbox=false的可信测试容器；第4节一次性迁移/主体与故障注入/清理；按第5节分批运行新增CI验收。禁止本地/宿主安装、runner权限修改、生产操作和浏览器TLS校验绕过。

## 7. 确认后的实现与操作入口

本节说明实现方式，不记录独立完成状态；实际验收仍只见PROJECT_STATUS.md。

- GitLab任务为`identity_browser_acceptance`，复用现有rootless模板，在containers阶段执行`ci/browser-acceptance.sh`；工作流推送main会触发全部七项任务。45分钟任务时限仅提供首次构建窗口，不放宽应用请求超时。
- 测试Compose为`ci/browser-compose.yaml`，所有镜像名由任务编号生成，检查Docker端点/TLS/rootless后才执行。应用基础镜像使用原Dockerfile，测试后端仅增加fixture包装，HTTPS代理使用测试配置；产品Compose及Nginx配置不改变。
- fixture的prepare在任务内以root分配新卷文件所有权，initialize/serve/verify以原应用用户10001执行。数据库初始化镜像保留既有入口所需默认能力；浏览器和应用运行使用非特权、只读根、cap_drop ALL与no-new-privileges，不添加额外能力。服务器密钥、CA证书、数据库秘密、应用秘密和测试主体分别放入任务命名卷，浏览器不挂载服务器或应用私钥卷。
- 信任准备容器只更新命名卷中的OS证书集合；浏览器挂载该集合，并以1000用户在临时HOME建立NSS信任。任务CA不导入宿主，不使用忽略证书参数。Chromium内部sandbox采用批准的false边界，默认Docker隔离保持。
- `frontend/e2e/identity.spec.ts`首批用例覆盖B01/B03/B04/B12的基础成功路径子集：首次登录、HTTPS Cookie属性/脚本不可读、存储为空、重载时一次刷新及Cookie轮换、退出清Cookie/重载不恢复。首批fixture核对唯一会话已撤销及一次刷新消费；随新增管理用例扩展精确会话数量与角色/凭据/审计核对，A原用例保持不变。它不代表这四项完整覆盖，更不代表B01–B16通过。
- `safe-reporter.ts`只输出固定用例编号、状态和白名单步骤；配置关闭原始trace/视频/截图/storageState/HAR。普通浏览器结果目录在临时文件系统，Git也忽略常见测试产物；没有CI敏感产物上传。
- 本地只可使用已安装npm进行质量检查与`npm exec -- playwright test --list --reporter=list`收集；该命令不执行测试或下载浏览器，输出“1 test”不等于真实验收成功。实际浏览器执行依赖任务内CA/主体/服务，不向本机增加设施。
- 成功路径显式销毁并核对任务容器/卷/网络，失败/中断通过trap尝试清理；rootless服务结束后任务引擎销毁。只清本任务project和镜像，不执行全局prune。下载失败根据日志报告具体缺失资源，不修改镜像源/代理/runner权限。


## 8. B-01 用例范围与接续边界

本节是方法与覆盖索引，实际通过/失败、提交和环境仍仅记录于PROJECT_STATUS.md。

`B02-TEMP`复用同一可信HTTPS任务栈，通过产品UI开户及交付临时密码、使用临时密码登录、直达`/users`、`/sessions`、`/tokens`、`/audit`并核对不发受限查询；完成首次改密，核对清Cookie与旧JWT失效，随后新密码登录。

普通用户UI只显示自身用户且无创建/审计入口，并从真实页面上下文发送有效JWT请求，独立验证开户和审计403。通过UI签发仅`profile.read`、一天有效期的自身API Token，检查原文默认隐藏、显式展示与关闭后移除；原文仅在测试进程内存中使用，验证`/me`有效且动作/范围受限、`/users`403，撤销后`/me`401，人类登录仍可进入会话页。最后通过UI撤销当前登录，核对Cookie和浏览器持久存储清理。

程序凭据的用途与账号主体类型不同：人类账号自签Token仍返回human主体归属，只获得当前批准的机器动作交集。不得把Token访问当后台JWT，也不能要求它自行转换账号类型。

B-01当时的fixture在任务独立数据库核对管理员两次登录均撤销且仅基础用例消费一次刷新；新用户维持user/human/active、临时标记与期限清除、epoch从1变2且密码为Argon2id；两次用户登录分别因改密和自身撤销失效；唯一Token为摘要存储、一天有效期、仅profile.read且已撤销；开户/签发/撤销各一条成功审计，被拒开户无持久化。精确数量用于发现重复提交或意外重试，不以仅检查页面标题代替最终状态。

这批覆盖B02、B06/B08/B09/B10/B15的子集，不是整个B或完整矩阵：管理员与超级管理员目标上界、机器主体、角色/状态/密码重置生命周期、代管Token近期复核、非当前/他人会话、超级管理员审计与秘密离开视图后的完整检查留B-02；权限变化/跨标签/响应丢失/依赖故障等仍按C验收。新增用例保持脱敏报告和不上传敏感产物，不改变产品或runner安全策略。


## 9. B-02 分批范围

B-02A以B10-MACHINE通过UI创建api_user/machine，无临时密码和密码重置操作。新登录未近期复核的代管签发应403且无原文，明确取消后在个人资料验证密码，再明确签发一天/profile.read Token。Token真实请求仅自身资料可读，用户管理及审计403。禁用账号撤销Token，启用后旧Token仍401；审计只读接口仅返回既有八项元数据。原文仅进程内存，沿用脱敏报告及任务隔离。

fixture核对管理员三次登录已撤销且仅基础一次刷新消费、一次近期复核；机器无密码/无登录会话、active/epoch=3；唯一代管Token摘要/期限/scope/撤销和创建者正确；机器开户与成功签发各一次、状态更新两次成功审计，发现重复提交或被拒操作意外写入。原B-01最终状态核对保留。

B-02B继续管理员/超级管理员目标上界、角色转换、重置密码及非当前/他人会话。C继续安全、跨标签、响应丢失与故障；本节为覆盖方法，实际结果与证据只见状态中心。


## 10. B-02B 管理员与生命周期方法

B08-MANAGE在独立浏览器上下文中用已有UI授权管理员及开户普通用户。管理员角色选项只允许user/api_user，真实JWT独立核对超级管理员详情404、审计及创建admin403。测试密码重置和他人会话撤销后旧JWT401，而已签发Token仍200；human→machine同时撤销会话与Token，machine→human只交付新临时密码并要求首次改密。所有原文只在进程内存，关闭交付视图后字段消失，不保存日志/截图/存储状态。

fixture保留前批断言，并核对超级管理员四个撤销会话/两次近期复核、管理员active/admin/human/epoch=2及两个撤销会话；受管理用户最终user/human/epoch=6、临时密码标记及期限、Argon2id、五个会话精确撤销原因；唯一Token摘要、一天期限及撤销，生命周期成功审计和被拒开户无写入。实际结果只见状态中心；C安全与故障仍需后续验收。


B-02C接续范围：保留以上管理成功路径，补充特权目标修改与授予上界、最后可用超级管理员保护及自身非当前会话。完整管理矩阵满足后再进入C安全/故障；这属于既有ADR-019验收细分，不新增产品或安全策略。


## 11. B-02C 特权目标与自身非当前会话方法

扩展B08-MANAGE，在授权管理员之前对唯一可用超级管理员自身禁用/降级分别执行UI确认，必须409/LAST_ADMIN_REQUIRED且原JWT仍200。管理员真实JWT请求修改超级管理员status/role/password-reset均404（不暴露目标），修改自己特权状态及向普通用户授予admin/super_admin均403。另一个独立上下文创建同一管理员的非当前登录，通过当前会话UI撤销该登录，目标JWT401，当前JWT200和刷新Cookie保留。

fixture核对超级管理员仍active/super_admin/human/epoch=1且被拒状态/角色/密码修改无成功审计；管理员三次会话最终精确因password_change、self_revoke、logout撤销；撤销自身非当前与他人会话合计两次成功审计。保留所有前批Token/角色/密码/会话/审计最终状态。此节为覆盖方法，真实结果只见状态中心，完整安全/故障矩阵仍由C补齐。

fixture验证失败仅输出固定F编号，不打印原始异常、SQL、行值或秘密；自身非当前会话沿用self_revoke，代管他人会话沿用management_revoke，不混用不同入口的持久化原因。


## 12. C-01 HTTPS Cookie 与请求头拒绝方法

新增B05-HEADERS检查真实预登录和刷新Cookie属性、期限及Set-Cookie存在且无Domain；身份上下文/登录/资料/拒绝/退出no-store。使用独立APIRequestContext向同一可信HTTPS应用发送缺失/错误Origin刷新请求，携带正常登录得到的Cookie与正确CSRF，使用NODE_EXTRA_CA_CERTS任务CA且ignoreHTTPSErrors=false；浏览器同源fetch独立验证缺失/错误/预登录上下文CSRF刷新请求，不拦截Origin；错误CSRF复核/当前会话撤销及仅Cookie管理读取也独立拒绝。真实Cookie和凭据均由正常登录获得，只留进程内存，未伪造签名或更改产品/信任策略。

拒绝后合法JWT仍200、原Cookie值未改变，最后通过产品UI退出并清Cookie/持久存储。fixture增加第五个管理员会话（本用例按文件顺序最后执行），必须logout/无reauth/无刷新更新时间变化；恰好一个未消费刷新凭据，成功审计只有session.login/session.logout，发现错误刷新消费或拒绝操作成功写入。其余前批断言完整保留。

这是HTTPS API客户端Origin拒绝和真实浏览器CSRF拒绝子集，不是完整跨源浏览上下文/SameSite跨站或CORS预检验证；真正跨源、跨标签/刷新竞争、权限变化、响应丢失和依赖故障等仍需后续批次。实际执行/失败/证据只见状态中心。


## 13. C-02A 跨标签刷新竞争方法

新增B13-TABS，在同一BrowserContext的两个真实标签页中顺序恢复身份和重载，分别核对一次200刷新与Cookie轮换。随后两个标签页同时重载，route屏障只延迟原始请求、不改请求头/凭据/响应；通过allHeaders在内存中确认两请求携带同一个当前Cookie，再共同放行。必须恰好一个200与一个401，不引入重放宽限、跨标签凭据持久化或静默重试。

旧JWT随后401；两个页面分别重新进入受保护路由，应显示登录、无管理导航和持久存储，不能再成功刷新。页面显式输入密码重新登录获得可用新JWT，再退出清Cookie。不要求跨标签即时推送退出，不将另一标签未重新读取的本地状态当作服务器授权事实。

fixture在原所有断言基础上核对管理员七个会话均撤销，只有一个refresh_replay会话；该会话四个刷新凭据/三个已消费，三个成功轮换审计与一个成功重放撤销审计；合计四次刷新消费含原基础用例。B05仍为按文件顺序最后创建的管理员会话，保留其拒绝无写入断言。固定F27–F29诊断不输出原文。用例文件顺序与精确数量须随新增用例一并维护。

此批只覆盖B13顺序轮换/同旧凭据竞争/显式恢复子集。退出与新登录竞争、B07权限变化/旧响应、真正跨源、响应丢失和依赖故障等仍待后续；实际结果只见状态中心。


## 14. C-02B-01 远程禁用与取消旧读取方法

新增B07-AUTHORITY，管理页面创建独立普通用户，该用户通过真实临时密码/首次改密建立会话。暂扣其用户列表真实200响应（route.fetch已访问服务端，仅延迟交付），由独立管理员上下文禁用，旧JWT401；用户通过现有会话导航发起真实读取，收到401后回到登录、无管理导航，旧列表请求必须已取消。

重新启用不恢复旧JWT，显式登录获得新JWT200，再释放旧成功读取。允许工具对取消的interception报错，但只接受request.failure明确存在的取消；新身份、当前页面和自身可见范围不受影响。这里验证的是真实请求取消与旧结果不恢复，不能写成已把旧成功或错误交付给新会话；迟到错误、未取消响应与人类角色范围动态收缩留后续。人类角色变更本身不撤销会话，不能误用禁用/主体转换的401预期。

fixture保留前批断言，管理员总八会话已撤销；新用户active/user/human、epoch=4、密码Argon2id且非临时；三个会话分别password_change/user.status.update/logout撤销，三个刷新凭据未消费；开户一次、状态修改两次成功审计。固定F30–F33诊断；只使用任务测试数据，无产品/依赖/表/策略调整。实际结果只见状态中心。


## 15. C-02B-02 动态人类角色范围方法

新增B07-ROLE，超级管理员近期复核后通过UI开户admin/human，该用户完成首次改密并打开开户表单。独立超级管理员会话将其降为user；原JWT立即读取/me为user、无user.create、user.read/self，用户列表只返回自身。未重读前的旧表单仅一次真实开户请求403；无自动重发、无持久化。随后按产品现有页面重载/context/refresh/me路径重读，恰好一次成功刷新，无新登录，旧开户表单与其他用户消失，当前会话仍唯一；最后正常退出。

fixture核对管理员九个撤销会话/三次近期复核；新用户active/user/human、epoch仍2、非临时Argon2id；仅两个会话分别password_change/logout撤销，没有role撤销；三个刷新凭据恰好一次消费，开户及角色更新各一条成功审计，禁止开户目标与由降权者发起的成功开户审计均不存在。固定F34–F37。现有其他断言保留；不改变角色/会话/前端刷新策略或引入接口。

这批验证服务端实时判权和真实页面重载后的身份重读，不代表同一未卸载组件权限快照重建、迟到错误/实际交付晚响应已全部覆盖。后续C-02B-03继续迟到错误及剩余边界；实际结果只见状态中心。


测试组负载边界：所有浏览器通过同一实际反代peer，登录/近期复核/改密共用既有30次/60秒预算；新增用例时须按动作累计核算。B08组开始前等待60秒自然窗口恢复，120秒用例/180秒全局限时保持；不清Redis、不伪造客户端地址、不放宽限流，仍检查单次提交。延迟只用于组间负载安排，不当作429或依赖故障验收证据。

## 16. 合并收尾：页面内重读与退出竞争

沿用B07-ROLE和B13-TABS，不再为每个断言独立构建全套CI。B07-ROLE在原降权拒绝后，使用产品“更新权限”按钮只读GET /me；核对相同JWT、相同document标记、旧开户表单和按钮消失，再保留原页面重载的一次刷新断言。390/1360宽度只检查此用户管理页的水平溢出，不代表完整B16。

按钮复用既有Query读取、权限快照和Outlet局部状态边界；读取中、应用写入中和退出中禁用。既有六项DOM回归改由实际按钮触发，验证密码/Token交付、确认、审计范围和失败隐藏；不增加自动权限推送、轮询、新接口或存储。

B13-TABS在显式恢复后，让另一标签发起当前Cookie的真实刷新，在请求到达服务端前暂扣；本页通过UI退出后释放。旧刷新应401且无成功重试、Cookie清除；等待两个页面退出流程结束后显式新登录，核对旧JWT401/新JWT200，再正常退出。只延迟原请求，不修改头/响应或安全政策；该顺序不代表新登录完成后才到达的旧Cookie响应已覆盖。

fixture同步要求十个管理员会话均撤销，原四次消费、唯一重放会话及精确审计断言全部保留。实际CI结果统一见状态中心。其余会话异步边界、安全/故障和完整布局分别集中为可交付批次；先本地质量与行为检查，再完整CI，不减少必测项。

## 17. 合并跨源与未知Token提交方法

任务内other.test仅为受控静态测试站点，沿用同一临时CA/非root浏览器/私有网络，无宿主端口；证书增加精确SAN，产品允许Origin保持api.test。B05使用跨站简单POST和浏览器自动OPTIONS，CDP只保留请求方法/目标/公开Origin/状态和Cookie、CORS是否存在的布尔值；不拦截或伪造Origin，不输出原始网络事件。拒绝后当前Cookie/JWT及持久化约束沿用原核对。

B11-WRITES在root自身Token页按提交前中断、201后丢失、非JSON和缺原文字段集中注入；后三种必须先访问真实服务完成提交。修改正文时去除原长度/压缩/类型头，验证实际交付201的损坏格式；未知结果禁止自动重发，先只读核对元数据并明确撤销，再显式新签发。首次撤销也丢弃已提交响应，验证只读恢复而非重复DELETE。原文仅进程内存供访问200→401检查，列表不返回原文，默认报告/落盘禁令不变。

本批fixture要求十一管理员会话均撤销，新增四个Token全部摘要、一日/profile.read、各一次签发/撤销成功审计；提交前失败不得有第五个Token，原所有断言保留。实际通过/失败及未覆盖项仅见状态中心；不代表数据库/Redis实际停机或刷新响应丢失已经验收。

## 18. 实际依赖故障与刷新正文丢失合并方法

浏览器以原1000用户向自己的临时/tmp发出四个固定动作，CI job原Docker CLI读取并只允许redis-down/up、postgres-down/up的确定顺序，操作限定本任务Compose project。完成后写固定确认，拒绝任意其他动作；没有新服务端控制API、公开端口、Docker socket、特权或额外依赖。恢复通过原健康检查，退出/失败沿用本任务资源清理。Redis测试实例无持久化，真实重启会失去易失状态，不能把这一恢复作为生产Redis恢复承诺或人为清计数的借口。

B14依次验证Redis停机时登录前503拒绝且密码清除、显式恢复；数据库停机时/me503拒绝并隐藏旧权限、数据库恢复后显式同JWT重读。六个主要页面在390/1360通过现有菜单导航检查溢出；登录空输入检验焦点。这里只覆盖布局子集，其他嵌套路由、全键盘和拒绝/分页/空态留最终核对。

B03暂扣真实成功刷新，将Cookie响应头正常交付但移除已提交的正文；界面必须不能接受身份、恰好一次刷新且无自动重发，显式登录先撤销旧Cookie会话，再建立新JWT。该场景与包括Cookie头在内的完整响应丢失分别记录。新增SQL精确核对十四管理员撤销会话、五次消费；基础与正文丢失轮换各一次及登录/刷新/退出审计。测试套件总时限300秒覆盖故障操作，单例/重试0/产品请求上限和安全策略保持。实际执行结果只见状态中心。

## 19. 一次密码未知交付与真实限流恢复合并方法

B11-PASSWORD分别对两个独立user开户真实201后丢失响应、缺临时密码字段，检查未知界面无交付或重发，先列表核对再受控重置。第一个账号的首次重置真实200后也丢失响应；必须只读核对后显式再次重置。旧开户密码真实登录401，新临时密码200/强制改密，关闭原文视图与退出清理；密码仅进程内存，无截图/转储/日志。SQL精确核对两账号、epoch3/2、Argon2id和24小时期限、唯一logout会话/未消费凭据、开户/重置/登录/退出成功审计。管理员十六会话全撤销，五次刷新消费/四近期复核会话，原全部约束保留。

B14-RATE经真实UI向同一peer提交不同不存在账号失败登录，最多31次直到真实429；隔离用户名失败阈值，不能把历史peer计数当空窗口精确阈值测量。429必须RATE_LIMITED/no-store、清密码，无自动重发；61秒真实服务窗口自然恢复后明确登录200并退出。无Redis修改、IP伪造、降低限流或新依赖；套件300秒/单例150秒为有界测试预算。实际验收只见状态中心；近期复核五分钟到期与完整响应丢失仍独立待验。

## 20. 真实近期复核到期与重载刷新

B10-EXPIRY创建独立机器账号，管理员同会话真实复核后等待301秒。JWT实际寿命十分钟，与五分钟复核是独立期限。301秒后按既有页面重载/context/refresh/me恢复路径仅一次刷新；Cookie轮换不更新近期复核，代签必须403/AUTH_REAUTH_REQUIRED/no-store、无原文或自动重试。重新复核后显式签发一天/profile.read、原文默认隐藏/关闭清除并访问200，随后受控撤销401/退出。SQL精确核对新机器与唯一Token/成功审计，新复核轮换会话两凭据/一次消费及两次复核审计间隔>五分钟。管理员十七会话均撤销、六次消费/五复核会话，原所有断言保留；无复核轮换与新复核轮换分别验证。

禁止改服务器/浏览器时钟、回写数据库时间或缩短产品安全窗口。本组390秒、总套件660秒仅为包含真实等待的有界测试预算；单workers1、retries0及产品超时不变。这里只验证代签复核到期/重载刷新不续复核/显式恢复范围，不代表近到期多个读取共用刷新已覆盖，其余完整响应丢失/异步响应/完整布局仍按矩阵核对，实际结果只见状态中心。

故障监控退出竞争修正：仅docker exec读取返回成功时解析/tmp动作，失败输出丢弃；容器结束时的运行时诊断不能成为控制请求。成功读取仍按原四动作确定顺序白名单拒绝非法值，浏览器退出码/四步完成/最终SQL及清理仍必须通过。#138浏览器全通过后的监控失败不计整批成功，修复结果统一见状态中心。

## 21. 临近有效期共享刷新与整份响应丢失合并方法

复用B10-EXPIRY：先301秒自然复核到期，再等待原570秒客户端定时器触发刷新，只暂停原请求，不更改时钟/头/响应。导航到用户管理的两查询必须同时展示加载、未发GET/没有第二刷新，释放后一次刷新200/两个GET200使用相同新JWT，Cookie轮换但复核不续期，原403/复核恢复/SQL不变量保留。单例690秒/全局960秒覆盖实际定时器，单workers1/重试0保持；此组的真实多读取证据替代此前未覆盖说明，是否通过仅见状态中心。

B03-WHOLE使用既有独立HTTPS API request工厂创建隔离Cookie容器，转发原真实浏览器请求头/正文，完成200提交后中断原请求。不使用route.fetch共享Cookie容器来伪称Header丢失；浏览器必须保持旧Cookie值，头/正文均未交付，只一次刷新且无自动重发。显式登录以已消费旧Cookie引导拒绝/清Cookie后恢复，但服务器旧会话仍有效，必须经自身非当前会话受控撤销才判旧JWT401；新JWT仍200，最终退出。SQL新增self_revoke轮换会话两凭据/一次消费、登录/刷新/撤销各一次，管理员十九会话全撤销/七次消费，原所有核对保留。TLS检查不关闭，秘密仅内存、不输出/落盘。
