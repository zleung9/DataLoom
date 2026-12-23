# DataLoom 0.5.1 传输操作手册

[工作台](http://127.0.0.1:28803/) · [传输中心](http://127.0.0.1:28803/#/center) · [审计](http://127.0.0.1:28803/#/transfers) · [接口定义](http://127.0.0.1:28803/openapi.json)

## 网页与权限

1. 新用户登录即可使用三库。只读允许浏览和下载正式内容，读写增加上传及管理本人草稿。管理员可在授权库审核，平台管理员可跨库管理。内容审核与反馈公开审批互相独立。
2. 网页上传、读取文件、预览、打包自动申请最长 10 分钟的单作用域 Key，操作后撤销。目录检索和任务状态可以用登录会话。脚本在 [API Keys](http://127.0.0.1:28803/#/keys) 选择有效期，按需选择 `literature`、`polymer`、`bench` 下的 `read`、`upload`、`download`。本人在指定内网 HTTP 入口或 HTTPS 登录后可创建、查看、复制和换发，默认 30 天。详见 [密钥运维](KEYS.md)。撤销后旧 Key 不再用于新请求。不要把 Key 放入地址栏、清单、截图或代码。
3. [文献集](http://127.0.0.1:28803/#/literature) → 上传文献。填写标题和可选 DOI、作者、期刊、年份、分类，选择一份 PDF，可同时选一份 Markdown 和 PNG/JPEG。无解析服务时只显示收到的内容。审核后按题名或 DOI 查找，详情可以阅读、翻页、双栏对照、逐文件下载和打包。已有题录选择“补充附件”，仅能增加文件。作者更新全文应从我的资源选择更新文献并提供全套新文件。图片链接用 `![图](images/a.png)`，相对所选目录根。跨目录上传请选整个文件夹。
4. [数据集](http://127.0.0.1:28803/#/polymer) → 创建数据集。名称、分类和说明必填，可设目录短名、标签、版本说明。支持 CSV、TSV、JSON、JSONL、Parquet、XYZ、EXTXYZ、TXT、MD，沿用表头、列数和结构校验。首版为 1。进入详情选择最新版 → 上传新版本，允许追加新路径，同名和过时基础版本会拒绝。版本记录查看差异。选定版本后用文件页或打包下载。Studio 支持 CSV、TSV、Parquet。
5. [评测集](http://127.0.0.1:28803/#/bench/datasets) → 导入评测集。填写标识、名称、版本和评分口径，选择 `questions.jsonl` 和题图。单题“提交评测结果”只产生个人回执。正式成绩请从新题库详情进入“提交正式成绩审核”，单独上传 `results.jsonl`。冻结题库禁止通过此入口改榜。打包时可选已发布成绩，个人提交不会被导出。
6. 文件校验后保存为私人草稿。到[我的资源](http://127.0.0.1:28803/#/mine)主动申请发布。回到传输中心，展开“清单与校验”核对每个文件的进度和 SHA-256。管理员可下载核对、审核发布或驳回。仅“已发布”带正式资源链接。上传暂停后选择“继续上传”并重新选原文件。摘要错误需取消后纠正清单再创建。批量导入选择 `upload.json` 和所有文件，或选包含清单的文件夹。一次最多 50 项，逐项独立保存草稿，遇错停止，重试从失败项开始。
7. 详情页“打包下载”自动带入编号、版本。批量导出每行一个编号，版本空格分隔。文献使用内部编号，不填 DOI。刷新任务后下载 ZIP。传输记录可按任务 ID、资源、请求 ID、状态查询，平台管理员可看全部用户。文件发送成功指服务端完成发送，客户端另验摘要。

## 命令行

以下在 atlas-platform 目录执行。使用 Python 3.11+ 标准库，或 Bash、curl、jq、shasum。正式站只有 HTTP。脚本建议在单独终端先开 SSH 隧道，在可信终端通过环境变量注入所需的 Key。不要向正式库提交示例数据。样本请在隔离环境使用，真实使用时先替换文件、标识和题录。

```bash
ssh -N -L 127.0.0.1:32803:127.0.0.1:28803 atlas-host
```

另一个终端使用 Bash。若使用隔离站，替换地址。下面的示例按本次使用的样本格式给出。

```bash
export ATLAS_URL=http://127.0.0.1:32803
read -rsp 'Atlas Key ' ATLAS_KEY
export ATLAS_KEY
D=examples/transfer
C=scripts/atlas_transfer.py
python3 "$C" upload "$D/upload.json"
python3 "$C" status "uploads/$JOB"
# JOB 为任务编号。REV 是核对过的草稿 revision
python3 "$C" submit "$JOB" "$REV"
# 模块管理员独立核对提交后的新 revision，使用自己的 admin 作用域密钥
python3 "$C" publish "$JOB" "$REVIEW_REV"
# append.json 的 target 填首版返回的 resource_id
python3 "$C" upload "$D/append.json"
python3 "$C" upload "$D/results.json"
# 对新增任务分别审核后，编辑相应导出模板的 id 和 version
for m in literature polymer bench; do
  python3 "$C" export "$D/$m-export.json" "$m.zip"
done
# 单文件与中断后的导出包
python3 "$C" download "literature/papers/$PAPER/download/$FILE" original.pdf
python3 "$C" download "polymer/files/$FILE/download?version=1" source.csv
python3 "$C" download "downloads/$EXPORT" resumed.zip
unset ATLAS_KEY
```

Python 接口可直接从 scripts 导入。清单中的 paths 相对清单目录，单个文件使用文件名，目录展开并保留内部路径。重复运行相同清单会自动识别已接收字节。同一账号可更换有效 Key 后继续。任务过期后用新的 request_id。部分下载保留 .part，重试同一 download 命令继续，摘要核对成功才改名。

```python
import json, sys
from pathlib import Path
sys.path.insert(0,"scripts")
from atlas_transfer import Client
c = Client()
root = Path("examples/transfer")
for entry in json.loads((root / "upload.json").read_text()):
    job = c.upload(entry, root)
    print(job["id"], job["state"])
# 已经完成审核的资源按清单导出
for module in ("literature", "polymer", "bench"):
    c.export(json.loads((root / f"{module}-export.json").read_text()), module+".zip")
```

curl 脚本使用 Authorization 请求头，适用于单文件不超过 8 MiB 且 paths 全部为同目录文件的清单。以下与 Python 二选一。索引 0、1 是双栏论文和纯 PDF，2 是新数据集，3 是新题库。

```bash
D=examples/transfer
for i in 0 1 2 3; do
  bash "$D/curl.sh" upload "$D/upload.json" "$i"
done
bash "$D/curl.sh" submit "$JOB" "$REV"
bash "$D/curl.sh" publish "$JOB" "$REVIEW_REV"
bash "$D/curl.sh" upload "$D/append.json" 0
bash "$D/curl.sh" upload "$D/results.json" 0
for m in literature polymer bench; do
  bash "$D/curl.sh" export "$D/$m-export.json" "$m.zip"
done
```

## API 协议与旧接口映射

请求前缀 `/api/v1`，`Authorization: Bearer <API_KEY>`。提交和查询本人的上传任务用模块 upload，导出和取文件用 download，普通目录查询用 read。管理员发布使用对应模块 admin 作用域及服务端管理员身份。网页申请 Key 或管理账户使用登录会话。任务查询也支持登录会话。401 重新授权，403 检查账户状态、模块角色和范围，409 核对偏移、重复或版本，422 纠正字段和文件，429 退避重试，507 存储不足。保留响应 X-Request-ID 排查。

旧能力 | 统一接口与调用顺序
---|---
Portal 个人令牌 | POST、GET /auth/api-keys，POST /auth/api-keys/{id}/reveal，DELETE /auth/api-keys/{id}
通用暂存 | 原 POST /data/{module}/{type}/{id} 与 GET /files/{id} 保持仅本人暂存语义。建档请走新任务，旧 file_id 不可直接绑定其他资源
Polymer POST /datasets、上传、批次卡片 | POST /uploads 传 module、metadata、files 数组。每项包括 path、size、sha256。可传 Idempotency-Key。新建不填 target。返回 id 与 spec.files 中的 file_id
旧 PATCH /uploads/{id} 与 complete | GET /uploads/{id} 读 received，PATCH /uploads/{id}/files/{file_id} 传二进制，头 Upload-Offset 和可选 X-Chunk-SHA256。偏移从 0 起，已收内容重传需完全一致
校验与发布 | POST /uploads/{id}/validate 返回 draft。后续 POST /uploads/{id}/{action}?revision=N，动作 submit、withdraw、publish、reject、hide、restore、cancel。驳回或下架传 JSON 字段 reason。过期快照返回 409。管理员 GET /uploads/{id}/files/{file_id} 核对待审文件。成功返回 result.resource_id、version、url。GET /jobs 是网页任务列表
旧 Polymer 追加与快照 | 原 /polymer/uploads、/polymer/batches 校验后生成私人草稿，旧 publish 返回 409。新任务 target 填实际 dataset_id，base_version 填当前数字字符串。GET /polymer/datasets/{id}/versions、/polymer/versions/{vid}/diff 和 /polymer/files/{fid}/download?version=1
Literature 题录、原文与解析 | GET /literature/papers?q=、/literature/papers/{id}/files、/literature/papers/{id}/download/{file_id}。补附件的 target 为现有题录编号，不传 metadata
旧 bundles 与 Polymer snapshot、新 Bench 整包 | POST /exports 提交 module 和 resources 数组，每项有 id、version。include_pdf 默认 true，include_results 默认 false。GET /exports/{id} 至 ready，再 GET /downloads/{id}。只有任务本人可取包，其他用户以自己的权限重新导出。文件流支持 Range 和 X-Atlas-SHA256
旧 Bench /evaluations | POST /bench/evaluations 个人作答需要已发布题目和幂等键。GET /bench/submissions 读自己的回执。GET /bench/datasets/{id}/questions 和 evaluations、/bench/matrix 查正式数据
传输审计 | GET /transfers?q={任务号}，分片含文件号和偏移。登录管理员可指定 all_users=true

### 题库 JSONL 与旧格式

每行一个 JSON 对象，不接受未声明字段。questions.jsonl 的 question_id 唯一且必填，prompt 和 review_criteria 为必填文本，title、reference、solution、category、source 为可选文本，assets 为相对路径字符串数组。图像为 PNG/JPEG。导出题库后以题集目录为根导入 questions.jsonl 和 images 子目录，使用新标识。metadata.json 用于填写字段，results.jsonl 分开提交。题库版本与标识一一对应，同一标识不能覆盖。

results.jsonl 每行指定 model_id、question_id、answer，以及可选 reasoning、verdict、basis、score。正式成绩按已评分作答的算术平均值汇总，score 仅支持 0 至 1 数值或 null。无记录表示缺答。相同题集和模型不能重复发榜。不同评分尺度不要直接导入。

旧 bench-atlas.eval.v1 整条记录会被明确拒绝。按下表人工拆分并审核，保留原始回执。脚本示例仅使用新结构。

旧字段 | 新字段与保留要求
---|---
question.dataset_id、question.question_id | metadata.dataset_id 和 question_id，不能按行序匹配
question.raw_data.prompt 或 question | prompt。参考答案 reference_answer 映射 reference，reference_solution 映射 solution，review_criteria、category、assets 按原义保留。来源填 source
model.model_id、response.content、response.reasoning | model_id、answer、reasoning
judgment.verdict、score、basis | verdict、score、basis，评审器和抽取答案附在 basis。对象或其他分制需先核定统计规则，不能自动当成 0
request、idempotency_key | 原始请求和来源由提交方留存。个人提交用 schema_version 为 1 的字符串，另附 dataset_id、question_id、model_id、idempotency_key、answer

### 限制

单任务最多 1000 个非空文件，总计 32 GiB，分片 8 MiB 以内。文献最多 100 件含附件，Markdown 和评测 JSONL 单件 32 MiB。导出每次最多 100 项，ZIP 保留 24 小时。仅未完成的临时上传按 7 天清理，草稿、待审、驳回、下架和版本文件保留，发布异常需人工重试或驳回。发布文件不随任务清理。网页下载使用 Blob，大数据建议 Python。文献校验覆盖 PDF 头尾、摘要、格式和引用，无全文结构或恶意文件扫描。已发布参考答案按模块读权限开放，不支持题级保密。正式成绩只对新建评测集启用。

## 批量接口

本人会话 GET /api/v1/publications，可传 review=true、module、author、q、state、since、until。GET /api/v1/admin/users 可传 module、role、active、q。加 targets=true 返回筛选集合的 id 和 revision。POST /api/v1/actions 接收 action 与 items，每个目标固定 id、revision。grant 只传拟变更的 modules 或 active，edit 和 classify 传 metadata。单批最多 10000 项，超过 20 项由 Worker 每次处理 20 项。使用 GET /api/v1/actions/{id} 查看逐项结果，仅重试 failed，遇到 skipped 应重新核对状态。用户单行 PATCH /api/v1/admin/users/{id} 也需 revision。
