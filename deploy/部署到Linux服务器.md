# 小红书内容合规预警 —— Linux 服务器部署手册

> 适用：**Ubuntu 24.04 LTS（首选）** / 22.04（需补装 Python 3.12）/ Debian 12 / Rocky·Alma 9，2 核 2G 起步
> 系统门槛见 0.4：检测程序要 Python ≥ 3.10，下载器要 Python ≥ 3.12
> 对应程序版本：`xhs_compliance 0.1.0`
> 本手册覆盖：从现有 Windows 机器迁移 → 服务器上跑通 → 每日自动巡检 → 2C2G 调参 → 排障

---

## 0. 先把选择定下来

### 0.1 下载器用不用 Docker

| | 裸跑（推荐） | Docker |
|---|---|---|
| 内存占用 | 只占下载器本身 150~250 MB | 多一层 dockerd 常驻 80~120 MB |
| 2C2G 适配 | 好 | 勉强 |
| 升级 | `git pull` + 重启服务 | 重新 pull 镜像 + 重建容器 |
| 适用场景 | 单机部署、机器小、想省内存 | 机器上已经跑着别的容器、想隔离 |

**结论：2C2G 用裸跑。** Docker 只是打包方式，这个项目对容器没有依赖。
下面第 4 章两条路都写了，按需选一条。

### 0.2 下载器与检测程序是否同机

| 方案 | 形态 | 优点 | 缺点 |
|---|---|---|---|
| **A（本手册主线）** | 下载器 + 检测都在服务器 | 单机、好维护 | 机房 IP 拉小红书有被风控风险 |
| **B** | 下载器留现有 Windows 机 | 用家庭/办公网 IP，风控低 | 两台机器都得在线 |
| **C** | 全部留在现有 Windows 机 | 什么都不用改 | 就是现状 |

方案 B 的做法：服务器上只装第 5 章之后的检测程序，`config/app.yaml` 里
`downloader.api_base` 指向 `http://<Windows机内网IP>:5556`，
并把 Windows 上 `start_web.bat` 改成让下载器监听 `0.0.0.0`（默认只绑 127.0.0.1），同时放行防火墙 5556。

### 0.3 本目录附带的可直接用的文件

| 文件 | 用途 | 部署到 |
|---|---|---|
| `部署到Linux服务器.md` | 本手册 | — |
| `install.sh` | **一键部署脚本**（见 3.0） | 留在 `deploy/`，root 执行 |
| `运行与测试命令速查.md` | 部署后的日常命令 / 测试清单 / 故障快查 | 留在 `deploy/` |
| `xhs-downloader.service` | 下载器 API 守护 | `/etc/systemd/system/` |
| `xhs-compliance-daily.sh` | 每日三步（拉取→巡检→推送） | 留在 `deploy/`，给 timer 调用 |
| `xhs-compliance-daily.service` | 定时任务的一次性执行单元 | `/etc/systemd/system/` |
| `xhs-compliance-daily.timer` | 09:30 / 18:00 触发 | `/etc/systemd/system/` |
| `xhs-compliance-fileserver.service` | Excel 下载链接服务（可选） | `/etc/systemd/system/` |
| `xhs-compliance.env.example` | Cookie / AI Key 集中配置模板 | `/etc/xhs-compliance.env` |

### 0.4 服务器系统要求（先对照确认）

> 内存与磁盘的详细测算、清理策略、告警阈值见 [`服务器配置清单.md`](./服务器配置清单.md)。

| 项 | 要求 | 说明 |
|---|---|---|
| 发行版 | **Ubuntu 24.04 LTS（首选）**、Debian 12、Rocky/Alma 9 | 关键看自带的 Python 版本 |
| **Python** | 检测程序 **≥3.10**；下载器 **≥3.12** | 两个独立 venv，互不影响 |
| 架构 | **x86_64 首选**，aarch64 也可 | numpy / Pillow / curl-cffi 都有 manylinux 轮子 |
| CPU / 内存 | 2 核 2 G 起步，2 核 4 G 舒适 | 见 6.5 调参 |
| 磁盘 | ≥ 20 GB 可用 | `reports/media` 每年约 10~30 GB |
| init 系统 | **systemd** | 容器/精简镜像没有 systemd 就改用 cron + supervisor |
| 时区 | `Asia/Shanghai` | 报告文件名、定时触发都按本地时区 |
| 出网 | `www.xiaohongshu.com`、`pgy.xiaohongshu.com`、`oapi.dingtalk.com`、`dashscope.aliyuncs.com` | 有防火墙白名单就放这些域名 |
| 入网 | 只需 SSH；**5556 不对外**、8099 限内网 | 下载器与文件服务都不要暴露公网 |

**Python 3.12 是硬门槛（下载器要求）**，先确认：

```bash
python3 -V            # 期望 3.12.x
```

- Ubuntu 24.04 自带 3.12 → 直接用。
- Ubuntu 22.04 自带 3.10、Debian 12 自带 3.11 → 下载器装不上，需另装 3.12：
  ```bash
  add-apt-repository -y ppa:deadsnakes/ppa && apt update
  apt install -y python3.12 python3.12-venv
  python3.12 -V
  ```
- Rocky/Alma 9 自带 3.9 → `dnf install -y python3.12 python3.12-pip`，或统一用 `uv` 装解释器。

**不推荐的系统**

| 系统 | 原因 |
|---|---|
| Alpine / 任意 musl 发行版 | `numpy` `Pillow` `curl-cffi` 没有 musl 轮子，要现场编译（还得装 Rust 工具链） |
| CentOS 7 | Python 3.6 + glibc 2.17，3.12 基本装不上；换 Rocky 9 |
| Windows Server | 能跑（就是现在的形态），但本手册的 systemd / cron 全部不适用 |
| 纯容器内跑（无 systemd） | 得自己换成 cron 或 supervisor 管理两个进程 |

---

## 1. 目标架构

