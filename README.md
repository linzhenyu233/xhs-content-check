# 小红书内容合规检测预警（简易验证版）

对小红书账号/商品帖做"品类一致性"巡检：把内容（文字 + 图文/视频画面）拉下来，
判断它**是不是在讲公司规定的品类**（默认主营「钻石/培育钻石」），
出现「黄金/足金」或其他无关品类，就产出一条可解释的预警。

闭环：**蒲公英导出 → 解析链接 → 下载 → 内容提取（图文/视频帧） → AI 分类/关键词匹配 → 预警输出**。

```
蒲公英后台导出 xlsx            inbox\ （每天丢一个文件进来）
        │                          │
        └──────────────────────────┴──► pgy/inbox 解析链接 + 增量去重
                                              │
XHS-Downloader(main.exe api)          xhs_compliance
┌──────────────────────┐   POST /xhs/detail   ┌──────────────────────────┐
│ 取作品数据 + 下载媒体 │ ───────────────────► │ sources  取数（5 种来源）│
└──────────────────────┘                      │   ↓                      │
        ▲ 落盘 D:\XHS_Backup\...              │ media    定位/抽帧        │
        └─────────────────────────────────────│   ↓                      │
                                              │ vision   图/视频帧判定    │
                                              │   ↓                      │
                                              │ detect   文本⊕视觉 融合   │
                                              │   ↓                      │
                                              │ alert    控制台/日志/企微 │
                                              └──────────────────────────┘
```

---

## 1. 快速开始

```powershell
cd c:\Users\zssj\PycharmProjects\自动化检测预警
pip install -r requirements.txt
pip install -e .            # 一次性：之后任意目录都能用 xhs-menu / xhs-compliance / python -m xhs_compliance

# ⓪ 不想记命令：双击 run_menu.bat，或任意目录执行 xhs-menu
#    菜单里 1=每日巡检 2=预览链接 3=查单条 4=本地巡检 5=今日预警 9=设置

# ⓪-2 每天的日常：把蒲公英导出的 xlsx 丢进 inbox\，然后一条命令跑完
python -m xhs_compliance --inbox                     # 自动读链接，只检测新增笔记
python -m xhs_compliance --inbox --quiet             # 只看汇总
python -m xhs_compliance --inbox --list-inbox        # 先核对解析出来的链接对不对
python -m xhs_compliance --inbox --recheck           # 强制把所有表重跑一遍
python -m xhs_compliance --inbox --since-days 5      # （可选）再按发布日期收窄

# ① 离线自检：规则/视觉/端到端 全链路断言，不联网、不需要下载器
python -m xhs_compliance --self-test

# ② 跑内置样例，看预警长什么样（合规 / 违规 / 待复核 / 视频降级）
python -m xhs_compliance --fixtures

# ③ 巡检本地已下载内容（读下载器的 ExploreData.db，不联网）
python -m xhs_compliance --all-local                 # 全部
python -m xhs_compliance --author 69fd9081000000000103f400
python -m xhs_compliance 6ace49460000000002013f53    # 单个作品

# ④ 真机：拉一个笔记并检测（先双击 XHS-Downloader(1)\XHS-Downloader\start_web.bat）
python -m xhs_compliance "https://www.xiaohongshu.com/explore/<作品ID>?xsec_token=..." --expect diamond
```

也有现成的批处理：`run_inbox.bat`、`run_selftest.bat`、`run_fixtures.bat`、`run_scan_local.bat`、`run_live.bat "链接"`。

退出码：`0` 无违规 ｜ `1` 存在 ALERT ｜ `2` 参数或运行错误 —— 可以直接挂到任务计划/CI。

---

## 2. 目录结构

