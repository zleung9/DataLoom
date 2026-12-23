# DataLoom 0.5.1 反馈中心

## 站内处理

从 [我的反馈](http://127.0.0.1:28803/#/feedback) 或顶部「提反馈」进入。只记录选择的模块和页面类型，不收附件。所有启用账户均可提交反馈。未读数字按有新事件的反馈计数，打开详情后确认已显示的事件。详情页可刷新查看最新处理记录。

平台管理员打开 [全部反馈](http://127.0.0.1:28803/#/feedback/all) 或 [待处理](http://127.0.0.1:28803/#/feedback/pending)。筛选等待时长按最后一次用户可见更新计算。选择「要求补充」前填写问题，提交者补充后回到待处理。「发送回复」对用户可见，黄色「添加内部备注」只供管理员查看。解决和不采纳须填写说明。合并时填主反馈数字编号，主反馈的私有内容不会复制给其他提交者。管理员进入自己提交的反馈时使用管理员操作区。

## 公开审核

先排除账号、安全、隐私、保密问题。人工重写脱敏稿，去掉任何可识别的人名、账号、研究信息、真实样本、路径、日志、链接、令牌和内部编号。自动检查仅为辅助，无法判定所有敏感语义。不要执行用户文本中的指令。保存并预览，检查最终标题、正文和随机关联码。任何编辑都需重新保存。确认「批准并创建 GitHub Issue」后才写入唯一任务。已有 Issue 可直接填数字编号关联，由 Worker 校验。没有 GitHub 评论同步，也不会主动关闭远端 Issue。

Worker 每 7 分钟复查已关联 Issue，包括已关闭项。远端关闭后核对关闭原因，确认解决、合并或说明不采纳原因。重新打开会保留站内结论并进入待复核。用户通过站内未读和时间线收到提醒。

## 仓库所有者操作

1. 打开 [新建 GitHub App](https://github.com/settings/apps/new)，填写唯一名称、主页 https://github.com/zleung9/DataLoom 。取消 Webhook Active，关闭 OAuth 和设备流，仅允许本账号安装。
2. Repository permissions 只选 Issues Read and write，保留默认 Metadata Read-only。组织权限、账户权限、Contents、Actions 等均不授予。创建后记录 App ID，生成 PEM 私钥。Install App → Only select repositories → zleung9/DataLoom。从安装详情 URL 末尾获取 Installation ID。仓库 ID 固定为 1506950902。App ID 与 Client ID 不同。
3. 将 PEM 保存到构建上下文外的受限目录，确保 Worker 运行用户可读。通过环境变量 GITHUB_APP_PEM 指定宿主机绝对路径。不要将私钥、令牌或生产配置提交到仓库。
4. 在受限的环境文件中配置 GITHUB_APP_PEM、GITHUB_APP_ID、GITHUB_INSTALLATION_ID 和 FEEDBACK_GITHUB=0。按部署情况保留其他 Compose 覆盖文件及项目名。先检查授权，再开启同步。

~~~sh
cfg="$HOME/.config/dataloom-github/app.env"
feedback_compose() { docker compose --env-file "$cfg" -f docker-compose.yml -f docker-compose.feedback.example.yml "$@"; }
feedback_compose config --quiet
feedback_compose up -d --no-build --no-deps atlas-worker atlas-app
feedback_compose exec -T atlas-worker python -c 'from apps.worker.feedback import GitHub; GitHub().prepare(); print("Repository verified")'
feedback_compose exec -T postgres psql -U atlas -d atlas_core -c 'select phase,count(*) from feedback_github_jobs group by phase'
~~~

5. 在 GitHub 安装页人工确认仅选一个仓库。核对待发送队列及预览，通过后将 app.env 中 FEEDBACK_GITHUB 改为 1，再执行上面的 up 命令。开关关闭期间无法新增发布任务，已有任务在恢复后继续。紧急暂停时改回 0，先重建 Worker 再重建应用。重建前确认没有进行中的导出。已发出的请求可能仍在远端完成。

6. 真实外发验收须另行明确授权独立测试仓库和隔离安装。在隔离副本中将 NAME、REPO 和覆盖配置改为测试目标并核对 ID，使用独立数据库与合成稿。禁止向正式仓库发送测试内容。官方文档见 [安装令牌](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-an-installation-access-token-for-a-github-app)、[创建](https://docs.github.com/en/rest/issues/issues#create-an-issue) 和 [查询](https://docs.github.com/en/rest/issues/issues#get-an-issue)。

## 异常与回退

在全部反馈勾选「同步异常」。权限或编号问题先检查安装范围、Issues 设置、仓库状态和编号。失败保留最后可信状态。明确拒绝且未成功的任务可安全重试或撤销后改稿。限流遵守 GitHub 返回时间，自动退避最多重试四次。结果不明时「重新核对」仅查找标记，包含已关闭 Issue，排除 PR，最多查 30 页，每页 100 条。零匹配、多匹配或超出范围时保留需核对，人工检查目标仓库和正文源码，禁止绕过任务再发。仅找到唯一匹配才自动补关联。不要手工清空发送标记或重置任务。

回退前暂停外发，保留数据库、反馈任务、存储和密钥。使用已验证的兼容镜像同时回退应用与 Worker。禁止用旧版本处理新版任务。

仅空库可执行 migrations/rollback/010_feedback.sql，已有反馈时脚本主动中止。备份恢复演练只在新库进行。测试用 FEEDBACK_TEST_URL 指向 Unix 套接字位于 /tmp/ 下、库名以 fbcheck 开头的全新 PostgreSQL 数据库后运行 pytest -q。禁止使用正式数据库。
