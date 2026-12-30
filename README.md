# 澄台 Chengtai

澄台是一款在本机运行的个人工作台。把一封邮件、一条 GitHub 议题或一段聊天记录放进收件箱，判断要不要处理，再把它变成待办或任务。原文、相关讨论、交付物和最后采用的版本都能从同一件事追溯。

你可以全程手写，也可以让模型起草回复，或把需要读文件、运行命令、改代码的任务交给本地 Agent。交付后由你检查内容、打回重做或确认定稿。

**当前版本** `0.2.0` · **界面** 中文，支持浅色和深色 · **存储** 本机 SQLite 和文件目录 · **许可证** [MIT](LICENSE)

**[下载 Windows 64 位桌面版](https://github.com/majingzhen/Chengtai/releases/download/v0.2.0/Chengtai.exe)** · [发布说明与文件校验](https://github.com/majingzhen/Chengtai/releases/tag/v0.2.0) · [反馈问题](https://github.com/majingzhen/Chengtai/issues)

[快速开始](#快速开始) · [第一次使用](#第一次使用) · [消息来源](#消息来源) · [模型与本地-agent](#模型与本地-agent) · [备份与恢复](#备份与恢复) · [源码开发](#源码开发) · [常见问题](#常见问题)

![澄台今日页，汇集待决定的事项、今日到期任务、等待中的回复、来信和项目进度](docs/images/today.png)

## 快速开始

| 你手上的文件 | 从这里开始 |
| --- | --- |
| 已经有 `Chengtai.exe` | 双击打开澄台桌面窗口，点「填入示例」体验完整流程 |
| 一份完整源码，想生成 Windows 程序 | 在仓库根目录运行 `.\build-exe.cmd`，生成 `dist\Chengtai.exe` |
| 想修改代码或参与开发 | 按[从源码运行](#从源码运行)安装依赖，再启动前后端 |

### 运行 Windows 桌面版

1. 下载并**双击 `Chengtai.exe`**，直接进入「澄台 · 本地 AI 工作伙伴」窗口。首次启动会为当前 Windows 用户创建数据库和偏好文件。
2. 拖动窗口边缘调整大小，或双击标题栏最大化。要让澄台继续收取消息和处理委托，点右上角的**最小化**。
3. **点右上角的 × 退出**。本机服务随窗口关闭。退出前请保存编辑中的内容，等正在执行的委托完成或在任务详情中取消运行。

桌面版将界面、Python 运行环境和本机服务打包成一个 EXE，通过系统的 WebView2 运行时在应用窗口内显示界面。Windows 11 通常已预装该组件。手动录入、管理事项、手写交付物和备份均可离线使用。邮件、GitHub、模型、Git 和本地 Agent 按需配置。

<details>
<summary>查看 Windows 桌面版首次启动截图</summary>

![澄台的独立 Windows 窗口，首次打开时可以粘贴消息、填入示例或添加邮箱](docs/images/desktop.png)

</details>

### 构建 Windows EXE

准备 Windows、Python 3.11 或更新版本（含 pip 和 venv）、Node.js 22.12 或更新版本及 npm。构建时需要访问 npm 和 Python 软件包源。当前单文件版在 Windows 11 x64、Python 3.14.6、Node.js 24.23.0 上完成构建验证。

在包含 `README.md` 和 `build-exe.cmd` 的**仓库根目录**打开 PowerShell。后续源码和构建命令也从这里执行。

```powershell
.\build-exe.cmd
```

看到「构建完成」后运行生成的文件。

```powershell
.\dist\Chengtai.exe
```

构建入口优先调用 `py -3`，找不到 Python 启动器时使用 `python`。装有多套 Python 时，可直接用选定的解释器运行 `python .\scripts\build_exe.py`。

脚本在 `dist` 下建立临时目录，按锁文件执行 `npm ci` 和 Vite 构建，再新建 Python 虚拟环境，安装后端、pywebview 和 PyInstaller。PyInstaller 使用 `--onefile --windowed` 生成带应用图标的 Windows 图形程序。打包内容包括前端静态资源、后端、桌面窗口组件、SQLite 迁移脚本和渠道插件。个人数据库、附件、运行记录与开发环境均排除在外。构建成功后替换旧 EXE，临时目录随即清理。

重新打包前先退出正在运行的旧版 EXE。分发时只需复制 `dist\Chengtai.exe`。升级前可先做一次[完整备份](#备份与恢复)，再替换程序文件。

[Windows 入口](build-exe.cmd) · [构建脚本](scripts/build_exe.py) · [后端依赖](backend/pyproject.toml) · [前端依赖](frontend/package.json)

## 第一次使用

### 从一条消息到一份定稿

下面的示例可以在空白工作台里完成，模型与消息渠道都可以留到以后配置。

1. 在「今日」点击「填入示例」，编辑框会出现「请确认新版上线清单，今天 16 点前给我回复。」已有消息时，也可以从「收件箱」打开「粘贴」。
2. 点击「存入收件箱」或按 `Ctrl+Enter`。在详情中核对原文和分诊依据，选择「转为任务」。
3. 在「手写交付物」里保留名称「回复草稿」，填入「已核对首次启动和备份恢复。请在发布前补充回滚步骤，我会在 16 点前复核。」
4. 点击「保存交付物」，再点「通过并完成」。核对内容后点「确认」。
5. 打开「任务 → 已完成」，找到刚才的任务，复制定稿到原来的沟通工具中发送。

![深色模式下的收件箱，左侧是消息列表，右侧显示选中的上线清单、分诊依据和处理操作](docs/images/inbox.png)

今日页和收件箱截图使用演示数据。新工作台会从第一条消息开始。

### 待办和任务怎么选

| 遇到的事 | 建议操作 | 后续处理 |
| --- | --- | --- |
| 对方只需要一句答复 | 写回复 | 输入正文，点「复制回复」 |
| 下周要跟进一次排期 | 转为待办 | 设置优先级、截止时间，办完后勾选完成 |
| 已经发出问题，等对方答复 | 将待办设为等待 | 记录在等谁、等什么，关联回复后从「有回音了」继续处理 |
| 需要一份报告、文件或代码补丁 | 转为任务 | 手写或委托，再按验收标准核对结果 |
| 收到同一件事的补充信息 | 关联到已有事项 | 在同一个事项里查看上下文和交付版本 |

「今日」汇集要你决定的事项、今天到期的工作、回复、运行进度和接下来七天的安排。点击简报中的来信可以回到原文。关闭汇总模型时也能直接查看来信列表。

- **录入**　每条手动消息最多 20,000 个字符，可填发送者和会话。保存超时后在原页面点「重试保存」，系统会复用提交编号，避免重复录入。编辑内容后会生成新编号。
- **搜索**　按 `Ctrl+K` 聚焦搜索框。macOS 上使用 `⌘K` 和 `⌘Enter`。
- **提醒**　在「设置 → 通知」开启「浏览器系统通知」并授权。系统支持通知时，保持工作台运行即可收到等待回答、交付待验收和消息来源连接失败的提醒。涉密事项只显示通用提示。

## 消息来源

手动输入开箱即用。其他渠道在「设置 → 消息来源 → 可用渠道」添加，已启用的账号和连接状态会显示在「已接入」中。

### 邮件

1. 在邮箱服务商处开启 IMAP，准备 IMAP 收信地址、邮箱地址和授权码。
2. 在「邮件 → 添加邮箱」填写信息。默认通过 SSL/TLS 连接 `993` 端口并只读访问 `INBOX`。例如收信地址填 `imap.example.com`，端口单独填写。
3. 点击「测试连接」，成功后「保存并启用」。默认首次回溯 7 天，每 120 秒检查一次，可在高级选项调整。

澄台通过 IMAP 读取邮件和附件。发信仍在原邮件客户端完成。需要委托处理附件时，在委托单中逐个选择。

### GitHub Issues

准备 GitHub 用户名，以及仅授权目标仓库、拥有 **Issues 只读权限**的细粒度 Token。打开「GitHub Issues」，勾选已登记的仓库，或按 `owner/repo` 填写仓库列表。多个仓库可分行填写。

收取范围可选「全部」「指派给我」或「指定标签」。测试连接后点「保存并启用」。默认首次回溯 7 天，每 5 分钟检查一次。

同一议题的正文和评论归入同一会话，Pull Request 及其评论会被过滤。议题关闭或重开时会出现提示。将议题转为任务后，可以在预填的委托单里挑选相关评论、调整验收标准，并选择是否[修改项目代码](#项目与代码修改)。

### 本机推送

本机脚本可以把构建结果、巡检提醒等文本送进收件箱。下面的示例使用 Python 3 标准库，运行脚本的机器需要安装 Python。

1. 在「本机推送 → 创建端点」填写一个账号名，例如 `release-bot`，点「保存并启用」。
2. 保存只展示一次的**推送密钥**。在「设置 → 消息来源 → 已接入」找到这个账号，复制**服务地址**和**端点编号**。
3. 在仓库根目录运行示例。将 `$base` 改为刚才复制的服务地址。下面的命令会提示输入端点编号和密钥。

```powershell
$base = 'http://127.0.0.1:8000'
$endpoint = Read-Host '端点编号'
$pushSecret = Read-Host '推送密钥'
py -3 .\scripts\push_example.py `
  --base $base --endpoint $endpoint --secret $pushSecret `
  --chat-id scripts --external-id demo-1 `
  --sender '发布助手' --chat-name '版本发布' `
  --content '请确认新版上线清单'
Remove-Variable pushSecret
```

首次成功返回 `201`。用相同的账号、会话、消息编号和正文重试，返回 `200` 和 `replayed: true`。相同编号换成不同正文会返回 `409`。每条新消息都要分配新的 `--external-id`。需要标为涉密时加 `--sensitive`。

<details>
<summary>用其他语言接入推送接口</summary>

向 `POST /api/inbound/push/{endpoint_id}` 发送 UTF-8 JSON，使用端点自己的推送密钥签名。最小请求体如下。

```json
{
  "chat_id": "scripts",
  "external_id": "demo-1",
  "content": "请确认新版上线清单"
}
```

| 请求头 | 值 |
| --- | --- |
| `Content-Type` | `application/json; charset=utf-8` |
| `X-Chengtai-Timestamp` | 十进制 Unix 时间戳，单位为秒，与本机时间相差最多 300 秒 |
| `X-Chengtai-Signature` | 使用推送密钥的 UTF-8 字节作为密钥，对时间戳、英文句点和原始请求体依次拼接后的字节计算 HMAC-SHA256，发送十六进制结果 |

签名和发送应使用同一份请求体字节。可选字段包括 `sender`、`chat_name`、`reply_to` 和布尔值 `sensitive`。可运行示例和接口实现见[推送脚本](scripts/push_example.py)与[接收端](backend/chengtai/inbound.py)。

</details>

## 分诊与偏好学习

分诊会为来信建议「需要处理」「可等待」或「无需处理」。普通消息依次匹配同文规则、关键词偏好和内置规则。开启分诊模型后，模型可以补充判断。你可以随时改判，也可以直接把来信关联到已有事项。

试着让澄台记住一条周报规则。

1. 在收件箱录入「请确认项目周报」，将建议改为「无需处理」。
2. 选择「以后都这样」，匹配词填「项目周报」，作用范围选「这个来源」，点「保存分诊」。
3. 再从同一来源录入「请确认项目周报，周五版」，查看分诊结果和命中依据。在「设置 → 偏好学习」可以修改或删除这条规则。

「就这一次」用于单次纠正。「以后都这样」可限定会话、账号或来源，匹配词需取自原文中连续的 2–32 个字符，避开换行和竖线。留空并确认后只匹配相同原文。「设置规则」可以指定某会话只收录，或把某来源一律标为涉密。

### 直接编辑偏好文件

偏好保存在数据目录中的 UTF-8 Markdown 文件里。每行一条规则，以 `#` 开头的标题和以 `>` 开头的备注会保留。可在设置页编辑，也可以用文本编辑器打开 `LEARNED.md`。

```markdown
# 我的工作偏好

> 手动录入的例行周报只需存档。

- 分诊 | manual | 项目周报 | 无需处理 | 亲口
- 写作 | 称呼 | 您好 | 印证
- 委托 | 验收 | 上线清单必须含回滚项 | 亲口
```

「亲口」表示你明确指定的规则，「印证」来自多次修正。设置页会标明格式错误所在行。遇到版本冲突时，先复制自己的修改，再点「重新读取」合并。偏好文件修复后可在设置页重试同步待处理的修正。

## 模型与本地 Agent

| 执行方式 | 适合的工作 | 需要准备 |
| --- | --- | --- |
| 手写交付物 | 回复、核对清单、涉密事项 | 直接编辑并确认 |
| 模型直接写 | 文本草稿、方案、简短说明 | 兼容 OpenAI Chat Completions 的服务 |
| 本地 Agent | 读附件、统计表格、生成文件、修改代码 | 已安装并登录的命令行工具和相应权限 |

### 连接模型

打开「设置 → 模型 → 新增端点」，填写端点名称、服务基础地址、模型名和服务需要的 API 密钥。例如，兼容服务运行在本机 11434 端口时可填 `http://127.0.0.1:11434/v1`。澄台会自动在地址后追加 `/chat/completions`。

保存端点后点击「测试连接」。在「内容发往」中分别为**分诊、汇总、委托**选择端点，核对数据去向后点「保存选择」。三项可分别关闭，也可分别使用不同模型。使用外部端点时，所选用途需要的普通消息正文或委托内容会发送到相应服务。

### 启用本地 Agent

| 工具 | 安装与登录 |
| --- | --- |
| Codex | 安装 Codex 桌面版或命令行版，完成登录并确认命令可用 |
| WorkBuddy | 使用已登录的 `codebuddy` 命令行，或桌面版随附的 `codebuddy-lite-wb.mjs`。运行内置脚本需要 Node.js |
| Claude Code | 安装命令行，在终端运行 `claude` 并完成登录 |
| OpenCode | 安装 `opencode`，为 `opencode run` 配置可用的默认模型 |

在「设置 → 本地 Agent」选择工具，点击「重新识别」。必要时用「更改路径」指定命令行程序的完整路径，保存后再「测试连接」。测试会向工具发起一次简短请求。确认账号、路径和权限后，勾选「我已了解」，启用该工具并点「保存 Agent 设置」。每个工具都要单独启用。

本地 Agent 沿用对应工具的账号和执行权限，能读取本机文件、运行命令并访问网络。委托内容可能由工具发往它配置的模型服务。提交前请核对原文、附件、文件路径和项目范围。

### 用一份清单练习委托与验收

准备一份 UTF-8 的 `清单.csv`，用下面几行数据就能人工核对结果。

```csv
类别,事项
文档,更新安装指南
测试,验证首次启动
测试,验证备份恢复
```

1. 新建任务，点「委托」，选择已启用的 Agent。目标写「按类别统计条目数，输出 Markdown 表格，再用一句话说明总数」。
2. 在「输入」勾选需要的原文和附件，用「选择文件」添加 `清单.csv`。单个文件上限为 20 MiB，选择后会在本机保存副本。也可用「添加本机文件」填写路径。
3. 保留一份文本交付物「回复草稿」，再添加文件类型的 `汇总.md`。设置人工标准「文档 1 条、测试 2 条，共 3 条」，并为 `汇总.md` 加一条程序核对「文件非空」。
4. 核对「运行预算」，点击「保存并委托」。运行中可展开轨迹查看步骤、命令和输出。遇到问题可以「回答并继续」，也可以取消运行。
5. 点击「去验收」，逐份核对交付物和清单。需要修改时点「打回重做」，写明理由，例如「请按条目数从高到低排序」，再发起重做。通过后确认整批定稿，在「任务 → 已完成」取回文件和文本。

「设置 → 运行预算」可限制执行步数、运行分钟数、模型 Token、文本字符数和文件总字节数。填正整数，留空表示该项不限。单次委托可覆盖默认值，重做沿用委托单上的预算。用量以工具上报为准，文本和文件大小在交付时核对。

## 项目与代码修改

打开「设置 → 项目」，填入本机文件夹，点「查找仓库」查看该目录及下一级中的 Git 仓库，勾选后登记。普通文件夹也能直接登记，用于归集来信和事项。

同一会话、仓库链接、已记住的发件人或域名可以帮助确定项目。只提到名称或别名时，澄台会给出推荐，由你确认。可以在事项详情中调整项目归属。

委托修改代码需要安装 Git，关联一个可用的本地 Git 仓库，并启用本地 Agent。

1. 在项目设置中核对默认分支，填写准备命令和测试命令。把目标议题转为任务，打开委托单并勾选「修改项目代码」。
2. 澄台从已有提交创建独立浅副本。指定默认分支时优先取本地分支，其次取本机已有的 `origin` 跟踪分支。留空时取 `HEAD`。副本只包含已提交内容，依赖和环境文件需在副本中准备。
3. Agent 按委托单处理代码。验收页可以逐文件查看差异，也可以下载完整补丁。对同一项目打回重做时，会从原基准和上次补丁继续。
4. 核对补丁、测试结果和分支名，例如 `fix/issue-123`。确认通过后，澄台在原仓库创建本地分支和提交。当前工作区仍在原分支，推送和创建 Pull Request 由你决定。

## 数据与隐私

### 数据目录

| 运行方式 | 默认数据库文件 |
| --- | --- |
| Windows 桌面版 | `%LOCALAPPDATA%\Chengtai\data\chengtai.db` |
| 按本文安装的源码版 | `backend/data/chengtai.db` |
| 自定义 | 环境变量 `CHENGTAI_DB_PATH` 指向的 SQLite 文件 |

两个版本各有默认数据目录。要从源码版迁到 EXE，使用下文的完整备份和恢复。启动时会自动创建目录并应用数据库迁移。升级已有库前会在同目录创建数据库快照。

| 文件或目录 | 保存的内容 |
| --- | --- |
| `chengtai.db` | 消息原文、事项、定稿、设置和各渠道凭据等 |
| `LEARNED.md` | 可编辑的分诊、写作和验收偏好 |
| `attachments/` | 来信附件和手动选择的文件副本 |
| `runs/` | 委托说明、输入、运行中间材料和交付文件 |
| `.webview2/` | 桌面窗口使用的 WebView2 配置和缓存，完整备份会跳过此目录 |

数据库名为 `work.db` 时，偏好文件名为 `work.db.LEARNED.md`。附件和运行目录与数据库处于同一目录，因此请为不同工作台使用各自的文件夹。单文件版会阻止同一数据目录重复启动。

### 自定义端口和路径

本机服务只监听 `127.0.0.1`，默认端口为 `8000`。这个端口被占用时，桌面版会自动选择空闲端口。接入本机推送后，可在「设置 → 消息来源 → 已接入」查看当前服务地址。脚本需要固定地址时，可指定 `CHENGTAI_PORT`。

在 PowerShell 中设置环境变量，然后在**同一个终端**启动程序。下例从仓库根目录运行桌面版。数据库路径要写到文件名，建议使用仓库外的独立目录。

```powershell
$env:CHENGTAI_PORT = '8010'
$env:CHENGTAI_DB_PATH = 'D:\ChengtaiData\work.db'
.\dist\Chengtai.exe
```

端口范围为 1–65535。显式指定的端口不可用时，程序会提示更换。变量只影响当前 PowerShell 会话及其子进程。可新开终端使用默认配置，或在退出服务后清除本次设置。

```powershell
Remove-Item Env:CHENGTAI_PORT, Env:CHENGTAI_DB_PATH -ErrorAction SilentlyContinue
```

用于脚本集成时，可在 PowerShell 运行 `.\dist\Chengtai.exe --no-browser | Out-Host` 仅启动本机服务。终端会打印本次访问链接。用 `.\dist\Chengtai.exe --help | Out-Host` 查看命令行参数。

### 哪些内容会离开本机

- **面板访问**　每次启动生成新的面板令牌。桌面版自动将令牌交给应用窗口，页面在当前会话的 `sessionStorage` 中保存令牌并清理链接。使用源码版或仅启动服务时，请用本次终端打印的完整链接访问。分享日志或截图时遮住 `#k=` 后的内容。
- **外部连接**　启用邮箱和 GitHub 后会访问相应服务。模型按「内容发往」中的选择接收数据。Agent 可以使用自己的网络和工具权限。
- **涉密内容**　录入时可手动勾选「标为涉密」，也可在「设置 → 涉密与来源」维护关键词。默认关键词包含「薪酬」。涉密消息在列表里隐藏摘要，详情默认折叠，只供本机人工处理，跳过模型请求与偏好提取。
- **磁盘存储**　Windows 使用当前系统账号的 DPAPI 保护邮箱授权码、GitHub Token、模型密钥和推送密钥。其他系统按原样保存密钥。消息正文、草稿、附件、偏好和运行材料仍以可读形式存放，涉密标记也会保留原文。请按这些材料的敏感程度保管数据目录和备份。

## 备份与恢复

### 完整备份

先让运行中的任务结束。在「设置 → 备份 → 完整备份」填写数据目录外的新文件夹或空文件夹，点「备份到该文件夹」。备份里有 `manifest.json`、`备份说明.txt`、数据库、偏好文件，以及现有的附件与运行材料。临时项目代码副本会跳过。

也可先关闭桌面窗口或停止源码版服务，再从仓库根目录使用下列命令。按当前使用的版本选择一条，目标文件夹每次使用新名称。`| Out-Host` 让 PowerShell 等待桌面程序执行完毕并显示结果。

```powershell
# Windows 桌面版
.\dist\Chengtai.exe backup 'D:\ChengtaiBackup\desktop-01' | Out-Host

# 源码版
.\backend\.venv\Scripts\python.exe -m chengtai backup 'D:\ChengtaiBackup\source-01'
```

### 恢复到新目录

下面的例子把上一步的源码版备份迁移到桌面版。先关闭桌面窗口，停止源码版服务，在新 PowerShell 窗口进入仓库根目录，把路径改成自己的备份位置和目标位置。

```powershell
$env:CHENGTAI_DB_PATH = 'D:\ChengtaiRestored\chengtai.db'
.\dist\Chengtai.exe restore 'D:\ChengtaiBackup\source-01' | Out-Host
if ($LASTEXITCODE -eq 0) { .\dist\Chengtai.exe }
```

在工作台核对来信、定稿、偏好和附件。以后继续使用这个自定义目录时，启动前也要设置相同的 `CHENGTAI_DB_PATH`。要迁入单文件版默认目录，请在首次恢复前直接省略设置变量这一步，并确认默认目录为空。

源码版同样可以读取完整备份。例如恢复上面的单文件版备份到源码版当前指定的数据目录。

```powershell
.\backend\.venv\Scripts\python.exe -m chengtai restore 'D:\ChengtaiBackup\desktop-01'
```

**恢复时遇到已有数据会中止。** 确认已另行备份、确实需要覆盖目标数据库、偏好、附件和运行目录时，才在备份目录参数后添加 `--force`，桌面版要写在 `| Out-Host` 前。恢复到其他电脑或 Windows 账号后，需重新填写邮箱授权码、GitHub Token、模型密钥，并重新创建推送端点。

### 运行材料归档

「设置 → 备份」还能查看各类数据占用。要单独导出运行轨迹和输入副本，指定数据目录外的新 `.zip` 文件，点击「导出归档 ZIP」。归档只收录已结束、非涉密、不可续跑的运行，原文件会保留。要恢复整个工作台，请使用完整备份文件夹。

## 源码开发

### 从源码运行

准备 Python 3.11+、Node.js 22.12+ 和 npm。运行 Git 相关测试或代码委托还需安装 Git。以下命令按 Windows PowerShell 编写，直接调用虚拟环境内的 Python。

可通过 Git 获取源码。已经解压源码包时，直接进入包含 `build-exe.cmd` 的目录。

```powershell
git clone https://github.com/majingzhen/Chengtai.git
Set-Location Chengtai
```

在仓库根目录创建虚拟环境，安装依赖，构建前端并启动后端。

```powershell
py -3 -m venv backend/.venv
.\backend\.venv\Scripts\python.exe -m pip install -e "./backend[test]"
npm.cmd --prefix frontend ci
npm.cmd --prefix frontend run build
.\backend\.venv\Scripts\python.exe -m chengtai
```

如果系统只提供 `python` 命令，将第一行的 `py -3` 换为 `python`。源码开发时，在浏览器中打开终端打印的完整链接，按 `Ctrl+C` 停止服务。源码版使用 `frontend/dist` 提供页面，修改前端后重新运行构建命令，或开启下方的开发服务器。要测试 Windows 桌面窗口，按[构建 Windows EXE](#构建-windows-exe)生成程序并双击运行。

<details>
<summary>macOS / Linux 源码启动命令</summary>

```bash
python3 -m venv backend/.venv
./backend/.venv/bin/python -m pip install -e './backend[test]'
npm --prefix frontend ci
npm --prefix frontend run build
./backend/.venv/bin/python -m chengtai
```

单文件 EXE 构建脚本面向 Windows。不同系统上的密钥保存方式见[数据与隐私](#数据与隐私)。

</details>

### 前端热更新

保持后端运行，另开终端在仓库根目录执行以下命令。

```powershell
npm.cmd --prefix frontend run dev
```

访问 [Vite 开发页面](http://127.0.0.1:5173/)，在「面板令牌」输入框粘贴后端启动窗口里的完整链接，点「打开面板」。Vite 将 `/api` 代理到后端。若 8000 已占用，在两个终端分别设置相同的 `CHENGTAI_PORT` 后再启动各自的进程。

### 代码结构

前端使用 Svelte 5、TypeScript 和 Vite，后端使用 Python、FastAPI 和 Uvicorn。SQLite 保存结构化数据，文件系统保存附件与交付物。渠道插件将消息转换为统一的收件箱记录，事项关联原文，委托单描述输入、执行方式、验收标准和预算。执行结果经过验收后成为定稿。

| 路径 | 作用 |
| --- | --- |
| [frontend/src/](frontend/src/) | 页面组件、主题、浏览器通知和 API 客户端 |
| [backend/chengtai/windows.py](backend/chengtai/windows.py) | Windows 窗口、WebView2 初始化、数据目录锁和本机服务的启动与退出 |
| [backend/chengtai/app.py](backend/chengtai/app.py) | HTTP 路由、面板令牌检查和后台服务生命周期 |
| [backend/chengtai/plugins/](backend/chengtai/plugins/) | 手动输入、邮件、GitHub Issues 和本机推送的实现与渠道清单 |
| [backend/chengtai/inbox.py](backend/chengtai/inbox.py) · [triage.py](backend/chengtai/triage.py) · [learned.py](backend/chengtai/learned.py) | 消息入库、去重、分诊与可编辑的偏好规则 |
| [backend/chengtai/briefs.py](backend/chengtai/briefs.py) · [runs.py](backend/chengtai/runs.py) · [review.py](backend/chengtai/review.py) | 委托单、执行状态、验收和定稿 |
| [backend/chengtai/agent_cli.py](backend/chengtai/agent_cli.py) · [project_patch.py](backend/chengtai/project_patch.py) | 命令行工具适配、项目副本和代码补丁 |
| [backend/chengtai/db.py](backend/chengtai/db.py) · [migrations/](backend/chengtai/migrations/) | 数据库连接、版本迁移、完整备份与恢复 |
| [backend/tests/](backend/tests/) · [frontend/tests/](frontend/tests/) · [frontend/e2e/](frontend/e2e/) | 后端测试、前端检查和浏览器端到端用例 |
| [scripts/](scripts/) · [docs/](docs/) | 打包与推送示例脚本、主题色规范和演示图片 |

### 运行测试

先完成源码安装。后端测试会创建临时数据库和 Git 仓库，外部渠道和 Agent 使用测试替身。

```powershell
.\backend\.venv\Scripts\python.exe -m unittest discover -s backend/tests -v
npm.cmd --prefix frontend run check
node --experimental-strip-types --test frontend/tests/test_style.mjs frontend/tests/test_failures.mjs
npm.cmd --prefix frontend run build
```

浏览器测试使用 Playwright 和 Chromium。首次运行先安装浏览器，之后可以直接执行最后一行。测试命令会自动构建前端，并使用 `backend/.venv` 中的解释器启动隔离实例。

```powershell
Push-Location frontend
npx.cmd playwright install chromium
Pop-Location
npm.cmd --prefix frontend run test:e2e -- --workers=2
```

### 参与贡献

- **报告问题**　请附上版本、操作系统、运行方式、复现步骤、预期和实际结果。涉及消息、令牌或路径时，用虚构数据复现并遮盖个人信息。
- **提交代码**　说明改动影响的场景和验证方法。改动数据库结构时按顺序新增迁移文件，并验证从旧库升级。修改主题色时同步更新[配色表](docs/palette.md)并运行样式测试。
- **新增渠道**　可参考[本机推送插件](backend/chengtai/plugins/push/)和[渠道注册表](backend/chengtai/plugins/registry.py)。插件目录名应与 `manifest.json` 的 `id` 一致，提供连接测试、实例创建和运行状态，并用模拟来源验证重试和去重。
- **发布前检查**　用 `git status --short` 核对提交内容。数据库、偏好、附件、运行材料、备份、依赖目录和本机配置都属于本地文件。`dist/` 中的程序可以单独作为发布附件提供。

## 常见问题

| 现象 | 处理方法 |
| --- | --- |
| 打开 EXE 时提示缺少 WebView2 | 安装 Microsoft 提供的 Evergreen WebView2 运行时，再双击程序。[下载 WebView2 运行时](https://developer.microsoft.com/microsoft-edge/webview2/) |
| 显示此数据目录已有澄台在运行 | 在任务栏切换到澄台窗口，或关闭旧窗口再启动。需要两套工作台时，给它们设置不同的数据目录和端口。 |
| 页面要求输入面板令牌 | 桌面版关闭窗口再打开即可获取新令牌。源码版或仅启动服务时，将本次终端输出中带 `#k=` 的完整链接粘贴到输入框。 |
| 源码版访问首页得到 404 | 在仓库根目录运行 `npm.cmd --prefix frontend run build`，再重启后端。 |
| 换成 EXE 后看不到原来的事项 | 核对两种运行方式的默认数据目录。用源码版执行完整备份，再将备份恢复到 EXE 的目标目录。 |
| 构建提示找不到 Python 或 npm | 用 `py -3 --version`、`node --version`、`npm.cmd --version` 检查版本。安装后重新打开 PowerShell。 |
| 构建结束时无法写入 EXE | 退出仍在运行的旧版程序，确认 `dist` 目录可写，再执行构建脚本。 |
| 推送返回签名错误 | 检查端点编号和对应密钥、本机时钟、时间戳单位及参与签名的原始字节。 |
| 模型连接成功，但委托仍不可选 | 在「内容发往」中为「委托」选择端点并保存。涉密事项仅支持手写。 |
| Agent 路径已找到，但连接或执行失败 | 用同一系统账号在终端检查登录状态和默认模型。Codex 在 Windows 上提示 `app runtime provisioning service is unavailable` 时，先检查该工具的运行环境，再重试文件委托。 |

## 许可证

澄台采用 [MIT 许可证](LICENSE)，允许使用、修改、分发和商用。分发软件副本或其重要部分时，请保留版权声明和许可声明。第三方依赖遵循各自的许可证。
