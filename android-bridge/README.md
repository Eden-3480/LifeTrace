# LifeTrace 手机同步与导出 · 1.3

需要 Android 14 或更新系统，且系统已提供 Health Connect。该工程使用 Android 原生 API，发行包提供调试 APK。源码不附 Gradle Wrapper 或 Android SDK。构建可用 JDK 17、Gradle 8.9、Android SDK Platform 34 和 Build Tools 34。在本目录运行 `gradle assembleDebug`，调试安装包输出到 `build/outputs/apk/debug/`。本次使用官方平台接口、AAPT2、D8 和 apksig 直接构建和校验 APK，未使用 Gradle 构建或真机验证。

1. 在 OPPO 健康里允许向 Health Connect 写入所需类别。在 Health Connect 的数据浏览界面检查是否已有对应日期和来源的记录。手机上的连接开关不能证明每种数据都已写入。导出器读取所有已获准的来源。
2. 安装并打开 LifeTrace 同步，选择愿意共享的健康权限。需要手机记录时，在使用情况访问权限里单独允许本应用。两类可独立使用。系统设置中可随时撤销。

## 手动发送录音

手机配对后可选一段已获同意的 WAV 或 M4A，电脑需另外勾选允许接收原件。预览时校正开始时间，确认后才发送。若前台中断，重选同一文件续传。手表使用同一套传输类，需与手机工程同级存放。手表需要 Android 8+、局域网、可用麦克风和数字输入。用电脑的「手表数字码」配对，核对证书指纹后输入，停止录音后手动发送。手表的授权仅限媒体、配对状态和解除配对。详见 [接入说明](../README.md)。

## 手动文件方式

3. 点“导出全部已授权项目”，在系统文件选择器选择本机下载目录，保持前台直到显示条数。选择云盘可能使文件经该服务上传。中断或失败时请删除残留文件。
4. 用 USB 文件传输把 JSONL 复制到 Windows，再在 LifeTrace 中导入。导出文件为明文，包含应用包名和健康记录，用完请妥善清理。同步复选框对手动文件无效。

## 局域网同步

1. 在可信局域网内打开 Windows 接收服务。使用系统扫码工具扫描本人电脑显示的二维码，复制完整配对串，粘贴到手机输入框。也可以直接复制电脑显示的文本。格式为 `LT12|IPv4|端口|证书指纹|一次性码`。配对串包含临时凭据，请勿分享，配对后清理剪贴板。
2. 也可点「发现电脑」，应用在 UDP 47832 广播请求并等待单播答复。发现结果未经认证，只显示首个候选，务必先与电脑逐字核对完整 SHA-256 指纹，再在末尾竖线后填写 32 位一次性码。访客网络、设备隔离和防火墙可能阻断发现。发现失败可粘贴完整配对串。
3. 点「确认配对」。应用仅接受指纹与配对串匹配且在有效期内的 HTTPS 叶证书，不跟随重定向。确认后另行勾选有权限的项目，点「立即同步勾选项」执行一次。默认关闭自动同步。主动开启后，每次回到前台和每轮完成约 5 分钟后同步。离开前台停止发起新批次，已在途请求可能完成。无常驻服务。
4. 每轮回看七天以补收迟到数据。事件内容摘要用于增量去重，已确认摘要在后续收集时清理超过八天的条目。手机按类别存储待发批次，每批最多 200 条、请求体不超过 1 MiB。令牌和正文用 Android Keystore 中的 AES 密钥以 GCM 加密。地址、指纹、类别、时间和摘要等索引元数据保存在应用私有区，未另行加密。
5. 确认收到完整计数后移除相应批次。中断后从未确认批次重试，电脑按事件编号去重。取消勾选或撤销权限会暂停该类发送，积压仍保留，重新授权并勾选后可续传。没有事件要上传时也会向电脑查询配对状态，检查令牌是否已撤销。断网后可立即重试或等待下一轮自动同步。待发数据没有自动过期清理，长期离线请关注手机剩余空间。
6. 电脑返回 401 时清空本机配对及队列。400 或 409 会保留待发批次，核对时间、原始记录及电脑设备绑定后再试。电脑地址或证书变化时，解除配对并重新核对新配对串。解除会清空本机待发数据，七天窗口外的数据可能无法再次读取。电脑不可达时还需在电脑端撤销设备。解除不会删除电脑已经导入的记录。

