"""Command-line entry point. No implicit service, Git, or account configuration."""

import argparse
from collections import defaultdict
import json
import math
import sys
import time
from threading import Event
from contextlib import ExitStack
from pathlib import Path

from . import __version__
from .files import locked, project
from .source import Library, fingerprint
from .sync import initialize, make_plan
from .transaction import recover, undo_plan

COMMANDS = {
    "sync": "同步当前项目或指定项目（默认）",
    "init": "为新项目创建空的 skills/ 和 agents/",
    "check": "只检查，同步有差异时退出 1",
    "watch": "立即同步，随后在前台监听源目录",
    "undo": "撤销目标项目上一次有变动的同步",
    "recover": "处理写入中断后遗留的事务",
    "agy": "启动受控的 agy 交互会话，空闲时刷新 Skill",
}
ERRORS = (ValueError, OSError, KeyError, TypeError, RecursionError)


def _parse(argv: list[str]) -> argparse.Namespace:
    command = argv.pop(0) if argv and argv[0] in COMMANDS else "sync"
    if command == "sync" and argv and argv[0] in ("-h", "--help"):
        details = "\n".join(f"  {k:<9} {v}" for k, v in COMMANDS.items())
        description = (
            "同步 Claude Code、Codex、Pi 和 agy 的项目 Skill 与 Agent，可选 OpenCode 子代理。\n\n"
            + details
        )
    else:
        description = COMMANDS[command]
    parser = argparse.ArgumentParser(
        prog="agent-skill-sync" + (f" {command}" if command != "sync" else ""),
        description=description,
        formatter_class=argparse.RawTextHelpFormatter,
        epilog="示例  agent-skill-sync --source ./library ../project-a ../project-b",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "targets", metavar="PROJECT", type=Path, nargs="*", help="目标项目根目录，默认为当前目录"
    )
    if command in {"sync", "check", "watch", "agy"}:
        parser.add_argument("-s", "--source", type=Path, help="包含 skills/ 或 agents/ 的公共来源项目")
    if command in {"sync", "check"}:
        parser.add_argument(
            "--local-ignore",
            action=argparse.BooleanOptionalAction,
            default=None,
            help="用工作树内受管 .gitignore 精确忽略生成输出；--no-local-ignore 撤回规则；缺省沿用",
        )
    if command not in {"check", "watch", "agy", "recover"}:
        parser.add_argument("-n", "--dry-run", action="store_true", help="只预览，不写入")
    if command != "agy":
        parser.add_argument("--json", action="store_true", help="以 JSON 输出结果")
        parser.add_argument("-v", "--verbose", action="store_true", help="列出变动路径")
    if command == "watch":
        parser.add_argument("--interval", type=float, default=0.6, help="扫描间隔，默认 0.6 秒")
    client_args = []
    if command == "agy" and "--" in argv:
        split = argv.index("--")
        client_args, argv = argv[split + 1 :], argv[:split]
    args = parser.parse_intermixed_args(argv)
    args.command = command
    args.client_args = client_args
    args.targets = args.targets or [Path.cwd()]
    if command == "agy" and len(args.targets) != 1:
        parser.error("agy 只能操作一个项目，透传给客户端的参数请放在 -- 后")
    if command == "watch" and (not math.isfinite(args.interval) or args.interval < 0.1):
        parser.error("--interval 必须至少为 0.1 秒")
    return args


def batch(
    targets: list[Path],
    source: Path | None,
    *,
    write: bool,
    undo: bool = False,
    local_ignore: bool | None = None,
) -> list[dict]:
    """Validate every target before starting the first write. Atomicity is per project."""
    with ExitStack() as stack:
        for root in sorted(set(targets) | ({source} if source else set())):
            stack.enter_context(locked(root))
        library = Library.load(source) if source else None
        plans = []
        for root in targets:
            try:
                plan = (
                    undo_plan(root)
                    if undo
                    else make_plan(root, library or Library.load(root), local_ignore=local_ignore)
                )
                plans.append(plan)
            except ERRORS as e:
                raise ValueError(f"{root}\n{e}") from e
        if write:
            finished = []
            for plan in plans:
                try:
                    plan.commit()
                except ERRORS as e:
                    suffix = "。已写入的项目 " + "、".join(finished) if finished else ""
                    raise ValueError(f"{plan.root} 写入失败，{e}{suffix}") from e
                if plan.pending:
                    finished.append(str(plan.root))
        return [plan.report() for plan in plans]


