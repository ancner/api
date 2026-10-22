# 自包含离线部署入口

依据[ADR-033完整方案](../../docs/self-contained-deployment-plan.md)。本目录提供自包含部署工具源码；完整发布包须有绑定四镜像的元数据、归档并通过实际验收，不能把仓库目录直接当安装包。准确可用版本、分批签收及迁移覆盖见[状态中心](../../PROJECT_STATUS.md)。

## 包与运行位置

目标是已有Docker Engine/Compose的Linux/amd64主机。运行四个服务：frontend/Nginx、backend、PostgreSQL17.11、Redis7.4.7；前后端与依赖镜像全部由同一个离线包导入，不连接外部数据库/Redis。首次部署需要准确HTTPS名称、私网绑定地址和受信任证书材料，不提供HTTP认证备用入口或默认管理员。

完整发布包还必须包含images.tar、release.json、release.env、mime.types和SHA256SUMS；这些由CI绑定实际镜像生成，仓库不填写虚构ID或提供运行密钥。包校验是完整性检查，不是签名或来源信任；只使用已获准项目准确任务下载的附件。GitLab附件保留政策沿原Maintainer/仅成功/7天请求有效期，需要长期保存由有权人员Keep。

代码与运行状态分开：包目录保持固定版本、只读使用；state目录位于包外的已有受限父目录下，路径只接受绝对路径的字母、数字、下划线、点、斜杠和连字符，不接受符号链接、空格、逗号或上级跳转。真实秘密/证书/数据库备份不属于发布包，不应上传GitLab附件。

## 首次初始化（仅在目标环境操作已授权后）

以下是未来使用说明，本轮不会部署实际主机。解压完整发布包并核对其外层SHA后，在交互终端运行：

```sh
./apictl init /absolute/private/api-state
```

默认不传第二个参数时使用当前目录下api-state。确认NEW后输入项目名api-...、HTTPS名称、明确私网/loopback地址、1024–65535端口、所选已实现功能、完整证书链/私钥绝对路径及可选CA文件。证书私钥必须限制其他用户读取，名称与证书SAN精确匹配；不会自动签发证书、信任CA或关闭TLS校验。CA留空时使用镜像系统信任；私有CA必须明确提供可信CA文件。

功能输入为空表示全部关闭；data/claims需要相应选择，claims依赖data；presence/tasks依赖devices。这些是已有功能的显式选择，不增加业务能力。PG/Redis密码、JWT签名密钥及CSRF密钥独立生成，数据/任务材料仅在选择对应能力后生成；不需手填外部连接或数据库口令，不打印生成材料。

init导入四镜像并核对平台/ID，仅认领新项目和新state；原项目存在容器、数据卷或缓存卷时拒绝。通过Docker原子容器名预约及state锁避免并发初始化；不接管未知库或已有数据。秘密保存在各服务独立只读挂载的受限子目录，backend通过runtime.py将白名单字段载入自身环境，其他服务看不到应用认证材料。宿主/Docker管理员仍能读取材料。

首次步骤是生成配置→启动并认证核实PG/Redis→空目标检查→显式Alembic迁移→所选密钥绑定→管理员隐藏密码交互→标记初始化完成→启动应用→真实TLS/同源认证上下文检查。管理员由操作者输入，不保存默认密码或提供无交互登录口令。应用HTTP启动和日常start永远不建表、不迁移、不重新初始化。

## 日常启动、检查、停止

```sh
./apictl start /absolute/private/api-state
./apictl check /absolute/private/api-state
./apictl stop /absolute/private/api-state
```

start校验同一发布版本、四镜像ID/平台、原配置文件指纹/权限与初始化完成标记；从原参数重建公开Compose配置，固定已核对的项目名，不接受COMPOSE_PROJECT_NAME覆盖。先认证核实依赖、镜像对应Alembic head、已有初始化事实及所选数据/任务的只读历史密钥绑定，再启动应用并验证可信HTTPS。Compose明确pull_policy=never，无build；不下载镜像、换键或跑迁移。普通up和静态页面200不是就绪证明。

