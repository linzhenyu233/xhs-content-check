"""本机只读文件服务：给钉钉群里的「下载 Excel」链接用。

为什么用这个：
- 钉钉自定义机器人不能发文件，但可以发 markdown 链接；
- 本机起一个只读 HTTP 服务，把 reports/daily 下的 xlsx 暴露成链接，
  群里在公司网络内的同事点开就能下载。

安全约束：
- 只暴露 reports/daily 目录（不含 reports/scan-*.jsonl 等明细）；
- 只允许 GET / HEAD，禁止目录列表；
- 不写日志、不落盘，进程停掉即失效。

启动：python -m xhs_compliance.fileserver
或双击项目根目录的 start_file_server.bat
"""

from __future__ import annotations

import socket
import sys

from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def local_ip() -> str:
    """取本机内网 IP（连一下外网地址，不真正发包）。"""
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        probe.connect(("8.8.8.8", 80))
        address = probe.getsockname()[0]
        probe.close()
        return address
    except Exception:  # noqa: BLE001
        return "127.0.0.1"


class DailyFileHandler(SimpleHTTPRequestHandler):
    """只读、不列目录、不打印每条请求。"""

    def list_directory(self, path):  # noqa: A003 - 父类接口名
        self.send_error(403, "Directory listing disabled")
        return None

    def do_POST(self):  # noqa: N802 - 父类接口名
        self.send_error(405, "Method Not Allowed")

    def end_headers(self):
        # 禁止缓存，避免群里点开拿到旧文件
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def log_message(self, fmt, *args):  # noqa: A003
        pass


def serve(directory, port: int = 8099, host: str = "0.0.0.0") -> None:
    root = Path(directory).resolve()
    root.mkdir(parents=True, exist_ok=True)
    handler = partial(DailyFileHandler, directory=str(root))
    httpd = ThreadingHTTPServer((host, port), handler)
    print("Excel 下载服务已启动")
    print("  目录：%s" % root)
    print("  地址：http://%s:%d/" % (local_ip(), port))
    print("  说明：仅公司内网可访问；关掉本窗口服务即停止")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


def main(argv=None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="本机只读 Excel 下载服务")
    parser.add_argument("--port", type=int, default=8099)
    parser.add_argument("--dir", default="reports/daily")
    parser.add_argument("--host", default="0.0.0.0")
    args = parser.parse_args(argv)

    root = Path(args.dir)
    if not root.is_absolute():
        root = Path(__file__).resolve().parent.parent / root
    try:
        serve(root, args.port, args.host)
    except OSError as exc:
        print("[error] 启动失败（端口被占用？）：%s" % exc)
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
