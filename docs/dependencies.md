# 第三方依赖

agent-skill-sync 自身的代码使用 [MIT 许可证](../LICENSE)。下列第三方包分别沿用各自的许可证。

依赖版本由 [pyproject.toml](../pyproject.toml) 固定。构建 `.pyz` 时从当前 Python 环境收集这些包的源文件、元数据及附带的许可证文本。构建过程不读取用户项目的 Agent、Skill 或凭据。

| 包 | 用途 | 包内许可证 |
| --- | --- | --- |
| [supagents 2.1.0](https://github.com/fmind/agent-supagents/tree/v2.1.0) | 在内存中生成各客户端的角色格式 | MIT |
| [ruamel.yaml 0.19.1](https://yaml.dev/doc/ruamel.yaml/) | 读取 YAML，更新策略时保留用户字段和注释 | MIT |
| [tomli-w 1.2.0](https://github.com/hukkin/tomli-w) | 为 Supagents 写出 Codex TOML | MIT |
| [pyte 0.8.2](https://github.com/selectel/pyte) | 识别受控终端重画后的文本和光标 | LGPL v3 |
| [wcwidth 0.9.6](https://github.com/jquast/wcwidth) | 确定字符在终端中占用的列数 | MIT |

`pyte` 的 Python 源文件以原始形式随包提供。附带许可证位于归档的 `pyte-0.8.2.dist-info/LICENSE`，另附 [GNU GPL v3 全文](../third_party/GPL-3.0.txt)。如需查看或替换库实现，可以解压到空目录后在该目录运行。

```sh
python3 -m zipfile -e dist/agent-skill-sync.pyz .work/unpacked
python3 .work/unpacked --help
```

构建脚本只打包纯 Python 文件。`wcwidth` 可选的本机加速模块不在归档内。工具不捆绑任何客户端程序、账号凭据或第三方模型。
