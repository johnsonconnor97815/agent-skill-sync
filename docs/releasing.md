# 用一个标签发布

先将要发布的改动合入 `main`，确认本地 `HEAD` 与 GitHub 上的 `main` 指向同一提交，且包含[发布工作流](https://github.com/johnsonconnor97815/agent-skill-sync/blob/main/.github/workflows/tag-release.yml)。将变量 `tag` 设为尚未使用的新版本标签后，在仓库根目录运行。

```sh
git -c push.followTags=false push origin "HEAD:refs/tags/${tag:?请先设置新版本标签}"
```

这条命令直接在 GitHub 上为当前提交创建轻量标签，不会包含本地未提交的改动。若已在本地创建了普通标签或附注标签，用 `git -c push.followTags=false push origin "refs/tags/${tag:?请先设置新版本标签}"` 推送它即可。只在本地打标签不会触发 GitHub Actions。

支持 `vX.Y.Z` 和 `vX.Y.Z.postN`，各段为无前导零的非负整数。一次推送一个新标签。删除、强制移动和重复推送同一个标签都不能用来重新发布。预发布版本不走此流程。

## 发布时会发生什么

1. [Tag release](https://github.com/johnsonconnor97815/agent-skill-sync/actions/workflows/tag-release.yml) 在独立目录导出标签指向的提交，把标签版本写入打包副本的项目元数据、命令行版本和安装示例，随后在 Python 3.12 执行全套测试。无需事先改版本文件。
2. 构建单文件程序 `.pyz`、完整离线包 `.tar.gz` 和供 pipx 安装的 `.whl`，为每个文件生成 SHA-256 校验文件。测试单文件程序、安装 wheel，核对两个命令输出的版本及离线包的内容。此阶段对仓库只有读取权限。
3. 发布任务从 `main` 使用[发布脚本](../scripts/tag_release.py)，核对远端标签和已测试的提交，先把六个附件上传到草稿。确认每个附件的 GitHub SHA-256 与构建结果一致后，才公开发布。多个发布任务[排队执行](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency)，补发旧版本会保留较新的最新正式版。
4. 发布成功后直接调用 [Sync release links](https://github.com/johnsonconnor97815/agent-skill-sync/actions/workflows/release-readme.yml)，按[最新正式版](https://github.com/johnsonconnor97815/agent-skill-sync/releases/latest)更新 `main` 的 README。这样可避免依赖由 [`GITHUB_TOKEN` 产生的后续事件](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/trigger-a-workflow)。安装示例没有变化时不会提交。

流程使用本仓库的 `GITHUB_TOKEN`，只有发布和更新 README 的任务需要 `contents: write`。仓库规则须允许 Actions 写 Release 和提交 README。源码标签保持原样，GitHub 自动生成的 Source code 压缩包也会保留原提交中的版本号。需要安装正式版时请使用发布附件。

## 演练和重试

在 **Actions → Tag release → Run workflow** 选择 `main` 并填写测试版本号。该入口只测试、打包、上传临时构建产物，再下载复核。不会推送标签、创建 Release 或修改 README。临时产物保留 3 天。

- 测试或打包失败时不会创建发布草稿。临时故障可在原标签的运行页面选择 **Re-run failed jobs**。修复代码后请推送新的版本标签。
- 上传中断时，重跑可继续同一提交对应的草稿，只补传缺件。其他来源的草稿、内容不同的同名附件或已移动的标签都会让发布停止。核对原因后再处理，流程不会覆盖附件或挪动标签。
- 如果已发布但首页没有更新，先核对附件和分支写入规则，再运行 **Actions → Sync release links → Run workflow → main**。无需重新发布。只读检查和离线测试见[验证记录](verification.md)。