```
                       ┌──────────────────────────────────────┐
 systemd 定时 09:30/18:00 │  /opt/xhs-compliance                  │
        │              │  ① tools/pgy_fetch.py  → inbox/*.xlsx │
        ▼              │  ② xhs_compliance --inbox  → 报告/告警 │
 daily.sh ─────────────►│  ③ xhs_compliance --daily-push → 钉钉 │
                       └──────────────┬───────────────────────┘
                                      │ HTTP POST /xhs/detail
                                      ▼
                       ┌──────────────────────────────────────┐
                       │  下载器 API  :5556（本机回环）         │
                       │  settings.json → work_path/folder      │
                       └──────────────┬───────────────────────┘
                                      │ 落盘
                                      ▼
                       /opt/xhs-downloader/Volume/Download/<作品ID>_*
                                      │ 读取
                                      ▼
                       检测程序 media.py（ffmpeg 抽帧）
```

三处路径必须对齐（错一个就“找不到图”，且不报错）：

```
下载器 settings.json: work_path=/opt/xhs-downloader/Volume, folder_name=Download
        ↓ 拼接
config/app.yaml: downloader.download_root=/opt/xhs-downloader/Volume/Download
        ↓ 使用
media.locate_local(root) 在 root 下递归找 <作品ID>_* 的图片/视频
```

---

## 2. 迁移清单：从 Windows 搬什么

### 2.1 必须搬（很小）

| 路径 | 说明 |
|---|---|
| `xhs_compliance/` | 程序本体，约 0.6 MB |
| `config/app.yaml` `config/rules.yaml` | 运行配置 / 关键词规则 |
| `config/local.json` | **真正生效的那层配置**：AI Key、视觉后端、钉钉 webhook、文件服务（见 6.2） |
| `tools/` | `pgy_fetch.py`（拉笔记清单）必需；其余是调试脚本 |
| `requirements.txt` `pyproject.toml` | 依赖 |
| `fixtures/` | 只在跑 `--self-test` 时需要，建议带上 |
| `state/pgy_cookies.txt` | 蒲公英 Cookie，1 KB，**必须搬**（30 天过期一次） |

### 2.2 可选搬

| 路径 | 搬的好处 | 不搬的后果 |
|---|---|---|
| `state/seen.json` | 历史已推过的告警不重复推 | 服务器上第一次跑会把历史违规重推一遍（`dedup` 账本为空） |
| `state/inbox_seen.json` | 已检过的笔记不重复检 | 会重检最近 3 天的笔记（一般可接受） |
| `state/ai_cache.json` | 省 AI 调用费用 | 重新付费 |
| `reports/` `alarms/` | 保留历史留痕 | 历史报告不跟着走（服务器从今天开始记） |

### 2.3 绝对不要搬（1 GB 里 99% 都在这几处）

| 路径 | 实测体积 | 为什么不要 |
|---|---|---|
| `XHS-Downloader(1)/` | **75.3 MB** / 1227 文件 | Windows 的 PyInstaller 产物，Linux 跑不了；已在 `.gitignore` |
| `reports/` | **705.9 MB** / 839 文件 | 下载素材 + 抽帧，服务器重新生成 |
| `state/`（除上面几个 json） | **230.1 MB** | 其中 `pgy_note_list.json` 单个 35 MB，是拉取留痕 |
| `inbox/*` | 小 | 历史导出表，服务器会自己拉新的 |
| `.idea/` `__pycache__/` `*.egg-info/` | 小 | 开发产物 |

一句话记忆：**项目 1 GB，真正要部署的代码只有 1 MB 出头。**

---

## 3. 服务器初始化

### 3.0 一键部署（推荐）

仓库里带了一个幂等的安装脚本 [`deploy/install.sh`](./install.sh)，把本章到第 8 章的手工步骤全串起来了。

```bash
# ① 先把代码拉到服务器（私有仓库凭证见 3.2）
git clone git@github.com-xhs:linzhenyu233/xhs-content-check.git /opt/xhs-compliance

# ② 一条命令装完
cd /opt/xhs-compliance
chmod +x deploy/install.sh
./deploy/install.sh
```

它会做这些事：

| 步骤 | 内容 |
|---|---|
| 1 | 识别发行版/架构/内存，缺 `ffmpeg git curl rsync` 就装（apt / dnf 自适应，RHEL 系自动装 EPEL） |
| 2 | 挑 Python：检测程序 ≥3.10、下载器 ≥3.12，缺 3.12 直接报错并给补装命令 |
| 3 | 内存 <3.5G 且无 swap 时建 2G 交换文件 |
| 4 | 建目录 `/opt/xhs-compliance`、`/opt/xhs-downloader`（**默认以 root 运行，不建任何账号**） |
| 5 | 同步/clone 代码 → 建 venv → `pip install -r requirements.txt` |
| 6 | clone 下载器 → 用 3.12 建 venv → 装依赖 → 生成 `Volume/settings.json`（已存在不动） |
| 7 | 生成 `/etc/xhs-compliance.env`（`chmod 600`，已存在不动），并写入本机实际的 `settings_file` / `download_root` |
| 8 | 安装并启用 systemd：下载器 + 每日 timer（09:30/18:00）；文件服务**只装不启用**（要启用加 `--with-fileserver`，见 8.4） |
| 9 | 注册每日清理 cron（03:10，下载留 7 天 / 抽帧留 15 天，见 9.2；不想要加 `--no-cleanup`） |
| 10 | 冒烟：`--self-test` + 探测 5556 接口 |
| 11 | 打印"还需要手工做哪几步"清单 |

**想手动一步步来（或想核对脚本做了什么），按下表对照：**

| install.sh 的动作 | 手动做法 |
|---|---|
| 装系统依赖、检查 Python 版本 | 3.1 的 ②（Python 3.12 见 0.4） |
| 建 2G swap | 3.1 的 ③ |
| 建目录 | 3.1 的 ⑤ |
| clone 代码 | 3.2 |
| 建 venv、装依赖 | 第 5 章 |
| 部署下载器 | 4.1 → 4.2（settings.json） |
| 生成 `/etc/xhs-compliance.env` 并写入下载器路径 | **6.3** |
| 安装 systemd（下载器 / 每日任务 / 文件服务） | 4.3、8.1、8.4 |
| 注册每日清理 cron | `cleanup.sh` + `crontab -e` 加一行（见 9.2） |
| 冒烟自检 | 第 7 章 |
| 补 `config/local.json`、`pgy_cookies.txt` | 2.1、6.2 |

常用参数：

