# 镜像来源与许可索引

本包分发前后端应用镜像及两个固定依赖镜像，不重新授权第三方软件。
实际平台、应用提交、四个Image ID及唯一版本见release.json；外层manifest另绑定归档SHA。
交付标签统一使用api-platform/组件:唯一版本；下表是构建时使用的上游来源，软件版本不随项目标签格式改变。导入本包不覆盖宿主机的postgres/redis官方标签。
Image ID和SHA用于核对实际交付，不等于镜像签名或漏洞审计。

| 组成 | 固定基线与来源 |
| --- | --- |
| 后端 | 项目deploy/backend.Dockerfile；Python3.11.16-slim-bookworm及已锁定Python包 |
| 前端 | 项目deploy/frontend.Dockerfile；Nginx1.28.3-alpine及已构建静态资源 |
| 数据库 | [Docker Official PostgreSQL](https://hub.docker.com/_/postgres)，postgres:17.11-bookworm；[PostgreSQL许可](https://www.postgresql.org/about/licence/) |
| 缓存 | [Docker Official Redis](https://hub.docker.com/_/redis)，redis:7.4.7-alpine；[Redis7.4.7原版许可文件](https://github.com/redis/redis/blob/7.4.7/LICENSE.txt) |

原镜像内的软件和随附版权/许可文件保持不变；各上游组件分别适用其许可条款。
包内同时保存固定上游版本的[Redis许可原文](REDIS-LICENSE.txt)与[PostgreSQL许可原文](POSTGRES-LICENSE.txt)，来自redis/redis的7.4.7/LICENSE.txt及postgres/postgres的REL_17_11/COPYRIGHT。
原始SHA-256分别为abffee3703161c0a6a0cd7f635b2c1ebb3b81bd199e9d18ea89652d678ae4287、3d6af92ff8a4c2cdf69afb1cf44edea727922f5cd0cf8b5f72b11cdecac8fdfd；构建时与其余安装文件一并写入内层SHA256SUMS。
Redis7.4版本的使用/再分发条件应以对应版本的原版许可为准，本说明不提供法律结论。
本部署包不包含Docker Engine或Compose的安装程序，测试控制器使用的CLI不随本包分发。
