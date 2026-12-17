# 同步规则

## 内容从哪里来

每个项目单独选择 Skill 和 Agent 的来源。有公共库时只从 `--source` 指向的项目读取。目标项目保留相对路径的完整副本，可离线使用。目录链接始终指向同一项目，不会跨工作树或链接到用户主目录。

```text
skills/<name>/SKILL.md              技能说明
skills/<name>/scripts/              随附脚本
skills/<name>/references/           参考资料
skills/<name>/agents/openai.yaml    可选的 Codex 策略
agents/<name>.md                    角色定义
agents/_*.md                        可选的共用模板

.claude/skills        -> ../skills  Claude Code
.agents/skills        -> ../skills  Codex、ChatGPT 内置 Codex、Pi、agy
.claude/agents/<name>.md            Claude Code
.codex/agents/<name>.toml           两套 Codex
.pi/agents/<name>.md                Pi 的 pi-subagents 扩展
tools/agy-roles/<name>.md           agy
.agents/agents.json                 agy 的角色发现清单
.opencode/agents/<name>.md          OpenCode V2，仅声明 OPENCODE 的角色
```

旧项目只有 `.claude/skills/` 时，工具把 `.agents/skills` 链接到 `../.claude/skills`。只有 `.agents/skills/` 时方向相反。已有真实的入口目录时，只在里面给每个 Skill 建链接。旧项目的 `.claude/agents/` 如果是来源，原来写给 Claude 的定义原样保留。模板和各端覆盖建议在根目录 `agents/` 中使用，以免 Claude 直接读到尚未转换的源文件。

项目可以只提供其中一类。两类都缺少时，先建空目录再添加内容。已经同步过的整个来源目录突然消失时，工具停止并提示检查。要同步最后一个条目的删除，请保留空的来源目录。

## 一个角色如何供多个客户端使用

```yaml
---
name: reader
description: 查找说明文档中与问题相关的段落，返回文件位置。
tools: Read, Grep, Glob
disallowedTools: Write, Edit, NotebookEdit
PI:
  advertise: true
AGY:
  model: inherit
  mainAgent: true
  subagent: true
---
只阅读指定范围。按文件位置列出依据。不要改文件。
```

角色名与文件名相同，可省略 `name`。使用小写字母、数字、短横线和下划线，首字符为字母或数字。`description` 和正文必填。每个 `agents/*.md` 代表一个角色，`README.md`、隐藏文件和 `_*.md` 模板除外。模板可通过 `extends: _readonly` 继承。循环和越界引用会报错。模板正文可用 `{{BODY}}` 指定插入位置。

