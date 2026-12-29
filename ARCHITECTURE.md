# LifeTrace 2.3.0 架构

2.3 按原配对核对录音收件和持久来源关联；波形与选段均使用不改写原件的毫秒轴。校对进度不等于正文授权；片段项目确认以完整身份和版本作核验。两周对比在桌面与授权后的只读 MCP 共用；旧工具默认清单不变。历史备份点与已有增量镜像隔离，单点独立回读及临时库演练，当前库恢复另需确认、核对冲突及保留期。

新增 `audio_review.py` / `audio_review_page.py` 管理安全进度和内存波形；`project_relations.py` 以来源/片段精确版本核验显式关系，`project_review.compare` 对14天完整授权窗口生成两周比较，权限不足和缺依据均保留未知；`backup_points.py` / `backup_points_page.py` 管理单点加密文件和只读演练。关系归档与旧 Memory-v1 区分，依赖经核对的项目、原件和片段；安全进度不归档，无凭据或本次授权。

2.2 设备自检是可选认证请求，与 v1 同步写入、接收确认分别记录。录音片段以已接收原件 ID、规范版本和原件毫秒轴核验，不能按标题或字数推断。统一片段回查检查当前授权、时间区间和引用版本；原声单独允许。项目回顾在桌面与本地 MCP 共用确定性查询；MCP 项目及历史授权显式开启，仍不写库、不监听公网。记忆扩展归档复用口令认证与原子迁移流程，普通归档依旧默认，不导出配对、授权、会话或密钥。


2.1 新入口均按显式来源/日期、完整原件标识及版本核验：事件建议和报告在本地生成，模型只处理明确预览确认的片段；实体候选与身份确认分离。MCP 控制台进程是 stdio 桥，不另开 Vault 或写入数据库，桌面对本机连接和每次请求执行授权核验，锁屏/撤权/退出即断开。详见各功能指南。

release.properties 提供桌面、安装器、Gradle 和本地 Android 构建版本。release_info.py 校验属性，生成 Windows 资源，并拒绝不匹配的发布标签。桌面程序打包时内嵌属性文件。

安装器只操作程序和校验标记，先暂存再替换。个人库升级由 vault.Vault 首次打开时独立处理。手机 SyncPolicy 决定本次读取完成后能否发送，手机和手表共用 Transport 核验响应完整性。三端构建和复测入口见 [交付与验收清单](RELEASE_CHECKLIST.md)。

cross_review.py 按时区和原始主键关联记录，按页查询参照。cross_review_page.py 在界面线程复核出处并使用 audio_evidence.PlaybackBar，review_stats.py 仅合并勾选范围的区间，review_timeline.py 输出可回查的时间图。保存沿用现有笔记路径和保留策略，原始库不新增表。

capture_health.py 读取本地前台时间段与会话状态，计算当日覆盖和七日趋势。运行标记只用于检测异常中断。migration.py 为关联归档构建恢复计划，写入前复核快照、期限与剩余空间。移动端 Transport 对可重复发送的操作限制重试次数。Windows 通过 SyncCore 区分配对设备与异常类别。

手机与手表通过共享的 AudioPanel、MediaUpload 和 Transport 发送单段录音。Windows 端在 SyncCore 鉴权后调用 media_sync.Media，接收加密分片、校验摘要与时长，并将加密原件关联到中心事件。只在主动允许时接收。录音与手机使用记录的增量队列分开。

recording_review.Review 通过本地进程的标准输入传递解密后的音频。可选 Whisper tiny 校验成功后识别，用户校对并确认才写入笔记。同时段查询独立展示，转到 AI 助理不会触发联网。

Windows 桌面应用管理个人数据。手机仅在用户授权、启用接收和完成配对后，向选定电脑提交数据。离线使用时，采集、文件导入、查询与归档均可独立运行。

首页由 home_page.py 汇总现有数据，示例模式共享数据中心的内存库。memory_digest.py 本地汇总，memory_page.py 管理转写子进程和会话草稿。只有保存后的笔记进入归档。手机 SyncService 限时运行，SyncSource 与前台共享读取与排队逻辑，SyncPolicy 限制后台范围。录音始终由前台主动发送。

recap.py 在 SQLite 所属线程按日期查询两期原始记录，计算覆盖天数与分项汇总。每日和阶段笔记前缀用于排除已有总结。仅手动保存时写 notes。长期回顾的合成示例使用单独的内存 Store，禁止提交模型或保存。设备联调复用鉴权后的状态查询，Windows 仅从接收状态与配对计数构造诊断文字。

