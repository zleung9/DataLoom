# Atlas Platform

这是四个平台合并后的第一阶段代码基线。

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
- 原有四个仓库保存在 `components/`，用于逐模块迁移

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

创建第一个 API Key 需要先登录并使用登录令牌调用创建接口。个人密钥创建和回看需要可信 HTTPS 登录。网页传输使用单独申请的短时密钥。

## 迁移顺序

1. 导入用户和模块元数据
2. 导入 Polymer 数据并保留原文件校验值
3. 导入 Literature 目录、索引和全文文件
4. 导入 Bench 快照和评测提交
5. 将旧接口挂到统一 API 路由
6. 进行只读比对后切换流量

Keycloak 的 Argon2 凭据会保留在内置用户系统中，并由迁移平台验证。新创建的账户使用本地 scrypt 格式。管理员仍然可以在新平台容器中运行以下命令为账户设置新 passphrase：

```bash
python /migration/set_passphrase.py "$ATLAS_ADMIN_USERNAME"
```
