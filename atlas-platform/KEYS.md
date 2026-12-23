# DataLoom 0.5.1 个人密钥运维

在 [密钥管理](http://127.0.0.1:28803/#/keys) 选择必要权限。默认 30 天，接受 1 至 3650 的整数。空值、非整数及超限值返回 422。仅摘要的旧密钥无法还原，可换发。换发使用 replace_id，新密钥加密并回读成功，同一事务撤销旧密钥。需要并行迁移脚本时可单独创建一把，验证新脚本后撤销旧密钥。剪贴板受限时系统选中文本供手动复制。请尽快隐藏。

## 传输边界

默认仅允许 HTTPS。仅在隔离网络中按需设置 ATLAS_HTTP_ORIGIN 启用指定站点的 HTTP 例外。HTTP 不提供保密、完整性或服务器身份保证，内网链路上的监听者可能取得登录凭据和密钥。Host 和 Origin 校验不能代替网络隔离。沿用现有内网边界，禁止对公网开放。部署可信 TLS 后删除 docker-compose.migration.yml 中的 ATLAS_HTTP_ORIGIN 并仅重建 atlas-app。默认禁用代理头。使用代理终止 TLS 时只信任受控网关并清除客户端转发头。重新经 HTTPS 登录，再确认普通 HTTP 会话不能回看。参见 [OWASP](https://cheatsheetseries.owasp.org/cheatsheets/REST_Security_Cheat_Sheet.html#https)。

- POST `/api/v1/auth/api-keys` 接受 `scopes` 和可选的 `expires_in_days`，兼容原 `name`。网页短时密钥使用 `temporary=true` 和单一下载或上传权限，10 分钟内有效，传输后主动撤销。
- GET `/api/v1/auth/api-keys` 仅返回本人个人密钥的元数据。POST `/api/v1/auth/api-keys/{id}/reveal` 仅接受本人登录会话，限 HTTPS 或上述内网例外。响应禁止缓存，禁止记录返回体。DELETE `/api/v1/auth/api-keys/{id}` 撤销本人密钥。浏览器使用等效的 POST /api/v1/auth/api-keys/{id}/revoke，兼容限制 DELETE 的链路。
- 核心库 `key_events` 按用户、密钥内部编号、操作及时间记录创建、回看和撤销。传输继续记入 `transfer_events`。禁止将密钥粘贴到工单、日志、URL 或截图。

## 升级和回退

升级前核对代码、数据库及存储快照。在 PostgreSQL 核心库执行 `migrations/009_personal_keys.sql` 后再启动新应用。旧版整日有效期及无限期记录保留为个人密钥，按约 10 分钟的有效时长和唯一传输作用域共同识别历史网页密钥。保留全部摘要和状态。旧版本回退时恢复上一版镜像和配置，保留新增列和表，避免覆盖期间新增的数据。重新升级前复核回退期间新签发的短时记录。

## 备份、恢复与轮换

- 应用以只读方式挂载 `atlas-keyring` 卷，`ATLAS_KEYRING_FILE` 指向 `/run/atlas-keys/ring.json`。只有应用运行用户需要读取，禁止放进镜像、仓库或数据库。文件包含活动版本 `active` 及版本映射 `keys`，每个值为 32 字节独立安全随机数的标准 Base64 编码。权限 0400，独立保管受控备份。程序不会自行创建密钥，缺失或校验失败返回 503。
- 恢复时先从受保护的备份还原所有版本到专用卷，核对所有者、权限和版本，使用隔离测试身份检查回看。不能为缺失版本生成同名替代值。丢失主密钥时原摘要仍能鉴权，无法回看的用户需主动换发。
- 轮换时备份核心库和独立密钥卷，新增随机版本并切换 active，原子替换文件且保留旧版本。用运行中的应用容器执行 `python -m apps.api.services.rotate_keys`。程序在事务内重加密并复核摘要，异常回滚，再次运行应返回 0。确认历史备份仍配有各自旧版本后再安排下线。不要在轮换期间更改密钥文件。

## 单元格接口

GET `/api/v1/polymer/files/{fid}/preview?version=1&offset=20` 返回第 21 条开始的摘要与同形布尔矩阵 `truncated`。追加 `&column=1` 可读取第 21 条第二列完整的 `value`。行、列从 0 起算，不含表头。两者均校验文件大小和 SHA-256，需 polymer:download 并记录传输。预览最多前 32 列，每页 20 条，末页起点 10000。

安全参考见 [OWASP Secrets Management](https://cheatsheetseries.owasp.org/cheatsheets/Secrets_Management_Cheat_Sheet.html) 和 [OWASP REST Security](https://cheatsheetseries.owasp.org/cheatsheets/REST_Security_Cheat_Sheet.html)。
