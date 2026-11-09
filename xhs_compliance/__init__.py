"""小红书内容合规检测预警（简易验证版）。

闭环：下载 -> 内容提取（图文/视频帧） -> 规则/AI 分类 -> 预警输出。

快速开始::

    python -m xhs_compliance --self-test          # 离线自检（不联网）
    python -m xhs_compliance --fixtures           # 跑内置样例
    python -m xhs_compliance --author <作者ID>    # 巡检本地已下载内容
    python -m xhs_compliance <笔记链接>            # 真机：调 XHS-Downloader 下载并检测
"""

__version__ = "0.1.0"
