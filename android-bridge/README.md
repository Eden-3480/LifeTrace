# LifeTrace 手机导出器

需要 Android 14 或更新系统，且系统已提供 Health Connect。该工程使用 Android 原生 API，发行包提供调试 APK。源码不附 Gradle Wrapper 或 Android SDK。构建可用 JDK 17、Gradle 8.9、Android SDK Platform 34 和 Build Tools 34。在本目录运行 `gradle assembleDebug`，调试安装包输出到 `build/outputs/apk/debug/`。本次使用官方平台接口、AAPT2、D8 和 apksig 直接构建和校验 APK，未使用 Gradle 构建或真机验证。

1. 在 OPPO 健康里允许向 Health Connect 写入所需类别。在 Health Connect 的数据浏览界面检查是否已有对应日期和来源的记录。手机上的连接开关不能证明每种数据都已写入。导出器读取所有已获准的来源。
2. 安装并打开 LifeTrace 导出，选择愿意共享的健康权限。需要手机记录时，在使用情况访问权限里单独允许本应用。两类可独立使用。系统设置中可随时撤销。
3. 点“导出全部已授权项目”，在系统文件选择器选择本机下载目录，保持前台直到显示条数。选择云盘可能使文件经该服务上传。中断或失败时请删除残留文件。
4. 用 USB 文件传输把 JSONL 复制到 Windows，再在 LifeTrace 中导入。导出文件为明文，包含应用包名和健康记录，用完请妥善清理。应用无联网权限，不在后台自动同步。

## 范围和限制

- 每次查询过去 7 天，时间按导出时的系统时区写入并截到秒。健康记录按每页 500 条读取。步数为区间原始值，热量仅为活动热量，睡眠和运动是整个会话的分钟数，包含期间清醒或暂停部分。心率和血氧为采样点。来源包名在 data.origin。多个设备或来源可能重复记录同一活动，不宜直接相加。
- 应用记录仅配对同一包名和 Activity 类名的 RESUMED 与 PAUSED 事件。同包重叠活动合并，跨应用分屏可重叠。不会估算缺失端点。熄屏、重启、窗口边界和同秒起止可能造成漏记。同类多实例无法区分。系统通常只保留几天事件，建议每天导出。记录表示前台状态，无法判断用户注意力。
- 设备代号为安装时生成的随机值，清除应用数据或重装后会改变。健康 ID 来自 Health Connect，心率另加样本序号。手机 ID 来自包名和起止毫秒。

原生接口参考 [Health Connect 读取](https://developer.android.com/reference/android/health/connect/HealthConnectManager)、[授权配置](https://developer.android.com/health-and-fitness/guides/health-connect/develop/get-started)、[使用事件](https://developer.android.com/reference/android/app/usage/UsageEvents.Event)。

纯 Java 测试可在本目录执行

```
javac --release 17 -d build src/main/java/local/lifetrace/Sessions.java checks/SessionCheck.java
java -cp build local.lifetrace.SessionCheck
```

另一种构建方式为 build-local.ps1。将 Google 官方 Android 34 public/android.jar、Google Maven aapt2-8.7.3-12006047-windows.jar、r8-8.7.18.jar、apksig-8.7.3.jar 放在 build 下，分别命名为 android.jar、aapt2.jar、r8.jar 和 apksig.jar。在仓库根目录准备 dist 目录。命令加 -Watch 可编译独立手表原型。每次生成临时测试签名，不适合发布更新。