```bash
./deploy/install.sh --help

./deploy/install.sh --skip-downloader        # 方案 B/C：下载器在别的机器上
./deploy/install.sh --with-fileserver        # 顺带启用 Excel 下载服务（:8099，见 8.4）
./deploy/install.sh --no-cleanup             # 不注册每日清理（默认会注册，见 8.5）
./deploy/install.sh --no-systemd             # 容器/无 systemd 环境，自己接 cron
./deploy/install.sh --dir /data/xhs --dl-dir /data/xhs-dl --user appuser
./deploy/install.sh --swap no                # 不创建交换文件
./deploy/install.sh -y                       # 全程不交互
```

**运行身份：默认直接用 root，不创建任何账号**（systemd 单元里的 `User=` 是注释状态）。
只有显式传 `--user <name>` 才会 `useradd` 建号并把单元里的 `User=` 放开。

脚本**重复执行安全**：已存在的 venv、`settings.json`、`/etc/xhs-compliance.env` 都不会被覆盖；
代码同步时排除 `reports/ alarms/ state/ logs/ out/ inbox/* config/local.json .venv`，不会碰已有数据。

> 装完仍要手工补 `config/local.json` 和 `state/pgy_cookies.txt`（仓库里没有），脚本最后会把命令打出来。

下面的 3.1、3.2 是**手工步骤**，用于脚本不适用（或想逐步核对）时。

### 3.1 初始化系统（手工）：时区 / 依赖 / swap / 目录

```bash
# ① 时区（很重要：报告文件名、cron 触发都按本地时区）
timedatectl set-timezone Asia/Shanghai
timedatectl status | grep 'Time zone'

# ② 系统依赖
apt update
apt install -y python3 python3-venv python3-pip ffmpeg git rsync curl

# ffmpeg 必须在【检测程序】这一侧，抽帧是 media.py 调 shutil.which("ffmpeg") 做的
ffmpeg -version | head -1

# 版本核对：检测程序 >= 3.10 即可，但下载器要求 >= 3.12（见 0.4）
python3 -V
# Ubuntu 22.04 / Debian 12 上若低于 3.12，补装：
#   apt install -y software-properties-common
#   add-apt-repository -y ppa:deadsnakes/ppa && apt update
#   apt install -y python3.12 python3.12-venv
# 之后第 4、5 章的命令里把 python3 换成 python3.12

# ③ 2 G 内存加 2 G swap 兜底（避免并发峰值被 OOM Killer 干掉）
fallocate -l 2G /swapfile && chmod 600 /swapfile
mkswap /swapfile && swapon /swapfile
echo '/swapfile none swap sw 0 0' >> /etc/fstab
free -h

# ④ 专用账号（可选；不建就用 root 跑）
#    useradd -m -s /bin/bash xhs

# ⑤ 目录规划
mkdir -p /opt/xhs-compliance /opt/xhs-downloader
```

### 3.2 传代码（git clone）

代码已托管在私有仓库 `https://github.com/linzhenyu233/xhs-content-check`，
仓库里只放代码/规则/文档（`.gitignore` 已排除密钥与运行时数据），clone 即可。

**① 先用 deploy key 配置只读凭证**（推荐；PAT 会明文留在 `.git/config`）

```bash
ssh-keygen -t ed25519 -C "xhs-server" -f /root/.ssh/xhs_deploy -N ""
cat /root/.ssh/xhs_deploy.pub
# 复制输出，粘贴到 GitHub → 仓库 Settings → Deploy keys → Add deploy key（不要勾 Allow write access）
```

```bash
cat >> /root/.ssh/config <<'EOF'
Host github.com-xhs
  HostName github.com
  User git
  IdentityFile /root/.ssh/xhs_deploy
  IdentitiesOnly yes
EOF
chmod 600 /root/.ssh/config
```

**② clone**

```bash
mkdir -p /opt
git clone git@github.com-xhs:linzhenyu233/xhs-content-check.git /opt/xhs-compliance
```

不想配 key 就用 PAT（把 Token 当密码，注意别提交进仓库）：

```bash
git clone https://<你的账号>:<PAT>@github.com/linzhenyu233/xhs-content-check.git /opt/xhs-compliance
```

**③ 补两个被 git 忽略的文件（必须，否则静默降级）**

仓库里**故意没有**这两个文件，缺了不会报错，但 AI 不生效、钉钉不推、拉不到笔记：

```bash
# 在 Windows 上执行（路径相对 c:\Users\zssj\PycharmProjects\自动化检测预警）
scp state/pgy_cookies.txt root@<服务器IP>:/opt/xhs-compliance/state/
scp config/local.json     root@<服务器IP>:/opt/xhs-compliance/config/
```

（可选）带上历史账本，避免服务器首次运行时把历史违规重推一遍：

```powershell
scp state/seen.json state/inbox_seen.json state/ai_cache.json root@<服务器IP>:/opt/xhs-compliance/state/
```

**④ 建运行时目录并核对**

```bash
cd /opt/xhs-compliance
mkdir -p inbox reports alarms state logs
ls config/                 # app.yaml rules.yaml local.json（local.json 来自 ③）
ls deploy/                 # 应能看到 systemd 单元与 daily.sh
```

> 仓库只放代码，`reports/`、`alarms/`、`state/`、`inbox/*`、`XHS-Downloader(1)/` 都在忽略列表里，
> 所以 clone 下来是"干净的新机器"状态，历史数据按需从 Windows 机单独拷。

**后续升级**：`cd /opt/xhs-compliance && git pull && systemctl restart xhs-downloader`（改的是下载器目录时重启对应服务）。

<details>
<summary>备选：不用 git，直接传文件（内网环境 / 无外网时）</summary>

```powershell
# Windows PowerShell：tar 白名单，不会误传 1 GB 运行时数据
cd c:\Users\zssj\PycharmProjects\自动化检测预警
tar -czf $env:TEMP\xhs-deploy.tar.gz `
    xhs_compliance config tools fixtures deploy `
    requirements.txt pyproject.toml README.md 操作手册.md
scp $env:TEMP\xhs-deploy.tar.gz root@<服务器IP>:/tmp/
```

```bash
# 服务器
cd /opt/xhs-compliance
tar -xzf /tmp/xhs-deploy.tar.gz && mkdir -p inbox reports alarms state logs
```
</details>

---

