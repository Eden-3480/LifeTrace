# LifeTrace 2.0.0 验收清单

用于隔离测试。Windows 程序未做发布者签名，手机和手表使用本地调试签名。只在测试账户和测试设备上体验。先用示例记录，保持采集暂停、接收关闭，不启用模型。解压到空目录，保留原压缩包和同名 .sha256。

## 先核对包与程序

在下载目录打开 PowerShell。仅 Windows 包将下方文件名的 Windows-Android 改成 Windows-x64。

~~~powershell
$zip = "LifeTrace-v2.0.0-Windows-Android.zip"
$expected = ((Get-Content -LiteralPath "$zip.sha256" -Raw) -split '\s+')[0]
if ((Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash -ne $expected) { throw "压缩包校验失败" }
Expand-Archive -LiteralPath $zip -DestinationPath .\LifeTrace-2.0.0
Set-Location .\LifeTrace-2.0.0
foreach ($app in ".\LifeTrace.exe", ".\LifeTrace-Setup.exe") {
    $p = Start-Process -FilePath $app -ArgumentList "--self-test" -WindowStyle Hidden -PassThru -Wait
    if ($p.ExitCode -ne 0) { throw "$app 自检失败 $($p.ExitCode)" }
}
~~~

自检只用临时数据。安装器自检不安装程序或创建快捷方式。压缩包校验只能核实内容和校验文件一致，请同时确认来源。

## 版本和文件

- Windows 便携包为 LifeTrace-v2.0.0-Windows-x64.zip，三端联调包为 LifeTrace-v2.0.0-Windows-Android.zip。两者均含 LifeTrace.exe 和 LifeTrace-Setup.exe。安装器也可单独分发，核对同名 .sha256 后使用。
- 应用与安装器的产品版本均为 2.0.0，Windows 文件版本 2.0.0.2。手机与手表均为 2.0.0（11）。三端联调包内两个 APK 使用本机调试签名。CI 在独立环境重新编译，仅检验 Android 清单和临时签名，不上传临时 APK。
- 源码包 LifeTrace-v2.0.0-source.zip 由提交树生成。按 README 安装依赖，在源码目录运行 python -m unittest -v、python year_benchmark.py 和 python recall_benchmark.py。后两项只使用合成数据。
- 发布前核对实际覆盖安装和设备权限，复核各平台签名。只有版本匹配的正式标签通过构建后才生成 GitHub 发布草稿。创建草稿不代表已对外发布。

## 先用 Windows 走一遍

1. 在独立测试账户启动 LifeTrace.exe，核对标题版本和底部隐私状态。点击「体验离线示例」，用方向键选一段记录，按回车查看原文并返回。取消示例，核对个人库未新增记录。选择跨设备回顾中的录音，查看同一时段活动，确认可回查原记录。
2. 用合成笔记手工建立待办，确认后试完成、重开和查看历史。试在确认框按取消，预期不产生新版本。不要把任务历史当作归档内容。
3. 用合成资料建立加密归档。需要来源引用时单独勾选证据选项。换空白测试库预览、恢复、重复恢复，核对第二次新增为零。配对与本机设置不随归档迁移。详见 [迁移说明](migration_guide.md)。

## 升级保护与联调报告

1. 用可丢弃的 RC1 测试库升级。首次打开时核对 activity.pre-2.0.ltdata 与 activity.recovery-policy.ltdata。重开不应覆盖原快照。仅用隔离副本演练损坏、取消和确认恢复，核对未确认时原库保持不变，确认后保留损坏副本，暂停采集并清除配对。详见 [升级与迁移](migration_guide.md)。
2. 在电脑「设备同步」查看配对步骤，打开联调报告预览，复制或另存为 TXT。核对报告只有汇总和建议。手机上核对待发及授权受阻数，手机和手表上核对录音队列。详见 [同步诊断](sync_device_guide.md)。

## 覆盖升级和故障复测

- 使用可重建的 Windows 测试账户，关闭旧程序并备份整份测试目录及旧安装包。用旧版安装器建立测试安装，创建合成记录并退出。再运行 2.0.0 安装器选「是」更新。核对开始菜单、版本号、记录、保留期和重启后数据。卸载只移除程序与快捷方式，测试库须保留。
- 若更新失败，退出程序并检查文件占用和磁盘空间。保留原程序、校验标记及库，排除故障后重试。遇到不匹配时不要手改标记。若需退回，使用原测试账户中的升级前完整副本和匹配版本。安装器回滚不负责恢复已升级的个人库。
- 自动化覆盖写入异常、文件占用和失败后重试。真实断电、多进程争用、实际桌面快捷方式及用户环境仍需复测。

## 手机、OPPO 手表与 Health Connect

| 测试 | 操作 | 通过条件 |
| --- | --- | --- |
| 配对 | 同一可信局域网，Windows 开启接收。Android 14+ 手机安装 Bridge，支持独立 APK 的 Android 8+ 手表安装 Watch。分别配对并检查连接 | 两个设备各有确认状态。若旧包签名不匹配，停止覆盖并保留待发内容 |
| 健康来源 | 在 OPPO 健康开启共享，先确认 Health Connect 中已有该日测试步数。只授予步数读取，前台同步两次 | 核对来源、日期和条数。第二次不新增重复记录，未授权类别不发送 |
| 权限 | 撤销步数权限，另行授权手机使用记录。尝试再次发送，再恢复步数授权 | 撤权期间无新增步数，使用记录独立工作。读取失败时检查提示和待发状态 |
| 弱网 | 手表只录一段无个人信息的测试音，开启电脑录音接收并确认上传，传输中断开 Wi-Fi 后重连。必要时重新确认同一原件 | 重试有上限，可中止。电脑只收到一个完整原件，手机或手表保留原文件 |
| 撤销 | 电脑撤销配对，再尝试发送。最后关闭接收和测试端授权 | 旧配对不能写入，已入库的测试记录仍在 |

真机验收请记录系统与 ROM、应用版本、授权类别、步骤、预期和实际条数、重试次数及能否复现。无需提供真实录音、健康明细、账单、完整日志、设备标识或配对信息。
