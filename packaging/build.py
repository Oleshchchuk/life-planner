#!/usr/bin/python3
"""Build deterministic archives in an automatically cleaned temporary directory."""
from __future__ import annotations

import argparse
import gzip
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from stage import ROOT, VERSION, stage_deb, stage_portable


def build(kind: str) -> Path:
    epoch = int(os.environ.get("SOURCE_DATE_EPOCH", "0"))
    if epoch < 0:
        raise SystemExit("SOURCE_DATE_EPOCH must be a nonnegative integer")
    os.umask(0o022)
    build_dir = ROOT / "build"
    output_dir = ROOT / "outputs"
    build_dir.mkdir(exist_ok=True)
    output_dir.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f"{kind}.", dir=build_dir) as temporary:
        temporary = Path(temporary)
        if kind == "deb":
            payload = temporary / "package"
            stage_deb(payload)
            for path in sorted(payload.rglob("*")) + [payload]:
                os.utime(path, (epoch, epoch), follow_symlinks=False)
            archive = temporary / f"life-planner_{VERSION}_all.deb"
            subprocess.run(
                ["dpkg-deb", "--root-owner-group", "-Zxz", "-z9", "--build", str(payload), str(archive)],
                env={**os.environ, "SOURCE_DATE_EPOCH": str(epoch)}, check=True,
            )
        else:
            folder = f"life-planner-{VERSION}"
            stage_portable(temporary / folder)
            uncompressed = temporary / "portable.tar"
            subprocess.run([
                "tar", "--sort=name", f"--mtime=@{epoch}", "--owner=0", "--group=0",
                "--numeric-owner", "--format=gnu", "-C", str(temporary), "-cf", str(uncompressed), folder,
            ], check=True)
            archive = temporary / f"life-planner-{VERSION}-linux.tar.gz"
            with uncompressed.open("rb") as source, archive.open("wb") as output:
                with gzip.GzipFile(filename="", mode="wb", fileobj=output, mtime=0) as compressed:
                    shutil.copyfileobj(source, compressed)
        result = output_dir / archive.name
        os.replace(archive, result)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("format", choices=("deb", "portable"))
    print(build(parser.parse_args().format))
