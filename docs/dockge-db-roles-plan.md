# ADR-035：Dockge 生产数据库最小权限分离方案（已批准，本次实现及隔离验收完成）

2026-10-23，用户对提交e2fd21b的本完整六节方案明确回复“批准方案，完成上线前账户分离（推荐）”。据此实施全新Dockge配置及隔离验收；不涉及实际主机、已有数据库或Runner。DOCKGE-02/fea7990/#557已完整签收本次实现及隔离验收；实际测试、经过与证明边界唯一见PROJECT_STATUS.md，不代表实际主机上线或旧库转换。

## 1. 背景与范围

用户要求用于真正上线的Dockge配置。当前正式文件已实现production、指定目录、HTTPS和显式运维，但沿用的 `POSTGRES_USER=bundle` 是PG初始化超管，应用和迁移共用它。不能把这一配置当作生产最小权限审核完成。本方案仅调整**全新Dockge部署**的数据库账户与秘密挂载，不操作任何实际服务器、已有数据库或业务数据，不新增业务表/接口/平台权限/依赖，不改变原BUNDLE包格式或旧布局。

依据：[PG17 initdb](https://www.postgresql.org/docs/17/app-initdb.html)、[官方镜像初始化入口](https://github.com/docker-library/postgres/blob/master/docker-entrypoint.sh)。当前迁移含普通PL/pgSQL函数/触发器，无自建扩展要求；最终仍以真实PG验证为准。

## 2. 推荐账户边界

| 账户 | 用途与权限 | 凭据可见范围 |
| --- | --- | --- |
| api_bootstrap | 官方镜像首次初始化集群的管理账户；不用于应用和普通迁移 | 仅PG私有配置/初始化脚本，不挂载给backend、verify或ops |
| api_migrator | NOSUPERUSER/NOCREATEDB/NOCREATEROLE/NOREPLICATION；拥有应用库与public应用对象，负责已批准Alembic迁移 | 仅显式ops容器的独立迁移秘密；普通应用/verify不可读 |
| bundle | NOSUPERUSER/NOCREATEDB/NOCREATEROLE/NOREPLICATION；仅CONNECT、public USAGE、业务表SELECT/INSERT/UPDATE/DELETE及必要序列USAGE/SELECT，无schema CREATE、TRUNCATE、角色管理或GRANT OPTION | 应用/verify及显式业务初始化ops的原应用环境文件 |

三个密码独立随机生成，沿用原生成器的安全随机方式和长度，文件权限/UID保持分服务受限。API主体、RBAC、Token、JWT/CSRF、数据/任务密钥及原连接地址语义不变；不把PG管理权限等同于平台超级管理员。

## 3. 初始化与迁移

仅在PG空目录首次初始化中，由私有init SQL创建上述两种普通角色，设置数据库/应用schema归属，并撤销PUBLIC的schema创建权。按api_migrator设置默认表/序列权限，确保0001→0006及未来该账户创建的应用对象对bundle具备所需DML；不授予bundle对象所有权。函数/触发器既有业务行为保持，不另加宽权限。

`ops migrate` 显式读取独立迁移连接；`ops admin`、`bind-data`、`bind-task`等业务写入使用bundle。backend与verify不挂载迁移/管理材料；普通Dockge up仍只执行只读verify，不自动迁移、建号、改角色或注册密钥。只允许固定运维动作切换迁移连接，不允许环境变量或任意命令提升权限。

已有配置/非空PG目录仍拒绝准备。官方镜像不会对已有PGDATA重跑init脚本，因此旧部署的账户调整**不在本次范围**，须另行审查对象归属与迁移窗口；禁止删库重装来套用新角色。

## 4. 备选与推荐理由

- 继续共用超管：配置简单，但应用失陷可影响整个PG集群，不作为正式上线推荐。
- 一个普通库所有者同时运行与迁移：隔离集群管理，但应用仍可改DDL和删结构，未实现运行/迁移分离。
- 推荐三账户：保留显式升级能力，限制日常应用到必要DML，凭据挂载与使用场景清晰；不引入新服务或依赖。

## 5. 验证与退出

保留原CI/Compose核验，追加真实隔离PG17验证：空库首次角色/默认授权；以迁移账户完成0001→0006；bundle能完成初始化、身份/密钥/数据/领取/设备任务所需DML及行锁；bundle不能建表、TRUNCATE、创建数据库/角色或提升权限；新增迁移对象默认DML授权正确。核对backend/verify不含迁移/管理挂载，错凭据/错角色/缺材料明确拒绝且无秘密输出；准备拒绝已有数据。

再执行production配置/原全部回归及必要Linux运维验证。测试失败先定位缺少的精确权限，不能把应用改回超管来通过。配置检查/隔离测试不等于实际Dockge上线、跨主机恢复或容量/RPO/RTO验收。

## 6. 风险与回退

风险为遗漏DML/锁/序列/默认权限、迁移归属不一致、将迁移凭据误挂到应用、已有库误套新初始化。通过空目标限制、显式动作、分离挂载与真实角色拒绝断言控制。

仓库实现可回退，保留数据与全部历史秘密；**不把已运行目标自动切回超管，不删除卷/目录，不自动REASSIGN OWNED或downgrade**。已有部署不自动更改。本次已批准范围仅为仓库实现与隔离验收；宿主环境/Runner/依赖/真实部署或迁移权限均不随之扩大。
