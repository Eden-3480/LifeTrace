# LifeTrace 协作指南

适用于本仓库所有目录。先读 [README](README.md) 和 [架构](ARCHITECTURE.md)。修改同步协议时同时核对 [API](API.md) 和两端实现。涉及表结构、保留期或恢复时查阅 [数据库](DATABASE.md)。

## 开工前必读

成员和 Agent 按任务认领，任何人都可以接手任何模块。每次新会话、恢复任务或切换任务都执行以下检查。仅咨询时只读，跳过认领和写入。

1. 检查 `git status -sb`、当前分支和远端。开发前运行 `git fetch origin --prune`，读最新 `origin/main` 上的本文件、[当前进度](STATUS.md)、[交接方法](HANDOFF.md)、[路线图](ROADMAP.md) 和 [变更记录](CHANGELOG.md)。本地规则有差异时先核对差异。用 `git log -10 --oneline origin/main` 和 `git log --oneline HEAD..origin/main` 看近期变更及本地落后内容。只读咨询可用 GitHub 查询代替 fetch。
2. 检查 [开放任务](https://github.com/Eden-3480/LifeTrace/issues?q=is%3Aissue+is%3Aopen)、[开放 PR](https://github.com/Eden-3480/LifeTrace/pulls?q=is%3Apr+is%3Aopen)（含草稿）、[远端分支](https://github.com/Eden-3480/LifeTrace/branches) 和相关任务最新评论。按目标、文件和接口查重，查看重叠分支相对 main 的改动。分支名本身不能证明任务仍在进行。
3. 简短报告主线版本、新变化、重叠工作和本次范围。无法读取远端时说明缺口，只做独立调查或本地准备，恢复访问后重新核对。不得将离线记录当作共享认领。

## 开发、交接与合并

- 在获授权的 GitHub 协作范围内，复用对应 Issue 或用任务模板创建。按 [认领格式](HANDOFF.md) 留言并回读，确认认领成功后再动共享代码。多个 Agent 共用账号时仍需各自写明分支。没有写权限时给出待发布的认领内容并说明阻塞。
- 从最新 origin/main 建立任务分支，建议 `agent/123-short-name`。并行任务使用独立工作树，已有工作先核实归属。禁止覆盖他人改动、强推或直接推 main。修改公共接口时先在关联任务注明兼容方案和依赖顺序。
- 阻塞、暂停、移交、范围变化时立即更新 Issue。跨会话前交代已验证项、剩余工作和可访问的提交。重新开工先核对最新认领和主线。
- 按下方要求验证。只暂存本任务的文件。推送任务分支，提交关联 Issue 的 PR，列出测试结果和缺口。需要更新进度时随 PR 修改 STATUS.md，用户可见变化同步 CHANGELOG.md。提交前再次检查主线、开放 PR 和受影响文件，解决冲突后重跑相关验证。
- 由另一位协作者审查，确认 CI 和验收结果后由获授权的维护者合并。合并后核查主线和 Issue 关闭情况，未完成内容单独交接。建分支、提交 PR 或测试通过都不能单独标为已合并。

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
