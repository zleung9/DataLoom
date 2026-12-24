"""Enrich FastAPI's OpenAPI document without changing request dependencies."""

import json
import re
from pathlib import Path

CATALOG = Path(__file__).with_name("api-docs.zh-CN.json")
METHODS = {"get", "post", "put", "patch", "delete", "head", "options", "trace"}
# Each entry is an alternative, never two bearer credentials in a single request.
AUTH = {
    "public": (),
    "session": ("AtlasSession",),
    "key": ("AtlasKey",),
    "either": ("AtlasSession", "AtlasKey"),
    "optional-session": ("AtlasSession", None),
}
# Existing wire descriptions for streamed responses and headers read via Request.
BINARY = {
    "GET /api/v1/bench/figures/{fid}",
    "GET /api/v1/literature/papers/{paper_id}/download/{file_id}",
    "GET /api/v1/polymer/files/{fid}/download",
    "GET /api/v1/polymer/files/{fid}/preview",
    "GET /api/v1/files/{file_id}",
    "GET /api/v1/uploads/{jid}/files/{fid}",
    "GET /api/v1/downloads/{jid}",
}


def load_catalog(raw):
    def distinct(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"重复的文档键 {key}")
            result[key] = value
        return result

    return json.loads(raw, object_pairs_hook=distinct)


def _chinese(text):
    return isinstance(text, str) and re.search(r"[\u3400-\u9fff]", text)


def validate(schema, catalog):
    operations = {
        f"{method.upper()} {path}": op
        for path, methods in schema["paths"].items()
        for method, op in methods.items()
        if method in METHODS
    }
    entries = catalog["operations"]
    errors = [f"缺少说明 {name}" for name in sorted(operations.keys() - entries.keys())]
    errors += [f"接口已移除 {name}" for name in sorted(entries.keys() - operations.keys())]
    tags = set()
    for item in catalog["tags"]:
        name = item.get("name")
        if not _chinese(name) or not _chinese(item.get("description")) or name in tags:
            errors.append(f"分类无效或重复 {name}")
        else:
            tags.add(name)
    for name, entry in entries.items():
        if not isinstance(entry, dict):
            errors.append(f"缺少操作说明 {name}")
            continue
        for field in ("summary", "description", "access"):
            if not _chinese(entry.get(field)):
                errors.append(f"{name} 缺少中文 {field}")
        labels = entry.get("tags")
        if not isinstance(labels, list) or not labels or not all(
            isinstance(tag, str) and tag in tags for tag in labels
        ):
            errors.append(f"{name} 分类无效")
        if not isinstance(entry.get("auth"), str) or entry["auth"] not in AUTH:
            errors.append(f"{name} 未知鉴权方式")
    if errors:
        raise ValueError("\n".join(errors))
    return operations


def _transport(name, op):
    if name in {"POST /api/v1/uploads", "POST /api/v1/exports"}:
        params = op.setdefault("parameters", [])
        if not any(p.get("name", "").lower() == "idempotency-key" for p in params):
            params.append({
                "in": "header",
                "name": "Idempotency-Key",
                "required": False,
                "schema": {"type": "string", "maxLength": 200},
            })
    if name in BINARY:
        response = op["responses"]["200"]
        response["description"] = "文件内容，X-Atlas-SHA256 为原始文件摘要"
        content = response.setdefault("content", {})
        if content.get("application/json") == {"schema": {}}:
            del content["application/json"]
        content.setdefault("application/octet-stream", {
            "schema": {"type": "string", "format": "binary"}
        })


def document_schema(schema):
    catalog = load_catalog(CATALOG.read_text(encoding="utf-8"))
    operations = validate(schema, catalog)
    schema["tags"] = catalog["tags"]
    schemes = schema.setdefault("components", {}).setdefault("securitySchemes", {})
    schemes["AtlasSession"] = {
        "type": "http",
        "scheme": "bearer",
        "description": "使用登录返回的 access_token，会话有效期为 12 小时。请只填写令牌，不加 Bearer 前缀。账户停用或要求重设口令时请联系管理员。",
    }
    schemes["AtlasKey"] = {
        "type": "http",
        "scheme": "bearer",
        "description": "只填写未过期、未撤销的 API 密钥。范围和当前账户的模块权限须同时满足要求。同模块 admin 范围可代替 read、upload 或 download 范围。文件传输不接受登录会话。",
    }
    for name, op in operations.items():
        entry = catalog["operations"][name]
        op["summary"] = entry["summary"]
        op["tags"] = entry["tags"]
        op["x-access"] = entry["access"]
        op["description"] = f"{entry['description']}\n\n**访问要求**　{entry['access']}"
        op["security"] = [{s: []} if s else {} for s in AUTH[entry["auth"]]]
        if entry.get("deprecated"):
            op["deprecated"] = True
        _transport(name, op)
