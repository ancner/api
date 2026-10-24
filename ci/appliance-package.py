"""Public three-image release metadata; all runtime secrets stay outside artifacts."""

import base64
import hashlib
import json
import os
import re
import sys

from test_image_delivery import context, pack_archive, require, scan_archive

SERVICES = ("app", "postgres", "redis")


def release(env, source):
    record = context(env)
    record.update(schema_version=4, layout="dockge-auto-v3")
    images = {}
    for line in source.splitlines():
        name, identifier = line.split("\t")
        require(name in SERVICES and name not in images)
        require(re.fullmatch(r"sha256:[0-9a-f]{64}", identifier))
        images[name] = {
            "tag": f"api-platform/{name}:{record['version']}",
            "image_id": identifier,
        }
    require(set(images) == set(SERVICES))
    require(len({value["image_id"] for value in images.values()}) == 3)
    record["images"] = images
    return record


def checked(env, record):
    require(isinstance(record, dict) and isinstance(record.get("images"), dict))
    source = "\n".join(name + "\t" + value["image_id"] for name, value in record["images"].items())
    require(record == release(env, source))
    return record


def compose(env, template):
    record = context(env)
    require(
        all(
            name not in template
            for name in ("API_PUBLIC_ORIGIN", "API_TRUSTED_PROXIES", "API_SETUP_CODE")
        )
    )
    for service in SERVICES:
        old = f"api-platform/{service}:RELEASE_TAG"
        require(template.count(old) == 1)
        template = template.replace(old, f"api-platform/{service}:{record['version']}")
    require("RELEASE_TAG" not in template)
    require("./data:/data" in template and "pull_policy: never" in template)
    return template


def manifest(env, record, archive, yaml):
    result = dict(checked(env, record))
    require(yaml.count(record["version"]) == 3 and "RELEASE_TAG" not in yaml)
    digest, size = hashlib.sha256(), 0
    while chunk := archive.read(65536):
        if size == 0:
            require(chunk.startswith(b"\x1f\x8b"))
        size += len(chunk)
        digest.update(chunk)
    require(size > 0)
    result["archive"] = {
        "filename": f"api-images-{record['version']}-linux-amd64.tar.gz",
        "format": "docker-save+gzip",
        "size_bytes": size,
        "sha256": digest.hexdigest(),
    }
    encoded = yaml.encode()
    result["compose"] = {
        "filename": "compose.yaml",
        "size_bytes": len(encoded),
        "sha256": hashlib.sha256(encoded).hexdigest(),
    }
    result["image_sources"] = {
        "postgres": "postgres:17.11-bookworm",
        "redis": "redis:7.4.7-alpine",
    }
    return result


def readme(env, record):
    version = context(env)["version"]
    require(record["version"] == version and record["schema_version"] == 4)
    require(record["layout"] == "dockge-auto-v3")
    archive = f"api-images-{version}-linux-amd64.tar.gz"
    return f"""# API Dockge 离线部署

版本：{version}。平台：Linux/amd64。PostgreSQL17.11、Redis7.4.7。
本附件的五个文件须来自同一成功任务；不要混用旧四镜像安装包。

1. 上传本包到服务器，校验后直接加载；不用解压镜像包或安装Python/Node。

```sh
sha256sum -c SHA256SUMS
docker load -i {archive}
```

2. 在Dockge建立api栈，粘贴同附件compose.yaml，只选择端口映射。
不填写设置码、公开地址或可信代理变量。
保留三个精确镜像tag，不点击拉取。默认127.0.0.1:8080供同机代理访问；
直接HTTP访问可改为8080:8000，按实际需要限制服务器网络访问。代理只须保留原Host。
代理是其他容器时，按下方版本化说明将它接入本栈edge网络，使用独立app别名。

3. 点击部署，prepare/initialize正常Exited(0)，app/PG/Redis健康后打开HTTP或HTTPS入口，
从prepare初始化日志复制API_INITIAL_SETUP_CODE=后的设置码，
在页面填写设置码和首次超级管理员账号/密码，再登录。没有默认账号密码。
程序自动私有保存设置码，待初始化时重新运行prepare显示同一码；普通app重启不打印。
管理员创建确认后码永久失效并清理临时文件，日志中的旧码不能再用。
只有有权管理本安装的人应查看初始化日志，不要公开或转发其中的码。

栈/A/stacks/api的数据是/A/stacks/api/data，目录/权限/口令/密钥/首次迁移自动准备。
不自动读取旧/A/stack/api/data，禁止把旧PGDATA直接套入新布局或删除秘密重装。
同版本同目录重建保留原账号/密钥/永久归属；旧format1实例不自动转为新策略，
不能通过删除目录/换密钥升级；功能组合与版本变更另行审查。
数据/领取/设备/心跳/任务在完整模板显式启用，程序全局默认关闭不变。
data/backups、data/restore/incoming目录已准备，后台全量备份恢复尚未实现。

新layout dockge-auto-v3：无手填设置码YAML；HTTP正常刷新和同源新标签自动登录，共享账号与退出；
HTTP明文且恢复凭据可被页面脚本读取，建议HTTPS。HTTPS沿用Secure/HttpOnly Cookie。
HTTP异常消费、过期、撤销或浏览器存储故障需重新登录；访问JWT与密码不持久保存。
原24小时空闲/7天绝对期限不变，切换源不会搬移浏览器会话。限流按实际连接对端，
代理后的客户端共用来源IP额度；转发身份头不作为信任依据。

原始镜像ID、源提交、YAML与归档大小/SHA见manifest.json。
完整说明：https://git.anid.cn/ancner/api/-/blob/{env["CI_COMMIT_SHA"]}/deploy/appliance/README.md
许可原文随应用镜像保存在/usr/share/doc/api-platform，PG/Redis原镜像许可保持。
本包通过隔离验证不等于实际主机、人工试用或生产容量验收。
"""


def main():
    action = os.environ["APPLIANCE_PACKAGE_ACTION"]
    context(os.environ)
    if action == "pack":
        pack_archive(sys.stdin.buffer, sys.stdout.buffer, os.environ, 3)
        return
    if action == "verify":
        scan_archive(sys.stdin.buffer, os.environ, 3)
        return
    if action == "verify-text":
        content = sys.stdin.buffer.read(1048577)
        require(len(content) <= 1048576)
        for key in ("APPLIANCE_SETUP_CODE", "APPLIANCE_ADMIN_PASSWORD", "CI_JOB_TOKEN"):
            value = os.environ.get(key, "")
            require(
                value
                and value.encode() not in content
                and json.dumps(value)[1:-1].encode() not in content
            )
        return
    if action == "release":
        result = release(os.environ, sys.stdin.read())
    elif action == "compose":
        print(compose(os.environ, sys.stdin.read()), end="")
        return
    elif action == "manifest":
        result = manifest(
            os.environ,
            json.loads(os.environ["APPLIANCE_RELEASE"]),
            sys.stdin.buffer,
            base64.b64decode(os.environ["APPLIANCE_COMPOSE_BASE64"], validate=True).decode(),
        )
    elif action == "readme":
        print(readme(os.environ, json.load(sys.stdin)), end="")
        return
    else:
        require(False)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (Exception, KeyboardInterrupt):
        print("Appliance package rejected; private values suppressed.", file=sys.stderr)
        raise SystemExit(1) from None
