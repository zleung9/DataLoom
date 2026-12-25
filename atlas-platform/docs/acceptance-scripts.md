# v0.6.1 验收脚本运行说明

适用版本：v0.6.1 及以后。脚本只使用合成账户、合成文件和 `/tmp` 下的临时 PostgreSQL，
禁止传入生产库、生产地址或真实资料。三个脚本都要求迁移 `001` 至 `014` 已执行；
`check_transfer.py` 还需要 Polymer 库的 `datasets`、`files`、`versions`、`version_files`、
`entity_terms` 表和迁移 `007`、`012`。

## 隔离环境

1. 用 `pgserver`（或同版本的独立 PostgreSQL）在 `/tmp` 下建立数据目录，创建
   `atlas_checkNNNN` 与 `atlas_checkNNNN_polymer` 两个空库。
2. 在核心库依次执行 `migrations/001` 至 `014`（跳过仅属于 Polymer 库的 `007`），
   在 Polymer 库建立目录表后执行 `007_polymer_batches.sql` 与
   `012_polymer_visibility.sql`。
3. 设置环境变量（连接串使用 Unix socket，主机名留空）：

```bash
export DATABASE_URL="postgresql+psycopg://postgres@/atlas_checkNNNN?host=/tmp/...&port=5432"
export POLYMER_DATABASE_URL="postgresql+psycopg://postgres@/atlas_checkNNNN_polymer?host=/tmp/...&port=5432"
export ATLAS_STORAGE_ROOT="/tmp/transfer-checkNNNN"
export ATLAS_KEYRING_FILE="/tmp/.../ring.json"
```

`ATLAS_STORAGE_ROOT` 必须以 `/tmp/transfer-` 开头。密钥环文件格式见
`apps/api/services/keyring.py`；只用于隔离验收。

## 命令

```bash
cd atlas-platform
.venv/bin/python -m scripts.check_ui
PYTHONPATH=.:scripts .venv/bin/python -m scripts.check_transfer
DATALOOM_QA_BASE=http://127.0.0.1:39805 \
DATALOOM_QA_PASSPHRASE='合成口令' \
QA_SCREENSHOTS=/tmp/qa-browser \
.venv/bin/python scripts/check_publication_browser.py
```

浏览器脚本需要一个一次性、已灌入合成账号的 QA 实例：`demo0` 为平台管理员，
`demo1` 至 `demo3` 为普通账号且共用同一口令；入口必须是回环地址。实例还需设置
`ATLAS_HTTP_ORIGIN` 等于该回环入口，否则个人密钥管理会按设计返回 403。

## 覆盖的新行为

- `check_ui.py`：`validate` 后直接 `published`、`autopublish` 事件、
  `dl_postreview.status='pending'`；普通用户事后审核 403；管理员 `postapprove`
  不新增资源或版本；`postreject` 必填原因、资源从 live 视图消失、任务回 `draft`
  且作者可见原因；原有版本归属、格式筛选、分页前过滤、字节预览和密钥作用域。
- `check_transfer.py`：并发 `validate` 只产生一份资源；事后审核权限与幂等；
  陈旧 `base_version` 在 validate 阶段拒绝；历史 `review` 任务仍可按旧路径
  `publish`；文献标签必选、题录 `detected`/`source` 落库、我的资源字段；
  分片续传、SHA 校验、ZIP、Range、隔离与审计。
- `check_publication_browser.py`：标签必选、两篇 PDF 逐篇入库、题录预览单行、
  键盘展开、390 像素无横向滚动、管理员批量 `postreject` 与单个 `postapprove`、
  作者侧看到打回原因。

失败步骤必须修复后重跑。跳过项、未覆盖项和真实缺陷分别记录，不能用历史通过次数代替本轮证据。
