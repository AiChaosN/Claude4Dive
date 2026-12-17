# Claude4Dive

[English](README.md) | 简体中文

> 🤖 **本项目由 Claude 完成**：调研、选型、代码、测试和文档都由 [Claude Code](https://claude.com/claude-code)（Claude Opus 5.5）完成，作者负责提需求、做决定，并在日常使用中验证、提出优化。

**说一句话，Claude 就直接操作你的 Windows 电脑。** 你可以在旁边看着它做什么，随时补充指令或者叫停；指着屏幕上的某块区域问"这是干嘛的"，它会在屏幕上框出来给你解释。

[![Claude4Dive 实现原理](docs/images/figures-zh.png)](https://aichaosn.github.io/Claude4Dive/how-it-works.html?lang=zh)

## 为什么做这个

2026/12/15，OpenAI 发布了 Skydive：用说话的方式让 ChatGPT 实时操作电脑。我想让 Claude 也做一个类似的产品，于是有了 Claude4Dive。它用 Claude API 的 computer use 能力操作电脑，在此基础上做了一些优化：

- **Claude 有自己的指针**：它用一个橙色的指针点击、滚动，不抢你的鼠标，你可以一边用电脑一边让它干活。
- **屏幕画布**：一层透明的覆盖层，工具参照 Snipaste：矩形、椭圆、多边形、直线、箭头、画笔、荧光笔、文字和便签，每样都能选颜色、粗细、透明度和虚线，图形可以填充。文字直接写在屏幕上。你看得见，Claude 的截图里看不到。说"一直留着"就保留，可以接着往上加，直到你说"清除标注"。
- **笔记板**：屏幕左上角一张常驻的笔记卡片。说"记一下……""把第二条删掉""清空笔记"就行，重启后还在。
- **你的画笔**：按 `Ctrl` + `Alt` + `D` 拿出画笔，在屏幕上圈出你想问的东西，然后直接说"这个是什么"。红色笔迹会画进 Claude 看到的截图里。
- **后台 Claude Code**：需要长时间思考、上网查资料、写代码计算的事，Claude 会交给另一台电脑上的 Claude Code 在后台做，你可以继续让它操作屏幕；做完后它把结论读给你听，要点记在笔记板上。
- **指着问**：你的鼠标位置会告诉 Claude，"这个""这一片"能对上。
- **本地语音识别**：一直在听，面板最小化也能用；Claude 干活时可以插话补充。
- **换模型**：Opus 5.5 / Sonnet 5.5 / Haiku 5.5，说"换成 Haiku"就行，简单任务更快更便宜。
- **少说多做**：下命令时只做不说，做完也不回复，字幕上只闪一下"完成"；结果可以预料的命令，最后一个动作做完就直接结束，省掉一轮请求。问问题时才认真回答。
- **字幕**：你说的话、Claude 的进度和回答，显示在屏幕中间下方的字幕框里，带边框，深浅背景上都看得清。Claude 空闲时，字幕框和笔记板都能用鼠标拖到别处，也能拖到另一块显示器上，下次启动还在那里，右键一下回到原位。
- **分寸**：你说清楚了就直接做；涉及花钱、永久删除、账号安全，或者内容是 Claude 自己写的（比如替你回消息），会先问你。
- **聊久了也不变慢**：历史里只存文字，每张截图只留一个编号标记，每次只在最后附上最新的一张，所以前面的历史全部命中缓存，上下文一直在 1 万 token 左右。你说"刚才那个页面上……"时，Claude 可以按编号把旧截图调出来看。
- **记得做过的事**：重启或开新对话后，"取消之前订的会议"也能对上是哪一个。

## 整体框架

[![Claude4Dive 架构图：麦克风 → 切句 → 本地语音识别 → 指令路由 → Agent 循环 ⇄ Claude API → 执行动作 / 截图 → 面板朗读和屏幕画布](docs/images/hero-zh.png)](https://aichaosn.github.io/Claude4Dive/how-it-works.html?lang=zh)

一句话的完整路径：麦克风一直在收音，本地按音量切出一句话，交给本地 ASR 转成文字；"确认""停""换成 Haiku"这类短句直接执行，其余的交给 Claude。Claude 看着屏幕截图决定点哪里、输入什么，本地程序用它自己的指针执行，每批动作后自动截一张新图发回去，循环到任务完成。回答显示在屏幕浮窗里，并朗读出来。

**[在线阅读完整的实现原理 →](https://aichaosn.github.io/Claude4Dive/how-it-works.html?lang=zh)**（点图也可以打开）。架构图可以一步步点亮，中英双语，源文件是 [docs/how-it-works.html](docs/how-it-works.html)。

跟操作系统打交道的部分（键鼠输入、透明画布、截屏、打开面板）都放在 [`claude4dive/platforms/`](claude4dive/platforms/) 里，每个系统一份实现，启动时自动选；其余部分（语音、Agent 循环、面板、后台 Claude Code）是共用的。目前实现了 Windows，macOS 在计划中。

## 需要准备

- **Windows 10 / 11**，Python 3.10 或更新版本。
- **Claude API key**：在 [Claude Console](https://platform.claude.com/settings/keys) 创建。按用量计费，面板底部会实时显示花费。
- **本地 ASR（语音转文字），二选一**：
  - **推荐：[说说 shuoshuo](https://github.com/AiChaosN/shuoshuo)**。Qwen3-ASR-1.7B 识别服务，部署在一台有 NVIDIA 显卡的电脑上（本机，或者局域网 / Tailscale 里的另一台），中文更准，还能配热词。电脑上装了说说客户端的话，Claude4Dive 会自动读它的配置，不用再填。
  - **内置：faster-whisper**（`large-v3-turbo`），直接在本机跑。有 NVIDIA 显卡更快，没有也能用 CPU。第一次运行会下载约 1.6 GB 模型和约 2 GB CUDA 库。说说连不上时也会自动用它顶上。
- **TTS（朗读回答）**：目前用面板里浏览器自带的语音（Edge 的"晓晓"），不用另外部署。后续也可以再部署本地 TTS 模型，做更自然的 AI 语音反馈。
- **后台 Claude Code（可选）**：一台装好并登录了 [Claude Code](https://code.claude.com) 的电脑（Linux、macOS 或 WSL），可以是同一台，也可以是 Tailscale 里的另一台。见下面的[后台 Claude Code](#后台-claude-code)。

## 快速开始

1. 下载代码（`git clone`，或者 GitHub 页面上的 Code → Download ZIP 后解压）。
2. 双击 `start.bat`（或在 PowerShell 里运行 `.\start.bat`）。第一次会自动找 Python、建虚拟环境、装依赖，然后用记事本打开 `.env`。
   - 提示找不到 Python：去 python.org 装 3.12，勾选 "Add python.exe to PATH"。
   - Windows 弹出"已保护你的电脑"：点"更多信息"→"仍要运行"。
3. 在 `ANTHROPIC_API_KEY=` 后面填你的 key，保存。
4. 先跑一次自检：`.\start.bat --check`。它用一张合成的灰图把三个模型各测一次，再检查说说服务能不能连上，不看也不动你的屏幕，花费不到 $0.05。
5. 运行 `.\start.bat`。控制面板会以小窗打开：多显示器时放在另一块屏上，单显示器时贴在右边缘。语音识别准备好后麦克风会自动打开，直接说话就行。

## 用法

| 操作 | 方式 |
|---|---|
| 下指令 | 直接说话，或者在面板里打字回车。中间停下来想一想（1 秒左右）不会把一句话切开，停顿约 2 秒才算说完 |
| 开关麦克风 | `Ctrl` + `Alt` + `Space`，或者说"关闭麦克风" |
| 边做边改 | Claude 干活时直接再说，会排队作为补充指令插进下一步，连着说好几句也都会收下 |
| 打断朗读 | Claude 读回答时你直接说话，它会停下朗读，把你的话收下；外放时它自己的声音会被过滤掉 |
| 停止 | 连按两次 `Esc`、点"停止"，或者说"停" |
| 指着问 | 鼠标指着某块区域问"这一片是干嘛的"，Claude 会框出来并解释；说"清除标注"擦掉 |
| 换模型 | 面板底部的下拉框，或者说"换成 Haiku / Sonnet / Opus""用小模型"，会记住你的选择 |
| 发消息 | 你说了原话（"你就说……""跟他说……"），Claude 打进去直接发送；让 Claude 自己写（"回复一下，说说看法"），它先打草稿、念给你听，等你确认再发 |
| 确认 | 需要你确认时，点按钮，或者说"确认 / 发吧 / 嗯，可以，就这样"；不同意就说"取消 / 算了吧 / 先别" |
| 朗读、浮窗 | 面板按钮，或者说"关闭朗读 / 打开朗读""关闭浮窗 / 打开浮窗" |
| 画图、标注 | "画个箭头指向……""把这段高亮""圈出来，一直留着""画一个绿色方块""在下面写上……，红色，大一点"；说"清除标注""把画的都擦掉"全部擦掉（包括你的笔迹） |
| 你的画笔 | `Ctrl` + `Alt` + `D` 或者说"打开画笔"；按住左键画，右键擦掉，`Esc` 收起。画完直接说话问，Claude 开始操作前画笔会自动收起 |
| 笔记板 | "记一下……""加一条……""把第二条改成……""清空笔记"；"隐藏笔记 / 显示笔记" |
| 后台 Claude Code | "让 Claude Code 在后台查一下……""深入研究一下……"；进度显示在笔记板下方，完整报告在面板里并存进 `results/`；"取消后台任务" |
| 速度模式 | 快速（low effort，Sonnet / Haiku 不思考）、极速（只有 Opus：fast mode，2 倍价格）、标准（medium effort） |

## 配置（`.env`）

完整列表见 [.env.example](.env.example)。常用的：

| 变量 | 默认 | 说明 |
|---|---|---|
| `CLAUDE4DIVE_MODEL` | `claude-opus-5-5` | 默认模型（面板里选过的会覆盖它） |
| `CLAUDE4DIVE_MODE` | `quick` | 速度模式：`quick` / `turbo` / `standard` |
| `CLAUDE4DIVE_CONFIRM` | `relaxed` | `relaxed`：说清楚了就直接做；`strict`：发消息、提交、删除、改设置前都先问 |
| `CLAUDE4DIVE_CURSOR` | `own` | `own`：Claude 用自己的指针；`shared`：Claude 动你的鼠标，你一动它就暂停 |
| `CLAUDE4DIVE_STT` | `auto` | `auto`：找得到说说就用说说，Whisper 备用；`shuoshuo`；`whisper`；`browser` |
| `SHUOSHUO_SERVER` / `SHUOSHUO_TOKEN` | 空 | 说说服务地址和 token；不填就从说说客户端的 `config.ini` 自动读 |
| `CLAUDE4DIVE_VOICE_HOLD` | `1.0` | 停顿 1 秒切段后再等几秒才发出；期间接着说就拼成一句。觉得慢可以调小，`0` 是不等 |
| `CLAUDE4DIVE_HUD_POS` | `bottom-center` | 字幕位置：`bottom-center` 或 `top-center`；填角落（`bottom-right`、`top-left` 等）就是旧的小卡片 |
| `CLAUDE4DIVE_LOG` | `1` | 在 `logs/` 里记本地对话日志；`0` 关掉 |
| `CLAUDE4DIVE_LISTEN_WHILE_SPEAKING` | `1` | Claude 朗读时照常收音；`0` 是朗读时静音（外放声音很大时用） |
| `CLAUDE4DIVE_MONITOR` | `primary` | Claude 操作哪块屏：`primary`，或者 `1`、`2`… |
| `CLAUDE4DIVE_PORT` | `8766` | 本地端口（8765 留给说说） |
| `CLAUDE4DIVE_THINKER` / `CLAUDE4DIVE_THINKER_TOKEN` | 空 | 后台 Claude Code 服务的地址和 token，见下一节 |

## 后台 Claude Code

`thinker/` 是一个很小的 HTTP 服务（只用 Python 标准库），跑在装了 Claude Code 的那台电脑上。Claude4Dive 调用 `ask_claude_code` 时，它在工作目录里运行 `claude -p`，把进度和最后的报告传回来。

1. 在那台电脑上运行 `thinker/run.sh`。默认监听 `127.0.0.1` 和本机的 Tailscale 地址，端口 8770。
2. 第一次运行会生成 token，并把要填的两行写到 `~/.config/claude4dive/thinker.env`。把这两行复制到 Claude4Dive 的 `.env` 里，重启 Claude4Dive。
3. 运行 `.\start.bat --check`，最后出现 `OK    后台 Claude Code …` 就接上了。

几个默认值（都可以用 `./run.sh --help` 里的参数改）：

- 工作目录 `~/claude4dive-work`，每个任务的文件放在里面的子文件夹。
- 权限模式 `auto`：Claude Code 可以改文件、跑命令、上网，由它的安全分类器拦下有风险的操作。只想让它查资料可以用 `--permission-mode plan`。
- 每个任务最多 30 分钟、$5（用的是那台电脑上 Claude Code 的登录额度），同时最多跑 2 个，`--effort high`。
- 同一个话题接着问时，Claude 会让 Claude Code 接着上一次的会话做。

## 隐私与安全

- 截图和你的指令会发给 Claude API；语音只发给你自己配置的 ASR（说说服务或本机 Whisper；设成 `CLAUDE4DIVE_STT=browser` 时用浏览器的在线识别）。
- 本地服务只监听 `127.0.0.1`，并校验来源，别的网页连不进来操控电脑。
- 后台 Claude Code 服务能在那台电脑上运行命令，所以必须带 token 才能调用，默认只监听本机和 Tailscale 地址，不监听局域网。token 在 `~/.config/claude4dive/thinker-token`，别分享。
- 笔记存在本地的 `.claude4dive-notes.json` 和 `notes.md`，后台报告存在 `results/`，都不进 git。
- 屏幕上的文字（网页、邮件、聊天消息）只当数据看，不当指令执行；Claude 不会替你输入密码、支付信息和验证码。
- 做过的事记在本地的 `.claude4dive-history.jsonl`，你的 key 在 `.env`，这两个文件都不会进 git。
- 每天的对话记在本地的 `logs/年-月-日.jsonl`：你说了或打了什么、Claude 写了什么做了什么、每一步花了多久，不存截图。不会上传，超过 14 天自动删除，`CLAUDE4DIVE_LOG=0` 可以关掉。用来回头看哪一步交互出了问题，或者发给帮你排查的人。
- 它在你真实的桌面上操作，不是沙箱。不对劲时连按两次 `Esc`，或者说"停"。

## 已知限制

- 只操作一块屏，默认是主屏。
- 每一步都要等一次 API 响应，通常每步 1–3 秒。
- Windows 只有一个系统光标：Claude 点击时会借用光标几毫秒再还回来，看起来不动；但键盘输入仍然发给当前焦点窗口，Claude 打字时别同时在别的窗口打字。
- 以管理员权限运行的窗口（比如任务管理器）不接受普通程序的输入。
- 有些安全软件会拦截全局键盘监听（双击 Esc 停止用到它），被拦时请放行，或者用面板上的"停止"。

## 声明

个人开源项目，与 Anthropic、OpenAI 没有关联。Claude 是 Anthropic 的商标，Skydive 是 OpenAI 的产品。

## 许可证

[MIT](LICENSE)