## 范围和限制

- 每次查询过去 7 天，时间按导出时的系统时区写入并截到秒。健康记录按每页 500 条读取。步数为区间原始值，热量仅为活动热量，睡眠和运动是整个会话的分钟数，包含期间清醒或暂停部分。心率和血氧为采样点。来源包名在 data.origin。多个设备或来源可能重复记录同一活动，不宜直接相加。
- 应用记录仅配对同一包名和 Activity 类名的 RESUMED 与 PAUSED 事件。同包重叠活动合并，跨应用分屏可重叠。不会估算缺失端点。熄屏、重启、窗口边界和同秒起止可能造成漏记。同类多实例无法区分。系统通常只保留几天事件，建议每天导出。记录表示前台状态，无法判断用户注意力。
- 设备代号为安装时生成的随机值，清除应用数据或重装后会改变。健康 ID 来自 Health Connect，心率另加样本序号。手机 ID 来自包名和起止毫秒。

原生接口参考 [Health Connect 读取](https://developer.android.com/reference/android/health/connect/HealthConnectManager)、[授权配置](https://developer.android.com/health-and-fitness/guides/health-connect/develop/get-started)、[使用事件](https://developer.android.com/reference/android/app/usage/UsageEvents.Event)。

纯 Java 测试可在本目录执行

```
javac --release 17 -d build src/main/java/local/lifetrace/Sessions.java checks/SessionCheck.java
java -cp build local.lifetrace.SessionCheck
javac --release 17 -d build src/main/java/local/lifetrace/Transport.java src/main/java/local/lifetrace/MediaUpload.java checks/SyncProbe.java
java -cp build local.lifetrace.SyncProbe --check
```

仅在隔离的合成测试环境中启动接收端并使用临时空库。运行 `java -cp build local.lifetrace.SyncProbe`，从标准输入提供一行测试配对串。该探针复用手机 HTTPS 传输层，检查错误指纹拒绝、合成手机和步数事件首次新增两条、重复两条、解除后 401。会在测试库中留下两条合成事件。添加 --media 和合成 WAV 路径可验证传输中断、重开和去重，需要接收端允许媒体，详见 test_sync.py。`--discover` 可单独测试局域网发现。请勿将一次性码保存到脚本、提交历史或日志。

真机验收仍需在 Android 14 以上的隔离测试设备上进行。记录系统版本并仅授权合成步数与测试应用使用记录，先只勾步数，确认电脑未收到应用记录。断开接收端，添加新样本后同步，重启应用确认待发数量保留。取消勾选后恢复网络，确认该类保持待发。重新勾选后检查续传和去重，分别测试后台暂停、撤销权限、解除配对及手动 JSONL 导出。JVM 网络测试不覆盖系统授权、Keystore、SQLite 队列或实际 Wi-Fi 路由。

另一种构建方式为 build-local.ps1。将 Google 官方 Android 34 public/android.jar、Google Maven aapt2-8.7.3-12006047-windows.jar、r8-8.7.18.jar、apksig-8.7.3.jar 放在 build 下，分别命名为 android.jar、aapt2.jar、r8.jar 和 apksig.jar。在仓库根目录准备 dist 目录。命令加 -Watch 可编译独立手表原型。从 1.3.1 起，build-local.ps1 在 .local-signing 内为两个包分别复用本机签名，口令使用当前 Windows 账户的 DPAPI 保护。请保管整个目录，勿上传。换电脑或丢失密钥后不能覆盖更新。旧版临时签名不兼容，请先导出录音和待发数据。
