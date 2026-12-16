# 验证记录

## 正式发布后更新安装说明

[Sync release links](https://github.com/johnsonconnor97815/agent-skill-sync/actions/workflows/release-readme.yml) 在正式发布、把预发布转为正式版或编辑正式发布时运行。推送到 `main` 的改动涉及 README、更新脚本或工作流时，也会重新核对。只改动 README 的 pipx 安装命令、单文件程序和校验文件链接、离线包链接与解压目录。说明已经正确时不会提交。

- 以 [GitHub 最新正式版](https://github.com/johnsonconnor97815/agent-skill-sync/releases/latest) 为准。标签格式为 `vX.Y.Z` 或 `vX.Y.Z.postN`。核对标签里的 `pyproject.toml`、`agent_skill_sync/__init__.py` 和三个下载项。分支中的开发版本不参与比较。旧版补发不会自动降级。
- 建议从包含[工作流](https://github.com/johnsonconnor97815/agent-skill-sync/blob/main/.github/workflows/release-readme.yml)的提交打标签，先把附件传到草稿，再正式发布。文件还在上传时最多等待约两分钟。缺件、版本不一致或示例缺失、重复时，检查失败并保留原文。修正后可在 Actions 选择 **Sync release links → Run workflow → main**。
- 按 [GitHub 的发布事件规则](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#release)，发布事件使用标签所在提交的工作流。历史分支没有这份工作流时，可从 main 手动运行。以后若用另一个工作流的 [`GITHUB_TOKEN` 发布](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/trigger-a-workflow)，请在发布成功后用 `uses: ./.github/workflows/release-readme.yml` 调用它，调用作业需有 `contents: write`。
- 构建正式版时先核对包版本与命令行版本，再按包版本生成离线包内的 README，保留工作目录中的原件。开发版和预发布包保留原有正式版安装说明。流程不会改写历史标签和已经发布的附件。

在仓库根目录、已登录 GitHub CLI 的环境运行 `python3 -IB scripts/release_readme.py` 可只读核对。运行 `python3 -B -m unittest discover -s tests -p 'test_release_readme.py'` 可离线复测。若改动安装示例的格式，同步更新 [PINS](../scripts/release_readme.py) 及对应测试。

## agy 1.5.32 的受控终端

2026-12-16，在 Linux、Python 3.12 下通过 68 项自动测试和打包自测。新增版本检查覆盖 1.5.31、1.5.32、未验证的版本、额外输出、失败退出和超时。版本不匹配时不写项目文件。

用打包的程序启动真实 agy 1.5.32。测试使用一次性项目、独立用户目录和只返回固定结果的本机接口。记录每次请求实际带入的 Skill 正文标记。同一交互会话中，修改、连续六次快速保存、新增和移除均能自动刷新。输入中文草稿或等待回复时延后，草稿保留到主动按下回车。没有把刷新命令发给模型。1.5.31 这次只复跑了模拟测试，原交互结果见下文。

普通 agy 会话仍由用户自己刷新。终端界面可能随版本变化，未验证的版本继续使用 `watch` 和原生 `agy`，修改后执行 `/skills reload` 并等完成提示。

## v0.1.1 的 Git 更新回归

2026-12-15（洛杉矶时间），Linux x86-64、Python 3.12.3。66 项自动测试通过。在两个本地 Git 仓库里，第一次同步后同时更新角色源文件和四份生成文件，另一个仓库快进到新提交。再次同步仅更新本机记录，文件内容、权限、文件编号和修改时间不变。接着编辑角色时，四端都能更新。

另测了手改内容、链接、执行位变化、外部来源、清单和原有手写文件。工具继续拒绝覆盖冲突文件。带用户修改的角色即使已从来源删除也会保留。

## v0.1.0 的基线

2026-12-15（洛杉矶时间），Linux x86-64、Python 3.12.3。测试在独立临时项目中完成。没有给原项目安装服务、切换分支、替换运行配置或执行任何 Skill 附带的业务脚本。

## 可以自行复查

已安装源码依赖时，在本项目目录执行以下命令。

```sh
.venv/bin/python -B -m unittest discover -s tests
.venv/bin/python scripts/build_zipapp.py
python3 -ISB scripts/smoke.py
```

这次 64 项测试通过。[离线自测](../scripts/smoke.py)只依赖系统 Python、Git 和已打包的 `.pyz`。`-I` 隔离个人 Python 环境，`-S` 跳过额外安装目录。自测创建临时 Git 仓库，用示例生成配置后重新克隆，再检查源文件变动、四端输出、手动调用策略、双项目分发和撤销。退出时清理样本。它不需要安装任一 Agent 客户端。

- [元数据测试](../tests/test_metadata.py)和[角色测试](../tests/test_roles.py)包括中文、换行、模板继承、循环、重复字段、非法类型、手动开关、注释保留、目标覆盖和工具限制映射。
- [同步测试](../tests/test_sync.py)覆盖当前与旧布局、多个目标、相对软链接、文件权限、合并前备份、手改保护、异常回退、写入中断恢复和克隆后认领。磁盘故障通过测试替身触发，未做真实掉电测试。
- [监听测试](../tests/test_watch.py)启动命令行子进程。源文件无效时两个项目保持上一次结果，修复后继续处理脚本、权限、改名和删除。
- [终端测试](../tests/test_terminal.py)模拟终端重画、用户输入、前台变化和超时。不允许把历史完成提示当作本次回执。

## 完整项目样本

另外用一份含 17 个 Skill、13 个 Agent 的旧布局样本做离线分发，命令等同于 `python3 -IS agent-skill-sync.pyz --source LIBRARY A B`。样本和用户项目的配置没有放入发行包。

- 每个目标写入 579 个文件或链接。其中 508 个 Skill 源文件、13 份 Agent 源文件、52 份客户端角色定义、3 份 Codex 调用策略、2 条目录软链接、1 份 agy 角色清单。
- 逐一比较 508 个 Skill 文件及 13 份角色源文件的内容和普通权限位。15 个可执行文件保留了执行位，两条链接下的文件与该项目的真实技能文件指向同一文件。
- 两个目标再次执行 `check`、`sync` 均为 0 处变动。`undo A B` 各撤销 579 处变动，空项目只留下本地状态目录及其忽略文件。
- 在另一个有同名个人文件的样本中，预检报告 16 个已有 Skill 目录和 13 份已有 Codex 文件。退出码为 2，没有覆盖这些路径。样本中有四个 Python 脚本按固定的目录深度找项目根，工具对它们给出提示，未改写或执行这些脚本。

## 实际客户端检查

另取上述 17 个 Skill 和 13 个 Agent 的真实配置头，把业务正文换成测试标记，使用独立 HOME 和临时信任配置。在同一测试项目用打包文件执行同步后，逐个检查客户端。

| 客户端 | 直接看到的结果 |
| --- | --- |
| Claude Code 2.1.322 | 初始化响应中有 13 个项目角色和 17 个项目命令 |
| Codex CLI 0.174.0 | 派发工具中有 13 个角色。`skills/list` 查到 17 个项目 Skill，输入提示中 14 个可自动选择 |
| ChatGPT 内置 Codex 0.177.4 | 直接运行安装包中的 Codex 可执行文件，同样得到 13、17、14。未操作桌面聊天界面 |
| Pi 1.10.0、pi-subagents 0.90.0 | 使用安装包的加载器和角色发现函数。13 个项目角色均可展示，17 个 Skill 中有 14 个可自动选择，没有重名诊断 |
| agy 1.5.31 | `agy agents` 列出 13 个项目主角色。普通请求带 14 个自动项，另外三个手动命令分别展开正确正文 |

agy 的交互试验在隔离的 tmux 3.4 窗口中启动受控入口，客户端只连接返回固定结果的本机 HTTP 测试接口。检查的是当前请求实际包含的正文标记，不依赖模型自报。一个会话完成 7 次刷新，覆盖修改、草稿等待、回复等待、连续保存、新增、改名和删除。六次短间隔保存合并为一次，读到最后一版。刷新命令没有进入发给模型的用户消息。

另用终端模拟键入中文、粘贴多行正文，并在发送刷新指令前人为增加 450 毫秒延迟，检验同时到达的输入。草稿保持到测试主动发送回车。一次早期失败来自 agy 只重画 `Reloading` 末尾的几个字符。修复后同时核对本次到达的统计信息和重画后的完整回执。

以上证明指定版本中的文件生成、发现和受控 Skill 刷新。没有验证所有客户端的真实模型会自动选对角色、实际完成子任务或具有相同的工具权限。`agy agents` 是主角色列表，不能单独证明子代理成功运行。未验证真人输入法、所有权限弹窗、远程重连、普通终端热接管及其他操作系统。