```
自动化检测预警/
├─ xhs_compliance/            主程序包
│  ├─ cli.py                  命令行入口（python -m xhs_compliance）
│  ├─ config.py               配置加载：app.yaml + 环境变量 + 自动读下载器 settings.json
│  ├─ models.py               数据模型：作品/命中证据/媒体判定/检测结论
│  ├─ pgy.py                  蒲公英导出解析：xlsx/csv/txt/json -> 笔记链接清单
│  ├─ inbox.py                收件箱：增量采集 + 导出表信息回填
│  ├─ sources.py              输入源：下载器API / 蒲公英清单 / 本地库 / 本地目录 / 离线样例
│  ├─ media.py                媒体定位、缺失时兜底下载、视频抽帧(ffmpeg)
│  ├─ vision.py               视觉判定：heuristic(本地) / llm(多模态) / off
│  ├─ rules.py                关键词规则引擎（白/黑/灰/忽略 + 权重 + 正则 + 品类推断）
│  ├─ detect.py               检测融合：把文本与视觉结论定档成 PASS/WARN/ALERT
│  ├─ alert.py                预警输出：控制台/日志/企业微信/钉钉 + 去重
│  ├─ pipeline.py             工作流编排
│  ├─ menu.py                 控制台菜单（点数字操作，run_menu.bat 的入口）
│  ├─ selftest.py             离线自检
│  └─ samples.py              合成样例图（自检用，避免依赖真实素材）
├─ config/
│  ├─ app.yaml                运行配置（下载器地址、视觉后端、品类、收件箱、通知渠道）
│  └─ rules.yaml              产品关键词规则 ← 运营只需要改这个
├─ inbox/                     ★ 蒲公英导出的文件丢这里（每天一个）
├─ fixtures/                  离线样例（含违规样例与合成图，自检/演示都用它）
├─ reports/                   scan-YYYYMMDD.jsonl 全量留痕（运行时生成）
├─ alarms/                    alarm-YYYYMMDD.jsonl / .md 违规告警（运行时生成）
├─ state/seen.json            告警去重账本（运行时生成）
├─ state/inbox_seen.json      收件箱已检测笔记账本（增量用，运行时生成）
└─ run_*.bat                  开箱即用的批处理
```

---

## 3. 关键模块说明

| 模块 | 职责 | 关键点 |
| --- | --- | --- |
| `pgy.py` | 解析蒲公英导出 | 导出表**前两行是分组表头、第 3 行才是列名**（213 列），按列名定位表头；链接既认单元格文本也认 `hyperlink.target`；兼容 csv/txt/json |
| `inbox.py` | 收件箱增量采集 | 多文件按笔记 id 去重 → 跳过已检测 → 只跑新增；**失败的笔记不记账，下次自动重试**；把导出表的标题/博主/日期/报备品牌回填给作品 |
| `sources.py` | 把"要检测什么"变成统一的 `NoteContent` | 5 种输入源一个收口：下载器 API、蒲公英清单、`ExploreData.db`、本地目录兜底、离线样例；单条取数失败只记错不中断整批 |
| `media.py` | 定位本地图片/视频，缺失时兜底下载 | 按 `<作品ID>_*` 在下载根目录递归找；`ffmpeg` 缺失时**不报错**，只记降级提示 |
| `vision.py` | 判断"画面里卖的是什么" | 三种后端可切换；启发式零成本可直接跑，多模态模型更好但需要 Key；模型不可用时自动退回启发式 |
| `rules.py` | 关键词匹配与品类推断 | 白/黑/灰/忽略四类名单，支持权重与正则；忽略词用"等长占位符遮蔽"消除修辞误伤（`黄金比例`不会命中黑名单 `黄金`） |
| `detect.py` | 文本 ⊕ 视觉 → 定档 | 4 条判定规则（见第 5 节），每条都带命中词/字段/权重/上下文片段；分类器可插拔 |
| `alert.py` | 预警落地 | 控制台高亮 + 全量 JSONL + 告警 JSONL/MD + 企业微信/钉钉 markdown；同一作品同一结论只推一次 |
| `pipeline.py` | 编排 | 取数 → 补媒体 → 抽帧 → 判定 → 告警；单条异常不影响其他作品 |
| `cli.py` | 命令行 | 目标识别、收件箱、批量读文件、`--json` / `--json-out` 输出（人类可读信息自动改走 stderr） |
| `menu.py` | 控制台菜单 | 纯标准库，把 9 个常用动作做成选项；自动检测下载器并帮忙启动；设置写进 `config/local.json`（不破坏 app.yaml 注释） |

---

## 4. 如何配置产品关键词规则（`config/rules.yaml`）

