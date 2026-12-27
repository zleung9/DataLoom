# DataLoom 构建与升级

## v0.6.1 迁移说明

v0.6.1 新增四个迁移，均作用于主库（应用使用的 PostgreSQL 库）。前三个只新增表与索引，第四个调整一列的类型：

1. [`migrations/013_postreview.sql`](../migrations/013_postreview.sql)：创建事后审核表 `dl_postreview` 与索引。执行前备份主库并核对表不存在；执行后确认表、索引与 `transfer_jobs` 计数不变。
2. [`migrations/014_resource_tags.sql`](../migrations/014_resource_tags.sql)：创建归类标签表 `dl_resource_tags`、索引与 7 条初始标签（高分子、大语言模型、单分子、分子筛、电池、硅基高分子、其它）。
3. [`migrations/015_metadata_resolver.sql`](../migrations/015_metadata_resolver.sql)：创建联网识别队列表 `dl_meta_queue`、缓存表 `dl_meta_cache`、出站审计表 `dl_meta_audit` 与配置表 `dl_flags`；写入 `metadata.resolve.level=0`、`metadata.resolve.mailto=''`、`metadata.match.threshold=0.92` 三个初值。迁移后默认关闭，不产生出站请求。

4. [`migrations/016_transfer_bytes.sql`](../migrations/016_transfer_bytes.sql)：把 `transfer_events.bytes` 从 `integer` 改为 `bigint`，使超过 2 GiB 的导出归档能写入传输审计。ORM 模型早已按 `BigInteger` 声明，旧库的表结构未同步。回滚脚本会先检查是否存在超过 `integer` 上限的记录，存在时拒绝回滚。

按 013、014、015、016 顺序在 `011`、`012` 之后执行，四个都在同一主库；已有迁移不重放。回滚脚本位于 `migrations/rollback/`，回滚前先导出 `dl_postreview`、`dl_resource_tags` 与 `dl_meta_audit`：删除表会丢失审核结论、标签清单与出站审计，已直发资源仍保持发布状态；已补全的题录保存在 `papers.metadata` 中，回退代码后仍可读。

## 准备受审源码

以下命令从 `atlas-platform` 执行。使用无部署凭据、无生产网络的独立环境，准备 Python 3.11 或以上版本、uv、Node.js、Git。版本取自 `pyproject.toml`。在干净的候选提交上运行以下命令，输出留在仓库以外的受控目录。

```sh
uv sync --frozen --extra test
.venv/bin/python -m scripts.check_candidate > "$EVIDENCE/candidate.json"
```

检查命令核对版本、依赖锁、中文日志、工作树、敏感文件类型、文档覆盖和静态资源完整性，运行 Python 和 Node.js 基础回归，输出相对路径、文件 SHA-256 摘要、运行时清单摘要及提交。仅在无生产凭据的只读构建任务执行，不授予仓库写入权限。文件检查是辅助措施。公开前仍须逐项检查完整历史、差异、合成样本、许可证及最终源码归档，尤其注意不可公开的附件、日志和配置。合并提交变化时重新验证。

基础检查不连接 PostgreSQL。完整回归需要独立安装 pyarrow、Playwright 和本机 Chrome，按各测试条件提供空库后另跑。不要传入现有数据库、用户数据或生产凭据。

```sh
.venv/bin/pytest -q -rs
node --test tests/test_web_key.mjs tests/test_feedback060.mjs
uv lock --check
.venv/bin/python scripts/check_feedback060.py --port "$TEST_PG_PORT" --out "$EVIDENCE/normal"
.venv/bin/python scripts/check_feedback060.py --port "$TEST_PG_PORT" --miss-notify --out "$EVIDENCE/no-notify"
```

`FEEDBACK_TEST_URL` 使用 `/tmp/` 下本地套接字和 `fbcheck` 前缀。`FEEDBACK060_TEST_URL` 和 `WORKER_TEST_URL` 分别使用 `feedback060_`、`worker_` 前缀和 `127.0.0.1`。均为 `postgresql+psycopg` 连接，每轮使用不同空库。性能脚本仅限本机非默认端口的独立测试实例，使用合成账户和模拟 GitHub。另按脚本的隔离要求执行 `check_transfer.py`、`check_ui.py`、`check_publication_browser.py` 和文档浏览器测试。核实所有跳过项。

## 固定构建输入

部署前由独立审核者核准唯一公开提交，核验远端提交与已测试提交一致。构建机仅使用其归档。以下示例要求 `PUBLIC_SHA` 来自受保护的审批记录，`BUILD_DIR` 是专用空目录，`BASE_IMAGE` 是已验证的固定基础镜像。禁止从运行时的默认分支猜测提交。

```sh
set -eu
test "$(git rev-parse --verify "${PUBLIC_SHA:?}^{commit}")" = "$PUBLIC_SHA"
git archive --format=tar -o "${BUILD_DIR:?}/source.tar" "$PUBLIC_SHA" -- .
mkdir "$BUILD_DIR/input"
tar -xf "$BUILD_DIR/source.tar" -C "$BUILD_DIR/input"
docker build --build-arg BASE_IMAGE="${BASE_IMAGE:?}" --build-arg DATALOOM_REVISION="$PUBLIC_SHA" \
  --iidfile "$BUILD_DIR/image.id" -t "dataloom:$PUBLIC_SHA" "$BUILD_DIR/input"
```

