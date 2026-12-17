# Pi 项目角色同名保护

`agent-skill-sync` 的预览、同步和 `check` 现在检查 Pi 的实际角色名，而不只检查输出文件路径。例如 `.pi/agents/zz-handwritten.md` 声明 `name: report-auditor` 时，即使文件名不同，也会与生成的 `.pi/agents/report-auditor.md` 冲突。诊断列出 Pi、最终运行名和双方路径；整个项目不写入，原人工文件、生成文件与既有同步记录均保留。命令返回错误状态 `2`，不会把这种情况报告为“已一致”。

## 已核对的客户端规则

以下规则按 Pi `1.10.0` 和 `pi-subagents` `0.90.0` 的离线发现行为核对。下表中的模块均来自 `pi-subagents` 安装包的 `src/agents/` 目录。

| 模块 | 直接核对内容 | SHA-256 |
| --- | --- | --- |
| `agents.js` | `inspectAgentDefinitionDirectory`、`resolveNearestProjectAgentDirs`、`loadAgentsFromDefinitionFiles`、`configuredAgentsForScope`、`resolveAgentName` | `2fdce75f08cbe121165dfb27aff07e621356bcec7e51c834ac232f8b4f3d0f15` |
| `frontmatter.js` | `parseFrontmatter`、块字符串解析 | `7d6e9b2f5955fa0c07eeb67fe972b056f5becd132469b078d489d8dba490bcb9` |
| `identity.js` | `parsePackageName`、`buildRuntimeName` | `eadd13ca221fef54f8dd5dbc2d655fe0651456c3282c7e8543f97ed0bc5c39d9` |

默认项目扫描根为 `.agents/` 与 `.pi/agents/`，均递归读取 `.md`。`.chain.md`、`.agents/skills/`（路径组件不区分大小写）、`.git`、`node_modules`、`.pi`、`sync-backups` 及含有 `.git` 或项目配置目录的嵌套项目不属于本次扫描候选。文件没有非空 `name` 和 `description` 时，Pi 不将其加载为角色。

Pi 的角色元数据读取器只解析部分 YAML 形式，实际并非完整 YAML 解析器。保护使用相同的字符串规则识别名称：支持单、双引号、CRLF、折叠块和普通缩进块；重复键采用最后一个值。它不会将 YAML anchors / aliases 展开为名称，也不会移除普通值内的行尾注释或文件前的 BOM。不能直接用工具现有的严格 YAML 来源解析器代替，否则会把客户端未加载的名称误认成冲突。工具只识别冲突声明，不代替 Pi 验证所有其他角色字段；同名定义中的其他无效字段也可能使 Pi 拒绝启动该角色。

存在 `package` 时，按该版本 Pi 的清理规则形成 `package.name` 运行名，以此比较。不同包的同一本地名称可共存。Pi 原生 `alias` / `aliases` 的匹配优先级低于 canonical name（完整运行名），因此人工角色声明 `aliases: report-auditor` 不会替换同名生成角色，本次不将它单独判为冲突。

## 写入、漂移与撤销

检查根据最终计划比较角色，包括即将新建、更新或移除的生成文件。非冲突人工 Markdown 保持原样；旧 `.agents/agents/<name>.md` 即使文件名相同，只要实际角色名不同，也可共存。未生成的人工角色之间的同名关系不属于工具管理范围。

同步后新增的同名人工文件会使下一次预览、同步和 `check` 失败。计划生成后，真正写入前再次扫描默认角色目录，并检查生成输出是否在检查期间变化；没有文件变动的计划也执行此复查。单次扫描使用目录文件描述符、`O_NOFOLLOW` 和文件类型核对，不沿外部链接读取。Pi 本身可能跟随角色文件或目录链接；工具无法在拒绝读取目标的前提下证明其中没有冲突，因此保留链接并明确拒绝这次同步，而非把链接报告成已确认的同名角色。已排除的 Skill 目录和备份等不触发这项拒绝。

`undo`、中断恢复及没有剩余生成角色的清理不执行同名检查。因此新增同名人工文件不会阻止安全撤销；原有文件哈希、状态记录及链接祖先保护仍然适用。撤销不会删除新增人工角色。

## 检查范围与未验证项

本次只检查上述已证实的默认项目扫描根。检测到项目 `.pi/settings.json` 的 `subagents.agentScanDirs`、`agentExcludeDirs` 或 `projectRootResolution` 时，结果明确提示检查范围受限；不读取扩展路径，也不应用配置的排除规则。设置文件是链接或无法解析时也给出范围提示，不读取链接目标。存在这些配置时，通过默认范围检查不代表完整客户端扫描范围已验收。

未读取用户级设置，未检查用户级、包级、运行时注册的角色、父项目配置或不同 Pi 版本；这些层的优先级不能由本次检查外推。Claude Code、Codex、Antigravity CLI、OpenCode 的异名文件是否能覆盖同名角色，本轮未独立验证；继续沿用既有同路径保护，不套用 Pi 规则。

## 离线验证

在源码仓库根目录准备好依赖后，执行以下命令。

```sh
.venv/bin/python -B -m unittest discover -s tests -p 'test_role_collisions.py'
```

新增测试覆盖默认递归目录、有效名称标量、不同文件名的同名定义、人工角色共存、旧源码布局、生成包名、预览和检查无写入、同步后漂移、提交前新增冲突、生成文件漂移、多目标预检、链接保留、扩展配置范围提示，以及带冲突撤销和清理。

早期离线检查用该版本的 `frontmatter.js` 对照 28 个元数据样例，结果与工具名称解析一致。隔离 `HOME`、`PI_CODING_AGENT_DIR`、全局 npm 根，设置 `PI_OFFLINE=1`，在临时项目调用原生 `discoverAgents`，确认三份同名定义中 `.pi/agents/zz-handwritten.md` 被选中，工具权限为 `read,write,bash`，`agentDiagnostics` 为 `[]`。这项记录只覆盖上述版本的角色发现与名称解析，未调用模型。

v0.1.3 复查时，示例 `reviewer` 单独存在时由 `.pi/agents/reviewer.md` 提供，工具为 `read,grep,find`。新增同名的 `zz-handwritten.md` 后，原生 `discoverAgents` 选择了带 `read,write,bash` 的手写版本，没有报告冲突。同步器的 `check` 返回 `2`，列出双方路径。两个角色文件和状态记录的 SHA-256 均保持不变。