## 4. 部署下载器（XHS-Downloader）

### 4.1 裸跑（2C2G 推荐）

下载器要求 **Python ≥ 3.12**（`pyproject.toml` 里写死），依赖里有 `curl-cffi`、`textual`、`fastapi`、`uvicorn`，全部是纯轮子，x86_64 / aarch64 都可直接装。

```bash
cd /opt/xhs-downloader

git clone --depth 1 https://github.com/JoeanAmier/XHS-Downloader.git .
# 拉不动就换镜像：git clone --depth 1 https://gitcode.com/gh_mirrors/xh/XHS-Downloader.git .

python3.12 -m venv .venv          # 系统 python3 已是 3.12 时用 python3
. .venv/bin/activate
pip install --no-cache-dir -U pip
pip install --no-cache-dir -r requirements.txt
```

装的时候留意两点：

- 若报 `requires-python >=3.12` 而你的解释器是 3.10/3.11 → 回 0.4 补装 3.12，**别用 `--ignore-requires-python` 硬装**。
- 若 `curl-cffi` 走到源码编译（出现 `Building wheel` 且卡很久）→ 说明当前平台没有匹配的轮子，通常是 Alpine/ARM 太新的 glibc 组合，换 Ubuntu 24.04 x86_64 最省事（编译还要 Rust 工具链）。

首次启动，让它自己生成配置（**必须在它的目录下启动**，配置在 `./Volume/`）：

```bash
cd /opt/xhs-downloader
.venv/bin/python main.py api
# 看到监听 5556 即可 Ctrl+C，接下来改配置
```

**2.8 起还要配 API 鉴权令牌**（缺了所有取数都是 403，这是最容易卡住的一步）。

令牌由下载器用 `Volume/auth_secret.key` 做 HMAC 生成，**不设过期时间**，生成一次填一次就行：

```bash
cd /opt/xhs-downloader
.venv/bin/python -c "from source.module.auth import generate_auth_token as g; print(g())"
# 输出形如 eyJjcmVhdGVfdGltZSI6MTc5NDIwNjYzOCwi...Ksrfcko8SetH8VRUUkhaWpWCX3IHL76AFASUUL33F_0
```

把它写进 `/etc/xhs-compliance.env`：

```bash
sed -i '/^XHS_DOWNLOADER_TOKEN=/d' /etc/xhs-compliance.env
echo "XHS_DOWNLOADER_TOKEN=<上面那条输出>" >> /etc/xhs-compliance.env
chmod 600 /etc/xhs-compliance.env
```

也可以从启动日志里抄（日志里被折成两行，拼起来才是完整的）：

```bash
journalctl -u xhs-downloader -n 40 --no-pager | grep -A2 '鉴权令牌'
```

> 换了机器 / 删了 `Volume/auth_secret.key` → 令牌失效，重新生成。
> `install.sh` 部署时会自动生成并写入（见 3.0），手工部署才需要做这一步。

### 4.2 改 `Volume/settings.json`

```bash
nano /opt/xhs-downloader/Volume/settings.json
```

要动这几项（其余保持默认）：

```json
{
  "work_path": "/opt/xhs-downloader/Volume",
  "folder_name": "Download",
  "name_format": "作品标题",
  "record_data": true,
  "folder_mode": true,
  "image_download": true,
  "video_download": true,
  "cookie": "web_session=xxxx; a1=xxxx; webId=xxxx"
}
```

逐项说明：

- `work_path` 必须是**服务器绝对路径**，不要写 `./Volume`。写成相对路径时，检测程序那边拼出来的 `download_root` 会跟着**进程 cwd** 漂移，换个目录启动就找不到图。
- `folder_name` 是 `work_path` 下的子目录名，最终下载根 = `/opt/xhs-downloader/Volume/Download`。
- `record_data: true` 才会生成 `ExploreData.db`（只有 `--all-local` 用到）。
- `name_format` 是**`<作品ID>_` 之后那段**的模板（作品ID 由程序自动加，不要写进来，否则会重复成 `<ID>_<ID>_标题`）。默认含“作品描述”，中文标题 + 长描述容易撞 Linux 单段文件名 255 字节上限报 `File name too long`，所以这里只留“作品标题”。检测程序定位媒体只依赖前缀 `<作品ID>_`（`36:43:xhs_compliance/media.py`），改这段没有副作用。
  如果不想动这一项，也可以先跑，真报了再改（脚本生成的 settings.json 不含该字段，走下载器默认值）。
- `cookie` 就是小红书网页登录态（F12 → Network → 任意 xiaohongshu 请求 → 复制 Cookie）。留空也能跑一部分，但大概率取数失败。

### 4.3 用 systemd 守护

仓库里已带好：[`deploy/xhs-downloader.service`](./xhs-downloader.service)

用 **root** 执行（假设代码已传到 `/opt/xhs-compliance`）：

```bash
cp /opt/xhs-compliance/deploy/xhs-downloader.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now xhs-downloader
systemctl status xhs-downloader --no-pager

# 验证接口（项目 ping() 探测的就是这个地址）
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:5556/openapi.json   # 期望 200
```

### 4.4 备选：Docker 版

```bash
docker pull joeanamier/xhs-downloader      # 或 ghcr.io/joeanamier/xhs-downloader

mkdir -p /opt/xhs-downloader/Volume
docker run -d --name xhs-downloader \
  --restart unless-stopped \
  -p 127.0.0.1:5556:5556 \
  -v /opt/xhs-downloader/Volume:/app/Volume \
  -e TZ=Asia/Shanghai \
  joeanamier/xhs-downloader python main.py api
```

- 卷必须挂到 **`/app/Volume`**（镜像声明的 `VOLUME`），`settings.json` 在里面。
- `python main.py api` 是 API 模式；不写就是 TUI 模式，没有 5556。
- 只绑 `127.0.0.1`，**不要** `-p 5556:5556` 暴露到公网。
- 容器内路径映射：`/app/Volume/Download` ↔ 宿主机 `/opt/xhs-downloader/Volume/Download`。

---

## 5. 部署检测程序

```bash
cd /opt/xhs-compliance

python3 -m venv .venv
. .venv/bin/activate
pip install --no-cache-dir -U pip
pip install --no-cache-dir -r requirements.txt
pip install --no-cache-dir -e .        # 可选：装了才有 xhs-compliance / xhs-menu 命令

# 目录自检
mkdir -p inbox reports alarms state logs
ls -1
```

