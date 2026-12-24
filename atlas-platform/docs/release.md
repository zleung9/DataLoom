# DataLoom 软件发布

发布命令只在受控部署主机运行。平台和反馈后台不接收发布请求，也不需要发布密钥。默认关闭远端写入。部署授权与发布授权分别核对。以下示例均以受审版本的 `atlas-platform` 为工作目录，使用按锁文件准备好的 Python 3.11 或更高版本环境。

## 发布前检查

在不含部署凭据的开发环境或持续集成任务中运行以下命令。

```sh
python -m scripts.release check 0.6.0
python -m pytest -q tests/test_release.py
```

`check` 只读当前工作树。它核对 `pyproject.toml` 的 `project.version` 与 `uv.lock`，提取仓库根 `CHANGELOG.md` 中唯一的 `## v0.6.0` 或 `## DataLoom v0.6.0` 段。标题可附日期，正文保留三级标题，止于下一条二级标题。统一换行为 LF，去除首尾空白，按 UTF-8 计算 SHA-256 摘要。缺失、重复、空白及常见占位文案会阻止发布。人工复核整段内容可公开，避免把内部材料写入日志。检查输出只有版本和摘要。

## 独立身份与信任边界

1. 创建专用 GitHub App，关闭 Webhook，只在 `zleung9/DataLoom` 安装一次，选择仅指定仓库。只授予 Contents 读写、Metadata 只读。不要添加 Issues、Actions 或 Workflows 写权限。若 GitHub 因工作流差异拒绝写入，请转人工复核受审提交和仓库规则。
2. 使用独立部署账户和受保护的本地文件系统。部署程序和发布工具须来自受审版本，账户不能运行待审分支或外部任务。只有该账户可以写验收回执、队列和运行配置。禁止把这些目录或密钥挂到 Web、反馈后台、通用构建任务，禁止与反馈 App 共用安装或私钥。不可使用个人令牌、浏览器登录态或 Git 连接凭据。
3. 以下为部署账户配置示例。全部使用无符号链接的真实绝对路径，目录权限 `0700`，文件 `0600` 或 `0400`，属主为部署账户或可供其受控读取的系统账户。父目录必须防止其他账户替换子目录。密钥通过受控文件提供。路径和数字仅为示例。

```sh
export RELEASE_STATE=/var/lib/example-release/state
export RELEASE_RECEIPTS=/var/lib/example-release/receipts
export RELEASE_SOURCE=/var/lib/example-release/source.git
export RELEASE_APP_ID=100001
export RELEASE_INSTALLATION_ID=100002
export RELEASE_KEY_FILE=/etc/example-release/key.pem
export RELEASE_ENABLED=0
```

`RELEASE_SOURCE` 是部署端保存的完整可信 Git 对象库，可使用裸库。必须预先包含受审提交及其对象，保留待处理与已发布记录对应的对象。工具不会拉取代码或执行该库中的脚本。`RELEASE_RECEIPTS` 仅放正式回执，`RELEASE_STATE` 是单机持久状态目录，两者分开备份并保证重启后可用。不要在多台机器用独立状态副本并发发布。文件权限与部署账户隔离构成可信来源，公开请求、网页字段和普通构建结果均不得写入这两处。

4. 获准后，在实际部署端执行 `python -m scripts.release probe`。该命令会通过系统域名解析和证书验证连接 `api.github.com`，签发短期安装令牌，核对应用、安装范围、仓库名、公开状态、仓库编号 `1506950902` 和权限。令牌只在内存中使用，不跟随重定向。不会写入仓库。反馈后台需在自己的运行环境独立检查，参见[反馈说明](../FEEDBACK.md)。不要把探测成功当作发布授权或端到端写入测试。