只改这个文件，重跑即生效，**不用动代码**。词条三种写法：

```yaml
- 钻石                                        # 普通关键词，权重默认 1.0
- {term: 培育钻石, weight: 1.2}               # 带权重（越大越"重"）
- {regex: "18\\s*k\\s*金", label: 18K金, weight: 1.1}   # 正则，label 是显示名
```

四类名单（按品类分别配置）：

| 名单 | 字段 | 命中后果 |
| --- | --- | --- |
| 白名单 | `positive` | 命中数 < `detect.positive_min_hits` → **ALERT**（内容与所售品类不符） |
| 黑名单 | `forbidden` | 命中即 → **ALERT**（钻石帖里出现黄金） |
| 灰名单 | `review_terms` | 只 → **WARN**（转人工复核，例如"铂金""莫桑石"） |
| 忽略词 | `ignore_terms` | 直接丢弃（修辞误伤词，例如"黄金比例""金色的"） |

另外两个全局开关：

- `strict_other_category` + `other_category_terms`：除黑名单外，"其他无关品类"是否也算违规，默认 `true`。
  **当前口径（2026-10-19）**：珠宝大类都算相关（彩宝/珍珠/翡翠/玉石/粉钻/彩钻），
  列表里只留非珠宝类（银饰/合金/硅胶）；想收紧就把彩宝等词加回来。
- 加一个品类（例如"珍珠"）只需在 `categories` 下新增一段，接口自动认。

对应到需求原文：

```yaml
categories:
  diamond:                      # 发钻石
    positive:  [钻石, 培育钻石, 钻戒, 一克拉, 净度, 火彩, …]   # 白名单：必须有钻石内容
    forbidden: [黄金, 足金, 古法金, 金价, 克重, 18K金, …]      # 黑名单：不得出现黄金
```

权重：命中 = 词权重 × 字段权重，字段权重在 `config/app.yaml` 的 `detect.text_weights`
（标题 2.0 / 话题 1.5 / 正文 1.0 / 文件名 0.3）。同一字段重复出现只计一次，避免刷词。

想先看当前口径：`python -m xhs_compliance --list-rules`。

---

## 5. 判定口径（全部可解释）

| # | 触发条件 | 结论 |
| --- | --- | --- |
| 1 | 命中本品类黑名单 | ALERT |
| 2 | 白名单命中数 < 阈值（默认 1） | ALERT |
| 3 | `--expect auto` 时，推断品类 ≠ 公司主营品类 | ALERT |
| 4 | 命中灰名单 / 视觉疑似 | WARN |
| — | 以上都不触发 | PASS |

`--expect` 三种用法：

- `--expect diamond`（默认）严格口径：**不管这条帖子本来是什么品类**，只要出现黄金/足金/其他无关品类就告警 → 适合"我们只做钻石"的品牌号巡检。
- `--expect auto` 自洽口径：先把内容归类，再看该类别的黑白名单是否互斥；推断品类与主营品类不符时另报一条。
- `--expect gold` / `--expect colored_gem`：换成对照品类（做异常复盘时有用）。

视觉结论的分量：

- `heuristic`（默认）：只回答"画面里有没有大面积金黄/暖黄色系"，属**辅助证据**，默认判 WARN（`vision.heuristic_strength` 可改成 `alert`）。
- `llm`：多模态模型的结论（是否钻石/是否黄金/置信度/依据）视为硬判依据，可直接出 ALERT。

---

## 6. AI 复核（可选）

关键词规则保证"不漏硬证据"，但抓不到两件事：**文案根本没提品类**（视频常见）、
**规避写法/图上的字**（海报印着"足金999"）。所以加了一层 AI 复核（`ai.py`），
只在**有争议**的结论上调用，省钱且不改变关键词的硬判定。

```yaml
# config/app.yaml
ai:
  enabled: false               # 改成 true 才生效
  model: "qwen-vl-max"         # 多模态；只做文本可用 qwen-plus 更便宜
  base_url: "https://dashscope.aliyuncs.com/compatible-mode/v1"
  api_key: ""                  # 也可以留空，读下面的环境变量
  api_key_env: "DASHSCOPE_API_KEY"
  mode: "assist"               # assist=只复核争议结论；decide=AI 直接定档
  min_confidence: 0.75
  max_calls: 60                # 单次运行最多调几次（控费）
  cache: "state/ai_cache.json" # 同样的问题不重复花钱
  vision_max_images: 4

vision:
  backend: "llm"               # 想让 AI 看图就切到 llm；heuristic=本地色彩统计
```

