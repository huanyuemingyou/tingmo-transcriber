# 听墨转写 · 批量视频/音频转文字工具

把视频、音频批量转成文字稿（txt）或字幕（srt）。基于 faster-whisper + ffmpeg，本地离线运行，不需要联网、不需要上传任何文件。

> **下载成品**：到 [Releases 页面](https://github.com/huanyuemingyou/tingmo-transcriber/releases) 下载压缩包（`tingmo-transcriber_CPU.rar` / `tingmo-transcriber_GPU.rar`），解压后双击 exe 即可使用，无需安装任何环境。

---

## 一、先看这里：你的电脑该用哪个版本？

软件提供两个版本，**选错也不要紧**（GPU 版在显卡用不了时会自动改用 CPU），按下面规则选最省事：

| 你的电脑 | 推荐版本 | 原因 |
|---|---|---|
| 有 NVIDIA 显卡（N 卡，GTX/RTX 都算） | **GPU 版** | 快 3~10 倍 |
| 没有 N 卡（AMD 显卡 / 英特尔核显 / 无独显） | **CPU 版** | 用不了 GPU，CPU 版更小更干净 |
| 不确定有没有 N 卡 | GPU 版 | 有卡自动加速，没卡自动降级 CPU |

### GPU 版的设备怎么选？

打开软件后，界面有一行「转换设备」：

- **GPU (CUDA)**：用显卡转写，快。推荐。
- **CPU**：用处理器转写，慢一些，但任何电脑都能跑。

> 选了 GPU 但驱动太旧、显卡不支持时，软件会**自动降级为 CPU 继续转**，不会报错中断，日志里会写明原因。

### GPU 版对显卡驱动的要求

- 需要显卡驱动版本 **531 以上**（2023 年 3 月之后发布的驱动都满足）。
- 怎么看驱动版本：开始菜单搜 `nvidia-smi` 回车，第一行就是驱动版本；或 设备管理器 → 显示适配器 → 显卡属性。
- 驱动太旧的话：去 NVIDIA 官网下载对应显卡的最新驱动装上即可（1050 Ti 等老卡也能装到最新驱动）。

### 各显卡的大致速度（1 小时视频的转写耗时）

| 硬件 | 速度 | 转 1 小时视频大约 |
|---|---|---|
| RTX 40 系（4070 等） | 约 30 倍速 | 2~3 分钟 |
| RTX 30 系 / 20 系 | 约 15~25 倍速 | 3~5 分钟 |
| GTX 16 系 / 10 系（1050 Ti 等） | 约 8~15 倍速 | 5~8 分钟 |
| 纯 CPU | 约 4 倍速 | 15~20 分钟 |

> 10 系老卡会自动使用 int8 精度（老卡跑 float16 反而慢），所以速度依然不错。

---

## 二、界面每个按钮是干什么的

### 顶部设置区

| 控件 | 作用 |
|---|---|
| **视频目录** + `浏览...` | 选择要转写的视频/音频所在的文件夹 |
| **z / x**（右上角） | 点击弹出支付宝 / 微信收款码（支持作者 😄） |
| **名称前缀** | 只扫描「文件名以这几个字开头」的文件，例如填 `第01讲` 就只扫第 01 讲开头的视频。留空 = 全部扫描 |
| `扫描` | 把目录里符合条件的音视频文件列进下方列表 |
| `添加文件...` | 不按目录，手动挑选文件加入列表（自动去重） |
| **模型目录** + `浏览...` | faster-whisper 模型的位置。**一般不用动**（打包版已自带模型） |
| **转换设备** | GPU (CUDA) 或 CPU，见上文 |
| **输出格式** | `txt` = 纯文字稿（每句一行）；`srt` = 字幕文件（带时间码，可导入剪辑/播放器） |
| **语言** | `自动检测` / `中文` / `英文`。中文课程选中文识别最准 |

### 文件列表区

| 控件 | 作用 |
|---|---|
| **选择列（☑/☐）** | 点击单元格打勾 / 取消。打勾的文件才会被转写、被删除 |
| `全选` / `全不选` | 一键勾选或取消所有文件 |
| `输出到…` | 把所有文件的输出目录统一设到某个文件夹 |
| `恢复源目录` | 所有文件恢复为「输出到视频所在目录」 |
| **双击「输出目录」列** | 单独给某个文件指定输出目录 |
| **右键任意行** | 快捷菜单：打开结果文件 / 打开所在文件夹 / 恢复为源目录 / 重置（删除结果，重新转写） |
| 时长 / 预计耗时列 | 读取文件时长后自动估算（按当前设备速度） |

### 底部按钮区

| 控件 | 作用 |
|---|---|
| `删除勾选` | 把列表中**打勾**的文件移出列表（不会删除磁盘上的文件！） |
| `开始` | 开始转写所有勾选且未完成的文件 |
| `停止` | 转完当前段后停止。**已转好的部分会保留**，下次点开始自动续跑 |
| `清理进程` | 强制清理残留的 ffmpeg 进程并重启软件。一般用不到，卡死时才用 |
| `重试失败` | 把转写失败的文件重新打勾，方便一键重跑 |
| `清空日志` | 清空下方日志窗口 |

### 状态栏与日志

- **总体进度**：第几个文件 / 共几个
- **当前文件**：该文件转到了第几段
- **预计总耗时**：按当前勾选文件和设备速度估算
- **日志**：带时间戳的运行记录，出错时原因都在这里

---

## 三、使用流程（三步）

1. 选好「视频目录」→ 点 `扫描`（或 `添加文件...`）
2. 勾选要转的文件，选好「输出格式」和「语言」
3. 点 `开始`，等日志出现「本次运行结束」

转写完成的 .txt / .srt 默认保存在视频旁边（或你指定的输出目录）。

---

## 四、贴心功能

- **自动跳过**：已生成结果的文件下次自动跳过（重复扫描不会重转）
- **断点续跑**：中途停止 / 断电 / 崩溃后，已转的段保留，下次继续，不浪费
- **繁体自动转简体**：模型偶尔输出繁体，软件会自动统一成简体
- **记忆配置**：目录、前缀、格式、语言、设备都会记住，下次打开不用重填
- **完成提醒**：全部转完会响提示音 + 弹窗（人不在电脑前也能知道）
- **支持格式**：mp4 / mkv / mov / avi / flv / wmv / ts / webm / m4v / mp3 / wav / m4a / aac / flac / ogg

---

## 五、常见问题

**1. 杀毒软件报警？**
PyInstaller 打包的软件常被误报。添加信任 / 允许运行即可，本软件不含任何恶意代码，全程本地运行不上传文件。

**2. 打开很慢？**
首次启动要加载模型（small 模型约几百 MB），属正常现象。

**3. 选了 GPU 但很慢 / 日志显示降级 CPU？**
驱动太旧或显卡不支持。更新显卡驱动，或直接改用 CPU 模式。日志会显示检测到的显卡和驱动版本。

**4. 转出来的文字有重复段？**
同一文件重复转写导致。用右键「重置（删除结果，重新转写）」清掉旧结果再转。

**5. 想转英文视频？**
顶部「语言」选「英文」或「自动检测」。

---

## 支持作者

如果这个工具帮到了你，欢迎扫码支持一下，你的鼓励是持续更新的动力 😊

![微信收款码](support/微信收款码.png)
![支付宝收款码](support/支付宝收款码.png)

---

*本工具基于 faster-whisper（OpenAI Whisper 加速版）与 ffmpeg 构建，仅供个人学习使用。*

---

## English / English Version

**Tingmo Transcriber (听墨转写)** — a free, offline Windows tool that converts videos and audio files to text (**txt**) or subtitles (**srt**) in batch.

Built on faster-whisper + ffmpeg. Everything runs **locally on your machine** — no upload, no internet required, no account needed.

### Download

Get the latest release here: [Releases](https://github.com/huanyuemingyou/tingmo-transcriber/releases)

Two packages are provided. Extract the archive and double-click the `.exe` — no installation, no Python environment needed.

| Your computer | Recommended package | Why |
|---|---|---|
| Has an NVIDIA GPU (GTX/RTX) | **GPU version** | 3~10× faster |
| No NVIDIA GPU (AMD / Intel / no discrete GPU) | **CPU version** | smaller, works everywhere |
| Not sure | GPU version | auto-falls back to CPU if GPU unavailable |

> GPU version requirements: NVIDIA driver **531+** (released after March 2023). Older cards like GTX 1050 Ti work with int8 precision automatically.

### Quick Start (3 steps)

1. Pick the folder with your videos/audio → click **Scan** (or **Add Files...**)
2. Check the files you want to convert, choose output format (`txt` or `srt`) and language (Auto / Chinese / English)
3. Click **Start** and wait for "本次运行结束" (done) in the log

The output `.txt`/`.srt` files are saved next to your videos (or in a folder you choose).

### Key Features

- **Batch conversion** — mp4 / mkv / mov / avi / flv / wmv / ts / webm / m4v / mp3 / wav / m4a / aac / flac / ogg
- **Resume support** — stop or crash mid-way? Finished segments are kept; just click Start again
- **Auto-skip** — already-converted files are skipped on rescan
- **Traditional → Simplified Chinese** — auto-converted in output
- **Settings memory** — folders, format, language and device are remembered
- **Completion alert** — beep + popup when everything is done
- **GPU / CPU switch** — choose in the UI; auto-downgrades to CPU if the GPU fails

### FAQ

- **Antivirus warning?** PyInstaller-built apps are often false-flagged. Allow/trust it — the app is fully local and contains no malware.
- **Slow startup?** First launch loads the bundled model (~hundreds of MB), which is normal.
- **GPU slower than expected / log shows CPU fallback?** Update your NVIDIA driver, or just use CPU mode.
- **Duplicated text segments?** Re-run caused duplicates — use right-click → Reset to clear old results.

### Support the Author

If this tool helped you, scanning the QR codes below is appreciated — it keeps the project alive 😊

![WeChat QR](support/微信收款码.png)
![Alipay QR](support/支付宝收款码.png)

*Built with faster-whisper (accelerated OpenAI Whisper) and ffmpeg. For personal/learning use only.*