依赖只有 5 个纯 Python 包（PyYAML / Pillow / numpy / openpyxl / openai），全部有二进制轮子，无编译坑。

> 检测程序只要 **Python ≥ 3.10**，与下载器（≥ 3.12）**用各自独立的 venv**，互不影响。
> 如果这台机器同时跑下载器，这里直接用 3.12 建 venv 也没问题（本项目在 3.12 上正常）。

> `run_menu.bat` / `xhs-menu` 在服务器上**不要用**：菜单里有大量 Windows 专属逻辑（netstat 探端口、start 批处理、pythonw 后台）。服务器统一走命令行。

---

## 6. 配置

配置优先级：**环境变量 > `config/local.json` > `config/app.yaml` > 代码默认值**（`218:241:xhs_compliance/config.py`）。
很多人只改 `app.yaml` 发现不生效，原因就是 `local.json` 里已经覆盖了。

### 6.1 `config/app.yaml` 的 Linux 差异项

只需改 `downloader` 段，其余保持原样：

```yaml
downloader:
  api_base: "http://127.0.0.1:5556"
  settings_file: "/opt/xhs-downloader/Volume/settings.json"
  download_root: "/opt/xhs-downloader/Volume/Download"   # 必须写绝对路径
  cookie: ""                                             # 留空=读 settings.json
  timeout: 180
  start_bat: ""                                          # Linux 无意义，留空
```

`start_bat` 留空的原因：它只在 Windows 版“下载器没开就帮你拉起”的逻辑里用到，服务器上由 systemd 负责开机自启。

> **用 `install.sh` 部署时不用手改这个文件**：脚本会把 `settings_file` / `download_root` 写进
> `/etc/xhs-compliance.env`（环境变量优先级更高），从而保持 `app.yaml` 干净、`git pull` 升级不冲突。
> **手动部署**也可以走同样路子，按 6.3 建那个文件即可，效果完全一样；不建就按上面的改 `app.yaml`。
> 代价是**手工交互执行命令前要先加载环境变量**：
>
> ```bash
> set -a; . /etc/xhs-compliance.env; set +a
> cd /opt/xhs-compliance && .venv/bin/python -m xhs_compliance --list-rules
> ```
>
> `deploy/xhs-compliance-daily.sh` 和 systemd 服务已经自动做了这一步，只有你 SSH 上去手敲命令时才需要。

### 6.2 `config/local.json`：真正生效的那层

现有 Windows 机器上的内容（已确认）：

```json
{
  "ai": {
    "enabled": true,
    "model": "qwen3-vl-plus",
    "vision_max_images": 2,
    "video_max_images": 4,
    "mode": "hybrid",
    "api_key": "sk-xxxx"
  },
  "vision": { "backend": "llm" },
  "detect": { "expect": "diamond" },
  "notify": {
    "dingtalk_webhook": "https://oapi.dingtalk.com/robot/send?access_token=xxxx",
    "file_server": { "enabled": true, "port": 8099, "host": "" }
  }
}
```

**必须原样搬过去**，否则服务器上 `app.yaml` 里 `ai.enabled: false`、`vision.backend: heuristic` 会开始生效，检测行为从“AI 看图”退回“关键词 + 色彩统计”，结论会明显变化，且你不会收到任何提示。

### 6.3 `/etc/xhs-compliance.env`（手动创建，推荐）

不建这个文件也能跑（密钥留在 `local.json` / `settings.json` 里），但建了有三个好处：
① 密钥不进代码目录、`chmod 600` 一把锁；② 下载器路径不用改 `app.yaml`，`git pull` 升级不冲突；
③ 与 `install.sh` 部署出来的结构完全一致，排障时好对照。

**手动步骤**

```bash
cp /opt/xhs-compliance/deploy/xhs-compliance.env.example /etc/xhs-compliance.env
nano /etc/xhs-compliance.env
```

至少填/确认下面这些（其余行可以留注释）：

```bash
TZ=Asia/Shanghai
XHS_DOWNLOADER_API=http://127.0.0.1:5556
# Cookie 必须用单引号包起来：里面带分号，不加引号会被 shell 截断成第一个字段
XHS_COOKIE='web_session=xxxx; a1=xxxx; webId=xxxx'
DASHSCOPE_API_KEY=sk-xxxx                     # 开 AI 复核才需要

# 这两行是关键：不写的话会退回程序默认的 Windows 路径（读不到也不报错）
XHS_DOWNLOADER_SETTINGS=/opt/xhs-downloader/Volume/settings.json
XHS_DOWNLOAD_ROOT=/opt/xhs-downloader/Volume/Download

# XHS-Downloader 2.8 起 api 模式要求 Bearer 令牌，缺了所有取数都是 403
XHS_DOWNLOADER_TOKEN=eyJjcmVhdGVfdGltZSI6...（见 4.1 末尾的生成方法）
```

```bash
chmod 600 /etc/xhs-compliance.env
chown root:root /etc/xhs-compliance.env        # 用专用账号时：chown root:xhs
```

**建了之后要配套改两处**

1. `config/app.yaml` 的 `settings_file` / `download_root` **不用再改**（环境变量优先级更高），
   保持仓库原样，这样 `git pull` 不会冲突。想走文件配置也可以，但**二选一，别两边写不同值**。
2. `config/local.json` 里的 `ai.api_key`、`downloader.cookie` 建议改成 `""`，交给环境变量。

**手工执行命令前必须加载**，否则读到的是默认路径：

```bash
set -a; . /etc/xhs-compliance.env; set +a
```

（systemd 单元和 `xhs-compliance-daily.sh` 内部已自动加载，只有 SSH 上去手敲命令时需要。）

模板见 [`deploy/xhs-compliance.env.example`](./xhs-compliance.env.example)；各 systemd 单元都用
`EnvironmentFile=-/etc/xhs-compliance.env` 加载它（`-` 表示文件不存在也不报错）。

### 6.4 两套 Cookie，别搞混