```powershell
pip install openai
$env:DASHSCOPE_API_KEY = "sk-xxxx"     # 或 setx 成用户环境变量
python -m xhs_compliance --all-local   # 也可以在菜单 9 → 6 里填 Key 并开启
```

**只在有争议时调用**（省 token）：结论是 PASS 且零命中 → 不问；ALERT 且命中黑名单
（硬证据）→ 不问；其余（白名单未达标 / 灰名单 / 画面疑似）才问。

**画面优先**（`detect.visual_priority`，默认开）：只要 AI 视觉能对画面定论，就按画面定档——
画面是钻石/珠宝 → PASS（文案写"黄金"也只作提示）；画面是黄金/非珠宝 → ALERT。
画面看不清、或没有图（视频抽帧失败）才退回文案判定。配套：视频默认送 4 帧
（`ai.video_max_images`）并按多数票处理单帧异常（`vision.frame_vote`）。

**三种模式**（`ai.mode`）：`hybrid`（默认）= **关键词管"确定的"，AI 管"模糊的"**——
只有正向命中且画面无异常 → 直接 PASS 不调模型；命中黑名单硬证据 → 直接 ALERT 不调模型；
白名单未达标 / 灰名单 / 画面异常 → 交 AI，且 AI 说了算。
`assist` 送审范围相同但 AI 只能纠偏；`decide` 连硬证据也送审、AI 可双向推翻（最费）。
`hybrid`/`decide` 保留安全垫：AI 置信度不足 → 转人工 WARN；AI 判 PASS 但文案有"足金/黄金"硬词
→ 至少 WARN（`detect.hard_evidence_floor`）。每次改判都写进 `reasons` 与报告 `ai` 字段
（模型、置信度、关键词初判、最终档位），可追溯。

没有任何 Key / 超时 / 返回不合法时，全部**自动退回关键词结论**，并在 `degraded` 里写明原因，
流水线不会中断。想验证链路但又不想花钱：`python tools/mock_llm.py` 起本地假模型，
把 `ai.base_url` 指向 `http://127.0.0.1:5599/v1` 即可。

---

## 7. 预警输出与通知渠道

每条作品都会写一行到 `reports/scan-YYYYMMDD.jsonl`（全量，含 PASS）；
WARN/ALERT 额外写 `alarms/alarm-YYYYMMDD.jsonl`（机器读）和 `alarms/alarm-YYYYMMDD.md`（可直接贴群）。

配了 webhook 就会推 markdown 消息：

```yaml
notify:
  wecom_webhook: "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=xxxx"
  dingtalk_webhook: "https://oapi.dingtalk.com/robot/send?access_token=xxxx"
  dingtalk_secret: ""          # 钉钉安全设置勾了「加签」才填（SEC 开头），留空=裸地址发送
  dedup: true                  # 同一作品同一结论只推一次（账本 state/seen.json）
```

> 钉钉的安全设置**推荐只勾「加签」**：与本机公网 IP 无关，也不会因消息文案不含关键词而失败。
> 若想零改动，可改勾「自定义关键词」并填「预警」——所有消息都带「内容合规预警」字样。
> 不要勾「IP地址（段）」：家用/办公宽带的公网 IP 会变。

默认是**每日汇总**模式（`notify.mode: daily`）：逐条不推，每天推一份含当天全部记录的表格。
手动生成/推送：`python -m xhs_compliance --daily-report` / `--daily-push`；定时任务用 `install_daily_task.bat` 注册。

`--no-notify` = 只落盘不推送；`--json` = 结果 JSON 打到 stdout（人类可读信息自动改到 stderr，方便被别的程序调用）；
`--json-out result.json` = 结果 JSON 以 **UTF-8** 写到文件（PowerShell 的 `>` 会写成 UTF-16，别用它）。

