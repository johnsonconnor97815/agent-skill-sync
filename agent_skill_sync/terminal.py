"""Forward a single interactive agy process through a private, foreground PTY."""

import errno
import os
import pty
import re
import select
import shutil
import signal
import subprocess
import sys
import termios
import threading
import time
import tty
from pathlib import Path
from queue import SimpleQueue

import pyte

from .cli import ERRORS, batch, updates
from .source import fingerprint

SUPPORTED_VERSIONS = ("1.5.31", "1.5.32")
RELOAD = b"/skills reload\r"
ACK = re.compile(r"\d+ skills?(?:: \d+ added, \d+ updated, \d+ removed\.| \(no changes\)\.)")
ANSI = re.compile(rb"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))")


def empty_prompt(screen: pyte.Screen) -> bool:
    """Conservative match for the tested agy prompt. A draft or menu must wait."""
    row = screen.cursor.y
    if screen.cursor.x != 2 or row < 1 or row + 2 >= screen.lines or screen.cursor.hidden:
        return False
    rows = screen.display
    return (
        rows[row].strip() == ">"
        and rows[row - 1].startswith("─" * 12)
        and rows[row + 1].startswith("─" * 12)
        and rows[row + 2].strip().startswith("? for shortcuts")
    )


def foreground(master: int, pid: int, binary: Path) -> bool:
    try:
        return (
            os.tcgetpgrp(master) == pid
            and os.tcgetpgrp(0) == os.getpgrp()
            and binary.samefile(f"/proc/{pid}/exe")
        )
    except OSError:
        return False


def _write(fd: int, data: bytes) -> None:
    buf = memoryview(data)
    while buf:
        n = os.write(fd, buf)
        if not n:
            raise OSError("终端连接已关闭")
        buf = buf[n:]


def _size(master: int) -> tuple[int, int]:
    dims = termios.tcgetwinsize(0)
    termios.tcsetwinsize(master, dims)
    return dims


def _notice(message: str) -> None:
    text = "".join(c if c.isprintable() else " " for c in message)
    _write(2, f"\r\n[agent-skill-sync] {text}\r\n".encode())


def _monitor(root: Path, source: Path | None, stop: threading.Event, events: SimpleQueue) -> None:
    for _, error in updates([root], source, 0.4, stop):
        try:
            events.put((None, error) if error else (fingerprint(root, only_skills=True), None))
        except ERRORS as exc:
            events.put((None, str(exc)))