若基础镜像未预装依赖，使用已验证的离线依赖源并加 `--build-arg INSTALL_DEPS=1`。核对依赖实际版本、`python -m pip check` 和运行时测试，保留基础镜像及最终镜像摘要。Dockerfile 将 `pyproject.toml` 和应用源码复制进镜像，生成 `/app/build.json`。本地运行默认标记 `development`，禁止用这个标记验收正式部署。核对镜像修订标签、元数据和实际服务版本。若部署端沿用 Compose 构建，显式传入 `DATALOOM_REVISION`，同样固定上下文和基础镜像。应用与 Worker 优先共用同一已验收镜像，使用单独的受限覆盖文件将两个服务的 image 固定到该制品。

## 变更窗口与回退

1. 保留应用、后台进程和数据库三个常驻服务。先核对实际项目名、全部 Compose 覆盖文件、只读归档、组权限、密钥环、存储、精确来源设置和队列。备份两个数据库、配置、密钥环和存储，另存旧镜像与依赖。停写或建立一致快照，在独立环境恢复并比对行数、序列、文件摘要、密钥可读性、授权、审批和在途任务。验证失败则停止切换。
2. 从 0.5.1 升级复用已有 010 至 012 结构；升级到 0.6.1 时另执行 013，见上文迁移说明。不重放旧脚本。保留待审、正在发送与待核对记录，避免中断打包和发布，确认排空或取得交接后才更新。两个 GitHub 功能默认关闭。核对[反馈手册](../FEEDBACK.md)和[发布手册](release.md)，两套身份、开关和授权分别管理。
3. 取得部署授权后，在已核验的项目及完整覆盖文件组合下运行 `docker compose config --quiet`，再使用 `up -d --no-deps --no-build atlas-app atlas-worker`。不操作数据库容器，不覆盖现场配置。检查服务健康、后台启动版本和任务进度，复查挂载及队列。通过真实用户入口核对首页、`/healthz`、`/openapi.json`、`/docs`、实际加载的静态资源及代表性只读业务。保持来源校验，禁止增加通配策略。
4. 业务或权限异常时暂停相关写入与外发，停发布调度并按发布手册撤销未发布任务。恢复原来的服务镜像和配置，保持新数据及任务，旧 Worker 禁止消费新版外发队列。重新核对读写兼容、授权、任务和存储。若仅文档异常，可恢复经验证的同源文档和配套资源。出现新写入后禁止以旧备份覆盖现库。GitHub 不可用时保留站内服务及未完成任务，先核对再恢复。

## 从生产验收到正式发布

仅受控部署账户可运行此步骤。验收程序需将原始校验结果保存在受限存储，并原子写入 `DEPLOY_EVIDENCE/<版本>.json`，例如版本号 `0.6.0`。该目录使用独立绝对路径，权限 0700，文件 0600，不向应用、普通构建或外部请求开放。`RELEASE_SOURCE`、`RELEASE_RECEIPTS`、`RELEASE_STATE` 见[发布配置](release.md)。所有记录必须来自真实观测与授权审批。不得直接接受客户端上报的通过标记。

| 必需字段 | 值或来源 |
|---|---|
| `event`、`environment`、`result` | 仅 `formal_release`、`production`、`accepted`。重启、重建、回退和内容审核不写该记录 |
| `repository_id`、`version`、`sha` | 数字 1506950902、无 v 前缀三段版本、已审公开提交的完整 40 位标识 |
| `image_digest`、`notes_sha256` | 两容器实际使用的同一不可变制品摘要 `sha256:` 加 64 位小写十六进制，固定提交对应的正文摘要取 `scripts.release check` 第二列 |
| `evidence`、`accepted_at` | 受控验收档案编号（1 至 100 位字母、数字、下划线或连字符）和验收完成的 Unix 整秒 |
| `sites` | `candidate`、`public`、`deployed`、`app`、`worker` 各自实测 `sha`、`runtime_sha256`。后两项另含 `image_digest` 和 `version` |
| `checks` | `health`、`openapi`、`static`、`worker`、`jobs`、`mounts`、`migrations`、`read_only_smoke`、`backup_restore`、`review`、`release_authorization` 分别取自验收与审批系统。必须全部为 `pass` |

五处以相同规则独立收集 `apps/` 全部文件和 `pyproject.toml`，路径相对项目根目录，使用正斜杠。排除解释器生成的 `__pycache__`，不跟随符号链接。对每个文件计算 SHA-256 十六进制值，将路径到摘要的字典交给 `scripts.accept_build.digest`。不能复制候选值代替现场实测。分别保存完整清单与差异，另查仓库其他文件、镜像生成的 `build.json`、部署端私有配置和挂载。验收程序须拒绝未解释的缺失、额外文件或差异。

