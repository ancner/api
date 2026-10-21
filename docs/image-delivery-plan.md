# 流水线部署镜像交付方案

2026-10-21，2026-10-22接续；用户已对00621b2的ADR-031完整§1–8明确回复“批准”，实现已提交，实际交付阻塞于Registry地址前置，尚未签收。只读检查与恢复见[使用说明](image-delivery-usage.md)。下文待确认措辞保留原提案基线，不重复索取本次批准。本方案明确保存位置、权限、成功门槛和交付证据，不把构建需求扩大为实例设置或服务器部署。实际进度唯一见[状态中心](../PROJECT_STATUS.md)。

## 1. 当前事实与目标

- 原九项CI及TRIAL-02A已由f91711a/#524完整签收。当前容器任务构建并验证镜像后清理，没有docker push/save或可下载的部署镜像包。
- 本轮通过GitLab API只读核验：项目4为private，main受保护，GitLab19.4.1，container_registry_access_level=enabled，镜像仓库条目为0。public_jobs=true是现有设置，本轮不修改；不能把私有项目或制品角色限制理解为对所有CI Job Token的隔离保证。
- 仓库功能开启不等于Registry网络、TLS、认证和大文件上传已实际可用；这些须在获批任务中核验，当前没有登录或推送。
- 目标是每次受保护main的正常完整流水线通过后交付两个可按摘要拉取的Linux/amd64应用镜像，以及同一批次的无秘密清单。实际环境搭建TRIAL-02B仍按用户要求暂缓，P8生产验收未完成。

## 2. 备选、推荐与边界

| 方式 | 取舍 |
| --- | --- |
| 私有GitLab Container Registry | 推荐；项目已启用，适合按digest交付和服务器docker pull，不经普通制品传大镜像归档 |
| docker save归档作为Job artifact | 可离线docker load，但有存储/上传体积及有效期限制；暂不实施，不自动以拆包/放宽服务器限制解决 |
| 第三方公共仓库或自动部署服务器 | 扩大公开/凭据/环境边界，本次不采用 |

只交付现有backend/frontend应用镜像，不交付测试夹具、浏览器、CI账号/密钥/证书、数据库数据或填充配置。不推送PG/Redis基础镜像，不新增依赖、接口、表、迁移、宿主工具、Runner权限或生产操作。将来需要离线包另明确交付范围。

## 3. 流水线与版本规则

新增最后images阶段和一个image_delivery任务，复用现有固定摘要rootless DinD、TLS与任务独立网络，timeout30分钟；when=on_success、不得allow_failure。原九任务的定义、顺序门槛、断言及安全时间保持。新任务不通过needs绕过阶段屏障，必须等全部九项成功；仅受保护main且来源push/web可运行，其他分支/标签不发布，现有workflow保持。

backend/frontend分别位于CI_REGISTRY_IMAGE/backend和/frontend；只信任GitLab注入的CI_REGISTRY/CI_REGISTRY_IMAGE/CI_REGISTRY_USER/CI_REGISTRY_PASSWORD，不猜地址或接受任意额外镜像目标。缺项、非预期项目路径/分支/架构或TLS/登录失败即停止，不切换HTTP、不加insecure-registry、不申请管理员Token。

tag固定为sha-完整CI_COMMIT_SHA-p流水线ID-j任务ID，两个镜像共用该版本标识；重试任务有新job ID，不覆盖先前批次。不写latest/stable，不声称tag不可被外部管理员改写，部署引用使用仓库路径@sha256摘要。版本清单记录完整提交、流水线/任务、平台、两个本地Image ID与Registry digest。固定基础tag和锁文件不保证跨时间逐字节可复现，不作此承诺。

## 4. 构建、验证与发布顺序

1. 新任务使用现有ci/container-acceptance.sh构建现有两个Dockerfile并执行其全部容器验收；测试合成秘密仍由现有network-none夹具产生，仅运行时注入。默认功能关闭，不能连接实际数据库或初始化真实账号。
2. 为既有脚本添加仅CI交付模式的末尾交接：所有原断言成功后，核对本任务生成的项目/镜像，给两个应用Image ID增加§3受限目标tag并记录无秘密ID。默认模式不触发交接，原compose清理不改；清理原本地tag后，交付tag让同一镜像保留到外层发布脚本。路径仅允许本任务.cache子目录，交接不执行推送、登录或外部脚本。
3. 外层交付脚本确认交接成功，再使用本任务临时DOCKER_CONFIG目录和password-stdin认证。无xtrace、无完整环境或Docker配置回显；凭据只用于当前项目Registry，完成/失败均删除临时配置。
4. 推送已验收的两个Image ID对应tag，记录严格校验的Registry digest；清除本任务本地交付tag后，按每个digest重新拉取，核对Image ID与推送前一致。两者都成功才生成最终完成清单并令任务成功。禁止推送未经本任务容器检查的额外重建镜像。
5. 本任务验证的是实际交付镜像的非root/只读根、健康、代理/请求限制与优雅关闭等原容器检查。九项中的完整浏览器/真实PG验收来自同提交各自构建，不宣称它们运行了这一Registry digest；同提交仍有基础tag漂移可能，结果必须按此边界记录。

