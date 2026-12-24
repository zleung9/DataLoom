# DataLoom

在工作台打开「API 文档」或访问同源 `/docs`，按任务搜索应用程序编程接口（API）。版本来自 `pyproject.toml`。参见[构建与升级](docs/upgrade.md)、[反馈管理员手册](FEEDBACK.md)和[发布管理员手册](docs/release.md)。

注册后为普通账户，默认三库读写。用户在[我的资源](http://127.0.0.1:28803/#/mine)编辑草稿、主动申请发布或撤回。管理员在[内容审核](http://127.0.0.1:28803/#/review)核验快照，在[用户管理](http://127.0.0.1:28803/#/users)管理各库授权。禁止访问、只读、读写、管理员分别映射 none、viewer、contributor、admin。启用状态独立保存，平台管理员和本人受保护。详见 [传输手册](TRANSFER.md)。

## 已完成

- 统一 API 进程的基础骨架
- 内置用户注册和登录
- 角色范围 `member`、`contributor`、`admin`
- 按模块授予的 API Key 作用域
- API Key 通过 SHA-256 摘要鉴权，新个人密钥另存认证加密副本。[配置与轮换](KEYS.md)
- 所有文件上传和下载都经过 API Key 鉴权
- 文件校验和计算
- 每次传输的不可变审计记录
- PostgreSQL、对象存储和后台 Worker 的最小 Compose 部署
- 旧平台归档不随公开版本发布

## 本地运行

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -e '.[test]'
uvicorn apps.api.main:app --reload
```

默认使用 `./atlas.db` 和 `./storage`，便于先验证迁移逻辑。

## API Key 示例

文件传输必须使用：

```http
Authorization: Bearer ak_live_...
```

创建第一个 API Key 需要先登录并使用登录令牌调用创建接口。个人密钥创建和回看要求本人会话，内网例外详见 KEYS.md。网页传输使用单独申请的短时密钥。

## 迁移顺序

1. 导入用户和模块元数据
2. 导入 Polymer 数据并保留原文件校验值
3. 导入 Literature 目录、索引和全文文件
4. 导入 Bench 快照和评测提交
5. 将旧接口挂到统一 API 路由
6. 进行只读比对后切换流量

Keycloak 的 Argon2 凭据会保留在内置用户系统中，并由迁移平台验证。新创建的账户使用本地 scrypt 格式。管理员仍然可以在新平台容器中运行以下命令为账户设置新 passphrase：

```bash
python /migration/set_passphrase.py example-user
```

## 从 0.3.1 或 0.4.0 升级

完成双库备份与恢复验证，停止旧 Worker 和应用。从 0.3.1 升级时先在 atlas_core 执行一次 migrations/010_feedback.sql。在 atlas_polymer 运行 migrations/012_polymer_visibility.sql，在 atlas_core 运行 migrations/011_publication.sql。两个编号用于独立数据库。检查 dl_grants、三库 live_ 视图计数和旧任务，再同时启动新版服务。SQLite 仅用于基础账户测试。回退时暂停写入保留新增数据，禁止旧 Worker 处理新版任务。仅在无新写入的窗口可对原授权使用 migrations/rollback/011_grants.sql，保留新增字段与历史记录。出现下架、修订或新注册后应优先使用兼容新版模型的修复镜像。
