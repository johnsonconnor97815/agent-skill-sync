# 本机忽略验证

以下检查面向 Linux、Python 3.12 和 Git 2.43。测试使用临时 Git 仓库和独立工作树，不依赖开发者的目录结构。

使用 `sync --local-ignore` 启用，使用 `sync --no-local-ignore` 停用。`check` 可预览两种策略，省略选项时沿用当前工作树的选择。停用后生成文件仍保留。

## 自动测试

在源码仓库根目录准备好依赖后运行下列命令。

```sh
.venv/bin/python -B -m unittest discover -s tests -p 'test_local_ignore.py'
.venv/bin/python -B -m unittest discover -s tests -p 'test_sync.py'
```

[本机忽略测试](../tests/test_local_ignore.py)和[同步测试](../tests/test_sync.py)覆盖以下情况。

- 干净和有人工改动的项目，装配前后 `git status --porcelain=v1 -z --untracked-files=all` 与索引条目保持一致；原根忽略规则和 `info/exclude` 字节不变。精确规则不会隐藏同目录的其他人工文件或相似文件名。
- 两个真实的 Git 工作树分别维护自己的规则。一个工作树启用后，另一个工作树的文件和状态保持不变。已有受管 Skill 链接可以直接启用，链接目标和文件编号保持不变。
- 拒绝跨越嵌套仓库、裸仓库或子模块写入。Git 设置 `core.ignoreCase=true` 时拒绝生成规则，允许撤回原有规则。
- `check` 已一致返回 0、待同步返回 1、冲突返回 2；检查和预览不写入；重复同步不改变文件；空项目记住选择，后续普通命令沿用。
- 手写 Manifest、手写策略、未知归属的逐字相同输出或链接、现有 `.gitignore`、已跟踪、暂存及暂存删除的输出均拒绝接管。Git 检查使用字面路径，覆盖带 `[]` 的文件名，并保护被强制暂存的本地状态文件。
- 人工修改受管忽略规则、生成输出或执行位会触发现有摘要保护。被手改但恰好与新渲染一致的输出，在启用及停用时仍冲突。计划生成后才暂存的文件在应用前被拒绝。
- 停用、源条目删除、撤销、模拟写入失败回退和中断恢复都包含忽略文件。恢复忽略规则前，工具会核对规则覆盖的其他输出，避免重新隐藏手写文件。恢复写入前会逐个复查目标文件。状态已经提交后，恢复只清除待处理记录，保留后来暂存的输出。复制 Skill 时即使没有状态目录，也会跳过带工具标记的忽略文件，保留普通手写规则。
- 外部分发可忽略所有复制输出，包含附件的 Git 通配符、空格及末尾空格文件名。原默认仍不额外生成 OpenCode 输出。

## 手动替换链接后的恢复

[Git 忽略规则](https://git-scm.com/docs/gitignore)中的 `/skills` 也会匹配同名目录。如果把受管的 `.claude/skills` 链接替换为普通目录，里面的手写文件可能不会出现在 `git status` 里。同步器会保留目录并报冲突。请按以下顺序处理。

1. 先暂停监听，把整个手写目录移到项目外，确认备份完整。
2. 按原来的目标恢复链接。例如根目录 `skills/` 为来源时，在项目根目录执行 `ln -s ../skills .claude/skills`。其他布局请先核对原链接目标。
3. 执行 `agent-skill-sync sync --no-local-ignore` 和 `agent-skill-sync check`，两条命令均应返回 0。使用公共库时，两条命令都要带上原来的 `--source`。
4. 如需保留真实目录，确认当前位置仍为软链接后只移除链接，移回备份。用 `git status --untracked-files=all` 检查。上级目录原有的忽略规则仍然有效，可用 `git check-ignore -v` 配合具体文件路径核对。再用 `--dry-run` 确认下一次同步不会与手写文件冲突。

## 独立包

```sh
.venv/bin/python -B scripts/build_zipapp.py
python3 -ISB scripts/smoke.py
```

独立包自测在临时 Git 仓库中同步示例，检查启用后普通 `check` 沿用设置、`info/exclude` 不变、`undo` 后状态恢复。

以上测试不覆盖客户端执行、真实掉电或其他进程同时改写 Git 索引。移动含有受管忽略文件的整个源目录前，请先停用。工具不会自动接管新路径中的忽略文件。