Registry发布两个镜像不是原子操作。第一个成功、第二个失败时整个任务失败，不产生完成清单、不标记可交付；保留已推送的唯一tag用于诊断，不自动删除远程镜像、不覆盖旧版。发布结果未知先核对同一tag/digest；不把部分上传或流水线此前九项成功冒充本次交付成功。

## 5. 权限、制品与保留

镜像留在现有项目私有Registry；本轮不修改项目/Registry可见性、Job Token允许列表或受保护分支。拉取者须具备现有项目权限；部署时如需独立只读凭据另安排，不创建长期Token，不在服务器保存CI临时凭据。

仅小型完成清单与使用说明进入Job artifact，artifacts:access=maintainer、when=on_success、expire_in=7 days；不保存docker config、合成秘密、展开Compose、环境文件或完整inspect。GitLab最新成功制品保留设置可能使其超过7天，不能承诺七天必删；角色限制也不替代现有CI Job Token授权。Registry镜像不由artifact过期删除，本次不新增自动远程清理；存储增长列为维护限制，需要清理策略时另审并保留正在使用版本。

清单仅包含经白名单校验的公开构建元数据，不输出镜像完整环境/层历史。镜像构建上下文继续排除.env、缓存和测试数据；检查Dockerfile及上下文边界，针对这次合成秘密核对交付层内容，不能只查最终Config.Env就声称全部层无秘密。拉取核对证明交付内容与本任务容器验收一致，不是新的漏洞扫描或完整供应链认证。

## 6. 实现文件与验收

| 文件 | 最小职责 |
| --- | --- |
| .gitlab-ci.yml | 原九项保持，新增最终images/image_delivery及小型受限artifact声明 |
| ci/container-acceptance.sh | 保留原验收/清理，仅成功末尾追加受限CI模式镜像tag/ID交接 |
| ci/image-delivery.sh | 固定目标/版本、调用原容器验收、临时认证、push/digest回拉核对、完成清单和自身资源清理 |
| ci/test_image_delivery.py | 现有Python stdlib检查门槛/版本/路径、失败与无完成清单、秘密不展开及旧模式不变等有意义回归 |
| docs/image-delivery-usage.md | GitLab获取清单、摘要拉取/验证及Compose镜像参数说明；无自动部署或真实凭据 |
| AGENTS/STATUS/ROADMAP/DECISIONS/README | 同步批准、实际证据、限制和接续 |

不修改应用源码、依赖锁、应用Dockerfile、原Compose或试用配置，构建平台首批仅linux/amd64，不启动多架构构建器或模拟器。

先集中完成本地shell语法、现有Ruff/格式、stdlib协议/失败测试、文档和实际GitLab CI lint；本地无Docker，不安装。随后一次完整流水线须原九项全部成功，新任务在其后启动；两镜像容器验收、推送、digest回拉/Image ID匹配、完成清单、秘密边界、任务自身容器/镜像/临时认证清理及受限artifact实际上传均成功才签收。只读核对Registry元数据与artifact内容绑定同一SHA，不下载或执行镜像到Windows，不向实际主机部署。

网络/权限/配额失败先定位并记录，不能自动改GitLab/Runner/宿主配置或换公共仓库；缺CI_REGISTRY也不静默改用归档。所有失败保留真实状态，不削减原验收或放宽TLS。

## 7. 风险、回退与后续

新增构建会增加流水线时间，集中最后任务构建并复用原容器验证，失败不重复运行无关源码的整套验收。存储、Registry可达性、上传时限及基础tag漂移仍需实际结果，当前没有新性能/安全承诺。

需要回退时停用新交付任务、撤回可选交接模式，恢复原九项路径；已推送镜像和已使用digest不自动删除，不通过重新分配数据、删卷或downgrade回退。已签收产品及TRIAL-02A不因交付失败而被改写为未完成；源码交付失败单列。

交付签收后只意味着存在可拉取的应用镜像。TRIAL-02B仍暂缓，人工试用/INT-01和P8生产容量、备份恢复、监控与发布授权仍独立，不自动开启功能或执行部署。

## 8. 明确批准范围

请确认完整§1–8：保留原九项并新增受保护main最终交付任务、可选成功镜像交接、当前项目私有Registry两个应用镜像、唯一版本tag与digest核对、小型Maintainer制品/7天请求有效期、规定文件及完整验收。不新增依赖/表/接口，不改宿主/Runner、项目权限或生产环境，不创建长期凭据、不实际部署；实际搭建继续按用户要求暂缓。

审查依据为AGENTS §2及ADR-030既有范围明确排除镜像发布；用户本次已确定构建目标，尚未确认上述新增保存/权限/发布失败规则。相关官方行为依据：[GitLab制品访问、大小与保留](https://docs.gitlab.com/ci/jobs/job_artifacts/)、[CI YAML artifacts:access](https://docs.gitlab.com/ci/yaml/#artifactsaccess)。