def _relay(master: int, pid: int, binary: Path, initial: str, events: SimpleQueue) -> None:
    rows, cols = _size(master)
    screen = pyte.Screen(cols, rows)
    stream = pyte.ByteStream(screen)
    resized = threading.Event()
    old_handler = signal.signal(signal.SIGWINCH, lambda *_: resized.set())
    original = termios.tcgetattr(0)
    active = True
    held = False
    applied = target = initial
    inflight = None
    reply = bytearray()
    queued = bytearray()
    last_input = last_output = time.monotonic()
    deadline = 0.0
    try:
        tty.setraw(0)
        while True:
            if resized.is_set():
                resized.clear()
                rows, cols = _size(master)
                screen.resize(rows, cols)
                last_output = time.monotonic()
            while not events.empty():
                target, error = events.get()
                if error:
                    _notice(f"已暂停刷新，修正后自动重试。{error[:300]}")
            ready, _, _ = select.select([0, master], [], [], 0.08)
            if master in ready:
                try:
                    data = os.read(master, 65536)
                except OSError as e:
                    if e.errno == errno.EIO:
                        return
                    raise
                if not data:
                    return
                _write(1, data)
                if active:
                    try:
                        stream.feed(data)
                    except (ValueError, IndexError, TypeError):
                        active = False
                        _notice("无法识别终端画面，已停用自动刷新")
                if inflight:
                    reply.extend(data)
                    del reply[:-65536]
                last_output = time.monotonic()
            if 0 in ready:
                keys = os.read(0, 4096)
                if not keys:
                    return
                last_input = time.monotonic()
                if held:
                    if keys == b"\x07":
                        queued.clear()
                        held = False
                        _notice("已丢弃暂存输入，终端已交还")
                    elif keys == b"\x19" and foreground(master, pid, binary):
                        _write(master, bytes(queued))
                        queued.clear()
                        held = False
                    else:
                        _notice("刷新未确认。Ctrl+Y 交还暂存输入，Ctrl+G 丢弃")
                elif inflight:
                    queued.extend(keys)
                else:
                    _write(master, keys)
            now = time.monotonic()
            if inflight:
                # Only a new acknowledgement from this PTY can release queued input.
                status = ANSI.sub(b"", bytes(reply)).decode("utf-8", "ignore")
                # agy may update "Reloading" in place by emitting just "ed …".
                # Require a fresh count in the stream and the full rendered message.
                fresh = ACK.search(status)
                if (
                    fresh
                    and "Reloaded " + fresh.group(0) in "\n".join(screen.display)
                    and empty_prompt(screen)
                    and foreground(master, pid, binary)
                ):
                    applied, inflight = inflight, None
                elif now >= deadline or not active:
                    active, inflight = False, None
                    _notice("没有收到刷新完成提示，已停止自动刷新，请检查 agy 窗口")
                    if queued:
                        held = True
                        _notice("暂存输入未发送。Ctrl+Y 交还，Ctrl+G 丢弃")
                if inflight is None and queued and not held:
                    _write(master, bytes(queued))
                    queued.clear()
                    last_input = now
                continue
            if (
                not active
                or not target
                or target == applied
                or now - last_input < 0.6
                or now - last_output < 0.25
                or not empty_prompt(screen)
            ):
                continue
            if not foreground(master, pid, binary) or select.select([0, master], [], [], 0)[0]:
                continue
            # No secondary keyboard or shell shares this PTY. From here on, user
            # bytes are queued until the command has completed or timed out.
            inflight = target
            deadline = now + 6
            reply.clear()
            _write(master, RELOAD)
    finally:
        termios.tcsetattr(0, termios.TCSADRAIN, original)
        signal.signal(signal.SIGWINCH, old_handler)


def launch(root: Path, source: Path | None, args: list[str]) -> int:
    if not sys.platform.startswith("linux") or not all(os.isatty(fd) for fd in (0, 1)):
        raise ValueError("agy 自动刷新需要 Linux 本地交互终端")
    blocked = {
        "--print",
        "-p",
        "--prompt",
        "--remote-agent",
        "--remote-control",
        "--input-format",
        "--output-format",
        "--disable-slash-commands",
    }
    if (args and not args[0].startswith("-")) or any(arg.split("=")[0] in blocked for arg in args):
        raise ValueError("这里只支持本地 agy 交互模式")
    path = shutil.which("agy")
    if not path:
        raise ValueError("未安装 agy，仍可用 sync 或 watch 同步项目文件")
    binary = Path(path).resolve(strict=True)
    try:
        version = subprocess.run([str(binary), "--version"], capture_output=True, text=True, timeout=8)
    except subprocess.TimeoutExpired as e:
        raise ValueError("无法确认 agy 版本，已停止启动受控终端") from e
    if version.returncode or version.stdout.strip() not in SUPPORTED_VERSIONS:
        supported = "、".join(SUPPORTED_VERSIONS)
        raise ValueError(f"自动刷新只验证了 agy {supported}，当前版本请用 watch 和原生 agy")
    (result,) = batch([root], source, write=True)
    if result["warnings"]:
        print(f"同步有 {len(result['warnings'])} 条兼容性提示，请用 check 查看。", file=sys.stderr)
    initial = fingerprint(root, only_skills=True)
    pid, master = pty.fork()
    if pid == 0:
        try:
            os.chdir(root)
            os.execv(str(binary), [str(binary), *args])
        finally:
            os._exit(127)
    stop = threading.Event()
    events = SimpleQueue()
    worker = threading.Thread(target=_monitor, args=(root, source, stop, events), daemon=True)
    worker.start()
    try:
        _relay(master, pid, binary, initial, events)
    finally:
        stop.set()
        os.close(master)
        worker.join()
        _, status = os.waitpid(pid, 0)
    code = os.waitstatus_to_exitcode(status)
    return code if code >= 0 else 128 - code
