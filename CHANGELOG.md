# DataLoom 更新日志

## v0.5.1 · 2026-12-24

### 本版更新

自 0.3.1 以来，DataLoom 新增私人草稿、内容审核和反馈中心。文献库、数据集和评测集共用一套发布流程。

- **我的资源与内容审核**　上传校验通过后先保存为私人草稿。作者可编辑、撤回、重新提交。管理员可核对版本、批量审核、下架和恢复内容。
- **权限与密钥**　管理员可以按库调整角色和账号状态。个人 API Key 支持设置有效期、换发和撤销。网页传输结束后自动撤销临时密钥。
- **反馈中心**　用户可以补充信息、查看处理记录和未读提醒。平台管理员可回复、添加内部备注、合并反馈，并单独审核拟公开的内容。
- **GitHub 集成**　可选用 GitHub App 创建 Issue、回填链接并轮询关闭和重开状态。默认关闭外发。公开前需人工审核脱敏稿，站内对话和内部备注不会自动发送。
- **工作台与传输**　更新首页和导航，改进上传者归属、版本追踪、批量导出和传输审计。

### 升级提示

先备份两个数据库并停止旧应用和 Worker。从 0.3.1 升级时，先在 atlas_core 执行 010_feedback.sql。从 0.4.0 升级时跳过已执行的 010。随后在 atlas_polymer 执行 012_polymer_visibility.sql，在 atlas_core 执行 011_publication.sql。核对权限与数据后，同时启动同版本的应用和 Worker。

使用旧平台迁移脚本时，通过 ATLAS_ADMIN_USERNAME、ATLAS_BOARD_RELEASE 和 ATLAS_BOARD_API 指定部署环境。生产密钥和归档数据不包含在源码包中。

[升级说明](https://github.com/zleung9/DataLoom/blob/v0.5.1/atlas-platform/README.md) · [传输手册](https://github.com/zleung9/DataLoom/blob/v0.5.1/atlas-platform/TRANSFER.md) · [反馈中心与 GitHub App](https://github.com/zleung9/DataLoom/blob/v0.5.1/atlas-platform/FEEDBACK.md)
