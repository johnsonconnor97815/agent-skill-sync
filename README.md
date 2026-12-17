# agent-skill-sync

在项目里只维护一套 `skills/` 和 `agents/`。一条命令把 Skill 和 Agent 同步给 Claude Code、Codex CLI、ChatGPT 内置 Codex、Antigravity CLI（agy）和 Pi。也可以把同一套内容分发到几个项目。

从 v0.1.3 起，可以为指定角色生成 [OpenCode V2 子代理](docs/design.md#opencode-v2)。未声明 `OPENCODE` 的角色保持原有输出。

## 安装一次，多个项目共用

适用于 Linux、Python 3.12 及以上版本。同步时只读写本地文件，不需要启动客户端。源码仓库和完整包包含两个示例 Skill 和一个示例 Agent，团队的实际内容放在你自己的项目或独立的共享库里。

**已有 pipx** 时直接安装发布页的 wheel（Python 安装包）。以后升级也请使用对应版本的 wheel。发布包的版本号以 Git 标签为准。

```sh
pipx install 'https://github.com/johnsonconnor97815/agent-skill-sync/releases/download/v0.1.3/agent_skill_sync-0.1.3-py3-none-any.whl'
agent-skill-sync --version
```

**不想安装依赖**时，下载 [v0.1.3 单文件程序](https://github.com/johnsonconnor97815/agent-skill-sync/releases/download/v0.1.3/agent-skill-sync.pyz) 和 [SHA-256 校验文件](https://github.com/johnsonconnor97815/agent-skill-sync/releases/download/v0.1.3/agent-skill-sync.pyz.sha256)。把两者放在同一目录，核对后可直接运行。

```sh
sha256sum -c agent-skill-sync.pyz.sha256 && python3 agent-skill-sync.pyz --version
```

后续示例中的 `agent-skill-sync` 可以替换成 `python3 ./agent-skill-sync.pyz`。离线机器只需要这个文件和 Python。

## 其他项目怎样接入

### 项目自己维护 Skill 和 Agent

在目标项目根目录运行。已有 `skills/`、`agents/` 或 Claude 旧目录的项目可直接同步。

```sh
agent-skill-sync --dry-run
agent-skill-sync
agent-skill-sync check
```

新项目可先执行 `agent-skill-sync init`。把 [Skill 示例目录](examples/skills/release-note) 连同参考资料复制到 `skills/release-note/`，把 [Agent 示例](examples/agents/reviewer.md) 放在 `agents/reviewer.md`，再执行同步。发布项目代码时可只提交源目录，其他人检出后在项目根目录执行一次 `agent-skill-sync`。

### 多个项目共用一套内容

例如相邻的 `library/`、`project-a/` 和 `project-b/` 已经存在。只在 `library/skills/` 和 `library/agents/` 中维护公共内容。在它们的父目录运行以下命令。

```sh
agent-skill-sync --source ./library ./project-a ./project-b
agent-skill-sync check --source ./library ./project-a ./project-b

# 可选。保存后持续更新，按 Ctrl+C 停止。
agent-skill-sync watch --source ./library ./project-a ./project-b
```

`--source` 指向公共库根目录。之后的同步、检查和监听都沿用同一来源。生成的技能副本和软链接位于各自的项目内。无需在每个项目里复制本工具，也无需把共享库公开。

### 只在当前 Git 工作树忽略输出

希望只提交来源文件时，可在 Git 工作树根目录显式启用本机忽略。`check` 和预览只读，启用后的普通命令沿用这个选择。

```sh
agent-skill-sync check --local-ignore PROJECT
agent-skill-sync --local-ignore PROJECT
agent-skill-sync check PROJECT
agent-skill-sync PROJECT

# 只撤回工具自己的忽略文件，保留同步输出。
agent-skill-sync --no-local-ignore PROJECT
```

工具在输出的父目录创建 `.gitignore`，逐个列出输出名和 `.gitignore` 自身。它不会修改 `.git/info/exclude`、已有忽略文件、Git 暂存区或其他工作树。开启后，之前未跟踪的生成文件会从 `git status` 中消失。停用后，未被其他规则忽略的文件会重新显示。

启用前，请确认 Git 区分文件名大小写，且输出路径没有进入子模块或独立仓库。已跟踪或暂存的输出、同名手写文件、已有手工 `.gitignore`、含人工内容的清单或策略都会触发冲突。未知来源的同名文件或链接即使内容相同也不会自动接管。工具已登记的生成文件可以直接启用。

`sync` 和 `check` 可显式选择策略，`watch` 和 `agy` 沿用已保存的选择。`undo` 和 `recover` 同时处理输出与忽略规则。退回旧版或把生成的软链接改为普通目录前，先用本版执行 `--no-local-ignore`，确认 `check` 返回 0。若已经换成目录，请先[备份手写文件并恢复原链接](docs/local-ignore-verification.md#手动替换链接后的恢复)。

### 先在空项目试用

下载带有单文件程序的[完整离线包](https://github.com/johnsonconnor97815/agent-skill-sync/releases/download/v0.1.3/agent-skill-sync-0.1.3.tar.gz)。解压后进入 `agent-skill-sync-0.1.3/` 目录执行。

```sh
mkdir -p .work/demo
./sync --source examples .work/demo
./sync check --source examples .work/demo
./sync undo .work/demo
```

`./sync` 是完整包和源码目录里的启动脚本。GitHub 自动生成的源码压缩包不带 `dist/`，从源码运行时先按本文末尾的步骤准备环境。

## 维护方式

- 新项目先运行 `agent-skill-sync init ./project`。在 `skills/<名称>/SKILL.md` 写用途和操作步骤，同目录能放脚本和参考资料。Agent 定义写在 `agents/<名称>.md`。任意一类都可单独使用。
- 在已有项目中，两个来源分别选择。Skill 依次查找 `skills/`、`.claude/skills/`、`.agents/skills/`。Agent 依次查找 `agents/`、`.claude/agents/`。优先使用实际目录。使用旧布局时保留原来的 Claude 文件。
- 根目录布局下，`.claude/skills` 和 `.agents/skills` 通过相对软链接指向本项目的 `skills/`。已有的真实入口目录保留，按 Skill 在里面补链接。工具不会额外生成 `.pi/skills`、`.codex/skills` 或 `.agents/skills.json`。
- 修改 Skill 正文和随附资料时，本项目的链接直接可读。修改 Agent、手动调用开关或公共库时，用 `watch` 持续更新。监听期间不需要再运行同步脚本。
- 如果技能头写有 `disable-model-invocation: true`，工具为 Codex 补齐 `agents/openai.yaml` 中的 `policy.allow_implicit_invocation: false`。删除该限制时恢复同步前的内容。原文件明确允许自动调用时会报冲突。
- 只改一个 Agent 文件，工具会生成 Claude 的 Markdown、Codex 的 TOML、Pi 和 agy 的 Markdown。Pi 角色需要 [pi-subagents](https://github.com/nicobailon/pi-subagents/blob/v0.90.0/docs/agents.md)。ChatGPT 这里指内置 Codex 使用本地项目的场景。

## 常用命令

| 命令 | 效果 |
| --- | --- |
| `agent-skill-sync --dry-run PROJECT` | 列出将要写入、更新或移除的路径，全程只读 |
| `agent-skill-sync PROJECT` | 立即同步。可一次传多个项目 |
| `agent-skill-sync check PROJECT` | 已一致返回 0，有待处理变化返回 1，冲突或输入错误返回 2 |
| `agent-skill-sync watch PROJECT` | 首次扫描后在前台持续同步。`--interval 0.6` 指定扫描间隔，单位为秒 |
| `agent-skill-sync agy PROJECT` | 先同步，再启动受控的交互会话，空闲时自动刷新 Skill |
| `agent-skill-sync undo PROJECT` | 撤销最近一次有变化的同步。不需要传 `--source` |
| `agent-skill-sync recover PROJECT` | 进程异常退出且留下写入记录时，核对已写文件并处理未完成操作 |

`--json` 输出可供脚本读取的结果。`-v` 列出每个路径及逐角色提示。`sync`、`check`、`watch`、`agy` 支持 `--source`。不会创建后台服务或 Git 钩子。

## 只读角色与同名冲突

Codex 角色沿用父会话的权限。agy 1.5.32 即使只声明 `read_file` 并关闭默认工具，仍可能带入任务控制和用户已批准的 MCP 工具。在隔离测试中，主角色和子角色都能调用父会话放行的模拟写工具。严格只读时，请使用文件只读、无可写外部工具、与其他任务隔离的会话。需要禁止 agy 自动派发某个角色时，在其 `AGY` 配置里写 `subagent: false`。保留 `mainAgent: true` 时仍可显式启动。

同步前与 `check` 会检查 Pi 默认项目目录中不同文件声明的同名角色。发生冲突时保留原文件和上次同步记录，先检查角色来源再处理。自定义扫描路径的覆盖范围见[角色同名检查](docs/role-collisions.md)。

## 打开的 agy 会话

```sh
agent-skill-sync agy ./project
agent-skill-sync agy --source ./library ./project -- --mode plan
```

自动刷新仅在 Linux 本地交互终端、agy 1.5.31 和 1.5.32 验证。它只控制自己启动的进程。新增、改名、编辑或删除 `SKILL.md` 后，等输入框空白并且回复结束，再发 `/skills reload`。有草稿就等用户处理。刷新期间的新输入会暂存，收到完成提示后再交还。未确认完成时停止自动刷新，有暂存输入时可按 `Ctrl+Y` 交还或 `Ctrl+G` 丢弃。

普通 agy 窗口不会被接管。已打开的普通会话可手动执行 `/skills reload`，Pi 可执行 `/reload`。各客户端的 Agent 列表可能需要新会话才能更新。文件同步成功不能保证模型一定选择某个角色或技能。

## 文件保护

第一次接入现有项目建议先执行 `--dry-run`。工具会先检查全部目标的冲突。发现同名手写文件、已被手改的生成文件、失效来源或不安全的链接时，保留原件并报告路径。确认要保留哪一份后，把差异合入来源，将重名副本备份到客户端发现目录之外，再执行同步。默认没有强制覆盖开关。

如果项目同时提交角色源文件和各端生成文件，首次检出后先运行一次同步，再开始编辑。自 v0.1.1 起，拉取更新后工具会将本地角色文件与当前来源重新生成的内容逐字比较。无手写原件且内容与执行位一致时只更新本机记录，下一次保存仍可自动同步。内容不符时保留文件并报告冲突。

各项目分别保存 `.agent-skill-sync/`，包括来源位置、内容摘要、合并前的文件和最近一次撤销记录。目录自动排除在普通 Git 添加范围外。写入时逐文件原子替换，失败时尝试回退本项目。多个项目之间不保证同时提交。`undo` 只回退工具写过的路径，不改用户自己编辑的源文件。执行撤销前也能加 `--dry-run`。

不要把本地状态、密钥、业务数据或个人设置提交到公共库。跨项目分发会复制 Skill 内的脚本、资料和 Agent 原文。先确认来源可信、内容适合共享。不会复制仓库其他地方的程序、凭据、模型配置和依赖环境，也不会运行 Skill 脚本。脚本中写死的绝对路径或仓库层级仍需单独核对。

有关各端字段、工具权限、Git 克隆时的注意事项和分发范围，见[同步规则](docs/design.md)。实测结果、未验证范围和复查方式见[验证记录](docs/verification.md)和[本机忽略验证](docs/local-ignore-verification.md)。

## 从源码构建

在本仓库根目录中执行。构建或运行离线自测需要系统中有 Git。

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/python -B -m unittest discover -s tests
.venv/bin/python scripts/build_zipapp.py
(cd dist && sha256sum -c agent-skill-sync.pyz.sha256)
python3 -ISB scripts/smoke.py
```

构建脚本同时生成单文件程序、完整包和各自的 SHA-256 校验文件。安装后可使用 `.venv/bin/agent-skill-sync`。可选的 `pipx install .` 会把命令安装到个人环境。`.pyz` 内保留第三方 Python 源文件、版本信息和许可证，详见[依赖说明](docs/dependencies.md)。

## 发布新版本

维护者将一个正式版本标签推送到 GitHub 后，Actions 自动测试、打包、发布六个附件并更新本页。标签格式为 `vX.Y.Z` 或 `vX.Y.Z.postN`。无需先改源码中的版本号。命令、演练和失败重试见[发布说明](docs/releasing.md)。

## 许可证

本项目采用 [MIT 许可证](LICENSE)。单文件程序内包含第三方依赖及其各自的许可文本，见[依赖说明](docs/dependencies.md)。