| Cookie | 放哪 | 失效症状 | 有效期 |
|---|---|---|---|
| 小红书登录态 | `settings.json` 的 `cookie` / `XHS_COOKIE` | 单条报“作品拉取失败” | 数周到数月 |
| 蒲公英后台 | `state/pgy_cookies.txt` | `pgy_fetch.py` 报“换链接失败”、拉不到列表 | 约 30 天 |

### 6.5 2C2G 调参（建议直接改）

```yaml
run:
  workers: 2                  # 默认 3，2G 机器降到 2
media:
  max_images: 6               # 默认 9
  video_frames: 4             # 默认 6
ai:
  max_calls: 120              # 只在开启 AI 时有意义
  vision_max_images: 2
```

内存粗算（估算，以 `systemctl status` / `ps -o rss` 实测为准）：

| 组件 | 常驻 | 峰值 |
|---|---|---|
| 下载器 API | 150~250 MB | ~300 MB |
| 检测主进程（Pillow+numpy） | 80~150 MB | 视并发 |
| ffmpeg 抽帧 | 每路 50~120 MB | 2 路 ≈ 200 MB |

默认参数（3 并发 × 9 图 × 6 帧）峰值可到 1.2~1.4 GB，2 G 机器没有余量；按上表调完约 600~900 MB，安全。

---

## 7. 冒烟验证（按顺序，别跳步）

```bash
cd /opt/xhs-compliance
. .venv/bin/activate

# 加载部署时写进环境的配置（settings_file / download_root / cookie / AI Key）
# 不加载的话，下载器路径会退回 app.yaml 的默认值（Windows 路径），取数会失败
set -a; . /etc/xhs-compliance.env; set +a

# ① 下载器接口是否连通（探测地址与程序 ping() 一致，期望 200）
curl -s -o /dev/null -w 'downloader=%{http_code}\n' http://127.0.0.1:5556/openapi.json

# ② 离线自检：规则/视觉/端到端，不联网、不需要下载器
python -m xhs_compliance --self-test

# ③ 规则加载（确认 rules.yaml 生效）
python -m xhs_compliance --list-rules | head -30

# ④ 媒体定位：随便找一个已下载的作品目录名，确认前缀匹配
ls /opt/xhs-downloader/Volume/Download | head

# ⑤ 单条真机：验证 cookie + 取数 + 下载 + 判定（关键一步）
python -m xhs_compliance "https://www.xiaohongshu.com/explore/<作品ID>?xsec_token=..." --expect diamond

# ⑥ 收件箱链路（先只看解析，不检测）
python tools/pgy_fetch.py --days 3
python -m xhs_compliance --inbox --list-inbox

# ⑦ 小批实跑：先限制 2 条，确认 AI 额度和钉钉推送都通
python -m xhs_compliance --inbox --limit 2
python -m xhs_compliance --daily-report          # 只打印不推送
```

各步失败的最可能原因：

| 失败现象 | 原因 |
|---|---|
| ① 非 200 / 连接被拒 | 下载器没起、端口不是 5556 |
| ⑤ “作品拉取失败” | 小红书 Cookie 失效 / `xsec_token` 过期 |
| ⑤ 能拉到数据但“画面无判定” | `download_root` 写错，`media.locate_local` 找不到文件 |
| ⑤ 视频只走文本 | 没装 ffmpeg 或 PATH 里没有 |
| ⑦ 报“未配置渠道” | `local.json` 没搬、webhook 为空 |

**“找不到图”的判定方法**：报告 `reports/scan-YYYYMMDD.jsonl` 里该条记录的 `degraded` 字段会写明降级原因；同时 `media` 数组为空就是没定位到。

---

## 8. 定时任务

原 Windows 上是两个计划任务：**09:30 morning / 18:00 evening**，都由 `run_daily.bat` 执行
「拉取 → 巡检 → 推送」三步，推送用 `--daily-incremental` 保证一天两次不重复。
Linux 上二选一。

### 8.1 systemd timer（推荐）

仓库已带：[`deploy/xhs-compliance-daily.sh`](./xhs-compliance-daily.sh)、
[`deploy/xhs-compliance-daily.service`](./xhs-compliance-daily.service)、
[`deploy/xhs-compliance-daily.timer`](./xhs-compliance-daily.timer)

用 **root** 执行：

```bash
cd /opt/xhs-compliance
chmod +x deploy/xhs-compliance-daily.sh

cp deploy/xhs-compliance-daily.service deploy/xhs-compliance-daily.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now xhs-compliance-daily.timer

systemctl list-timers xhs-compliance-daily.timer --no-pager
```

手动立刻跑一次并看结果：

```bash
systemctl start xhs-compliance-daily.service
journalctl -u xhs-compliance-daily.service -n 50 --no-pager
tail -n 50 /opt/xhs-compliance/logs/daily_push.log
```

`Persistent=true` 已打开：机器关机错过时间点，开机后补跑一次。

### 8.2 cron（简单版）

```bash
crontab -e     # root 的 crontab（若用了专用账号，则 crontab -u xhs -e）
30 9  * * * /opt/xhs-compliance/deploy/xhs-compliance-daily.sh
0  18 * * * /opt/xhs-compliance/deploy/xhs-compliance-daily.sh
```

注意：cron 环境变量很少，脚本里已经显式 `cd` 并加载了 `/etc/xhs-compliance.env`，不要依赖登录 shell。

### 8.3 定时任务脚本做了什么

`deploy/xhs-compliance-daily.sh` 等价于原来的 `run_daily.bat`，三步：

```
① python tools/pgy_fetch.py --days 3      # 拉最近 3 天（接口 T+1~T+2 延迟，多拉防漏）
② python -m xhs_compliance --inbox --quiet # 只检测账本里没见过的笔记
③ python -m xhs_compliance --daily-push --daily-incremental
```

与原 bat 的差异（都是 Windows 专属逻辑，服务器上不需要）：

- 原 bat 会用 `netstat` 探 5556 并 `start start_web.bat` 拉起下载器 → 现在由 `xhs-downloader.service` 常驻。
- 原 bat 会探 8099 并拉起文件服务 → 现在由 `xhs-compliance-fileserver.service` 常驻。
- 脚本用 `flock` 防重叠：上一轮没跑完时第二轮直接跳过。

### 8.4 Excel 下载链接（默认关闭）

