# 本地 Python 启动失败诊断与修复方案

日期：2026-10-07。状态：原因已确认，用户自行关闭 SAC 后本地运行已恢复。决定索引：ADR-017；实际进度统一见 PROJECT_STATUS.md。

## 实测证据

- 既有 mise Python 3.11.16 最小启动 `python.exe -I -S -c "import sys; print(sys.version)"` 也失败，退出码为 -1058471934，即 0xc0e90002。尚未载入项目代码或第三方依赖。
- 授权会话中执行同一探测仍失败，因此不是 Codex 受限执行会话独有的问题。
- Windows CodeIntegrity/Operational 在探测时记录 3033、3077、3089、3118；3077 指向既有运行时的 python311.dll，并说明签名级别/代码完整性策略不允许加载；3118 为 Smart App Control 拦截记录。
- Python 可执行文件和 python311.dll 的 Authenticode 状态均为 NotSigned。Smart App Control 的 VerifiedAndReputablePolicyState 为 1（开启）。这不能推断文件恶意或损坏。
- DLL 仅有默认数据流，没有 Zone.Identifier；不存在可通过清除下载标记处理的证据。
- backend/.venv/pyvenv.cfg 仍指向既有 mise Python 3.11.16。重新创建虚拟环境、更换项目依赖、修改业务代码不能解决此次 DLL 加载拒绝。
- 本轮挂起的最小探测已按核验的 PID 结束，仅清理本轮任务进程，不修改其他程序。

## 修复路径及确认边界

微软说明 Smart App Control 当前没有针对单个应用的放行例外。首选保持防护，由运行时提供方提供可被该策略接受的同版本可信构建；当前没有找到或验证这样的替代制品，不安装其他 Python 或自行签名/改变信任库。

若用户选择维持现有构建并立即恢复开发，可明确批准在这台开发机关闭 Smart App Control。操作影响全机的这一应用拦截层，不只是 Python；保留 Defender 杀毒、实时保护及防火墙。它属于安全策略调整，不能以一般修复授权代替具体确认。

批准后的操作入口：Windows 安全中心 → 应用和浏览器控制 → 智能应用控制（Smart App Control）→ 关闭。使用受支持的设置入口，由设备所有者完成；不直接改注册表、删除策略文件、关闭 Defender 或添加宽泛排除。组织管理的设备先由管理员审批。

## 验证与恢复

用户完成获准调整后，先重跑既有 Python 最小启动及 `.venv` 启动，确认 3.11.16 和项目解释器路径；再执行现有 uv 项目中的 Ruff/格式、mypy、Pytest 和 uv build。不得把设置已更改当成 Python/依赖已正常，逐项记录结果；如再有 DLL 拦截，读取对应新事件，不自动继续扩大安全变更。

恢复安全策略时使用同一 Windows 安全中心入口重新启用（能力取决于 Windows 更新/设备管理状态），启用后重新验证运行时；未验证前不保证当前构建仍可运行。微软当前说明较新更新支持重新启用，但本机回退能力尚未实测，不承诺旧系统可直接恢复。需要恢复或更新系统时另外提出方案，不重装 Windows。

## 官方依据

- [Microsoft Smart App Control FAQ](https://support.microsoft.com/en-us/windows/security/threat-malware-protection/smart-app-control-frequently-asked-questions)：未签名且无法判断可信度时会拦截，当前没有单应用绕过，设置入口可关闭，较新更新支持重新启用。
- [Microsoft 代码签名要求](https://learn.microsoft.com/en-us/windows/apps/develop/smart-app-control/code-signing-for-smart-app-control)：有效 RSA 签名和信任链要求。

后续开发：用户要求修复后继续推进；本地修复验证完成后继续 P3-03 预登录 CSRF 上下文与登录会话创建，不扩大为数据业务或生产部署。


## 实际修复验收（2026-10-07）

用户确认已自行关闭；只读复验 SAC=0。既有 mise Python 与项目 .venv 均为 3.11.16、最小启动退出 0；修复前基线 Ruff/格式、mypy 27 源文件、109 passed/41 skipped 和离线 sdist/wheel 通过。跳过项缺本地隔离 PostgreSQL/Redis，远程 #40 的真实服务证据有效。未安装/升级运行时、重建环境或修改其他 Windows 设置；不推断其他防护开关的实际状态。后续本批新增用例本地 Ruff/格式、mypy 31 源文件、118 passed/56 skipped 和离线打包通过，真实服务待 CI。