---

## 8. 真机使用注意（已实测）

- 下载器只暴露两个接口：`GET /`、`POST /xhs/detail`（参数 `url` / `download` / `index` / `cookie` / `proxy` / `skip`）。
  **没有"按账号拉全部作品"的接口**，所以日常巡检走**蒲公英导出**（`--inbox`）：
  蒲公英后台导出的"笔记批量数据"里本来就有 `笔记链接`（带 `xsec_token`）和 `笔记id`，程序直接读，
  不需要手工整理链接；也可以只在本地已下载内容上巡检（`--author` / `--all-local`，不联网）。
- 蒲公英导出实测结构（2026-10 版本）：sheet 名 `笔记批量数据`，**前 2 行是分组表头，第 3 行才是列名**
  （共 213 列），数据从第 4 行开始；`笔记链接` 有的行是超链接单元格、有的是纯文本，三种都认。
  `.xls`（旧格式）不支持，请在 Excel/WPS 里另存为 `.xlsx` 或 `.csv`。
  链接里的 `xsec_token` 有时效，**导出后尽快跑**；过期的会逐条报"作品拉取失败"且不记账，下次自动重试。
- 下载落盘结构：`<work_path>/<folder_name>/<作者ID>_<昵称>/<作品ID>_<标题>_<描述>/<作品ID>_..._1.jpeg`。
  本程序会自动从下载器的 `settings.json` 读出 `work_path/folder_name` 作为下载根目录，不用重复配置。
  该文件是 **UTF-8 BOM**，读的时候必须 `utf-8-sig`（已在代码里处理）。
- `skip=true` 时下载器对已下载作品直接返回"存在下载记录，跳过处理"，此时拿不到作品字段；
  程序会提示"需要重新校验请把 skip 设为 False"。
- 取数失败最常见的原因是 **Cookie 为空 / 链接里的 `xsec_token` 过期**，报错信息里已写明排查顺序；
  Cookie 可在下载器 GUI 里设置，或写进 `config/app.yaml` 的 `downloader.cookie`，或临时用 `$env:XHS_COOKIE`。
- 视频：本机没装 `ffmpeg` 时，视频作品**自动降级为文本检测**并在报告里给出 `degraded` 提示；
  想启用抽帧就把 ffmpeg 放进 PATH，或在 `media.ffmpeg` 写绝对路径；对抽出的帧同样会跑视觉判定。

---

## 9. 已知限制（下一步）

1. **本地启发式不是"识别"，是色彩占比统计**：它能抓住"整屏金黄"这种明显异常，但分不清"金色调的钻石首饰"和"黄金手镯"。要真正做品类识别，把 `vision.backend` 切到 `llm`。
2. **图片里的文字没做 OCR**：海报上的"足金 999"目前读不到，只能靠文案/话题判定。加 OCR（PaddleOCR 等）是 `vision.py` 里再加一个后端的事。
3. **视频抽帧依赖 ffmpeg**，未安装时只有文本生效。
4. **"发现新帖"已支持蒲公英接口直连**（2026-10-29 实测通过）：`tools/pgy_fetch.py` 用 cookie
   直接拉 `POST /api/solar/content/note/list`（分页参数 `pageNum`，每页固定 30 条，**不需要 x-s 签名**），
   默认只拉**最近 2 天**（接口数据 T+1，拉 2 天防漏），直接写 `inbox\pgy_notes_YYYYMMDD-YYYYMMDD.xlsx`
   （列名中文，含「笔记id」「笔记链接」两列，`pgy.py` 能直接认），随后 `python -m xhs_compliance --inbox`
   即可巡检。`run_daily.bat` 已串成「拉取 → 巡检 → 推送汇总」三步，由 `install_daily_task.bat` 注册。
   cookie 放在 `state/pgy_cookies.txt`（已被 .gitignore 忽略），约 30 天失效一次，重新 F12 复制即可。
   接口不支持按日期筛选，靠列表倒序提前停止翻页；账号里没有报备的日常笔记不在这个接口里。
5. 灰度口径（`铂金`、`18K金`、`莫桑石`）放在哪一档需要运营最终拍板，改 `rules.yaml` 一行即可。