def _display(args: argparse.Namespace, results: list[dict], *, applied: bool) -> None:
    if args.json:
        print(json.dumps({"applied": applied, "projects": results}, ensure_ascii=False), flush=True)
        return
    for result in results:
        summary = "已同步" if applied else "待同步"
        if args.command == "undo":
            summary = "已撤销" if applied else "准备撤销"
        elif not result["pending"]:
            summary = "已一致"
        total = (
            f"{len(result['skills'])} 个 Skill，{len(result['agents'])} 个 Agent，"
            if args.command != "undo"
            else ""
        )
        print(f"{result['target']}  {summary}  {total}{len(result['changes'])} 处文件变化", flush=True)
        warnings = defaultdict(list)
        for warning in result["warnings"]:
            prefix, _, message = warning.partition(".md: ")
            if message and not args.verbose:
                warnings[message].append(prefix)
            else:
                warnings[warning] = []
        for message, names in warnings.items():
            label = "、".join(names[:3])
            if len(names) > 3:
                label += f" 等 {len(names)} 个角色"
            print(f"  提示  {label + '  ' if label else ''}{message}", file=sys.stderr)
        if args.verbose or not applied:
            for item in result["changes"]:
                print(f"  {item['action']:<7} {item['path']}", flush=True)


def _error(message: str, as_json: bool) -> None:
    print(
        json.dumps({"error": message}, ensure_ascii=False) if as_json else f"错误  {message}",
        file=sys.stderr,
        flush=True,
    )


def updates(targets: list[Path], source: Path | None, interval: float, stop: Event):
    """Yield sync results or a new failure, retrying after corrected files."""
    roots = [source] if source else targets
    done = candidate = error = None
    retry = 0.0
    while not stop.is_set():
        try:
            observed = tuple(fingerprint(path) for path in roots)
            # Two consecutive matching scans coalesce editor renames and multi-file saves.
            if observed != candidate:
                candidate, retry = observed, 0.0
            elif (observed != done or error) and time.monotonic() >= retry:
                results = batch(targets, source, write=True)
                done, error = observed, None
                yield results, None
        except ERRORS as e:
            if str(e) != error:
                yield [], str(e)
            error = str(e)
            retry = time.monotonic() + 5
        stop.wait(interval if done is not None or error else min(interval, 0.2))


def watch(args: argparse.Namespace, targets: list[Path], source: Path | None) -> None:
    for results, error in updates(targets, source, args.interval, Event()):
        if error:
            _error(error, args.json)
        else:
            _display(args, results, applied=True)


def main(argv: list[str] | None = None) -> int:
    args = _parse(list(sys.argv[1:] if argv is None else argv))
    try:
        targets = list(dict.fromkeys(project(path) for path in args.targets))
        source = project(args.source) if getattr(args, "source", None) else None
        write = not getattr(args, "dry_run", False) and args.command != "check"
        if args.command in {"init", "recover"}:
            for root in targets:
                with locked(root):
                    result = initialize(root, not write) if args.command == "init" else recover(root)
                row = {"target": str(root), "action": args.command, "applied": write, "result": result}
                if args.json:
                    print(json.dumps(row, ensure_ascii=False))
                elif args.command == "init":
                    label = (
                        ("创建 " if write else "将创建 ") + "、".join(result) if result else "目录已存在"
                    )
                    print(f"{root}  {label}")
                else:
                    print(f"{root}  已恢复 {result} 处变动")
            return 0
        if args.command == "watch":
            watch(args, targets, source)
            return 0
        if args.command == "agy":
            from .terminal import launch

            return launch(targets[0], source, args.client_args)
        results = batch(
            targets,
            source,
            write=write,
            undo=args.command == "undo",
            local_ignore=getattr(args, "local_ignore", None),
        )
        _display(args, results, applied=write)
        return int(args.command == "check" and any(p["pending"] for p in results))
    except ERRORS as e:
        _error(str(e), getattr(args, "json", False))
        return 2
    except KeyboardInterrupt:
        return 130
