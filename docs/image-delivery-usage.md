# 部署镜像获取与核对

依据[ADR-031完整方案](image-delivery-plan.md)交付；实际签收结果及失败/恢复证据唯一见[状态中心](../PROJECT_STATUS.md)。本说明不是实际部署授权，TRIAL-02B仍按用户要求暂缓，P8生产门槛独立。

## 找到可用版本

在项目CI流水线中选择准确的提交和流水线编号，确认原九项及最后image_delivery全部成功，再由有权操作者下载该任务的artifact。不要仅看前九项成功、Registry存在一个tag或“最后成功”浮动链接认定两镜像已交付。

artifact包含manifest.json和本说明。清单的status必须为complete，source_commit/pipeline_id/job_id与所选任务一致；images必须同时包含backend/frontend，平台为linux/amd64，reference使用仓库路径@sha256摘要，image_id是该任务容器验收及回拉核对的Image ID。两个镜像使用同一sha-完整提交-p流水线-j任务版本tag；tag仅用于查找，实际部署固定reference。

镜像位于本项目私有Container Registry，可在项目Deploy/Container Registry页面查看。发布任务使用GitLab注入地址，不在说明中猜测Registry域名或端口；以完成清单为准。没有离线.tar.gz镜像包，不能把小型artifact直接交给docker load。

## 获授权环境中的拉取与检查

以下只说明方法，不自动连接服务器、配置Docker凭据或部署。由获准操作者确认目标环境、平台和受控只读Registry访问方式；不要将账号密码/Token发聊天、放命令参数或使用CI临时凭据作为长期部署凭据。

登录由环境负责人通过password-stdin等受控方式完成，保持HTTPS/TLS验证。将已核对的reference分别设置为BACKEND_REFERENCE、FRONTEND_REFERENCE后：

```sh
docker pull --platform linux/amd64 "$BACKEND_REFERENCE"
docker pull --platform linux/amd64 "$FRONTEND_REFERENCE"
docker image inspect --format '{{.Id}}' "$BACKEND_REFERENCE"
docker image inspect --format '{{.Id}}' "$FRONTEND_REFERENCE"
```

核对两个ID与manifest.json相同；只输出ID，不打印完整inspect/环境/凭据。摘要不存在、认证/TLS失败、平台或ID不符时停止，不切HTTP、不改insecure-registry或自动改用latest。生产是否使用此版本须另经P8和发布批准。

用于试用时，[试用Compose](../deploy/trial/README.md)的TRIAL_BACKEND_IMAGE和TRIAL_FRONTEND_IMAGE分别填上述摘要reference；其余环境变量、证书、数据密钥、独立卷、显式迁移/绑定/管理员初始化仍必须按已批准流程准备。拉取镜像不会自动完成这些工作，也不会开启数据/设备/任务功能。

## 限制、失败与保留

任务在构建前出现`Image delivery preflight failed`时，日志只报告固定步骤，不回显配置值。`registry_address`表示GitLab注入的`CI_REGISTRY`缺失或格式不符合要求；`registry_project_path`表示镜像前缀与本项目不一致；`registry_username`或`registry_password`表示相应临时凭据缺失。项目页面开启Container Registry功能，不能替代实例服务、HTTPS地址和CI变量就绪的检查。先核实实例配置及是否覆盖了预定义变量，不猜测地址、不手工添加长期密码，也不跳过检查。

若仅由外部Registry配置或网络阻塞，恢复后优先重试同一提交的失败交付任务，保留该流水线已通过的原九项证据；重试任务使用新job ID和唯一tag。若修改源码，则按原门槛重新验收。Registry配置、长期凭据或Runner变更仍须另行审查，任务失败不构成自动修改授权。

Docker安装的GitLab可由宿主机管理员执行以下只读检查。先找出GitLab容器名，后两条中的`gitlab`须替换为实际名称，不能填Runner容器名：

```sh
docker ps --format 'table {{.Names}}\t{{.Image}}'
docker exec gitlab gitlab-ctl status registry
docker exec gitlab gitlab-rails runner 'puts({enabled: Gitlab.config.registry.enabled, host: Gitlab.config.registry.host, port: Gitlab.config.registry.port}.to_json)'
```

仅提供GitLab容器对应行、Registry服务状态和上述三字段结果即可；不要发送完整配置、环境变量、密钥或Token。这些命令不重启、不重新配置服务，本项目尚未在实际宿主执行。启用状态或地址缺失时，再按[GitLab官方实例配置说明](https://docs.gitlab.com/administration/packages/container_registry/)形成具体调整方案；已有地址时再验证该真实HTTPS入口，不能仅以项目功能开关判断服务就绪。

- 实际交付镜像通过本任务原容器检查及digest回拉/ID一致性；同提交的完整浏览器/数据库验收在各自任务构建上执行，不能说这些浏览器运行了此交付digest。没有新漏洞扫描/签名或可复现构建认证。
- 两镜像推送不是原子操作。任何一项失败，任务无完成清单，已上传的唯一tag保留诊断，不推荐该批次；不能使用残留单镜像凑成版本。
- artifact仅供Maintainer经UI/API访问，请求有效期7天；GitLab最新成功保留策略及已有Job Token授权可能产生例外，不承诺届时自动删除或完全阻止其他CI访问。
- Registry镜像不随artifact过期自动删除；本次没有自动清理旧版或长期发布别名。需要保留正在使用的digest及对应清单；变更清理/授权策略须另外评估。
- 回退应用版本不能删除永久领取事实或历史密钥，也不能盲目downgrade数据库。实际部署失败按环境流程处理，交付成功不代表上线验收已完成。
