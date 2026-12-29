# LifeTrace 2.1.0 数据库

2.1 保留旧库结构、基本归档和设备协议。报告引用索引与新实体确认/拒绝为首次明确操作时增量创建的本机派生表，不迁移普通归档，不复用旧同名聚合为新版稳定身份；原件精确版本与授权均在回查时核验。MCP 授权、会话引用和游标在内存内维护，不能取得可写 Vault 或执行任意 SQL，不写库。详见 [证据报告](evidence_report_guide.md) 及 [关系趋势](entity_trends_guide.md)。

2.0 首次升级会在旧库旁保存并回验 activity.pre-2.0.ltdata，再写入含 vault_upgraded_2_0 标记的活动库。activity.recovery-policy.ltdata 由当前 Windows 账户保护，关联备份摘要，按来源保留升级以来最严格的已保存期限。备份与策略不随普通清理删除，可能含旧数据，请妥善管理。新建空库无旧版本升级快照。

若启动发现活动库损坏，须核验备份与期限记录、提示用户并获确认。恢复过程保留原文件副本，对各来源应用不超过 30 天的更严格期限，清除旧配对和收据，关闭自动采集。详见 [升级与迁移](migration_guide.md)。

打开历史加密库时，Vault 比较初始化前后的 SQLite schema_version 和写入计数。即使只补建表或触发器，也会将新快照加密并原子替换。替换失败会关闭内存连接、保留原文件并向上报告错误，排除故障后重新打开即可重试。无变化时不重复写入。归档格式和保留期规则不变。

运行标记 settings.capture_open 只保存布尔值，记录开始前置真并刷盘，正常停止清除。异常退出重启后暂停自动记录。本次会话的状态原因仅保留在内存。

可选的关联归档使用独立文件，在加密快照中增加 reviewed_links 行，按来源、设备、编号、类型及原称匹配，携带统一名和原文版本摘要。恢复时先过滤过期原文，再匹配原文版本。索引、本机设置和配对不迁移。参阅[迁移指南](migration_guide.md)。

全局 days 为 0 表示永久。来源 retention 缺省或为 0 代表跟随全局，正数在全局永久时独立生效，全局有限时取较短者。

## v2.0 Beta · 本地开发兼容说明

- 已存事件与回顾的本机引用表分别是 event_note_sources、review_note_sources，列为 note_id（主键）、note_revision、payload。它们只保存精确笔记版本、来源类别/完整主键、版本摘要与时间快照，不复制原件正文、转写或路径。删除对应 notes 记录或到期清理触发索引删除；查询不复活旧来源。
- 在原先普通、Media、Links、Media-Links 四种归档组合上新增显式勾选「包含已存事件与回顾的来源引用」。文件名在 .lta 前追加 -Evidence-v1，归档头使用专用 evidence-refs-v1 认证格式域；旧文件名、旧格式不变。证据索引仅随独立格式携带且只针对精确版本的已存笔记。版本2 payload 的 blocked 标记保存不可核验引用；导出缺失、原件编辑、目标机保留期筛除、身份冲突的依据不能因目标已有同名或同编号记录而解除。前台活动仅增长结束时间仍可核对原时间快照。见[迁移指南](migration_guide.md)。
- 本机确认的待办/决定以 notes 中的派生「用户确认」快照作为创建日期保留期锚。首次明确确认保存才创建 memory_task_items(note_id 主键, kind, state, revision, note_revision, payload) 与 memory_task_history(note_id, seq, stamp, action, state, payload)，历史主键为 note_id,seq。记录用户确认状态、内容、历史版本和原件键/版本/结束时间；引用索引不复制原件文本。memory_task_cleanup 在删除 notes 后清理两表，旧库无需预建。普通及证据归档仅携带用户已确认的笔记快照，**待办/决定本机索引与状态历史均不迁移**；恢复无本机索引时只读已存正文，不假装可编辑任务。见[待办与决策](memory_tasks_guide.md)。
- 用户主动开始采集先准备 started_once/capture_open 标记，持久保存成功后才采样；已知写盘异常恢复原标记行并停止、必要时保守标记异常中断。暂停或锁屏失败不得伪造活动、继续删除／恢复等后续操作。gap 原因只保留内存；时钟回退清旧状态，缺采样处保持未知。外观 night_theme 属本机偏好，不更改系统设置、不随归档迁移。

## 1.7 本机派生数据

- `semantic_vectors(kind,source_id,device,day,revision,pos,vector)` 按来源、原始标识、设备及段起点唯一。首次预览建表，确认后保存归一化的单精度向量。正文按需从原记录读取。模型维度变化需清空后重建。
- `entity_links(source,device,uid,revision,kind,alias,name)` 按来源、设备、原始标识、标签类型和原称唯一。首次确认时建表。只保留当前关联。
- 两表在本机加密库内，原记录变更或移除时清除对应行。旧库无需离线迁移。设置项 `retention` 按来源覆盖保留天数，以全局天数为上限。普通归档不含以上两表和本机设置，1.8 可通过独立关联归档携带确认关系。建议升级后使用同版或更新版本写入。
- 查询词、追问上下文、模型回答及预览不写入这两张表。

## 1.6 兼容说明

1.6 记忆问答只读现有表。笔记与本机活动使用 id，导入活动使用 device 与 id，中心记录使用 uid。引用和关联在内存中临时计算，只核对当前可查原文，不保留向量、模型密钥、问题或对话历史。无需迁移数据库或调整归档。

1.5 未改表。保存的回顾使用 notes，日期为截止日，保留期、删除与归档按该日期执行。不会因单独删除原事件而级联删除跨日总结。未保存的示例、检索片段和联调报告不入库。

## 录音原件与关联

