"""上传任务的排他暂存、版本校验与原子发布。"""

import hashlib
import logging
import re
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, replace
from pathlib import Path

from job_state import Attempt, Pending, digest, read_private, store_private

logger = logging.getLogger(__name__)


def _version(path: Path) -> str | None:
    if path.is_symlink() or path.resolve() != path.absolute():
        raise ValueError("上传路径不能使用链接。")
    try:
        st = path.stat()
    except FileNotFoundError:
        return None
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return f"{st.st_ino}:{st.st_mtime_ns}:{st.st_size}:{digest}"


def _temporary(dest: Path, job_id: str) -> Path:
    if not re.fullmatch(r"job-[0-9a-f]+", job_id) or dest.parent.name != "uploads":
        raise ValueError("无效的上传任务。")
    # previews 不参与书库扫描，保留原文件名供解析器使用。
    path = dest.parent.parent / "previews" / "incoming" / job_id / dest.name
    if path.resolve() != path.absolute():
        raise ValueError("暂存路径不能使用链接。")
    return path


@dataclass(frozen=True)
class UploadStage:
    dest: Path
    path: Path
    version: str
    previous: str | None
    publication: AbstractContextManager | None = None

    @classmethod
    def create(cls, dest: Path, job_id: str, data: bytes) -> "UploadStage":
        previous = _version(dest)
        path = _temporary(dest, job_id)
        path.parent.mkdir(parents=True, exist_ok=False)
        with path.open("xb") as stream:
            stream.write(data)
        version = _version(path)
        if not version or version.split(":")[-1] != hashlib.sha256(data).hexdigest():
            raise ValueError("上传内容已变化。")
        return cls(dest, path, version, previous)

    def receipt(self) -> dict:
        return {"version": self.version, "previous": self.previous}

    @classmethod
    def resume(cls, root: Path, item: dict) -> "UploadStage":
        name = item["doc_id"]
        if not name or name in (".", "..") or Path(name).name != name or any(c in name for c in "/\\:"):
            raise ValueError("无效的上传文件名。")
        dest = root / "uploads" / name
        if str(dest) != item["path"]:
            raise ValueError("上传目标与任务不匹配。")
        receipt = item["stage"]
        if not isinstance(receipt, dict) or not receipt.get("version"):
            raise ValueError("缺少上传凭据。")
        return cls(dest, _temporary(dest, item["job_id"]), receipt["version"], receipt["previous"])

    def prepare(self, attempt: Attempt, publication: AbstractContextManager) -> "UploadStage":
        seal = attempt.journal(self.dest.parent.parent) / "input"
        data = read_private(seal)
        if data is None:
            if _version(self.path) != self.version:
                if attempt.number > 1:
                    raise Pending
                raise ValueError("暂存已变化。")
            data = read_private(self.path)
            if data is None or digest(data) != self.version.split(":")[-1]:
                raise Pending
            store_private(seal, data)
            work = self
        else:
            if digest(data) != self.version.split(":")[-1]:
                raise Pending
            work = self.create(self.dest, "job-" + attempt.owner, data)
        return replace(work, previous=self.previous, publication=publication)

    def check(self) -> None:
        if _version(self.path) != self.version:
            raise ValueError("本次上传暂存不存在或已变更。")
        if _version(self.dest) != self.previous:
            raise ValueError("同名文件已变化，请核对后重新上传。")

    def publish(self) -> None:
        with self.publication or nullcontext():
            self.check()
            try:
                self.path.replace(self.dest)
            except OSError:
                if self.publication and _version(self.path) != self.version:
                    raise Pending from None
                raise
        self._remove_empty_directory()

    def discard(self) -> None:
        if _version(self.path) == self.version:
            self.path.unlink()
            self._remove_empty_directory()

    def _remove_empty_directory(self) -> None:
        try:
            self.path.parent.rmdir()
        except OSError:
            logger.warning("上传暂存目录未移除")