运行入口还会把实际传入的宿主state路径与已记录路径精确匹配；移动目录或拿备份副本直接start/check/stop均会拒绝，避免误用旧项目/卷。备份必须先走显式空目标restore-state流程重新绑定新项目和路径，不能修改标记或绕过检查启动副本。

check只读核对初始化和认证依赖；stop在已配置但尚未完成初始化时也可使用，仍需原完整配置有效。两者不会清表、删除卷或重置密码。所有入口用同一state锁，失败时不清运行数据。配置不匹配、缺少历史密钥或版本不一致时拒绝，不能用重新init恢复。

不同版本包目录分别保存，不覆盖正在使用的工具。升级涉及备份、兼容和单次显式迁移，不能把新包覆盖旧目录后直接start；A不提供无人确认的自动升级或恢复功能。

## 中断与保留

init中断后保留state和已创建的卷；不要删除部分目录/初始化标记后重试。先记录失败阶段，核对已有迁移、密钥绑定、用户/初始化事实，响应未知按原规则只读核对。若校验有效且需停止，可用stop；若配置本身损坏，获授权操作者须核对准确项目后用原公开Compose文件执行仅stop，禁止down --volumes、全局prune或盲目downgrade。锁残留也需先核对原进程结束，不能遇到锁就自动删除。

数据库与Redis采用独立持久卷；状态目录包含所有历史认证/加密/判重材料，必须与数据一起受控备份。Redis AOF everysec不是备份或零丢失承诺。镜像save不包含数据卷；只拷镜像不能迁移已有平台，原密钥丢失也不能重新生成来解密旧数据。不承诺热迁移、零停机或生产RPO/RTO。

## 同版本停写备份与空目标恢复

仅由获准操作者在维护窗口执行，使用同一完整发布包和Linux/amd64。本节是受控运维步骤，不是自动升级，也不会在本轮运行于真实主机。以下路径、项目名和镜像变量由操作者填写准确公开值；backend_image/redis_image取当前包release.env的对应IMAGE值，不要source任何运行环境文件。以有权保留UID的受控管理员身份操作，保持私网入口、同一HTTPS名称/端口和证书信任；需要更换域名时先另行审查配置，不手改密钥文件。

源端先记录该包SHA/四镜像ID、已有管理员、原永久领取的请求号/回执号及待核对任务/设备编号。真实秘密与业务内容不能写进操作记录、终端输出或GitLab。源state与备份父目录须为绝对路径、不含空格或符号链接，父目录仅管理员可读写；备份不得位于公开包目录。

```sh
umask 077
package=/absolute/read-only/release
state=/absolute/private/api-state
backup=/absolute/private/backup-new
project=api-existing-project
backend_image='<current BACKEND_IMAGE>'
redis_image='<current REDIS_IMAGE>'
postgres_id='<current POSTGRES_ID>'
test ! -e "$backup" && mkdir -m 700 "$backup"
cd "$package"
sha256sum -c SHA256SUMS
./apictl check "$state"
./apictl stop "$state"
dc() { docker compose -p "$project" --project-directory "$state" -f "$state/compose.json" "$@"; }
wait_pg() {
  pg_owner=$1
  pg_container=$2
  test -n "$pg_container"
  test "$(docker inspect --format '{{.Image}} {{index .Config.Labels "com.docker.compose.project"}} {{index .Config.Labels "com.docker.compose.service"}}' "$pg_container")" = "$postgres_id $pg_owner postgres" || return 1
  docker start "$pg_container" >/dev/null || return 1
  attempt=0
  while test "$(docker inspect --format '{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}} {{.Image}} {{index .Config.Labels "com.docker.compose.project"}} {{index .Config.Labels "com.docker.compose.service"}}' "$pg_container")" != "running healthy $postgres_id $pg_owner postgres"; do
    attempt=$((attempt + 1))
    test "$attempt" -lt 120 || return 1
    sleep 1
  done
}
dc up -d --no-deps postgres
wait_pg "$project" "$(dc ps -a -q postgres)" || exit 1
```

保持frontend/backend/Redis停止，只允许本次维护连接PG；禁止另有设备/程序或维护者写入。备份前核对其他活动事务计数为0，否则停止排查，不继续：

