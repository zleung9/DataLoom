"""Standard-library client. Never persist the bearer key or follow redirects."""

import hashlib, json, os, sys, time, urllib.request, urllib.error
from pathlib import Path


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class Client:
    def __init__(self, url=None, key=None):
        self.url = (url or os.environ["ATLAS_URL"]).rstrip("/") + "/api/v1/"
        self.key = key or os.environ["ATLAS_KEY"]
        self.http = urllib.request.build_opener(NoRedirect)

    def call(self, path, body=None, method=None, raw=False, **headers):
        if isinstance(body, dict):
            body = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(
            self.url + path,
            body,
            {"Authorization": "Bearer " + self.key, **headers},
            method=method,
        )
        for i in range(5):
            try:
                res = self.http.open(req, timeout=900)
                if raw:
                    return res
                with res:
                    return None if res.status == 204 else json.load(res)
            except urllib.error.HTTPError as exc:
                if exc.code not in (429, 502, 503, 504) or i == 4:
                    raise RuntimeError(
                        f"{exc.code} {path}: " + exc.read(400).decode(errors="replace")
                    ) from None
                time.sleep(20 if exc.code == 429 else 2**i)
            except (TimeoutError, urllib.error.URLError):
                if i == 4:
                    raise
                time.sleep(2**i)

    def upload(self, entry, root=Path("."), resume=None):
        files = {}
        root = root.resolve()
        for name in entry["paths"]:
            p = root / name
            if (
                Path(name).is_absolute()
                or ".." in Path(name).parts
                or p.is_symlink()
                or not p.resolve().is_relative_to(root)
            ):
                raise ValueError(name)
            if p.is_dir():
                for child in sorted(p.rglob("*")):
                    if child.is_symlink():
                        raise ValueError(str(child))
                    if child.is_file():
                        rel = child.relative_to(p).as_posix()
                        if rel in files:
                            raise ValueError(rel)
                        files[rel] = child
            else:
                if p.name in files:
                    raise ValueError(name)
                files[p.name] = p
        spec = {k: v for k, v in entry.items() if k not in ("paths", "request_id")}
        spec["files"] = []
        for name, p in files.items():
            with p.open("rb") as src:
                spec["files"].append(
                    dict(
                        path=name,
                        size=p.stat().st_size,
                        sha256=hashlib.file_digest(src, "sha256").hexdigest(),
                    )
                )
        if resume:
            task = self.call("uploads/" + resume)
        else:
            idem = hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()
            task = self.call(
                "uploads", spec, **{"Idempotency-Key": entry.get("request_id", idem)}
            )
        print(task["id"], task["state"], flush=True)
        path = "uploads/" + task["id"]
        if task["state"] in ("published", "review", "draft", "rejected"):
            return task
        if task["state"] not in ("uploaded", "uploading", "invalid"):
            raise RuntimeError(task["state"])
        for f in task["spec"]["files"]:
            if not any(
                x["path"] == f["path"] and x["sha256"] == f["sha256"]
                for x in spec["files"]
            ):
                raise ValueError(f["path"])
            with files[f["path"]].open("rb") as src:
                src.seek(f["received"])
                while chunk := src.read(4 * 1024**2):
                    self.call(
                        path + "/files/" + f["file_id"],
                        chunk,
                        "PATCH",
                        **{
                            "Content-Type": "application/octet-stream",
                            "Upload-Offset": str(src.tell() - len(chunk)),
                            "X-Chunk-SHA256": hashlib.sha256(chunk).hexdigest(),
                        },
                    )
        return self.call(path + "/validate", method="POST")

    def download(self, path, dest):
        dest = Path(dest)
        if dest.exists() or dest.is_symlink():
            raise FileExistsError(dest)
        tmp = dest.with_name(dest.name + ".part")
        if tmp.is_symlink():
            raise ValueError("Unsafe partial path")
        n = tmp.stat().st_size if tmp.exists() else 0
        with self.call(
            path, raw=True, **({"Range": f"bytes={n}-"} if n else {})
        ) as resp:
            with tmp.open("ab" if resp.status == 206 else "wb") as f:
                while data := resp.read(1024**2):
                    f.write(data)
            with tmp.open("rb") as f:
                digest = hashlib.file_digest(f, "sha256").hexdigest()
            if digest != resp.headers["X-Atlas-SHA256"]:
                raise ValueError("SHA-256 mismatch")
        tmp.rename(dest)
        print(dest, digest)

    def export(self, spec, dest):
        import uuid

        jid = self.call("exports", spec, **{"Idempotency-Key": uuid.uuid4().hex})["id"]
        print(jid, flush=True)
        for i in range(1800):
            status = self.call("exports/" + jid)
            if status["state"] == "ready":
                return self.download("downloads/" + jid, dest)
            if status["state"] != "queued":
                raise RuntimeError(status["error"])
            time.sleep(2)
        raise TimeoutError(jid)


if __name__ == "__main__":
    c = Client()
    mode, arg, *extra = sys.argv[1:]
    if mode == "upload":
        entries = json.loads(Path(arg).read_text())
        if extra and len(entries) != 1:
            raise ValueError("Explicit resume requires a single entry")
        for entry in entries:
            task = c.upload(entry, Path(arg).parent, extra[0] if extra else None)
            print(task["id"], task["state"])
    elif mode in ("submit", "withdraw", "publish"):
        revision = int(extra[0])
        print(
            c.call(f"uploads/{arg}/{mode}?revision={revision}", method="POST")["state"]
        )
    elif mode == "export":
        c.export(json.loads(Path(arg).read_text()), extra[0])
    elif mode == "download":
        c.download(arg, extra[0])
    elif mode == "status":
        print(c.call(arg))
    else:
        raise ValueError(mode)