`media_links(uid TEXT PRIMARY KEY,digest TEXT NOT NULL,ext TEXT NOT NULL)` 关联中心事件与本地加密文件。事件 source 为 watch_audio，id 为文件 SHA-256，设备为当前配对设备。网络事件 path 为空。接收同一设备、同内容时优先保留既有元数据和转写。仅新增事件写入 sync_receipts。不同设备可以引用同一加密文件。

文件在 activity.ltdata 同级的 recordings 目录下，分片名由配对的随机 owner、摘要和块序号组成，后缀 .ltpart。分片独立 DPAPI 保护，重新 open 根据连续序号恢复进度。开启接收录音时清理超过 24 小时的分片。最终以摘要为名，用 DPAPI 加密并原子写入 .ltclip，再在数据库事务内写入关联。文件写入与 SQLite 快照分开，失败后可重发或清理未关联文件。

删除 hub_events 时 media_cleanup 触发器清除对应关联，不移除文件。只有完全失去引用的文件才能通过清理操作删除。默认归档排除 media_links 及全部媒体文件。1.4 可选的 LifeTrace-Media.lta 另存有效关联及按摘要去重的录音内容。恢复时校验内容，使用目标账户重新加密。外部路径、孤立原件、待续传分片和配对信息不打包。本机表结构保持兼容。复盘文字经确认后以独立 notes 行保存，沿用笔记保留期及归档规则，设备时间线不返回笔记。

## Windows 1.6.1 设置兼容

前台事件和归档表结构未变。原有允许列表仍按允许模式读取，范围、排除项与运行选项作为新增设置键保存。保留天数为 0 表示永久保留，本机清理和接收范围使用同一设置。旧版正式库和两个独立试用库各自使用自己的目录。

## 本地存储

程序用 `%LOCALAPPDATA%\LifeTrace\activity.ltdata` 保存 Windows 当前用户 DPAPI 保护的 SQLite 快照。运行时 `vault.Vault` 在内存中打开数据库，检查完整性并初始化表。每约 10 秒检查变更，正常退出前也会保存。保存先写同目录临时文件，再原子替换。断电可能丢失尚未写盘的变更。

若新库不存在且发现旧版 `activity.sqlite3`，以只读方式复制旧库，保留原文件。新库损坏时先保留现场，不直接覆盖。跨账户迁移使用独立口令归档。

## 表与约束

| 表 | 主键 | 其他字段与用途 |
| --- | --- | --- |
| `settings` | `k` | `v` 为 JSON 文本，存本机标识、允许列表、空闲阈值、保留天数与服务端配对认证状态 |
| `activity_intervals` | `id` | 本机前台记录，`day, app, start, end, offset`，要求 `end > start` |
| `tags` | `id` | 本机活动的 `category, project`。删除活动后由 `clean_tags` 触发器清理 |
| `notes` | `id` | `day, stamp, title, body`，日期与时间为本地文本 |
| `archive` | `device, id` | 其他电脑导入的 Windows v1 活动，`day, app, start, end, offset` |
| `hub_events` | `uid` | 中心事件，`day, kind, start, end, payload`，`payload` 为完整中心 v1 JSON |
| `sync_receipts` | `uid` | `owner` 为本次配对的随机标识，记录新写入事件的读取归属。删除中心事件后由 `sync_cleanup` 触发器清理对应行 |

- `start/end` 采用 Unix 秒，区间左闭右开，`offset` 为相对 UTC 的分钟数。`day` 为 `YYYY-MM-DD`，按事件原本当地日期归档。睡眠归到醒来日，其余取开始日。本机前台片段跨午夜拆分。
- 日期索引有 `by_day(day,start)`、`hub_day(day,start)`、`notes_day(day)`、`archive_day(day)`。
- `hub_events.uid` 为 `hub.dump([kind, source, device, id])` 的 UTF-8 字节做 SHA-256 后的十六进制文本。比较规范化的完整载荷，相同则跳过，不同则拒绝整批。重复上传不转移 `owner`。
- `settings.sync_tls` 保存服务证书与私钥材料，`settings.sync_devices` 保存设备信息、令牌摘要、配对归属和同步计数。一次性码仅在内存中保留。
- 设备 ID 是事件身份的一部分。读取范围另由令牌对应的配对和 `sync_receipts` 限定，按 `sync_owner(owner)` 索引查询。撤销时清除该配对的归属行。历史文件导入和恢复的记录不会因设备同名而共享给新配对。

## Android 待发队列

`SyncStore.java` 在应用私有的 `sync.db` 中维护三张表。令牌 `pair.secret` 与待发批次 `pending.body` 使用 Android Keystore 中的密钥加密。地址、类别和 `seen` 中的事件摘要用于查询。批次成功确认后删除待发内容，将对应摘要标记为已发送，后续组批时清理超过 8 天的已发送摘要。解除配对清空这三张表。

## 删除、备份与演进

默认保留今天及此前 29 天。到期清理和按日删除作用于活动、外部 Windows 记录、笔记及中心事件，关联标签和归属记录随触发器清理。外部录音、明文导出与用户另存的历史归档独立保管。

`LifeTrace.lta` 是独立的加密快照，包含活动、标签、笔记、外部 Windows 记录与中心事件。可包含音频路径和转写，不含音频原件、`settings` 或 `sync_receipts`。归档同步最新状态及删除。恢复后沿用目标电脑保留期，需要重新配对才能建立新的同步关系。

改表时核对 `activity.Store`、`memory.initialize`、`hub.init` 和 `vault.Vault` 的初始化顺序。归档按列顺序保存行，主键列数由 `archive_page.TABLES` 指定。调整列序或主键要兼容旧归档，用临时目录验证旧库升级、重复打开、清理和恢复。