```sh
dc exec -T postgres sh -ec 'export PGPASSWORD="$(cat /run/bundle/password)"; exec psql -h 127.0.0.1 -U bundle -d bundle -Atc "SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() AND pid<>pg_backend_pid() AND backend_type=\$q\$client backend\$q\$ AND xact_start IS NOT NULL"'
dc run --rm --no-deps -T ops snapshot > "$backup/public-tables.json"
dc exec -T postgres sh -ec 'export PGPASSWORD="$(cat /run/bundle/password)"; exec pg_dump -h 127.0.0.1 -U bundle -d bundle -Fc --no-owner --no-privileges' > "$backup/database.dump"
dc exec -T postgres sh -ec 'export PGPASSWORD="$(cat /run/bundle/password)"; exec pg_dumpall -h 127.0.0.1 -U bundle --roles-only --no-role-passwords' > "$backup/roles.sql"
dc stop --timeout 30 postgres
docker run --rm --pull never --network none --read-only --log-driver none --user 0:0 \
  --cap-drop ALL --cap-add CHOWN --cap-add DAC_OVERRIDE --security-opt no-new-privileges \
  --mount "type=bind,source=$package,target=/bundle,readonly" \
  --mount "type=bind,source=$state,target=/state,readonly" \
  --mount "type=bind,source=$backup,target=/backup" \
  --entrypoint python "$backend_image" /bundle/control.py backup-state
docker run --rm --pull never --network none --read-only --log-driver none \
  -v "$project-cache:/cache:ro" --entrypoint tar "$redis_image" -cpf - -C /cache . > "$backup/cache.tar"
(cd "$backup" && find . -type f ! -name SHA256SUMS -exec sha256sum '{}' + > SHA256SUMS)
(cd "$backup" && sha256sum -c SHA256SUMS)
```

任一步失败则整份备份标记不可用于恢复，不继续上传、切换或删除源数据。backup-state只复制已校验完整state（包括全部历史键、JWT/CSRF/PG/Redis/证书材料），不替代PG/Redis备份；拒绝锁残留、额外文件、缺键/错指纹、版本不符、符号链接或已有目标。保留源端停止状态，避免双活。备份应通过已批准受控通道传输，保留文件UID/权限；不得使用GitLab artifact。角色文件用于核对：本模板仅有既有bundle角色，空PG由原密码创建同名角色，恢复不重新执行包含已有角色的SQL；自定义角色/所有者超出首版模板范围。

目标端先校验可信来源的完整备份SHA（清单必须与备份一起受控保存，SHA不是签名）。仅导入同一包images.tar；逐项核对release.json中的四个ID/平台。禁止init，禁止执行迁移或管理员初始化。使用全新项目名和新state路径，保留原HTTPS/Origin与所有秘密，停止源端直到切换结束：

```sh
target_parent=/absolute/private/restore-new
new_state=$target_parent/state
new_project=api-restored-project
test ! -e "$target_parent" && mkdir -m 700 "$target_parent"
test ! -e "$new_state"
(cd "$backup" && sha256sum -c SHA256SUMS)
docker image load -i "$package/images.tar"
docker create --name "$new_project-init-guard" --pull never --network none --read-only \
  --label com.docker.compose.project= --label com.docker.compose.service=__bundle_restore_guard \
  --entrypoint python "$backend_image" -c 'raise SystemExit(0)'
if docker volume inspect "$new_project-database" >/dev/null 2>&1; then exit 1; fi
if docker volume inspect "$new_project-cache" >/dev/null 2>&1; then exit 1; fi
test -z "$(docker ps -aq --filter "label=com.docker.compose.project=$new_project")"
printf '{"project":"%s","state":"%s"}\n' "$new_project" "$new_state" | \
docker run --rm -i --pull never --network none --read-only --log-driver none --user 0:0 \
  --cap-drop ALL --cap-add CHOWN --cap-add DAC_OVERRIDE --security-opt no-new-privileges \
  --mount "type=bind,source=$package,target=/bundle,readonly" \
  --mount "type=bind,source=$backup,target=/backup,readonly" \
  --mount "type=bind,source=$target_parent,target=/target" \
  --entrypoint python "$backend_image" /bundle/control.py restore-state
```

