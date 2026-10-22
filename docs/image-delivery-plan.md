# 流水线离线镜像交付方案

2026-10-22；依据用户直接指定的ADR-032实施，已完成完整十项CI及真实离线包导入/ID/SHA/清理/附件上传与小型文件下载核对，正式签收。该指令将ADR-031的Registry保存方式替换为GitLab流水线附件；原[Registry方案固定快照](https://git.anid.cn/ancner/api/-/blob/5c8eeee/docs/image-delivery-plan.md)及失败证据保留，不再要求配置Registry。准确版本、下载入口和证明边界唯一见[状态中心](../PROJECT_STATUS.md)。

2026-10-22后续：用户已批准[ADR-033完整§1–8](self-contained-deployment-plan.md)，A/#538已签收，B正在扩展同一image_build任务为四镜像+工具的自包含离线包。新格式为api-bundle/schema3，必须解压部署文件后使用apictl，不能直接docker load外层包；字段和操作见[当前下载说明](image-delivery-usage.md)。下文八节保留ADR-032两应用/schema2历史基线，不再作为禁止已批准四镜像打包的依据；新包实际上传仍待B验收，权限/保留/原九项与TLS边界不变。

## 1. 目标与边界

Runner构建现有前后端Docker镜像，通过原验收后导出可供docker load的压缩包，保存到当前私有项目GitLab Job artifact，供有权人员直接下载。只交付应用镜像，不打包数据库、Redis、运行时配置、业务数据或秘密，不实际部署，不改GitLab实例、Runner或环境，不安装依赖。

## 2. 版本与文件

保留受保护main、push/web和原九项成功后的最终images/image_build任务。唯一版本为sha-完整提交-p流水线ID-j任务ID，平台linux/amd64；本地镜像tag为api-platform/backend:版本、api-platform/frontend:版本，不执行login/push/pull。

输出严格为四个文件：含两镜像的api-images-版本-linux-amd64.tar.gz、SHA256SUMS、manifest.json、README.md。清单schema_version=2，含完成状态、提交/流水线/任务/平台/版本、归档文件名/格式/docker-save+gzip/字节数/SHA-256及两镜像tag/Image ID。归档SHA与镜像ID含义不同，不伪装为Registry digest；不含秘密或连接配置。

## 3. 构建与包验证

原九项全部成功后，复用原容器脚本完整构建、非root/只读根/健康/代理/请求限制/no-store及优雅退出检查，仅成功末尾进入可选交接。原普通验收模式与清理不变。

成功镜像先赋予唯一local tag；docker image save通过现有后端Python标准库流式扫描并gzip压缩，同一份字节同时检测本任务合成JWT/CSRF、CI_JOB_TOKEN和可选Registry凭据的原始/转义或认证编码形式。不给压缩包附加环境/日志/配置，不解包到文件系统。扫描只证明这些已知秘密不存在，不等于通用秘密扫描或供应链认证。

外层先删除本任务残留的原构建/交付tag，再导入刚导出的完整压缩包，逐个核对平台和Image ID与验收时相同；协议测试也使用导入后的后端镜像运行。不依赖Compose清理之后交付tag仍然存在。独立计算文件SHA-256并校验，生成白名单清单/说明；只有本地资源与临时文件清理通过才允许任务成功上传四个文件。必须以GitLab任务成功且artifact上传完成判定交付，不以脚本的“ready”标记代替上传事实。

## 4. 权限、保留与大小

沿用artifact access=maintainer、when=on_success、expire_in=7 days，私有项目和既有Job Token授权不改；最新成功制品保留规则可能超过7天，不能承诺届时必删。需要长期保留时由有权人员在GitLab选择Keep，不默认无限积累所有构建、不修改实例策略。

仅精确四路径进入artifact，不用untracked或整个.cache。实际压缩包和GitLab外层artifact仍受实例/项目上传大小、反向代理与存储限制；先以真实上传验证，不擅自提高限制。超限或存储失败时任务不签收，记录实际大小/失败阶段再提出具体处理，不自动转用其他仓库、分包或修改GitLab。

## 5. 失败与清理

构建/扫描/压缩/导入/ID/哈希/资源清理任一失败，删除本任务输出文件和临时包，不上传完成包；不保留半包冒充交付。上传本身失败时整项仍失败，不能用本地manifest当下载证据。仅清理本任务镜像tag、容器、网络与明确文件，不全局prune、不删除其他任务或历史远程artifact。

## 6. 影响与授权

只修改.gitlab-ci.yml最终交付artifact路径、ci/image-delivery.sh、ci/test_image_delivery.py、ci/container-acceptance.sh原成功末尾的可选块，以及治理/使用文档。原九任务、固定摘要rootless DinD/TLS、应用Dockerfile/Compose、代码/权限/默认开关、依赖与安全时间保持。

用户直接选择此前已解释的离线下载方式，是本次交付载体的明确变更指令，不重复请求原Registry方案批准；记录ADR-032替代ADR-031的保存/验证部分。没有实例配置、长期凭据、宿主、Runner或生产授权。

## 7. 验收与证据

先现有Python/Git Bash下协议及秘密扫描/归档校验单元测试、Ruff/格式/shell语法、CI YAML格式与GitLab实际lint；本机无Docker，不安装。然后集中运行原九项及最终离线交付，核对实际打包/重新导入/ID、Linux协议测试无跳过、SHA校验、资源清理和artifact上传。

只读下载小型manifest/校验清单并与任务提交、流水线、job、文件名/大小/hash及两镜像ID绑定，核对artifact文件树与元数据；不在Windows加载或执行镜像。完整浏览器/PG来自同提交各自构建，不宣称它们运行过交付ID。离线包成功不替代实际主机、人工试用、真实调用方或P8生产门槛。

## 8. 回退与维护

撤回离线交付任务及可选交接即可恢复原九项路径；不自动恢复Registry依赖、删历史包/业务事实或改环境。保留明确提交和包SHA，下载后先校验再docker load。实际部署独立授权，配置/证书/密钥/迁移和第三方服务另按已批准流程准备；TRIAL-02B暂缓、INT-01未准备和P8边界不变。

参考：[GitLab Job artifacts](https://docs.gitlab.com/ci/jobs/job_artifacts/)、[Docker image save](https://docs.docker.com/reference/cli/docker/image/save/)、[Docker image load](https://docs.docker.com/reference/cli/docker/image/load/)。保留/权限/上传限制以实例实际配置及验收为准。
