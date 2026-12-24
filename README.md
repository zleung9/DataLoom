# DataLoom

DataLoom 统一管理 Polymer、Literature 和 Bench 的科研数据、文件传输与发布审核。

- [更新日志](CHANGELOG.md)
- [项目和本地运行说明](atlas-platform/README.md)
- [数据传输与示例](atlas-platform/TRANSFER.md)
- [个人密钥与 HTTPS 配置](atlas-platform/KEYS.md)
- [反馈中心与 GitHub App 配置](atlas-platform/FEEDBACK.md)
- [构建、验证与回退](atlas-platform/docs/upgrade.md)
- [正式验收后的版本发布](atlas-platform/docs/release.md)

运行项目命令前请进入 `atlas-platform/`。仓库不包含生产数据、内部部署记录、密钥或旧平台归档。默认 Docker 构建依赖已有的 `atlas-poly:sso` 基础镜像。

## 智能体协作

开发前先读 [仓库入口](AGENTS.md)。用户与方案智能体讨论需求，由方案方整理成可独立执行的提示词，再交给另一智能体实施、测试和交付。只有 Issue 而没有可信交接时，先做只读分析。

[开发守则](atlas-platform/AGENTS.md) · [执行手册](atlas-platform/docs/agent-workflow.md) · [提示词与验收模板](atlas-platform/docs/agent-templates.md)

新接入的工具若不支持仓库指令，请在启动配置中显式加载上述文件。文件提供操作规则，实际写入和发布权限仍由仓库及部署环境控制。

## 旧平台迁移配置

只在需要对接旧平台时设置以下环境变量。

| 环境变量 | 用途 |
| --- | --- |
| `ATLAS_ADMIN_USERNAME` | 用户导入时指定管理员用户名。未设置时，新导入的用户按普通成员处理 |
| `ATLAS_BOARD_RELEASE`、`ATLAS_BOARD_API` | 旧评测平台发布目录与包含 `/api/` 的接口基址 |
| `ATLAS_ARCHIVE_USER` | 已授权的只读用户，格式为 `UID:GID` |
| `ATLAS_PAPERS_PATH`、`ATLAS_BOARD_DB` | 文献文件夹和评测 SQLite 文件的宿主机绝对路径 |
| `ATLAS_POLYMER_VOLUME` | 高分子数据所在的外部 Docker 卷名 |
