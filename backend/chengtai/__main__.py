import sys
from pathlib import Path

from chengtai import FROZEN, db, settings


COMMAND = "Chengtai.exe" if FROZEN else "python -m chengtai"


def _report(message: str, status: int = 0) -> int:
    stream = sys.stderr if status else sys.stdout
    if stream is not None:
        print(message, file=stream, flush=True)
    elif FROZEN:
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, message, "澄台", 0x10 if status else 0x40)
    return status


def _backup(arguments: list[str]) -> int:
    if len(arguments) != 1:
        return _report(f"用法：{COMMAND} backup <目标目录>", 2)
    try:
        result = db.backup(db.default_path(), Path(arguments[0]))
    except (ValueError, OSError) as exc:
        return _report(f"备份失败：目标目录不可用或无法写入（{exc}）。", 1)
    return _report(f"备份已保存：{result['target']}\n备份包含消息原文和各类密钥，请妥善保管。恢复到其他电脑或系统账号后，需要重新填写密钥。")


def _restore(arguments: list[str]) -> int:
    force = "--force" in arguments
    rest = [value for value in arguments if value != "--force"]
    if len(rest) != 1:
        return _report(f"用法：{COMMAND} restore <备份目录> [--force]", 2)
    try:
        result = db.restore(Path(rest[0]), db.default_path(), force=force)
    except FileExistsError:
        return _report("目标数据目录已有数据，请停止服务后换一个空目录，或加 --force 覆盖。", 1)
    except (ValueError, OSError) as exc:
        return _report(f"恢复失败：备份目录无效或无法写入（{exc}）。", 1)
    return _report(f"已恢复到 {result['database']}\n定稿、偏好文件和运行目录已一并恢复，请重新启动澄台。")


def main(arguments: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if arguments is None else arguments)
    if arguments[:1] == ["backup"]:
        return _backup(arguments[1:])
    if arguments[:1] == ["restore"]:
        return _restore(arguments[1:])
    if FROZEN and arguments and arguments != ["--no-browser"]:
        usage = f"用法：{COMMAND} [--no-browser] | backup <目标目录> | restore <备份目录> [--force]"
        return _report(usage, 0 if arguments in (["--help"], ["-h"]) else 2)
    try:
        port = settings.panel_port()
    except ValueError:
        return _report("启动失败：CHENGTAI_PORT 应为 1 到 65535 之间的端口号。", 2)
    if FROZEN:
        from chengtai.windows import serve

        try:
            return serve(port, headless=bool(arguments))
        except Exception as exc:
            return _report(f"启动失败：{exc}", 1)

    import uvicorn

    from chengtai.app import app

    print(f"澄台已启动：http://127.0.0.1:{port}/#k={app.state.token}", flush=True)
    uvicorn.run(
        app,
        host="127.0.0.1",
        port=port,
        proxy_headers=False,
        access_log=False,
    )
    return 0


if __name__ == "__main__":
    if FROZEN and len(sys.argv) > 1 and sys.stdout is None:
        # 图形程序仅在命令行模式复用调用方的终端，双击时没有控制台。
        import ctypes

        if ctypes.windll.kernel32.AttachConsole(-1):
            sys.stdout = open("CONOUT$", "w", encoding="utf-8", buffering=1)
            if sys.stderr is None:
                sys.stderr = sys.stdout
    status = main()
    if status:
        sys.exit(status)
