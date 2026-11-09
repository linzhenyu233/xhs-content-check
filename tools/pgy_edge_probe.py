"""探测本机 Edge 的 cookie 存储情况，判断能否直接解密复用登录态。"""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

LOCAL = os.environ.get("LOCALAPPDATA", "")
USER_DATA = os.path.join(LOCAL, "Microsoft", "Edge", "User Data")
LOCAL_STATE = os.path.join(USER_DATA, "Local State")

print("User Data 目录:", USER_DATA, "存在:", os.path.isdir(USER_DATA))
print("Local State 存在:", os.path.isfile(LOCAL_STATE))

# Edge 是否在运行
try:
    out = subprocess.run(
        ["tasklist", "/FI", "IMAGENAME eq msedge.exe", "/FO", "CSV", "/NH"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
    ).stdout
    running = "msedge.exe" in out.lower()
except Exception as exc:
    running = None
    print("检测进程失败:", exc)
print("Edge 是否正在运行:", running)

# 有哪些 profile 目录
profiles = []
for name in os.listdir(USER_DATA):
    if name == "Default" or name.startswith("Profile "):
        ck = os.path.join(USER_DATA, name, "Network", "Cookies")
        if os.path.isfile(ck):
            profiles.append((name, ck))
print("可用 profile:", [p[0] for p in profiles])

# Local State 里有没有 os_crypt
try:
    with open(LOCAL_STATE, "r", encoding="utf-8") as f:
        ls = json.load(f)
    oc = ls.get("os_crypt", {})
    print("os_crypt keys:", list(oc.keys()))
    ek = oc.get("encrypted_key", "")
    print("encrypted_key 长度:", len(ek))
except Exception as exc:
    print("读 Local State 失败:", exc)

# 抽样看 cookie 的加密版本
for name, ck_path in profiles:
    tmp = os.path.join(tempfile.gettempdir(), f"_edge_ck_{name.replace(' ', '_')}.db")
    try:
        shutil.copy2(ck_path, tmp)
        con = sqlite3.connect(tmp)
        rows = con.execute(
            "SELECT host_key, name, length(value), substr(encrypted_value,1,3), "
            "length(encrypted_value) FROM cookies WHERE host_key LIKE '%xiaohongshu%' LIMIT 25"
        ).fetchall()
        total = con.execute(
            "SELECT count(*) FROM cookies WHERE host_key LIKE '%xiaohongshu%'"
        ).fetchone()[0]
        con.close()
        print(f"\n[{name}] 小红书相关 cookie 共 {total} 条，抽样：")
        versions = {}
        for host, cname, vlen, prefix, elen in rows:
            p = prefix if isinstance(prefix, str) else prefix.decode("utf-8", "ignore")
            versions[p] = versions.get(p, 0) + 1
            print(f"    {host:<28} {cname:<22} 明文{">0" if vlen else "=0"} 前缀={p!r} 密文长度={elen}")
        print("    版本统计:", versions)
    except Exception as exc:
        print(f"[{name}] 读 cookie 库失败: {exc}")
    finally:
        try:
            os.remove(tmp)
        except Exception:
            pass