**先说结论：公网服务器上一般不要开。** `fileserver.py` 是个 60 行的
`SimpleHTTPRequestHandler`，**零鉴权 + 目录列表**，开了等于把 `reports/daily`
下所有日报公开（博主昵称、笔记标题、违规原因、生成时间）。

#### 消息里出现打不开的链接？

如果钉钉/企业微信里出现了 `http://10.x.x.x:8099/2026-11-09.xlsx` 这种点不开的链接，
说明 `config/local.json` 里的 `notify.file_server.enabled` 还是 `true`（多半是从 Windows
整份搬过来的），但文件服务并没有启用。**两个原因叠加**：

1. 服务没启动 → 8099 没人监听
2. `notify.file_server.host` 留空 → 程序调 `local_ip()` 取的是**内网 IP**（如 `10.1.0.4`），公网根本路由不过去

先确认：

```bash
systemctl is-active xhs-compliance-fileserver      # 期望 inactive 就是这个问题
ss -lntp | grep 8099                              # 无输出=没监听
```

#### 三选一

| 选择 | 做法 | 适用 |
|---|---|---|
| **不要链接**（推荐） | `local.json` 里改 `"file_server": { "enabled": false }` | 大多数情况；表格自己 `scp` 下来或手动发群 |
| 要链接 | ① `systemctl enable --now xhs-compliance-fileserver` ② `file_server.host` 填**公网 IP** ③ 云控制台防火墙放行 8099（限来源） | 内网/办公网访问 |
| 要链接又不想开公网 | nginx 反代 + basic auth，或挂到共享盘/网盘 | 有现成 web 服务时 |

**用 `install.sh` 部署的话**：

```bash
./deploy/install.sh --with-fileserver     # 启用服务，并自动把公网 IP 写进 local.json
```

`--with-fileserver` 会：
- 从腾讯云 metadata 取公网 IP，写进 `notify.file_server.host`（取不到会提示手工填）
- `systemctl enable --now xhs-compliance-fileserver`
- 提醒你去防火墙放行 8099

不带这个参数时，脚本会**检查 `local.json` 是否把链接打开了**，打开但服务没启用就明确告警
（而不是像以前一样只在末尾一行带过）。

#### 手工部署

```bash
# root 执行
cp /opt/xhs-compliance/deploy/xhs-compliance-fileserver.service /etc/systemd/system/
systemctl daemon-reload && systemctl enable --now xhs-compliance-fileserver
systemctl status xhs-compliance-fileserver --no-pager

# host 必须写公网 IP，否则生成内网地址
nano /opt/xhs-compliance/config/local.json
#   "file_server": { "enabled": true, "port": 8099, "host": "81.71.68.149" }
```

然后腾讯云控制台 → 轻量应用服务器 → 防火墙 → 添加规则：`TCP 8099`，
**来源填公司出口 IP**，不要 `0.0.0.0/0`。

改完重推一次才有新链接：

```bash
python -m xhs_compliance --daily-push --daily-force
```

> 钉钉自定义机器人本来就不能发文件，这个链接只是把 xlsx 摊在一个 HTTP 目录里。
> 不想折腾就直接关掉，`reports/daily/*.xlsx` 用 `scp` 取走即可。

---

## 9. 日常运维

### 9.1 日志与产物

| 路径 | 内容 |
|---|---|
| `reports/scan-YYYYMMDD.jsonl` | 全量留痕（含 PASS） |
| `alarms/alarm-YYYYMMDD.jsonl` `.md` | 违规告警 |
| `reports/daily/YYYY-MM-DD.md` / `内容合规预警_YYYY-MM-DD.xlsx` | 每日汇总 |
| `logs/daily_push.log` | 定时任务日志 |
| `state/*.json` | 去重账本、AI 缓存、推送水位 |
| `journalctl -u xhs-downloader` | 下载器日志 |

### 9.2 磁盘清理（已自动化，每天 03:10）

素材是持续增长的，所以部署时 `install.sh` **默认就会注册**每日清理（`deploy/cleanup.sh`）：

| 目录 | 保留 |
|---|---|
| 下载器下载原件 `<dl-dir>/Volume/Download` | **7 天** |
| 视频抽帧 `reports/media/*_frames` | **15 天** |

只删这两类时，稳定占用约 1~4 GB（看日更量），磁盘不再无限增长。详细测算见 [`服务器配置清单.md`](./服务器配置清单.md)。

```bash
# 先看会删哪些（列出目录 + 体积），不实际删
/opt/xhs-compliance/deploy/cleanup.sh --dry-run

# 立即执行一次
/opt/xhs-compliance/deploy/cleanup.sh

# 临时收紧保留天数
/opt/xhs-compliance/deploy/cleanup.sh --download-days 3 --frame-days 7

# 确认 cron 已注册 / 查看执行记录
crontab -l | grep cleanup
tail -20 /opt/xhs-compliance/logs/cleanup.log
```

不想自动清理就重跑部署时加 `--no-cleanup`，再按需手工执行上面的命令。

> 清理按**目录 mtime** 判断，中文标题不影响；`_frames` 之外的目录不会被误删。

查占用：

```bash
du -sh /opt/xhs-compliance/* /opt/xhs-downloader/Volume/* | sort -h
```

`state/pgy_daily`（每日清单留痕）默认不清理，需要时手动执行：

```bash
find /opt/xhs-compliance/state/pgy_daily -type f -mtime +90 -delete
```

### 9.3 备份（每周）

真正需要备份的只有“配置 + 账本”，不到 1 MB（可选带上 `reports/`）：

```bash
tar -czf /var/backups/xhs-$(date +%F).tar.gz \
    -C /opt/xhs-compliance config state reports/daily
```

`config/local.json` 和 `state/pgy_cookies.txt` 含密钥，备份文件要 `chmod 600`。

### 9.4 升级

```bash
# 检测程序
cd /opt/xhs-compliance && . .venv/bin/activate
# 重新上传代码后：
pip install -r requirements.txt
python -m xhs_compliance --self-test

# 下载器（裸跑）
cd /opt/xhs-downloader && git pull && .venv/bin/pip install -r requirements.txt
systemctl restart xhs-downloader

# 下载器（Docker）
docker pull joeanamier/xhs-downloader
docker rm -f xhs-downloader && docker run ...（同 4.4）
```

