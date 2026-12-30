"""Windows 单文件版。主线程运行桌面窗口，后台线程负责本机 API。"""
import ctypes
import msvcrt
import os
import socket
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import uvicorn

from chengtai import db
from chengtai.app import app


HOST = "127.0.0.1"
TITLE = "澄台 · 本地 AI 工作伙伴"


class PanelServer(uvicorn.Server):
    def __init__(self, port: int):
        # 无控制台的 GUI 进程没有 stdout，不能使用 Uvicorn 默认的终端日志格式化器。
        super().__init__(uvicorn.Config(
            app, host=HOST, port=port, proxy_headers=False, access_log=False, log_config=None, lifespan="on",
        ))
        self.ready = Event()
        self.url = f"http://{HOST}:{port}/#k={app.state.token}"

    async def startup(self, sockets=None):
        await super().startup(sockets)
        if self.started:
            self.ready.set()


def _show_window(url: str, directory: Path) -> None:
    import webview

    screen = webview.screens[0]
    if webview.renderer != "edgechromium":
        raise RuntimeError("请安装 Microsoft Edge WebView2 运行时后重新打开澄台。")
    webview.settings["ALLOW_DOWNLOADS"] = True
    webview.settings["ALLOW_FILE_URLS"] = False
    window = webview.create_window(
        TITLE, url, width=min(1440, screen.frame.Width), height=min(960, screen.frame.Height),
        min_size=(800, 540), text_select=True, background_color="#EEF2F8",
        localization={"windows.fileFilter.allFiles": "所有文件"},
    )

    def on_initialized(sender, args):
        if not args.IsSuccess:
            ctypes.windll.user32.MessageBoxW(
                None, "工作台加载失败，请检查 WebView2 运行时和数据目录写入权限。", TITLE, 0x10,
            )
            window.native.Close()

    def before_show():
        window.native.webview.CoreWebView2InitializationCompleted += on_initialized

    window.events.before_show += before_show
    webview.start(gui="edgechromium", private_mode=False, storage_path=str(directory / ".webview2"))


def _desktop(server: PanelServer, listener: socket.socket, directory: Path) -> None:
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="chengtai-api") as pool:
        service = pool.submit(server.run, sockets=[listener])
        # 启动失败也要唤醒主线程，以便在窗口中报告错误。
        service.add_done_callback(lambda _: server.ready.set())
        server.ready.wait()
        if not server.started:
            service.result()
            raise RuntimeError("本机服务启动失败，请检查数据库版本和数据目录写入权限。")
        try:
            _show_window(server.url, directory)
        finally:
            server.should_exit = True
        service.result()


def serve(port: int, *, headless: bool = False) -> int:
    directory = db.default_path().resolve().parent
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / ".chengtai.lock").open("a+b") as lock, socket.socket() as listener:
        # 启动时会恢复中断的委托，同一数据目录只允许一个服务执行恢复。
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except PermissionError:
            raise RuntimeError("此数据目录已有澄台在运行，请切换到已打开的窗口。") from None
        try:
            listener.bind((HOST, port))
        except OSError:
            if "CHENGTAI_PORT" in os.environ:
                raise RuntimeError(f"端口 {port} 不可用，请更改 CHENGTAI_PORT。") from None
            listener.bind((HOST, 0))
            port = listener.getsockname()[1]
            os.environ["CHENGTAI_PORT"] = str(port)
        server = PanelServer(port)
        if headless:
            if sys.stdout is None:
                raise RuntimeError("仅启动服务时请在终端中运行并接收标准输出。")
            print(f"澄台已启动：{server.url}", flush=True)
            try:
                server.run(sockets=[listener])
            except KeyboardInterrupt:
                return 0
            return 0 if server.started else 1
        _desktop(server, listener, directory)
        return 0