用独立受审脚本对候选、远端固定提交的归档、实际部署目录及两个容器分别取证。以下示例中 `PROBE` 是受审 `scripts/runtime_manifest.py` 的绝对路径，输出仅留在内部。容器使用实际项目名和全部覆盖配置，另从运行时查询镜像身份。

```sh
python -B "$PROBE" > "$EVIDENCE/candidate-runtime.json"
(cd "$PUBLIC_EXTRACT" && python -B "$PROBE") > "$EVIDENCE/public-runtime.json"
(cd "$DEPLOY_ROOT" && python -B "$PROBE") > "$EVIDENCE/deployed-runtime.json"
for service in atlas-app atlas-worker; do
  docker compose exec -T -w /app "$service" python -B - < "$PROBE" > "$EVIDENCE/$service.json"
  docker inspect --format '{{.Image}}' "$(docker compose ps -q "$service")"
done
```

验收系统在记录落盘后调用以下命令。只有验收和发布权限均齐备时才交给发布工具。

```sh
python -m scripts.accept_build "$VERSION" --check-only
python -m scripts.accept_build "$VERSION"
python -m scripts.release run "$VERSION"
```

首条只读，第二条验证并登记，退出码 4 表示证据不完整、权限不符或存在冲突。最后一条仍受独立开关限制。验收后登记前中断可重新执行前两条，已写回执会由受权的定时补偿任务接续。撤销记录阻止回退后自动追发。不要直接编辑队列。按发布手册复核正式链接、标签、正文和 Latest。发布失败保留已上线版本，单独恢复发布。

## 从 0.6.0 升级到 0.6.1

1. 依赖：文献题录识别新增 `pypdf`（BSD，纯 Python，无需系统库）。`pyproject.toml`、`requirements.txt` 和 `uv.lock` 已同步声明；基础镜像未预装依赖时，用 `--build-arg INSTALL_DEPS=1` 从已验证的离线源安装。
2. 迁移：在主库依次执行 `013_postreview.sql`、`014_resource_tags.sql`、`015_metadata_resolver.sql`、`016_transfer_bytes.sql`。前三个只新增表与索引，第四个把 `transfer_events.bytes` 扩为 `bigint`；已有迁移不重放。执行后核对 `dl_postreview` 为空、`dl_resource_tags` 恰有 7 条标签、`dl_flags` 恰有 3 条配置且级别为 0。
3. 开关：联网识别上线默认 L0（关闭）。平台管理员在“内容审核”→“题录联网识别”切换到 L1 或 L2 后才产生第一个出站请求；切换前建议填好联系邮箱。切换即时生效，无需重启应用或 Worker。关闭级别后保留已补全题录，Worker 不再发起查询；已排队的任务会标记为 skipped。
4. 网络：只需从部署容器放通 `api.crossref.org:443`、`export.arxiv.org:443`、`api.datacite.org:443`。客户端不允许跟随重定向，也不接受请求参数提供的地址。若出口需要代理，配置 `HTTPS_PROXY`，不要用 `NO_PROXY` 放行任意目标。
5. 回滚：代码回滚到 v0.6.0 镜像即可；数据回滚前先导出 `dl_postreview`、`dl_resource_tags` 与 `dl_meta_audit`，再执行 `migrations/rollback/015_metadata_resolver.sql`、`rollback/016_transfer_bytes.sql`、`rollback/014_resource_tags.sql` 与 `rollback/013_postreview.sql`（016 在存在超大记录时拒绝回滚）。文献题录与标签字段位于既有 JSONB 元数据中，回滚镜像后仍可读。
6. 验收：上传数据集并在校验后确认直接可见，管理员在内容审核页通过或不通过（不通过应下架并回到草稿）；上传带完整题录和不带题录的合成 PDF，核对题录自动识别、标签必选、多篇逐篇结果和“我的资源”单行展开；标签写接口须用普通账号复核 403。联网识别另按 L0 无审计、L1 命中覆盖、断网不影响发布三步核对。
## v0.6.2 迁移说明

v0.6.2 为反馈中心增加 GitHub Issue 关联与状态快照字段，保留已有反馈、事件和 Worker 任务。平台不会把 GitHub 评论写回数据库。

1. 备份主库并确认旧 Worker 没有正在修改反馈记录。
2. 在应用使用的主库执行 [`migrations/017_feedback_issue_snapshot.sql`](../migrations/017_feedback_issue_snapshot.sql)。该迁移只新增列和索引，可重复执行。
3. 配置受控智能体身份。推荐设置 `FEEDBACK_AGENT_KEY`，或使用 purpose 为 `feedback-agent` 且带 `feedback:agent` 权限的服务 API Key。普通用户会话不能调用绑定和状态接口。
4. 升级应用后先在隔离库验证创建、列表、详情、绑定幂等、错误仓库、重复绑定、越权和状态变化，再进行只读现场核对。

回滚时停止新的状态写入并保留反馈记录。只有确认没有依赖新字段的运行版本后，才评估执行 [`migrations/rollback/017_feedback_issue_snapshot.sql`](../migrations/rollback/017_feedback_issue_snapshot.sql)。
