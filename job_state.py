"""上传投递身份、领取凭据与状态校验。"""

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

TERMINAL = {"ready", "failed"}
RECLAIMABLE = {"working", "retry"}
LEASE_SECONDS = 900
FAILED_MESSAGE = "导入未完成，请核对文件后重试。"


class Pending(RuntimeError):
    """当前证据不足，保留任务供后续核对。"""


def valid_id(value) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", value))


def digest(data: str | bytes) -> str:
    return hashlib.sha256(data.encode() if isinstance(data, str) else data).hexdigest()


def valid_item(item) -> bool:
    if not isinstance(item, dict) or not valid_id(item.get("job_id")):
        return False
    if any(not isinstance(item.get(key), str) or not item[key] for key in ("path", "doc_id")):
        return False
    if "stage" in item:
        stage = item["stage"]
        if not isinstance(stage, dict) or not isinstance(stage.get("version"), str) or "previous" not in stage:
            return False
    return True


@dataclass(frozen=True)
class Delivery:
    job_id: str
    name: str
    raw: str | bytes
    binding: str
    legacy: bool

    @classmethod
    def identify(cls, item: dict) -> "Delivery":
        raw = item.get("_raw")
        if not valid_item(item) or not isinstance(raw, str | bytes) or not raw:
            raise Pending
        payload = {k: v for k, v in item.items() if k != "_raw"}
        canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        return cls(item["job_id"], item["doc_id"], raw, digest(digest(raw) + canonical), "stage" not in item)

    def matches(self, row: dict) -> bool:
        if row.get("doc_id") != self.name or row.get("filename") != self.name:
            return False
        if "binding" not in row:
            return self.legacy and row.get("status") == "queued"
        return row["binding"] == self.binding


def check_record(row: dict) -> None:
    if not isinstance(row, dict) or row.get("status") not in TERMINAL | {"dispatching", "queued", "running"}:
        raise Pending
    for key in ("created_at", "updated_at", "chunks", "total_chunks", "attempt", "lease_until"):
        if key in row and not re.fullmatch(r"[0-9]{1,20}", str(row[key])):
            raise Pending
    if not row.get("doc_id") or row["doc_id"] != row.get("filename"):
        raise Pending
    if "binding" in row:
        if not re.fullmatch("[a-f0-9]{64}", row["binding"]):
            raise Pending
        if row["status"] in TERMINAL and row.get("phase") != "done":
            raise Pending
        if row["status"] == "ready" and not {"chunks", "total_chunks", "mode"} <= row.keys():
            raise Pending
        if row["status"] == "failed" and row.get("error") != FAILED_MESSAGE:
            raise Pending
    elif row["status"] in {"running", "dispatching"}:
        raise Pending
    if row["status"] in {"queued", "dispatching"} and {"phase", "owner", "attempt", "lease_until"} & row.keys():
        raise Pending
    if row["status"] == "running" or row.get("phase") == "done":
        if not valid_id(row.get("owner")) or not int(row.get("attempt", 0)) or not int(row.get("lease_until", 0)):
            raise Pending
        if row["status"] == "running" and row.get("phase") not in RECLAIMABLE | {"publishing", "settling"}:
            raise Pending


def public_job(job_id: str, row: dict) -> dict:
    check_record(row)
    result = {"job_id": job_id, "status": row["status"]}
    for field in ("doc_id", "filename"):
        name = row.get(field, "")
        result[field] = name if isinstance(name, str) and re.fullmatch(r"[\w.\-]{1,200}", name) else ""
    for field in ("chunks", "total_chunks", "created_at", "updated_at"):
        result[field] = int(row.get(field, 0))
    mode = row.get("mode")
    result["mode"] = mode if mode in ("incremental", "full", "sync-fallback") else ""
    result["error"] = FAILED_MESSAGE if row["status"] == "failed" else ""
    return result


@dataclass(frozen=True)
class Attempt:
    delivery: Delivery
    owner: str
    number: int

    @classmethod
    def from_row(cls, delivery: Delivery, row: dict) -> "Attempt":
        if not delivery.matches(row) or row["status"] != "running":
            raise Pending
        return cls(delivery, row["owner"], int(row["attempt"]))

    def journal(self, root: Path) -> Path:
        directory = root / "previews" / "jobs" / self.delivery.binding
        if directory.resolve() != directory.absolute():
            raise Pending
        return directory

    def result_path(self, root: Path) -> Path:
        return self.journal(root) / f"{self.number}-{self.owner}.result"

    def outcome(self, root: Path) -> dict | None:
        data = read_private(self.result_path(root))
        if data is None:
            return None
        checksum, _, body = data.partition(b"\n")
        if digest(body).encode() != checksum:
            raise Pending
        result = json.loads(body)
        if result.get("key") != self._key() or result["fields"]["status"] not in TERMINAL:
            raise Pending
        return result["fields"]

    def record(self, root: Path, fields: dict) -> None:
        body = json.dumps({"key": self._key(), "fields": fields}, sort_keys=True).encode()
        store_private(self.result_path(root), digest(body).encode() + b"\n" + body)

    def _key(self) -> list:
        return [self.delivery.binding, self.owner, self.number]


def read_private(path: Path) -> bytes | None:
    if path.is_symlink() or path.resolve() != path.absolute():
        raise Pending
    try:
        with path.open("rb") as stream:
            return stream.read()
    except FileNotFoundError:
        return None
    except OSError:
        raise Pending from None


def store_private(path: Path, data: bytes) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(data)
        if read_private(path) != data:
            raise Pending
    except OSError:
        raise Pending from None