### 9.5 重启顺序

```bash
systemctl restart xhs-downloader        # 先下载器
systemctl restart xhs-compliance-fileserver
# 定时任务无需重启，下次触发自动用新代码
```

---

## 10. 故障排查表

| 症状 | 最可能原因 | 处理 |
|---|---|---|
| 全部笔记“作品拉取失败” | 小红书 Cookie 失效 / 链接 `xsec_token` 过期 | 更新 `settings.json` 的 cookie；重新导出链接（token 有时效，导出后尽快跑） |
| `pgy_fetch.py` 拉不到列表 | 蒲公英 Cookie 过期（约 30 天） | 重抓 `state/pgy_cookies.txt` |
| 报告里 `media` 为空、判定全是“仅文本” | `downloader.download_root` 配错，或 `work_path` 写成相对路径 | 对齐第 1 章的三处路径 |
| 下载器日志报 `File name too long` | 标题+描述拼出的目录名超 255 字节 | `settings.json` 的 `name_format` 去掉“作品描述” |
| 进程被 OOM Killer 杀掉 | 并发过高（看 `dmesg \| tail`） | `run.workers: 1`、加 swap、降 `video_frames` |
| 推送说“今天已经推送过” | `state/daily_sent.json` 已有当天水位 | `--daily-force` 重发；或删掉当天条目 |
| 钉钉报 310000 / 关键词不匹配 | 机器人安全设置 | 只勾“加签”并填 `dingtalk_secret`，不要用 IP 白名单 |
| AI 不生效、结论和关键词一致 | `config/local.json` 没搬（`ai.enabled` 回到 false） | 搬 `local.json`，或 `--ai-check` 验证模型连通 |
| AI 报额度/鉴权错误 | Key 失效或额度用尽 | `python -m xhs_compliance --ai-usage` 查用量 |
| `--all-local` 报“没找到作品数据库” | `ExploreData.db` 在 `<download_root>/ExploreData.db`，新卷里没有 | 日常不用它；要迁移历史就把整个下载根目录拷过来 |
| 定时任务没跑 | 时区不对 / timer 未 enable | `timedatectl`、`systemctl list-timers`、`journalctl -u xhs-compliance-daily` |
| 抽帧全部降级 | 服务器没 ffmpeg 或不在 PATH | `apt install ffmpeg`，或 `media.ffmpeg` 写绝对路径 |
| 所有笔记“作品拉取失败”，下载器日志是 `POST /xhs/detail 403` | **XHS-Downloader ≥2.8 的 API 要 Bearer 令牌**，`XHS_DOWNLOADER_TOKEN` 没配 | 见 4.1 末尾：生成令牌写入 `/etc/xhs-compliance.env` 后重跑 |
| 部分笔记报 `下载器内部错误（HTTP 500）` | 下载器处理该作品时内部异常（小红书返回空响应/风控），多因作品已删或仅自己可见 | 程序已自动重试 2 次（`downloader.retries`，环境变量 `XHS_DOWNLOADER_RETRIES`），重试仍失败就当该条已失效；失败不记账，下次自动再试 |

---

## 11. 与 Windows 版的差异小结

| Windows 做法 | Linux 对应 |
|---|---|
| `run_menu.bat` / `xhs-menu` 菜单 | 不用；直接命令行 |
| `start_web.bat` 拉起下载器（`main.exe api`） | `systemctl start xhs-downloader`（`main.py api`） |
| `install_autostart.bat`（登录自启） | systemd `enable`（开机自启） |
| `install_daily_task.bat`（09:30 / 18:00） | systemd timer 或 cron |
| `run_daily.bat` | `deploy/xhs-compliance-daily.sh` |
| `start_file_server.bat`（`pythonw` 后台） | `xhs-compliance-fileserver.service` |
| `PYTHONUTF8=1` 环境变量 | 不需要（Linux 默认 UTF-8） |
| `.bat` 里的 `netstat` 探端口 | systemd 依赖 + `Restart=always` |

---

## 附录 A：常用命令速查

> 更完整的命令、测试清单、故障快查看 [`运行与测试命令速查.md`](./运行与测试命令速查.md)。

```bash
# 服务
systemctl status xhs-downloader xhs-compliance-fileserver --no-pager
systemctl restart xhs-downloader
journalctl -u xhs-downloader -f

# 定时任务
systemctl list-timers xhs-compliance-daily.timer
sudo systemctl start xhs-compliance-daily.service
tail -f /opt/xhs-compliance/logs/daily_push.log

# 手工巡检
cd /opt/xhs-compliance && . .venv/bin/activate
python -m xhs_compliance --inbox --quiet
python -m xhs_compliance --daily-push --daily-incremental
python -m xhs_compliance --all-local            # 巡检本地已下载内容，不联网
python -m xhs_compliance --ai-check             # AI 连通性
python -m xhs_compliance --ai-usage             # AI 用量
python -m xhs_compliance --json-out /tmp/r.json "<链接>"

# 资源
free -h; df -h /opt; du -sh /opt/xhs-compliance/* | sort -h
ps -eo pid,rss,comm --sort=-rss | head -10
```

## 附录 B：目录总览（部署完成后）

```
/opt/xhs-compliance/
├─ xhs_compliance/          程序包
├─ config/                  app.yaml / rules.yaml / local.json
├─ tools/                   pgy_fetch.py 等
├─ fixtures/                离线样例
├─ deploy/                  本手册 + service/timer/脚本
├─ inbox/                   蒲公英导出表（自动生成）
├─ reports/                 全量留痕 + daily/*.md|xlsx + media/
├─ alarms/                  违规告警
├─ state/                   账本 / 缓存 / pgy_cookies.txt
├─ logs/                    定时任务日志
└─ .venv/

/opt/xhs-downloader/        下载器（裸跑时）
├─ main.py ...
├─ .venv/
└─ Volume/
   ├─ settings.json
   ├─ ExploreData.db
   └─ Download/<作者>_<昵称>/<作品ID>_*/

/etc/systemd/system/
├─ xhs-downloader.service
├─ xhs-compliance-daily.service
├─ xhs-compliance-daily.timer
└─ xhs-compliance-fileserver.service

/etc/xhs-compliance.env     可选：集中放 Cookie / AI Key（chmod 600）
```
