# LifeTrace 1.2 局域网 API

Windows 在用户启动同步后提供 `https://<IPv4>:<port>/api/v1`，默认 TCP 47831，限私有 IPv4 或回环地址。锁屏、睡眠或退出时停止服务。客户端用 UTF-8 JSON，POST 设置 `Content-Type: application/json` 和准确的 `Content-Length`，不使用分块传输。下表的路径均相对于这个地址。

## 发现与配对

1. 可选发现。向 UDP 广播地址 `255.255.255.255:47832` 发送 ASCII 文本 `LIFETRACE_DISCOVER_12`，回复为 `LT12|ip|port|fingerprint`。广播回复不含配对码，也不能单独证明设备身份。
2. 在 Windows 端生成配对串 `LT12|ip|port|fingerprint|code`。其中 `fingerprint` 为服务端叶证书 DER 字节的 SHA-256，表示为 64 位小写十六进制。一次性随机码 `code` 有效期 5 分钟。请勿分享含配对串的截图。
3. 客户端用从 Windows 端取得的指纹核对 HTTPS 证书及有效期，核对通过后才提交配对请求。地址变化时也要核对证书，不跟随重定向。
4. `POST /devices/pair` 发送 `{"code":"<一次性码>","device":"android-demo","name":"测试手机"}`。设备 ID 匹配 `[a-zA-Z0-9_-]{1,64}`，名称为 1–64 个字符。成功响应包含 `{"token":"<设备令牌>","device":"android-demo"}`。令牌只存于客户端受保护的位置，禁止放入 URL 或日志。

## 认证请求

除配对外，每次请求增加 `Authorization: Bearer <设备令牌>`。上传外层与每条事件的 `device` 都要等于配对设备 ID。

| 方法与路径 | 请求或返回内容 |
| --- | --- |
| POST `/sync/events` | 可混合 `phone`、`health`、`audio`。账单仅走文件导入 |
| POST `/sync/usage` | 同一批次结构，限 `phone` |
| POST `/sync/health` | 同一批次结构，限 `health` |
| POST `/sync/audio` | 同一批次结构，限 `audio` 元数据，`path` 必须为空字符串，不接受音频文件 |
| GET `/sync/status` | 返回 `device`、`name`、`last` 和累计 `inserted`、`duplicates`、`expired`。上次同步时间 `last` 为 UTC ISO 8601 字符串，未同步时为空字符串 |
| GET `/timeline` | 返回 `{"events":[...]}`，按开始时间倒序，最多 50 条、1 MiB，只读本次配对写入的记录。重新使用相同设备 ID 不授予旧配对的读取权 |
| POST `/devices/unpair` | 发送 `{}` 撤销当前配对，返回 `{"ok":true}`。保留已导入的记录，旧令牌后续请求返回 401 |

## 上传与重试

每批 1–200 条，请求正文总计不超过 1 MiB（1,048,576 字节）。下例为 `POST /sync/usage` 的合成请求。联调时将时间换为本机保留期内的已结束时间。

```json
{
  "device": "android-demo",
  "events": [
    {
      "v": 1,
      "kind": "phone",
      "source": "android_usage",
      "device": "android-demo",
      "id": "session-001",
      "start": "2026-12-19T09:00:00+08:00",
      "end": "2026-12-19T09:05:00+08:00",
      "data": {"app": "org.example.reader"}
    }
  ]
}
```

事件字段参见 [中心 v1 交换规范](数据中心接入与联调.md#交换规范-v1)。网络上传额外约束设备 ID。文件样本中的中文设备名需要替换为配对 ID。Windows 活动 v1 另走「检索与复盘」文件导入。

首批成功示例为 `{"ok":true,"inserted":1,"duplicates":0,"expired":0}`。响应中的三个计数分别表示新增、重复和早于保留期的记录。保留期按事件归档日期判断，睡眠用结束日。客户端收到成功响应后再推进增量进度。

| 结果 | 客户端处理 |
| --- | --- |
| 请求中断或未收到确认 | 用相同事件 ID 和内容重发。已入库的相同记录会跳过 |
| 400 | 核对字段、设备、时间、条数和批次内同键内容，修正后再发 |
| 401 | 检查配对码或令牌是否失效、已撤销，必要时重新配对 |
| 404 | 核对接口路径与请求方法 |
| 409 | 上传遇到同键不同内容时整批取消，核对来源和原记录。配对时则检查设备 ID 是否已绑定或是否已达 32 台上限 |
| 413 / 415 | 请求过大时拆小批次，媒体类型错误时改用 JSON |
| 503 | 服务忙或存储错误。检查桌面状态与磁盘，稍后重试 |