restore-state在target_parent/state中落盘，new_state必须精确对应；不要另行移动或更名。原子init-guard阻止其他目录并发初始化该项目，失败后保留预约并人工核对，不自动删除或重试。工具只允许改变项目名/宿主state路径，保持源issuer/audience、Origin、功能选择和全部秘密字节/UID；初始状态ready沿用原签收文件事实，但数据库仍须通过原head/初始化标记/历史密钥绑定核对，不能据此跳过数据恢复。

Redis归档在提取前检查所有成员仅是相对路径的普通目录/文件、没有链接、上级跳转或绝对路径；不接受来路不明或校验不符的tar。目标卷必须全新、空；按原UID999保留完整AOF目录及manifest，不只复制某一个aof文件：

```sh
docker volume create "$new_project-cache"
docker run --rm --pull never --network none --read-only --log-driver none --user 0:0 \
  -v "$new_project-cache:/cache" --entrypoint python "$backend_image" \
  -c 'import os; assert not os.listdir("/cache"); os.chown("/cache",999,999)'
docker run --rm -i --pull never --network none --read-only --log-driver none --user 0:0 \
  -v "$new_project-cache:/cache" --entrypoint tar "$redis_image" -xpf - -C /cache < "$backup/cache.tar"
target() { docker compose -p "$new_project" --project-directory "$new_state" -f "$new_state/compose.json" "$@"; }
target up -d --no-deps postgres
wait_pg "$new_project" "$(target ps -a -q postgres)" || exit 1
target exec -T postgres sh -ec 'export PGPASSWORD="$(cat /run/bundle/password)"; exec psql -h 127.0.0.1 -U bundle -d bundle -Atc "SELECT count(*) FROM pg_tables WHERE schemaname=\$q\$public\$q\$"'
```

上一条必须为0，否则保留双方现场并停止，禁止覆盖或清表。确认空目标后恢复，单事务失败会回滚本次SQL恢复；不自动重试或继续启动：

```sh
target exec -T postgres sh -ec 'export PGPASSWORD="$(cat /run/bundle/password)"; exec pg_restore -h 127.0.0.1 -U bundle -d bundle --no-owner --no-privileges --exit-on-error --single-transaction' < "$backup/database.dump"
target run --rm --no-deps -T ops snapshot > "$target_parent/public-tables-restored.json"
cmp "$backup/public-tables.json" "$target_parent/public-tables-restored.json"
./apictl start "$new_state"
./apictl check "$new_state"
docker rm "$new_project-init-guard"
```

启动前应核对迁移head、初始化标记和全表数量/原始行摘要与源维护快照一致；CI在HTTP启动前实际逐表核对，不用新写入补造原记录。启动会认证核查PG/Redis、原密钥绑定和可信HTTPS；验收原管理员会话可按原Cookie规则刷新、已撤销会话仍拒绝、原永久领取请求号取回同一回执/原文、设备任务的原delivery/归属/密文载荷可读。任务超时仍按原规则显示未知并人工核对，不重派、不执行设备端动作。通过后再按独立授权切换入口。

恢复失败时停止新入口，保留源/目标/备份；源端未写入且需回退时，先确认新端停止，再使用源同版本包/原state启动，防止双活。目标已经产生新写入后不得直接切回旧库。不得down --volumes、全局prune、重新init、换键或盲目downgrade；配置缺键不能靠重新生成恢复。本演练只证明同版本有限合成样本，不证明真实团队环境或生产恢复指标。

## 隔离验证边界

A在原trial_acceptance全部断言之后追加bundle专项。远程DinD不能访问job主机bind路径，CI仅把配置bind替换为同内容私有卷subpath，应用镜像、运行用户、命令、网络、文件权限及环境适配均保持；额外合成账号/回执只挂载给短时CI客户端，不进入部署包。

Windows本地测试明确跳过Linux权限/生命周期项；Linux必须全部实际运行。真实主机路径、UID、DNS、证书信任和人工隐藏密码输入仍须获准目标上的验收，CI不会冒充本机Docker安装、实际团队使用或P8生产发布。
