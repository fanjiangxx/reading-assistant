"""Install the pinned local retrieval model. Uses only the Python standard library."""
import argparse
import hashlib
import json
import sys
import tempfile
import time
from http.client import IncompleteRead
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen

MANIFEST = json.loads(Path(__file__).with_name("bge.json").read_text("utf-8"))
SOURCE = "https://huggingface.co/BAAI/bge-small-zh-v1.5/resolve/" + MANIFEST["revision"]
DEFAULT = Path(__file__).resolve().parents[1] / ".models" / "bge-small-zh-v1.5"


def verify(folder, files):
    for name, expected in files.items():
        path = folder / name
        if not path.is_file():
            raise ValueError(f"缺少模型文件 {name}")
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                raise ValueError(f"模型文件校验失败 {name}")


def download(name, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(3):
        try:
            with urlopen(f"{SOURCE}/{name}", timeout=90) as response, path.open("wb") as out:
                while block := response.read(1024 * 1024):
                    out.write(block)
            return
        except (OSError, IncompleteRead) as exc:
            if attempt == 2 or (isinstance(exc, HTTPError) and exc.code in (401, 403, 404)):
                status = f"HTTP {exc.code}" if isinstance(exc, HTTPError) else type(exc).__name__
                raise ValueError(f"{name} 下载失败（{status}），请检查 Hugging Face 连接及磁盘空间后重试") from exc
            time.sleep(2**attempt)


def prepare(target, files, *, check=False):
    if check or target.exists():
        verify(target, files)
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as temporary:
        staging = Path(temporary)
        for name in files:
            print(f"下载 {name}", flush=True)
            download(name, staging / name)
        verify(staging, files)
        if target.exists():
            verify(target, files)
        else:
            staging.rename(target)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--check", type=Path, metavar="DIR", help="只对照固定版本核验本地目录，不下载")
    args = cli.parse_args()
    target = args.check or DEFAULT
    try:
        prepare(target, MANIFEST["files"], check=args.check is not None)
    except (ValueError, OSError) as exc:
        print(f"未就绪，{exc}。已有模型不会被覆盖。", file=sys.stderr)
        return 1
    print(f"检索模型已核验 {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