安装记录必须明确列出 Contents 读写、Metadata 只读。GitHub 的[安装令牌响应示例](https://docs.github.com/en/rest/apps/apps?apiVersion=2026-03-10#create-an-installation-access-token-for-an-app)会省略默认 Metadata 字段。因此仅在安装权限完全一致时，短期令牌响应可省略该字段，仍需明确列出 Contents 读写且不得包含额外权限。

## 正式验收与登记

按[升级手册](upgrade.md)完成受审提交、镜像、运行服务和真实入口的生产验收。由部署端执行 `scripts.accept_build` 生成受限回执。恢复验收完成但回执尚未写入的任务时，重新核对原验收清单后执行同一入口。禁止手填回执、修改旧记录或直接复用公开请求。普通推送、预演、测试、失败部署、回滚、同版重建、重启、数据资源发布都不生成正式回执。

```sh
python -m scripts.release dry-run 0.6.0
python -m scripts.release finalize 0.6.0
python -m scripts.release status 0.6.0
```

- `dry-run` 离线核对验收回执、固定提交中的版本、依赖锁和中文正文摘要，不创建任务。它不判断远端冲突。
- `finalize` 重复核对并登记，唯一键为仓库编号和规范版本。只接受高于 `0.5.1` 的三段数字正式版本。受限记录保存环境、版本、完整提交、镜像与正文摘要、验收证据编号和时间、任务状态、尝试次数、重试时间、脱敏原因和发布地址。时间使用 Unix 整秒。登记不调用 GitHub。
- `status` 只读，不传版本时列出全部任务和未登记回执。状态包括 `unregistered` 未登记、`pending` 待发布、`processing` 处理中、`retry` 等待重试、`review` 待核对、`paused` 已暂停、`revoked` 已撤销、`published` 已核验发布。

## 发布与定时补偿

先检查存量任务、确认试验结果、验收状态和正式发布授权。仅在这些条件满足后，将受保护配置中的 `RELEASE_ENABLED` 设为 `1`，从该配置运行以下命令。不要将密钥内容写入命令行。

```sh
python -m scripts.release run 0.6.0
python -m scripts.release audit 0.6.0
python -m scripts.release run 0.6.0
```

`run` 先查远端，仅补缺项。第二次运行遇到已发布记录直接返回。`audit` 使用短期令牌重新读取固定提交、标签、正式发布和 Latest，不修复或改动远端。确认正式链接、标题、正文、标签提交和最新版本后再报告成功。

取得计划任务安装授权后，可让现有系统调度器每五分钟调用一次不带版本号的 `run`。例如部署账户的 cron 可以使用下列配置。示例路径应替换为受保护的运行目录和配置文件，文件只能由可信部署人员写入。无需新增容器、入站端口或常驻进程。

```cron
*/5 * * * * cd /opt/example-release/atlas-platform && . /etc/example-release/environment && .venv/bin/python -m scripts.release run
```

每次扫描会补登记已写入但中断的回执。使用 `flock` 对本机状态目录加排它锁，采用同目录临时文件、同步落盘和原子替换。进程中断后锁自动释放。写入前再次核对回执，恢复 `processing` 先读远端。GitHub 故障只影响发布，保留已上线的业务和全部任务。退出码 `0` 表示命令处理完成，`2` 表示参数无效，`3` 表示暂时故障或仍在退避，`4` 表示需检查配置、暂停或冲突，`5` 表示有待发布任务但开关关闭。批处理返回最大退出码，按 `status` 分项核对，尤其是已撤销的记录。

## 异常处理与回滚

| 情况 | 处理 |
|---|---|
| 权限或安装变化、身份不符、工作流限制 | 停止受影响任务，复查配置与受审提交，重新 `probe`。写入返回 404 也要复核权限。 |
| 标签缺失或存在 | 精确查询和匹配列表确认缺失后才创建轻量标签。已存在则递归解析带注释标签，最终提交必须与回执一致。绝不移动、覆盖或删除标签。 |
| 正文不同、同名草稿、预发布、Latest 异常 | 按标签和有权限的分页列表交叉核对。写入前核对 Latest 与已有最高稳定版本一致，冲突时转人工处理。只创建标题为 `DataLoom vX.Y.Z` 的公开正式版本。旧版补发显式关闭 `make_latest`。 |
| 请求超时、连接中断、并发冲突、限流 | 保留记录，下次先核对真实结果。指数退避从 60 秒起，常规上限 1 小时，服从更长的 `Retry-After` 和配额重置时间。限流对同一队列生效。连续未成功达到 10 次后转人工核对。 |
| 临时暂停与恢复 | 先停调度并等待当前持锁任务结束，执行 `python -m scripts.release pause 0.6.0`。核对远端与回执后执行 `python -m scripts.release resume 0.6.0`，再启用调度。恢复不跳过退避。 |
| 部署失效或回滚 | 停调度，核对在途结果，在回滚前执行 `python -m scripts.release revoke 0.6.0`。即使尚未登记，也会保留禁止补发的记录。撤销不可用 `resume` 解除。若已发布，保留历史，由获授权维护者说明影响、推荐回退版本并按需调整 Latest，修复另发补丁。 |

## 官方参考

- [应用身份签名](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-a-json-web-token-jwt-for-a-github-app)、[短期安装令牌](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-an-installation-access-token-for-a-github-app)、[安装可访问仓库](https://docs.github.com/en/rest/apps/installations)
- [Git 引用](https://docs.github.com/en/rest/git/refs)、[带注释标签](https://docs.github.com/en/rest/git/tags)、[发布列表、创建与 Latest](https://docs.github.com/en/rest/releases/releases?apiVersion=2026-03-10)、[速率限制](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api)
