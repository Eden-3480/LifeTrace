# LifeTrace 当前进度

开工入口为 [AGENTS.md](AGENTS.md)。以下记录主线已合并的功能和验收缺口。进行中的任务以 [Issues](https://github.com/Eden-3480/LifeTrace/issues) 和 [PR](https://github.com/Eden-3480/LifeTrace/pulls) 最新记录为准。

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
