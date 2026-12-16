"""File snapshots, safe relative paths, and atomic replacement on POSIX."""

import base64
import fcntl
import hashlib
import os
import stat
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

PRIVATE = ".agent-skill-sync"


@dataclass(frozen=True)
class Blob:
    data: bytes
    mode: int = 0o644
    link: bool = False

    @classmethod
    def symlink(cls, value: str) -> "Blob":
        return cls(os.fsencode(value), 0o777, True)

    def digest(self) -> str:
        header = f"{self.mode}:{int(self.link)}:".encode()
        return hashlib.sha256(header + self.data).hexdigest()

    def as_text(self, source: str) -> str:
        if self.link:
            raise ValueError(f"{source} 需要是普通文件，拒绝读取链接")
        try:
            return self.data.decode("utf-8")
        except UnicodeError as e:
            raise ValueError(f"{source} 需要使用 UTF-8") from e


def pack(blob: Blob | None) -> list | None:
    if blob is None:
        return None
    return [base64.b64encode(blob.data).decode(), blob.mode, blob.link]


def unpack(raw: list | None) -> Blob | None:
    if raw is None:
        return None
    if (
        not isinstance(raw, list)
        or len(raw) != 3
        or not isinstance(raw[0], str)
        or type(raw[1]) is not int
        or not 0 <= raw[1] <= 0o777
        or type(raw[2]) is not bool
    ):
        raise ValueError("无效的文件备份")
    return Blob(base64.b64decode(raw[0], validate=True), raw[1], raw[2])


def project(path: Path) -> Path:
    root = path.expanduser().resolve(strict=True)
    if root == Path(root.anchor) or not root.is_dir():
        raise ValueError(f"请指定现有的项目目录，不能使用文件系统根目录 {path}")
    return root


@contextmanager
def locked(root: Path):
    """Serialize writers without creating a lock file on a read-only check."""
    fd = os.open(root, os.O_DIRECTORY | os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def safe(root: Path, rel: str) -> Path:
    """Never follow an output ancestor symlink, even if it points inside root."""
    if not isinstance(rel, str) or any(
        p in {"", ".", "..", ".git"} or "\\" in p or "\x00" in p for p in rel.split("/")
    ):
        raise ValueError(f"不允许的相对路径 {rel!r}")
    path = root / rel
    parent = root
    for name in rel.split("/")[:-1]:
        parent = parent / name
        if parent.is_symlink() or (parent.exists() and not parent.is_dir()):
            raise ValueError(f"拒绝通过链接或普通文件写入 {parent.relative_to(root)}")
    return path


def snapshot(root: Path, rel: str) -> Blob | None:
    path = safe(root, rel)
    try:
        st = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(st.st_mode):
        return Blob.symlink(os.readlink(path))
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"需要普通文件或链接，已保留原路径 {rel}")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        opened = os.fstat(stream.fileno())
        if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(st, opened):
            raise ValueError(f"文件类型已变化，请重试 {rel}")
        return Blob(stream.read(), opened.st_mode & 0o777)


def replace(root: Path, rel: str, value: Blob | None) -> None:
    path = safe(root, rel)
    if value is None:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    safe(root, rel)
    fd, tmp = tempfile.mkstemp(prefix=".sync-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            if not value.link:
                stream.write(value.data)
                os.fchmod(stream.fileno(), value.mode)
                stream.flush()
                os.fsync(stream.fileno())
        if value.link:
            os.unlink(tmp)
            os.symlink(os.fsdecode(value.data), tmp)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def clean_parents(root: Path, dirs: list[str]) -> None:
    """Only remove empty directories that the corresponding transaction created."""
    for rel in sorted(dirs, key=lambda s: s.count("/"), reverse=True):
        try:
            safe(root, rel).rmdir()
        except OSError:
            pass
