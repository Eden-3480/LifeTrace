# 本地只读 MCP（2.3）

窄窗口或系统大字体下授权表单可滚动，确认、生成授权、撤销授权及状态固定可见；不需要放大窗口。

桌面设置中的「本地只读 MCP」默认关闭。日期必须是 YYYY-MM-DD，最多 90 天，至少勾选一个来源；录音、健康、账单分别显式选择。勾选确认范围与信任客户端，再点击生成一次性管道名及令牌，只把它提供给自己信任的本机 MCP 客户端。不要把令牌提交、记录或分享。切换日期或勾选项、锁屏、撤销、客户端断开、退出会断开并清除授权，解锁不会自动恢复。客户端已经收到的内容无法撤回。MCP host 可能将工具结果转交它配置的模型，是否信任 host 由用户决定。

使用 Windows 本地命名管道，当前登录 SID ACL、拒绝远端客户端、首实例、随机管道名和随机会话令牌。没有 HTTP/TCP 监听。桌面持有唯一 Vault 和数据库所属线程，桥只读写 IPC，不打开数据库、个人目录、归档或文件路径。默认不授予同账户所有程序；同账户恶意软件仍超出本机制防御边界。访问权限仅存在于桌面进程内，光标和引用不持久化。

协议：MCP 2025-11-25，stdio UTF-8 JSON-RPC 2.0；默认向客户端公布三个只读工具。源码：`python mcp_bridge.py <管道名>`；打包：`LifeTrace-MCP.exe <管道名>`。环境变量 `LIFETRACE_MCP_TOKEN` 填入界面显示的会话令牌。依赖：Python 3.12、pywin32 311；标准 MCP 客户端演示使用官方 mcp 2.4.1（legacy 模式）。只验证本机官方客户端，无 ChatGPT 直连、远程部署或外部模型联调。协议参考：https://modelcontextprotocol.io/specification/2025-11-25/basic/transports 。

| 工具 | 输入 |
|---|---|
| search_memory | first, last, sources, query, limit（1–20）, cursor（可选） |
| get_timeline | first, last, sources, limit, cursor（可选） |
| get_source | ref（查询返回的不透明引用） |

示例：`{"first":"2026-12-31","last":"2027-01-01","sources":["local","phone","notes"],"limit":10}`。查询返回 records（source、start、end、title、excerpt、clipped、ref）、count、next_cursor；时间线还返回 totals、days。电脑、手机、录音分别按区间并集计时，合并前台用时仅电脑与手机，重叠等于两端并集时长之和减合并时长。日期按桌面本地时区、半开区间裁剪；跨查询范围的记录不返回文本。搜索仅对授权记录可见摘要做不区分大小写的字面查找，不调用模型。原件最多 400 字，超长标记截断。摘要与原件不会返回文件路径或完整 ID。每次查询、分页和取原件复查授权与数据版本，不支持路径、SQL、写入。分页游标单次使用，范围/过滤/数据变化则失效；引用被修改、删除、到期或会话取消即失效。错误为固定代码（OUT_OF_SCOPE、STALE_SOURCE、REFERENCE_EXPIRED、CURSOR_EXPIRED、ACCESS_REVOKED 等）。

合成测试：`python -m unittest test_mcp_memory -v`；可启动带隔离数据的测试桌面后，在相同工作目录设置环境变量，`python mcp_client_demo.py <管道名> 2026-12-31 2027-01-01`，演示工具发现、时间线回查。演示只向可信客户端 stdout 输出其授权结果，不应记录私人数据。Windows 真实设备锁屏/不同用户、现场客户端连接、未授权模型均未验证；测试用模拟锁状态、临时库和实际 Windows pipe。


## v2.2：另行授权一个项目回顾（可选）

按 [项目回顾指南](project_review_guide.md) 设置固定项目、日期、来源、任务历史与片段文字，启动新的一次性客户端连接。默认工具集不变；仅本次项目授权公布 `get_project_review`（first、last、sources，limit 1–20、cursor 可选）。不传项目标识。`get_source` 可重验返回的不透明引用，不获取媒体文件。历史与片段文字默认关闭、分别许可。撤权、改授权或项目、锁屏或断连接须重新查询。


## v2.3：独立授权完整双周对比（可选）

在固定项目授权之上另勾「另行授权完整双周对比」，日期恰为周一至下周周日。只此时公布 `get_project_comparison`：使用 `first,last,sources,limit,cursor`，必须覆盖所授权两周的完整日期，不能从相邻日补取。结果另外包含 `weeks`（两周日期、证据/历史状态、合计、任务/决定计数），未知为 `null`（周、总量、日分别提供 `metric_status` 或 `day_metric_status`：`not_granted` 未授权、`no_evidence` 无证据、`verified` 有据）。仅电脑或手机一端授权时，该端可报告有据数值；完整前台并集和重叠保持未知。`get_source` 重建对比并核验完整结果版本；关系重新确认、原件修改、撤权、锁屏、项目切换或断连后旧比较引用/分页均不可再用。只读、无文件内容或永久键、无模型调用。原项目回顾与默认三工具保持兼容。详见项目回顾指南。
