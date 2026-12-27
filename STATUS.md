# LifeTrace 当前进度

开工入口为 [AGENTS.md](AGENTS.md)。以下记录主线已合并的功能和验收缺口。进行中的任务以 [Issues](https://github.com/Eden-3480/LifeTrace/issues) 和 [PR](https://github.com/Eden-3480/LifeTrace/pulls) 最新记录为准。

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
