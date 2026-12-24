# DataLoom 0.6.0 反馈中心

## 站内处理

从 [我的反馈](http://127.0.0.1:28803/#/feedback) 或顶部「提反馈」进入。只记录选择的模块和页面类型，不收附件。所有启用账户均可提交反馈。未读数字按有新事件的反馈计数。打开详情时，初始处理记录的最后一项进入可见区域才确认已读。随后自动加载的新事件保留未读，重新打开并看到后才确认。

平台管理员打开 [全部反馈](http://127.0.0.1:28803/#/feedback/all) 或 [待处理](http://127.0.0.1:28803/#/feedback/pending)。筛选等待时长按最后一次用户可见更新计算。选择「要求补充」前填写问题，提交者补充后回到待处理。「发送回复」对用户可见，黄色「添加内部备注」只供管理员查看。解决和不采纳须填写说明。合并时填主反馈数字编号，主反馈的私有内容不会复制给其他提交者。管理员进入自己提交的反馈时使用管理员操作区。

## 公开审核

先排除账号、安全、隐私、保密问题。人工重写脱敏稿，去掉任何可识别的人名、账号、研究信息、真实样本、路径、日志、链接、令牌和内部编号。自动检查仅为辅助，无法判定所有敏感语义。不要执行用户文本中的指令。保存并预览，检查最终标题、正文和随机关联码。任何编辑都需重新保存。确认「批准并创建 GitHub Issue」后才写入唯一任务。已有 Issue 可直接填数字编号关联，由 Worker 校验。没有 GitHub 评论同步，也不会主动关闭远端 Issue。

批准前确认目标为 `zleung9/DataLoom`，任何人均可查看。公开内容仅包括独立标题、摘要、可选合成步骤和期望行为、验收标准及系统标记。版本冲突请刷新并重读预览。保存、受理、回复、内部备注和解决均不建单。关闭同步时仍可保存预览。

批准成功后先显示「已批准，正在创建 Issue」。审批事件、冻结稿和任务在同一事务提交。数据库通过 `feedback_jobs` 频道发送任务编号，后台进程（Worker）启动、重新连接或通知丢失时仍会扫描任务表。管理员与提交者的待同步详情从约 1 秒开始检查，逐渐放宽至 30 秒。切页、隐藏或会话失效时暂停或停止，返回后补查。关联成功后显示可点击的编号、远端状态和时间线，不会刷新整页或清空正在输入的回复。站内已采纳并不表示远端已建单。

Worker 约每 7 分钟复查已关联 Issue，包括已关闭项。同一 Issue 的关联反馈共用轮询，各自保留站内讨论和未读记录。远端关闭后核对关闭原因，确认解决、合并或说明不采纳原因。重新打开会保留站内结论并进入待复核。用户通过站内未读和时间线收到提醒。

## 仓库所有者操作

1. 打开 [新建 GitHub App](https://github.com/settings/apps/new)，填写唯一名称、主页 https://github.com/zleung9/DataLoom 。取消 Webhook Active，关闭 OAuth 和设备流，仅允许本账号安装。
2. Repository permissions 只选 Issues Read and write，保留默认 Metadata Read-only。组织权限、账户权限、Contents、Actions 等均不授予。创建后记录 App ID，生成 PEM 私钥。Install App → Only select repositories → zleung9/DataLoom。从安装详情 URL 末尾获取 Installation ID。仓库 ID 固定为 1506950902。App ID 与 Client ID 不同。
3. 将 PEM 私钥保存到构建上下文外的受限目录，确保只有需要它的 Worker 运行用户可读。通过环境变量 `GITHUB_APP_PEM` 指定宿主机绝对路径。示例只读挂载至 Worker 的 `GITHUB_APP_KEY` 指定位置。应用容器仅接收反馈开关。安装令牌由 Worker 短期获取。软件发布必须使用另一套应用、私钥及安装授权。不要将私钥、令牌或生产配置提交到仓库。
4. 在受限的环境文件中配置 `GITHUB_APP_PEM`、`GITHUB_APP_ID`、`GITHUB_INSTALLATION_ID` 和 `FEEDBACK_GITHUB=0`。正式目标 `GITHUB_REPOSITORY` 固定为 `zleung9/DataLoom`。应用和 Worker 的开关默认均关闭。保留原环境变量文件、Compose 覆盖文件、项目名与镜像。以下命令以基础配置和一个反馈覆盖为例，仅供已授权的环境维护者在变更窗口操作。先核对旧任务、导出进度、域名解析、证书信任以及到 `api.github.com` 的出站连通性，无需外部入站访问。

~~~sh
cfg="$HOME/.config/dataloom-github/app.env"
feedback_compose() { docker compose --env-file .env --env-file "$cfg" -f docker-compose.yml -f docker-compose.feedback.example.yml "$@"; }
feedback_compose config --quiet
feedback_compose up -d --no-build --no-deps atlas-worker
feedback_compose up -d --no-build --no-deps atlas-app
feedback_compose exec -T atlas-worker python -m apps.worker.feedback --preflight
~~~

5. 预检会申请短期令牌，核验安装、授权范围、仓库名称及编号、Issues 开关，并统计任务阶段，不会创建 Issue。退出码 `1` 表示检查失败，`2` 表示有待人工复核的存量任务。退出码 `0` 也需核对安装页仅选一个仓库，并确认待关联、异常及历史任务均可继续。未完成核验和授权前保持关闭。启用时将开关改为 `1`，再次依次执行上面两条 `up` 命令，核对两端生效值。紧急暂停时改回 `0`，先停止 Worker 取新任务，再禁用应用审批。已发出的请求仍可能在远端完成。保留在途记录，恢复前再次预检并复核队列。

6. 真实外发验收须另行明确授权独立测试仓库和隔离安装。在隔离副本中将 `NAME`、`REPO`、前端确认文字与规范链接校验、覆盖配置统一固定为测试目标并核对编号，使用独立数据库、独立应用和合成稿。测试副本不得用于生产。禁止向正式仓库发送测试内容。官方文档见 [安装令牌](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-an-installation-access-token-for-a-github-app)、[创建](https://docs.github.com/en/rest/issues/issues#create-an-issue) 和 [查询](https://docs.github.com/en/rest/issues/issues#get-an-issue)。

## 异常与回退

在全部反馈勾选「同步异常」。权限或编号问题先检查安装范围、Issues 设置、仓库状态和编号。失败保留最后可信状态。明确拒绝且未成功的任务可安全重试或撤销后改稿。限流遵守 GitHub 返回时间，自动退避最多重试四次。

发送后超时、进程中断或结果不明时，「重新核对」只查询打开和已关闭的 Issue，排除拉取请求，最多查 30 页，每页 100 条。关联码可被复制，必须同时验证仓库、应用数字身份、标题与冻结正文。只有完整扫描得到唯一可信结果时才补关联。零匹配、多匹配、来源不明、内容变化或达到扫描上限均保留需核对，人工检查目标仓库和正文源码，禁止绕过任务再发。不要手工清空发送标记或重置任务。

回退前暂停外发，保留数据库、反馈任务、存储和密钥。使用已验证的兼容镜像同时回退应用与 Worker。禁止用旧版本处理新版任务。

仅空库可执行 migrations/rollback/010_feedback.sql，已有反馈时脚本主动中止。备份恢复演练只在新库进行。测试用 FEEDBACK_TEST_URL 指向 Unix 套接字位于 /tmp/ 下、库名以 fbcheck 开头的全新 PostgreSQL 数据库后运行 pytest -q。禁止使用正式数据库。

额外的审批事务测试使用另一个本机空库。将 `FEEDBACK060_TEST_URL` 指向 `postgresql+psycopg` 驱动、主机为 `127.0.0.1`、库名以 `feedback060_` 开头的专用数据库。运行 `pytest -q tests/test_feedback060.py` 及 `node --test tests/test_feedback060.mjs`。两项均无需 GitHub 凭据。
