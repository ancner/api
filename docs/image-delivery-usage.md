# 部署镜像包下载与核对

已签收的ADR-032两应用包继续保留；用户批准的[ADR-033完整部署包](self-contained-deployment-plan.md)正在B批次扩展验收，是否已可下载、准确版本及入口唯一见[状态中心](../PROJECT_STATUS.md)。两种归档格式不同，必须先核对manifest再操作。不使用Container Registry；实际主机搭建仍须独立授权，本说明不是部署授权。

## 自包含部署包（schema_version=3）

后续image_build成功附件包含api-bundle-sha-完整提交-p流水线-j任务-linux-amd64.tar.gz、外层SHA256SUMS、manifest.json和本说明。manifest须为complete/schema3，提交/流水线/任务与准确下载任务一致，四个镜像为backend/frontend/postgres/redis，并记录平台linux/amd64、包名/大小/SHA及实际Image ID。仅任务success且附件上传、文件核对成功才算交付；当前候选的真实结果见状态中心。

四镜像均使用本项目唯一版本标签api-platform/组件:sha-...，可以与宿主机的官方postgres/redis标签并存；底层软件仍固定PostgreSQL17.11/Redis7.4.7，上游引用记录在manifest的image_sources与包内来源说明。

先解开GitLab外层ZIP，在四文件目录执行sha256sum -c SHA256SUMS。**api-bundle归档是整套部署文件，不可直接docker load。** 将其解到新的版本目录，包含images.tar、apictl、配置工具、公开Compose/Nginx模板、release.json/env、内层SHA256SUMS、来源说明和使用指南；内层校验覆盖所有实际安装文件及images.tar。

由获准操作者在已有Docker/Compose的Linux/amd64主机，核对Docker目标上下文和精确版本后，按包内README执行./apictl init：提供新独立项目、受限状态位置和可信HTTPS材料，交互设置管理员，PG/Redis地址与独立密码、JWT/CSRF及所选功能密钥由受限工具准备。后续./apictl start启动四服务，./apictl stop保留数据与密钥；镜像已在包内，无需外部PG/Redis或镜像仓库拉取，应用不自动迁移或重新建号。日常启动不生成密钥。

包内不含真实配置、证书私钥、账号或业务数据；实际初始化步骤和默认关闭规则见[部署入口](../deploy/bundle/README.md)。迁移已有平台还须单独带走数据库/Redis状态及完整历史密钥，不可只搬images.tar，不可用init接管已有库。C停写恢复演练与实际目标环境仍分别有独立验收边界。

## 历史两应用包（schema_version=2）

打开项目CI/CD → Pipelines，选择准确提交和流水线，确认原九项及最终image_build任务全部成功。在image_build任务页面选择Browse或Download artifacts；四个文件位于.cache/image-delivery-任务ID/output/：

- api-images-sha-完整提交-p流水线ID-j任务ID-linux-amd64.tar.gz：包含backend和frontend两个应用Docker镜像。
- SHA256SUMS：上述镜像包的文件校验值。
- manifest.json：提交、版本、平台、包名/大小/哈希及两个镜像tag/Image ID。
- README.md：本说明。

如果下载的是GitLab外层artifact ZIP，先解压ZIP，找到上述四个文件；tar.gz是docker save镜像包，不是源码或数据库备份，无需自行解开其中镜像层。任务失败、只有本地“ready”日志或缺少任一文件都不能认定交付完成；不要使用浮动“最后成功”链接代替准确版本。

## 校验与导入

由获准操作者在具备Docker的linux/amd64目标环境执行；本项目不会自动连接服务器或安装Docker。先核对manifest中的status=complete、schema_version=2、source_commit/pipeline_id/job_id与所选任务一致，以及两个镜像均存在。

四个文件放在同一目录，执行：

```sh
sha256sum -c SHA256SUMS
```

再将实际tar.gz文件名赋给IMAGE_ARCHIVE，并将manifest中两镜像tag分别赋给BACKEND_TAG、FRONTEND_TAG：

```sh
docker load -i "$IMAGE_ARCHIVE"
docker image inspect --format '{{.Id}}' "$BACKEND_TAG"
docker image inspect --format '{{.Id}}' "$FRONTEND_TAG"
```

核对两个ID与manifest相同。校验不符、导入失败、平台不符或ID不匹配时停止；SHA-256用于传输完整性核对，不替代可信GitLab下载来源或数字签名。此历史两应用包不含运行配置、数据库/Redis、证书、密钥或业务数据，导入镜像不等于启动平台。

实际试用获准后，[试用Compose](../deploy/trial/README.md)的TRIAL_BACKEND_IMAGE和TRIAL_FRONTEND_IMAGE可分别使用已导入的准确tag；其余配置、独立卷、显式迁移/绑定/管理员初始化仍须按流程准备。不自动开启数据/设备/任务功能。

## 权限、保留和失败

artifact保持Maintainer访问、仅成功上传和7天请求有效期；最新成功保留以及既有CI Job Token授权可能产生例外，不承诺七天必删或无限期可下载。需要长期留存时由有权人员在任务页面选择Keep，并保留对应清单与SHA。Job artifacts是流水线构建附件，不把它当正式生产发布认证。[GitLab说明](https://docs.gitlab.com/ci/jobs/job_artifacts/)给出保留与大小限制规则。

归档受实例/项目/代理上传大小与存储限制，实际上传失败时任务不得签收。本项目不自动改限制、Runner或GitLab配置。失败先按日志阶段诊断，外部上传限制恢复后可重试同一提交的失败任务，生成新job ID版本；源码改动则重新满足原验收门槛。

实际交付ID通过本任务容器检查、已知秘密扫描、导入一致性与校验；同提交完整浏览器/数据库测试在各自任务构建上运行，不能说它们运行了交付ID。没有新增通用秘密扫描、漏洞签名或可复现构建认证。回退镜像不能删除永久领取事实、历史密钥或盲目downgrade数据库；生产仍须P8和独立部署批准。
