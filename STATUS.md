# LifeTrace 当前进度

开工入口为 [AGENTS.md](AGENTS.md)。以下记录主线已合并的功能和验收缺口。进行中的任务以 [Issues](https://github.com/Eden-3480/LifeTrace/issues) 和 [PR](https://github.com/Eden-3480/LifeTrace/pulls) 最新记录为准。

## 2.3.0 · 开发与候选验收

- [任务 #24](https://github.com/Eden-3480/LifeTrace/issues/24) 从最新 main 0b3060e5c3f764ab78dc98bc3d8f2917c1b18be3 开始，四条独立工作线与 dot/lifetrace-v2.3 集成分支。逐条收件、波形校对与项目关联、双周对比、独立历史备份点和隔离演练。保留全部 v2.2 回归，本候选等待独立验收和维护者审查；不自行合并、打标签或发布。

## 2.2.0 · 已发布 / 已合入

- [PR #23](https://github.com/Eden-3480/LifeTrace/pull/23) 已合入 main 0b3060e，与 [v2.2.0 正式发布](https://github.com/Eden-3480/LifeTrace/releases/tag/v2.2.0) 同 SHA，文件树与独立验收 4aa6227 完全一致。[主线 CI](https://github.com/Eden-3480/LifeTrace/actions/runs/52511410118)、[标签 CI](https://github.com/Eden-3480/LifeTrace/actions/runs/52513300665) 双端成功。
- 首轮三项缺陷修复后原 4/4，独立完整回归 419/419（含可选离线合成 Whisper）；Windows 正式附件与校验通过。现场真机、实际网络、安装、物理硬盘及跨账户等仍单列，不将合成测试称为实机验收。

## 2.1.0 · 已发布 / 已合入

- [PR #21](https://github.com/Eden-3480/LifeTrace/pull/21) 合入主线 fa80d1b，文件树与 [v2.1.0 发布](https://github.com/Eden-3480/LifeTrace/releases/tag/v2.1.0) 的 7488921 一致；主线 Windows/Android CI 双绿。
- Codex 独立验收原三项缺陷修复后 357/357（含可选合成 Whisper）与原复现 4/4，交付与独立重建校验通过。正式标签发布 CI 成功，GitHub Release 为 Windows 安装器、便携包和源码与校验文件，Android 调试联调包另行本地交付。
- 真实设备、实际覆盖安装、生产签名及现场边界仍需验证。详见 [2.2 候选验收清单](RELEASE_CHECKLIST.md) 与功能指南。

## 2.0.0 · 发布准备

- [#17](https://github.com/Eden-3480/LifeTrace/pull/17) 已合入 eb3b930，[主线检查](https://github.com/Eden-3480/LifeTrace/actions/runs/52222487323) 通过。正式版 [#19](https://github.com/Eden-3480/LifeTrace/pull/19) 已合入 `4f2f27f`，对应 [主线 CI](https://github.com/Eden-3480/LifeTrace/actions/runs/52452579300) 通过；实际发布另行决定。
- 升级快照与确认恢复、设备诊断、离线示例及历史来源回查、三端版本和发布草稿已集成到任务分支。年度演练使用合成记录，检索基准只核对本地证据，未调用外部模型。
- [验收清单](RELEASE_CHECKLIST.md) 将真实覆盖安装、实际移动硬盘、OPPO 手表、Health Connect、系统读屏和正式签名单列。是否已发布以 GitHub Releases 为准。

## 2.0.0-rc.1 · 候选验收

- [#11](https://github.com/Eden-3480/LifeTrace/pull/11)、[#13](https://github.com/Eden-3480/LifeTrace/pull/13)、[#15](https://github.com/Eden-3480/LifeTrace/pull/15) 已依次合入。主线 e528d6a、a633aed 和 1d85a4a 的 Windows 与 Android 检查逐次通过。RC 分支与审查状态见[任务 #16](https://github.com/Eden-3480/LifeTrace/issues/16)。
- 以模拟 v1.1、v1.2 结构验证加密库升级、写入失败重试、保留期和归档往返。安装器自检覆盖部分写入、文件锁定、更新回滚、重试和卸载。Java 本机 HTTPS 联调覆盖事件、分片和完成确认中断，核对重复入库与录音原件。
- 本地调试 APK 与上一版本机签名一致。实际覆盖安装、生产签名、Health Connect 授权、OPPO 手表真机、局域网和物理断电仍待[隔离复测](RC_CHECKLIST.md)。

## v2.0 Beta · 集成验收

- 基于 [Alpha PR #13](https://github.com/Eden-3480/LifeTrace/pull/13) 的 40e9b9a，包含 Alpha2 和 Beta 的累计改动。正式版号不变。分支、CI 和合并状态见[任务 #14](https://github.com/Eden-3480/LifeTrace/issues/14)。
- [事件与回顾证据迁移](migration_guide.md)49 项专项通过（10 新增及 39 既有）。独立 Evidence-v1 格式由用户明确勾选；验证加密库复开、录音和确认关联组合、重复恢复、无原件／过期引用冻结、冲突及写盘失败回滚、只读预览。旧归档格式不变。
- [待办与决策](memory_tasks_guide.md)46 项相关测试通过（12 新增及 34 既有）。用户逐次确认状态与历史、核查来源失效和锁屏取消；普通与证据归档都只携带任务笔记快照，不迁移任务历史及索引。增长语料优化：一次本机合成 365 天、8000 笔记、1360 万字，准确短语仍匹配 4 条，三次运行中位 3.54→3.16 秒；新增 5000 万字硬上限。
- 同步与采集相关 47 项不同专项合成用例通过：24 小时／7 日两秒采样、时钟变化、权限与弱网、严格等价时区重放、重复请求、损坏分片及关闭拒绝排队。两端 Android API 34 / Java 17 临时编译和签名校验通过，未安装、未真机验证。
- [Windows Beta UI](ui_beta_guide.md)：新增 7 项 UI/故障回归及 8 项采集健康测试共 15/15；上一轮导航、内容、首页和回顾 27/27。独立 QA 20 路由 × 明暗 × 两个尺寸 × 两种模拟 DPR，共160组通过。锁屏加密写盘故障仍停采、清理搜索／任务／归档口令，原存储文件保持，重试暂停通过。深色图表按本机主题绘制，部分固定色表格保持浅色。
- 独立 QA：4 代合成旧库 × 2 共 8 组，7 组历史普通／确认关联归档恢复通过；72 小时模拟 DPAPI 采样、弱网 TLS 与主窗口实际确认任务、来源和锁屏通过。各组测试会交叉，不相加作总体测试数。
- 接手时全量回归 283 项通过。修复锁屏确认框后，最终全量 286 项全部通过，包括可选 Whisper 和三项确认框回归，无跳过。源码和重新构建的 Windows EXE 自检均退出 0，安装器自检及便携包校验通过。
- 未签名的本地预览仅用于隔离验证。未进行正常安装或覆盖升级。锁屏时主窗口会清除并关闭待办保存与状态变更确认框，未确认的操作不会生效。
- OPPO、Health Connect、实际局域网及设备时差、个人大库、外部模型效果、真实显示设备与正常签名升级仍待验收。

## v2.0 Alpha2 · 历史验收

- Alpha2 与 Beta 一起提交，以下为 Alpha2 阶段的本地测试记录。
- [事件草稿](event_memory_guide.md)的持久来源验收 19 项通过（7 项新增），另验证加密库复开、旧库兼容、同事务保存、归档快照与保留期级联删除。原件更改／删除使旧引用失效，正常延长仍可核对保存时段。
- [长期问答](long_memory_alpha2_guide.md)的 43 项相关测试通过（9 项新增）。500 道模板合成题中，400 有依据问句的 Top5 检索及逐字引文各 400/400，100 无依据反例误命中 0，伪造引文接受 0；一次本机 p95 约 4.44ms。不是模型事实正确率或真实数据能力。程序内只读查询不监听，预算、证据及敏感来源检查有界。
- [设备管理](sync_device_guide.md)的 43 项相关测试通过，包含加密库复开、撤销、短时钟估计（不更改原事件）、TLS 回环、断点续传和丢 ACK 重试。手机／手表以 Android API 34、Java 17 及 aapt2/D8 完成本机构建与一次性签名校验，不适合覆盖原安装，也未安装或真机验证。
- [Windows 搜索与外观](search_theme_guide.md)新增 7 项自动测试和原有导航 4 项通过，独立 QA 在 900×640、1140×800 和模拟 DPR 1.0/1.25 验证两种主题；合成记录支持按主键回查、来源隔离及锁屏／切库清理。主题不改系统配置，旧绘制图表及少量表格保留浅色。
- 最终集成验收覆盖 246 项：全套运行 245 项通过、1 项可选 Whisper 测试跳过；另行单跑该 Whisper 测试 1/1 通过。Windows 源码入口与独立打包的 QA EXE 均通过 --self-test（未签名、未安装，生成物位于忽略目录）。Alpha2 远端 CI 未运行。
- 修复了窗口退出及切回浅色主题时遗留的 Qt 事件过滤器和延迟刷新，避免旧窗口拖慢后续全局样式重新应用。最小连续回归 8/8 通过、约 6.186 秒，未修改或跳过旧用例。
- 上述为模块验收，范围会交叉，不相加作为完整测试数。真实 OPPO 手表、Health Connect、设备时差、多来源真实语料、持续运行、模型效果和跨版本升级仍待实测。

## v2.0 Alpha · 集成验收

- 基于 v1.9 [PR #11](https://github.com/Eden-3480/LifeTrace/pull/11) 的提交 94af5a3。正式版本号保持不变，合并与 CI 进度见[任务 #12](https://github.com/Eden-3480/LifeTrace/issues/12)。
- 提交前完整回归 219 项全部通过，含合成 Whisper，无跳过。Windows 源码入口与重新构建的 EXE 均通过 --self-test。使用 Python 3.12、Qt 离屏及 JDK 25（编译目标 Java 17），未安装或发布。
- Windows 离屏验证左导航和旧入口、900×640 紧凑布局和 1140×800 完整布局、真实入口的临时库互斥与重启、模拟会话锁定时清理草稿。参见[左侧导航](navigation_guide.md)。
- [事件草稿](event_memory_guide.md)可用合成示例验证本地生成、逐条核验及独立笔记的保存边界；[跨设备回顾](review_sources_guide.md)可验证密集记录、实时延长、来源删除与归档副本限制。本轮验证只用临时库或合成数据。
- 跨设备回顾离屏验证 39 项通过（12 项新增、27 项回归）。1001 条合成匹配全部纳入统计，浏览上限 960 条、每页 120 条；同一活动延长 2 秒保留快照，缩短或分类变更拒绝用旧快照保存。另验证旧加密库打开、复开、失败回滚、保留期和归档正文往返。归档不迁移本地引用索引。
- 百万条合成前台记录的隔离内存库中，单日纳入 2740 条，生成 43 组；本机一次生成约 47 毫秒、重核约 45 毫秒。同密度七日超过 4000 条依据上限时明确要求缩小范围，不输出残缺统计。不能据此推断真实多来源库性能。
- [手机和手表](android-bridge/README.md)以 Android API 34、Java 17 在 Windows 完成本机构建和一次性测试签名校验。24 项相关自动测试包含 JVM／回环的合成录音断点续传、确认丢失后重试、去重、源变更和撤销。测试包不用于覆盖现有安装；真实 Android 文件授权、页面与进程恢复、OPPO 手表和实际 Wi-Fi 尚未验证。
- 本机预览不包含全应用暗色、自动云端整理、事件草稿持久引用或跨年度问答。真实设备、连续运行和跨版本个人库升级尚未实测。

## v1.9 · 跨设备回顾验收范围

[任务 #10](https://github.com/Eden-3480/LifeTrace/issues/10) 以 v1.8 主线 225f82a 为基线，包含 [#9](https://github.com/Eden-3480/LifeTrace/pull/9) 的 6cf2d0b。合入状态以 PR 为准。

- 合成测试覆盖同名记录直达、正文查找与翻页、区间去重、批量勾选、点图回看、原件核验、取消试听、独立保存、锁屏和删除失效。按[回顾说明](memory_guide.md#跨设备回顾)复测。
- 实际手机与手表的时钟差、记录缺失、长转写定位及音频硬件效果待实测。移动应用保持 1.8（9）。

## v1.8 · 验收范围

[任务 #6](https://github.com/Eden-3480/LifeTrace/issues/6) 的集成基线为 [40b5a8a](https://github.com/Eden-3480/LifeTrace/commit/40b5a8a4d7913fdb3d500e1fb0dafcaf63727362)。以任务及 PR 状态判断是否合入。

- 合成验证覆盖采集跨日和中断、移动端有界重试、迁移预览和失败回滚、中文检索基准。见[采集检查](capture_guide.md)、[手机联调](android-bridge/README.md)、[迁移](migration_guide.md)和[检索评估](recall_guide.md)。
- 真机验收待补充 Windows 登录、睡眠及连续运行，OPPO 手表录音、Health Connect 授权撤销及弱网续传，跨电脑恢复和移动盘意外拔出。不要使用个人库做破坏性演练。

## v1.7.1 · 集成采集与记忆管理

[集成任务 #4](https://github.com/Eden-3480/LifeTrace/issues/4) 合并 77cdf6c 与 a155c4f，覆盖普通启动、永久和按来源保留、断点续传、语义检索与归档演练。手机和手表版本保持 1.7。

[任务 #2](https://github.com/Eden-3480/LifeTrace/issues/2) 提供独立试用入口、普通启动修复、三种前台采集范围、托盘运行和保留期设置。复测步骤与限制见 [试用记录](WINDOWS-TRIAL-1.6.1.md)。审查时重点核对旧库隔离、永久保留及会话恢复。真实登录、锁屏、睡眠和全天连续性仍待验证。

## 2026-12-26 · v1.6

功能基线 [7e3364d](https://github.com/Eden-3480/LifeTrace/commit/7e3364d)。后续改动按实际合并记录核对。

- Windows 已包含时间线、数据中心、加密归档、录音复盘、跨期回顾与带来源的记忆检索。见 [变更记录](CHANGELOG.md)。
- 移动端支持配对和手动同步，后台模式与健康读取限制见 [手机说明](android-bridge/README.md)。手表录音、批量发送与续传见 [使用说明](README.md)。
- 待验收或跟进：Windows 常规启动需独立于自检验证，该版本的 Qt 锁调用问题在 1.7.1 集成中已修复。局域网连接与重试需按网络环境复测。检索需评估同义问法、中文日期和高密度数据。详见 [路线图](ROADMAP.md)。

更新规则：改变功能状态或验收结论的 PR 修改对应条目，注明版本、依据和实际验证范围。尚未合并的补丁写在关联任务中。避免写入私人数据或个人工作区路径。
