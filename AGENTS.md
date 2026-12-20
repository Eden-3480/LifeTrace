# LifeTrace 协作指南

适用于本仓库所有目录。先读 [README](README.md) 和 [架构](ARCHITECTURE.md)。修改同步协议时同时核对 [API](API.md) 和两端实现。涉及表结构、保留期或恢复时查阅 [数据库](DATABASE.md)。

## 本地验证

在 Windows x64 的 PowerShell 中，从仓库根目录执行。使用 Python 3.12 并安装 JDK 17 以运行 Java 联调测试。首次安装或依赖变化时请使用干净的依赖目录。

```powershell
python -m pip install --target .deps -r requirements.txt
$env:PYTHONPATH = "$PWD\.deps"
python -m unittest -v
.\build.ps1
$check = Start-Process -FilePath ".\dist\LifeTrace.exe" -ArgumentList "--self-test" -WindowStyle Hidden -Wait -PassThru
if ($check.ExitCode -ne 0) { throw "自检失败，退出码 $($check.ExitCode)" }
```

- 测试只用合成数据、临时目录和内存库。不要对个人库跑迁移演练或同步探针。界面测试使用 Qt 离屏模式。
- 涉及原生 Android 行为时参照 [桥接端说明](android-bridge/README.md) 编译并验证。记录 Android 版本、授权情况、测试步骤，区分 JVM 测试、打包校验和真机验证。
- [Windows CI](.github/workflows/ci.yml) 在推送、拉取请求和手动触发时执行测试、构建、自检，仅上传通过自检的 EXE。CI 不覆盖实际设备授权、OCR 语言包和局域网路由环境。

## 变更约定

1. 从目标分支切出短分支，一次解决一个问题。修复缺陷时先补能复现问题的测试。
2. 保持默认暂停采集、按需启用联网、请求模型前确认。不得在日志或调试截图中泄露事件正文、配对串、令牌、口令或密钥。
3. 保持事件标识稳定。同步改动至少检查重复提交、冲突回滚和令牌撤销。持久化改动检查旧库打开、保留期清理与归档往返。
4. 提交前检查 `git status --short` 和 `git diff --cached`。仅提交源码、文档、必要的合成样本和脱敏截图。构建产物、真实导出、录音、数据库和签名材料留在本机。
5. 拉取请求写明用途、影响、已执行的测试和未验证的场景。用户可见行为变更同步更新 [变更记录](CHANGELOG.md) 及相关说明。