knowledge.py 从明确选择的来源按日期读取记录，用主键和内容摘要绑定引用。默认文字检索不建索引。用户在 index_dialog.py 确认后，semantic_index.py 将本机向量存入原有加密库。entities.py 只持久化手工确认的标签。两类数据通过 SQLite 触发器随源记录清理。knowledge_page.py 在界面线程验证引用与生成预览，模型线程只接收确认过的请求与瞬时认证信息。向量排序和问答分开预览。模型的编号只映射到本轮提交的片段，逐行核对引文、数字及部分否定词。audio_evidence.py 在用户确认后将核验过的原件交给本机解码进程，退出或锁定时停止试听。旧请求返回时若检索条件失效或依据已删除，界面丢弃结果。

## Windows 1.6.1 采集与运行

Windows 前台采样仍由 `windows.current` 和 `activity.Tracker` 完成。Tracker 在计时前应用全部、排除或允许规则。同一会话不可用、锁屏或睡眠时结束采样连续性。重新进入可采集会话后按用户选择恢复。应用名称和图标可从本机程序文件临时补充，活动事件保留原文件名。

Qt 托盘在用户选择关闭到托盘时保留窗口进程。登录启动只在用户修改并保存设置后更新当前账户的独立 Run 项。首次手动开始后才允许以后启动时自动开始。

## 数据流

```mermaid
flowchart LR
    Win[Windows 前台] --> Tracker[Tracker] --> Store[(内存 SQLite)]
    File[文件与本地录音] --> Adapter[导入适配器] --> Hub[中心 v1 校验与写入]
    Android[Android 授权数据] --> Queue[手机待发队列] -->|HTTPS| Sync[同步服务]
    Sync --> Hub --> Store
    Store --> Views[时间线、趋势和质量检查]
    Store --> Vault[DPAPI 本机快照]
    Store --> Backup[口令归档]
    Backup -->|合并恢复| Store
```

| 入口 | 实现与职责 |
| --- | --- |
| 桌面与采集 | `main.py` 管理 PySide6 界面、计时器与生命周期，`windows.py` 查询会话和前台程序，`activity.Tracker` 按允许列表合并片段 |
| 文字与复盘 | `capture_page.py`、`ocr.py` 处理窗口识别，`workspace.py`、`memory.py` 负责笔记、Windows v1 交换和本地统计。模型请求由 `assistant_page.py` 单独预览和确认 |
| 数据中心 | `hub_adapters.py`、`hub_audio.py` 处理表格、健康 XML、音频及转写。文件和网络共用 `hub.py` 的校验、分批去重与事务写入。Windows v1 通过 `memory.py` 单独导入 |
| 分析 | `hub_page.py` 展示统一时间线，`quality.py` 按来源检查覆盖、时间超前和疑似重复。质量检查只读，趋势按指标汇总，健康来源分开统计 |
| 存储 | `vault.py` 负责当前账户保护的本机快照。`archive_page.py` 将选定表的行快照交给工作线程，默认归档排除音频，带录音版由 `audio_archive.py` 处理。两者排除配对凭据 |

## 同步过程

1. Windows 端在 `sync_page.py` 中管理接收开关、配对二维码和撤销操作。UDP 发现只提供地址和证书指纹。手机使用 Windows 显示的指纹校验证书，再用一次性码换取设备令牌。
2. 手机端 `android-bridge` 的 `SyncPanel` 在前台按勾选项检查权限。开启自动模式后，回到前台及约每 5 分钟触发同步。离开前台停止调度，已发出的请求可能仍会完成。`SyncStore` 跳过已知内容并保存待发批次，`Transport` 执行 HTTPS 请求。
3. Windows 的 `sync_server.Listener` 在网络线程读取请求，按容量限制排队。数据库所属线程通过 `pump()` 调用 `SyncCore`，验证令牌、设备、事件类型和保留期。网络线程不直接访问 SQLite。
4. 服务端将新增事件与配对归属写入同一事务。手机核对成功响应及数量后移除待发批次。断线后用原事件重发，同键相同内容只记一次，同键内容冲突取消整批。
5. 撤销配对会收回读取权，已导入事件继续由 Windows 管理。停止接收会关闭监听和取消当前配对码，保留已配对设备。

## 接口边界

- [局域网 API](API.md) 接收手机、健康和录音元数据。账单保留文件导入。`watch-recorder` 独立前台录音，可直接向电脑上传或导出文件。
- [数据库](DATABASE.md) 说明事件键、归属和清理逻辑。统计提示的疑似重复可能来自不同设备或不同来源，由用户核对。
- [协作指南](AGENTS.md) 包含测试与打包步骤。[路线图](ROADMAP.md) 单列计划中的音频文件传输。