- `name`、`description` 和最终正文对各端统一。Codex 的正文放在 `developer_instructions` 中。写入前会重新解析各端输出，核对名称、描述、正文和路径。
- 普通顶层字段按 Claude 的语义读。`CLAUDE`、`CODEX`、`PI`、`AGY` 可分别覆盖各自的字段。`OPENCODE` 用于额外生成 OpenCode 角色。禁止通过目标块改名、改描述、替换 Codex 正文或设置输出位置。Claude 的 `opus`、`haiku` 等模型名不会复制给其他端。
- 对明确的 Claude 工具列表，Pi 将 `Read/Grep/Glob` 映射成 `read,grep,find`。agy 对应的基本读工具是 `read_file`。在支持的目标上按源限制映射命令、编辑和写入工具。明确禁止写入时，默认去掉 Pi 和 agy 的命令执行与编辑工具。不能完整转换的限制会给出提示。如果没有可安全映射的工具，要求显式配置目标。显式覆盖可能放宽权限，请逐个核对。
- [Codex 子代理文档](https://developers.openai.com/codex/subagents/)说明权限与父会话相关。Claude 的工具限制无法保证在 Codex 上等效。需要强制只读时，应同时核对启动会话的实际权限和工具清单。
- [agy 角色配置](https://antigravity.google/docs/subagents/)中的 `model` 支持 `inherit`、`flash`、`pro`。默认同时设置 `mainAgent` 和 `subagent`。角色清单只增加 `{"path":"tools/agy-roles"}`，保留其他条目和字段。若已有同路径筛选，工具不会取消它。独立的 agy 目录避免 Pi 把 agy 的工具名当成自己的工具名。

## OpenCode V2

在 `agents/<name>.md` 的配置头中显式加入 `OPENCODE` 块即可启用。模板继承也会传递此块。没有该块的角色仍只生成原来四份文件。沿用现有 Markdown 渲染器和冲突保护，角色名、描述、正文来自同一份源文件。见 [reviewer 示例](../examples/agents/reviewer.md)。

```yaml
OPENCODE:
  permissions:
    - {action: "*", resource: "*", effect: deny}
    - {action: read, resource: "docs/*.md", effect: allow}
```

- 仅生成 `mode: subagent`，内置角色名保留。可选的 [`model`](https://opencode.ai/docs/agents/) 使用 `provider/model` 或 `provider/model#variant`。缺少提供商时，OpenCode v2.4.6 会跳过整个角色，工具会在写入前报错。同步器要求首条规则拒绝全部操作，其余授权须指明操作。按 [OpenCode 权限规则](https://opencode.ai/docs/permissions/) 的顺序保留列表，最后命中的规则生效。示例只允许读取项目 `docs/` 下的 Markdown。
- 必须显式填写权限，工具不会从 Claude 配置推断授权。同步器分别检查顶层工具限制和叠加 `CLAUDE` 块后的限制。只列出 `Read`、`Grep`、`Glob` 的任意子集，或明确禁用写入工具时，`allow` 和 `ask` 都不能超出允许的读取操作。资源范围需要在规则中具体写明。部署前仍需核对客户端合并后的权限。
- 推荐先预览再同步，使用 `opencode debug agents --standalone` 核对 [角色发现](https://opencode.ai/docs/agents/)、模式与权限顺序。移除该块后再次同步，只会撤销对应的受管输出，手工改动将触发冲突。退回 v0.1.3 之前的版本时，先移除所有角色和模板里的 `OPENCODE` 块，用新版同步并确认 `check` 返回 0。

## Skill 约定

每个一级目录中的 `SKILL.md` 要有独立的 YAML 配置头，`description` 为非空字符串。`name` 存在时必须与文件夹同名。`disable-model-invocation` 只接受布尔值。重复键、合并键、别名和自定义标签会中止同步。缺少入口文件的目录会发出提示并跳过。含另一个嵌套 `SKILL.md` 的技能目录会报错，以免快照被重复发现。

[agy 的发现规则](https://antigravity.google/docs/customization-discovery/)支持直接读取共享目录。这里无需为 Skill 单独维护名称列表。自动可选与手动可调用是两件事。仅手动项仍保留在项目中。`agents/openai.yaml` 有现成的接口说明时合并其策略，已明确为 `false` 的文件不改。用户原本手填的限制不会随意移除。

跨项目时复制技能目录内的内容与普通权限位，不跟随源目录中的链接。排除 `.git`、`.venv`、`node_modules`、常见缓存、`.raw`、`.ctagswork`、`*.local.json`、常见密钥和 `.env` 文件等。准确规则见 [source.py](../agent_skill_sync/source.py)。这份排除表不能替代人工保密检查，也不会读取所有 Git 忽略规则。本项目内共用软链接时，仍然能看到真实源目录里的原有内容。

## 保存、冲突和恢复

`sync --local-ignore` 和 `check --local-ignore` 把工作树内的忽略规则纳入同一份同步计划。启用时，`state.json` 保持 version 1，增加 `local_ignore: true`。规则文件的记录带 `kind: local-ignore`，没有人工 `base`。默认沿用已保存的选择，`--no-local-ignore` 仅撤回自有规则。分发 Skill 时会跳过已登记的规则文件，以及复制过来仍保留工具标记的 `.gitignore`。

仅在 Git 工作树根目录启用。Git 的 `core.ignoreCase=true` 会让一条忽略规则同时匹配大小写不同的文件，因此拒绝启用或继续生成规则，仍可停用。工具检查输出路径上的嵌套仓库、子模块、索引和 HEAD，拒绝改动已跟踪、已暂存或暂存删除的输出。写入前会复查。已有手写规则、未知文件和合并过手写原件的清单或策略均保留。同步时请避免其他程序同时修改这些文件或 Git 索引。

1. `watch` 读取目录名、相对路径、文件内容和权限。两次扫描一致后重新生成。编辑器用临时文件替换、整目录改名和删除都能检测。解析报错时保留上次生成结果，源修好后继续。链接直接指向源文件，因此用户正在编辑的内容仍会立即反映在链接里。
2. 同步按固定顺序锁定项目目录，先校验全部目标。链接祖先、目录越界、同名手写文件、生成后被人工更改的文件都会阻止覆盖。只有上次受管且内容摘要仍相符的旧输出才能删除或恢复。输入验证过后才写文件。不要同时用另一个生成器维护相同路径。
3. 文件在同一目录内临时写入再替换。`.agent-skill-sync/state.json` 记录来源、摘要、需要还原的原文件和最近一次变动。`pending.json` 用于异常中断后的检查。恢复与撤销都会检查当前内容，遇到额外修改停止。重跑未发生变化的 `sync` 不会吃掉最近的撤销机会。恢复操作不保证解决磁盘损坏或其他程序的并发覆盖。
4. Git 可以只保存原始 `agents/` 和 `skills/`，每个新检出先运行一次同步。希望第一次打开就能看到角色时，也可跟踪指定的客户端入口和生成文件。只提交必要文件，别把客户端的个人配置和 `.agent-skill-sync/` 一起加入。
5. 已跟踪生成文件时，新克隆先执行一次同步再改源文件。工具会重新比对带自己标记的角色和纯自动生成的 Codex 策略。与当前期望内容逐字相同才重建本机记录。未标记的文件、混合手写内容的策略以及公共库副本仍由用户保留，工具不会猜测原始版本。对已登记的本项目生成副本，拉取更新后仍按新来源比对。只有没有手写原件且与本次渲染结果逐字一致、执行位相同的普通生成文件才能更新记录，不会重新写入这些文件。手写内容、不同的执行位、链接和外部来源不享受此例外。
6. `--source` 绑定的是显式指定的本地路径。工具不会根据别的项目携带的状态记录自行去读外部目录。更换来源前先核对两边的内容和本地改动。`undo` 只保留一步，不能当作整个项目的历史备份。

## 正在使用的终端

`agy` 子命令为自己创建的进程分配一个独立的伪终端，即由程序接收键盘输入、转交给该进程的终端。它同时运行文件同步逻辑。只有 `SKILL.md` 的项目集合或文件摘要变化才排队刷新。核实前台进程、可执行文件、空白输入框、快捷键提示和短暂无输入的时间后，才发送固定的 `/skills reload`。不拼接文件名、技能内容或用户输入。

本次刷新必须有新到的完成数据和重画后的完整提示。遇到超时会停用自动刷新。刷新时又有编辑，等本次结束后重新判断。该机制依赖 agy 1.5.31 和 1.5.32 的本地交互界面，其他版本应使用 `watch` 配合客户端提供的[刷新命令](https://antigravity.google/docs/cli/reference/)。它没有接入其他终端、远程控制会话或桌面编辑器。
