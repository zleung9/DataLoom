# 本地测试与合并到 main 的自动化

适用版本：v0.6.1 及以后。目标是让“本地跑绿”和“GitHub 上是绿的”用同一套判定，
避免只在本地通过、推到远端才发现问题。

## 一套检查，三个入口

| 入口 | 触发 | 内容 | 耗时 |
|---|---|---|---|
| `scripts/premerge.py --quick` | git `pre-push` 钩子 | SQLite 测试、前端测试、依赖锁 | 约 15 秒 |
| `scripts/premerge.py` | 手动、CI | 上面全部 + 真实 PostgreSQL 套件 + 迁移往返 | 约 1 分钟 |
| GitHub Actions `checks` | PR 与 push main | 同 `premerge.py` 全量 | 约 3 分钟 |

三者调用同一份判定逻辑，差异只在是否启动临时 PostgreSQL。

## 本地怎么用

```sh
cd atlas-platform

# 一次性启用推送前检查
git config core.hooksPath .githooks

# 日常快速自检（等于 pre-push 钩子做的事）
.venv/bin/python -m scripts.premerge --quick

# 合并前完整自检；CI 跑的就是这条
uv pip install pgserver          # 只需一次
.venv/bin/python -m scripts.premerge
```

脚本在 `/tmp` 下用 pgserver 初始化 PostgreSQL，创建 `fbcheck_ci`、
`feedback060_ci`、`worker_ci` 三个空库，设置对应的测试环境变量，跑完立即停止并删除。
**不会连接开发者库或生产库。**

迁移检查会在一张临时库上依次执行 `001–016`（跳过仅属于 Polymer 库的 `007`、`012`），
再回滚 `013`、`014`、`015`，验证升级与回退都可重建。

## 分支流程

```sh
git switch -c fix/issue-3-title
# 改动、提交
git push -u origin fix/issue-3-title        # pre-push 钩子先跑快速检查
gh pr create --fill --base main
gh pr checks --watch                        # 等待 checks 通过
gh pr merge --squash                         # 受保护分支下由 GitHub 执行合并
```

启用分支保护后，`main` 只接受通过 `checks` 的 PR，直接 push 会被拒绝，
强制推送和删除分支同样被禁止。

## 启用分支保护（需要维护者执行一次）

```sh
cat > /tmp/dataloom-protection.json <<'JSON'
{
  "required_status_checks": {"strict": true, "contexts": ["checks"]},
  "enforce_admins": false,
  "required_pull_request_reviews": null,
  "restrictions": null,
  "allow_force_pushes": false,
  "allow_deletions": false,
  "required_conversation_resolution": true
}
JSON

gh api --method PUT repos/zleung9/DataLoom/branches/main/protection \
  --input /tmp/dataloom-protection.json
```

要点：

- `strict: true` 要求分支与 `main` 同步后再合，避免“绿在主分支之前的旧代码”。
- `contexts: ["checks"]` 里的名字必须和工作流 job 的 `name` 一致。
- 不要求人工 review，是为了单人仓库下能用 `gh pr merge` 一次完成；如果日后有多人协作，
  把 `required_pull_request_reviews` 改为 `{"required_approving_review_count": 1}`，
  并遵守仓库守则“不得自批”。

## 发布与部署不在本流程内

CI 只回答“能不能合”，不创建 Tag、不发 Release、不部署 cpu75。正式版本仍然走
`scripts/release.py` 与 `scripts.accept_build`，见 [release.md](release.md) 与
[upgrade.md](upgrade.md)。

## 一次性准备清单

1. 推送当前 `main`（含 v0.6.0 与 v0.6.1 改动）。
2. 确认账号具备 `workflow` scope：`gh auth refresh -s workflow`，
   否则 GitHub 会拒绝推送 `.github/workflows/` 下的文件。
3. 推送后在仓库 Actions 页面确认 `checks` 首次运行通过。
4. 执行上面的分支保护命令，之后所有改动都必须走 PR。
5. 需要联网测试时再单独设置 `DATALOOM_NETWORK_TEST=1`；默认关闭，CI 不访问外网。
