# -*- coding: utf-8 -*-
"""
批量视频/音频转文字稿工具（Windows 桌面 GUI 版）
================================================
核心逻辑移植自 参考_cli脚本.py（已实战验证）：
    ffmpeg 按 10 分钟切段 -> faster-whisper 逐段转写 -> 逐段写入 .tmp
    -> 全部完成后原子改名 .txt（视频级断点续跑：已存在同名 .txt 自动跳过）。

运行方式：
    1. 安装依赖：pip install faster-whisper
    2. 启动：    python main.py

环境要求：
    - Python 3.11 + tkinter（标准库，无需额外 GUI 依赖）
    - ffmpeg / ffprobe 已加入系统 PATH（启动时会检查并弹窗提示）
    - faster-whisper 模型目录（界面可配置，默认
      C:\\Users\\huany\\whisper-models\\faster-whisper-small）
"""
import hashlib
import json
import os
import pathlib
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk

# 简体中文转换（OpenCC）：whisper 中文输出可能偏繁体，统一转简体
try:
    from opencc import OpenCC
except Exception:
    OpenCC = None

# ---------- 路径定位（兼容：开发环境 / PyInstaller 打包环境） ----------
if getattr(sys, "frozen", False):
    # 打包后：exe 所在目录（解压即用，程序目录可写可读）
    APP_DIR = pathlib.Path(sys.executable).resolve().parent
else:
    APP_DIR = pathlib.Path(__file__).resolve().parent
# 素材图片（收款码/图标/小猫）：优先 support/ 子目录（打包版统一收纳，一级目录保持干净），
# 其次程序根目录（旧版打包兼容 / 源码开发）
def _asset_path(name):
    p = APP_DIR / "support" / name
    return p if p.exists() else APP_DIR / name


def _qr_path(name):
    return _asset_path(name)


ZFB_QR = _qr_path("支付宝收款码.png")
WX_QR = _qr_path("微信收款码.png")
# 打包版自带的模型/ffmpeg 目录（不存在时回退到系统 PATH / 原路径）
BUNDLED_MODEL_DIR = APP_DIR / "models" / "faster-whisper-small"
BUNDLED_FFMPEG_DIR = APP_DIR / "ffmpeg" / "bin"
BUNDLED_NVIDIA_DIR = APP_DIR / "nvidia"

SEG_SEC = 600  # 每段 10 分钟（CPU 长音频防崩溃）
DEFAULT_MODEL_DIR = str(BUNDLED_MODEL_DIR if BUNDLED_MODEL_DIR.exists()
                        else pathlib.Path(r"C:\Users\huany\whisper-models\faster-whisper-small"))
VIDEO_EXTS = {".mp4", ".mkv", ".mov", ".avi", ".flv", ".wmv", ".ts", ".webm",
              ".m4v", ".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg"}
# 纯音频扩展名：ffmpeg 直接 copy 音频流切段（免解码重编码，明显更快）
AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg"}
INITIAL_PROMPT = "以下是普通话的简体中文课程讲座内容，请使用简体中文转写。"


# OpenCC 繁→简转换器（懒加载，首个文件转写时初始化）
# 用 tw2sp：字对字转简体 + 台湾用词一并转大陆用词（软体→软件、滑鼠→鼠标）
_CC = None


def to_simplified(text):
    """繁体→简体；OpenCC 未安装/转换失败时原样返回。"""
    global _CC
    if OpenCC is None:
        return text
    try:
        if _CC is None:
            _CC = OpenCC("tw2sp")
        return _CC.convert(text)
    except Exception:
        return text
# 转写速度倍率（实时倍数，越大越快；含分段/加载开销的保守估算，2026-07-31 实测校准）
SPEED_GPU = 36.0   # RTX 4070 SUPER + small float16，实测 60s 音频 1.66s = 36x
SPEED_CPU = 4.0    # CPU int8 small（约 4-5x 实时）
# Windows 下禁止子进程创建控制台窗口（否则 ffmpeg/ffprobe 会闪黑框）
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if subprocess else 0


# 段目录名安全化工具
# ---------------------------------------------------------------
# Windows 会静默去掉目录/文件名的【结尾空格与点】：若段目录名以空格结尾
# （例：文件名前 12 字符恰好截在空格上「7、收藏品、艺术品风水 2018.5.19」），
# 系统实际建出的是去掉结尾空格的目录，而程序仍按带空格的原名去读写 →
# ffmpeg 写不出段文件、glob 也扫不到段，界面反复报「ffmpeg 未产出任何音频段」，
# 且失败残留的空目录会让每次重试都跳过 ffmpeg 而死锁。
_ILLEGAL_NAME_RE = re.compile(r'[\\/:*?"<>|]')
# 结尾空白（半角/全角/不间断空格）与点：Windows 建目录时会静默剥离，必须一并清掉
_TRAILING_JUNK_RE = re.compile(r'[\s.]+$')


def safe_seg_tag(stem, maxlen=12):
    """文件名片段 → 安全的段目录名后缀（替换非法字符、去结尾空白与点）。"""
    tag = _TRAILING_JUNK_RE.sub("", _ILLEGAL_NAME_RE.sub("_", stem[:maxlen]))
    return tag or "seg"


def find_ffmpeg(name):
    """查找 ffmpeg/ffprobe：优先打包目录，其次系统 PATH。"""
    if BUNDLED_FFMPEG_DIR.exists():
        p = BUNDLED_FFMPEG_DIR / (name + ".exe")
        if p.exists():
            return str(p)
    return shutil.which(name) or name


class _StoppedError(Exception):
    """用户点击停止时抛出，用于中断当前视频处理。"""


def format_dur(sec):
    if not sec or sec <= 0:
        return "--:--:--"
    sec = int(sec)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


class App:
    # 主题配色 — 现代中国水墨风（参考图提取）
    BG = "#f2ecdf"          # 宣纸米白（窗口背景）
    PAPER_DEEP = "#e9e2d0"  # 宣纸深
    CARD = "#faf6ec"        # 卡片/输入区背景（半透宣纸感）
    CARD_BORDER = "#d8cfb8" # 卡片细墨线描边
    PRIMARY = "#3f5d55"     # 青黛（主按钮）
    PRIMARY_DARK = "#2f4a43"
    BAMBOO = "#6f8f6a"      # 竹青
    CINNABAR = "#c23b2e"    # 朱砂红（危险/强调）
    CINNABAR_D = "#a03024"
    TEXT = "#2a2620"        # 墨黑
    TEXT_SUB = "#6d6559"    # 淡墨
    TEXT_FAINT = "#8d8579"  # 浅墨
    LINE = "#d5ccb8"        # 边框线
    GOLD = "#b98a3c"

    def __init__(self, root):
        self.root = root
        self.cfg = self._load_cfg()  # 记住上次配置（目录/前缀/模型/设备/格式/语言）
        self.queue = queue.Queue()
        self.stop_event = threading.Event()
        self.running = False
        self.videos = []
        self._dur_loader = None

        self._apply_theme()
        self.root.title("批量视频/音频转文字稿工具")
        self._center_window()
        self._set_window_icon()

        self._draw_background()
        self._detect_gpu()
        self.build_ui()
        self.loading = None  # "读取中"浮层窗口
        self._loading_after = None  # 延迟显示浮层的定时器句柄
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.after(100, self.poll_queue)
        self.check_ffmpeg()

    # ---------------- 主题 ----------------
    def _apply_theme(self):
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        self.root.configure(bg=self.BG)
        style.configure(".", font=("Microsoft YaHei UI", 10), background=self.BG,
                        foreground=self.TEXT)
        style.configure("TLabel", background=self.CARD, foreground=self.TEXT)
        style.configure("TLabelframe", background=self.CARD, bordercolor=self.LINE)
        style.configure("TLabelframe.Label", background=self.CARD, foreground=self.TEXT)
        # 卡片容器（模块区统一宣纸卡片：米白底 + 细墨线描边）
        style.configure("TFrame", background=self.CARD, bordercolor=self.CARD_BORDER,
                        relief="flat", borderwidth=1)
        style.configure("Card.TFrame", background=self.CARD, bordercolor=self.CARD_BORDER,
                        relief="solid", borderwidth=1)
        style.configure("TEntry", fieldbackground=self.CARD, foreground=self.TEXT,
                        bordercolor=self.LINE, lightcolor=self.LINE,
                        darkcolor=self.LINE, padding=5)
        style.configure("TCombobox", fieldbackground=self.CARD, foreground=self.TEXT,
                        bordercolor=self.LINE, padding=4, arrowsize=14)
        # 主按钮（青黛：扫描/开始/添加）
        style.configure("Primary.TButton", background=self.PRIMARY, foreground="#f6f1e3",
                        bordercolor=self.PRIMARY, focuscolor=self.PRIMARY,
                        padding=(14, 7), font=("Microsoft YaHei UI", 10))
        style.map("Primary.TButton",
                  background=[("active", self.PRIMARY_DARK), ("pressed", self.PRIMARY_DARK)],
                  foreground=[("active", "#f6f1e3"), ("pressed", "#f6f1e3")])
        # 普通按钮（宣纸描边）
        style.configure("TButton", background=self.CARD, foreground=self.TEXT,
                        bordercolor=self.LINE, padding=(14, 7))
        style.map("TButton",
                  background=[("active", "#efe8d8"), ("pressed", "#e6ddc8")],
                  bordercolor=[("active", self.PRIMARY)])
        # 危险按钮（朱砂：停止/清理进程）
        style.configure("Danger.TButton", background=self.CINNABAR, foreground="#fdf3ee",
                        bordercolor=self.CINNABAR, padding=(14, 7))
        style.map("Danger.TButton",
                  background=[("active", self.CINNABAR_D), ("pressed", self.CINNABAR_D)],
                  foreground=[("active", "#fdf3ee"), ("pressed", "#fdf3ee")])
        # 进度条（青黛）
        style.configure("TProgressbar", background=self.BAMBOO, troughcolor="#e4dcc8",
                        bordercolor="#e4dcc8", lightcolor=self.BAMBOO,
                        darkcolor=self.BAMBOO, thickness=12)
        # Treeview（宣纸卡片）
        style.configure("Treeview", background=self.CARD, fieldbackground=self.CARD,
                        foreground=self.TEXT, rowheight=28, borderwidth=0,
                        font=("Microsoft YaHei UI", 9))
        style.map("Treeview",
                  background=[("selected", "#e0dcc8")],
                  foreground=[("selected", self.TEXT)])
        style.configure("Treeview.Heading", background=self.PAPER_DEEP,
                        foreground=self.TEXT, font=("Microsoft YaHei UI", 9, "bold"),
                        relief="flat", padding=(6, 6))
        style.map("Treeview.Heading", background=[("active", "#ddd4bd")])
        # 滚动条（淡墨）
        style.configure("Vertical.TScrollbar", background="#d5ccb8",
                        troughcolor=self.BG, bordercolor=self.BG, arrowcolor=self.TEXT_SUB)

    def _center_window(self):
        """按屏幕分辨率自适应窗口大小与列表/日志行数，保证所有模块完整可见。"""
        self.root.update_idletasks()
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        # 窗口占屏幕 86% 高、72% 宽（不超过 1280x820，不低于 860x640）
        w = min(int(sw * 0.72), 1280)
        h = min(int(sh * 0.86), 820)
        w = max(w, 860)
        h = max(h, 640)
        x = (sw - w) // 2
        y = max((sh - h) // 2, 0)
        self.root.geometry(f"{w}x{h}+{max(x, 0)}+{y}")
        self.root.minsize(860, 640)
        # 按可用高度分配 tree / 日志行数（固定部分约 456px，含顶部水墨横幅）
        self._tree_rows = max(6, (h - 456) // 46)
        self._log_rows = max(5, (h - 456) // 54)

    def _set_window_icon(self):
        """设置窗口标题栏/任务栏图标（手绘小猫）。
        用 iconbitmap(.ico)：实测 PIL ImageTk + iconphoto 在本机 Tk 8.6 不生效，
        iconbitmap(ico) 与原生 tk.PhotoImage+iconphoto 均有效；用 iconbitmap 最简单。"""
        try:
            ico = _asset_path("软件图标.ico")
            if not ico.exists():
                return
            self.root.iconbitmap(str(ico))
        except Exception:
            pass  # 图标设置失败不影响功能

    def _draw_background(self):
        """在窗口最底层绘制水墨氛围：淡墨远山 + 竹叶 + 晕染。"""
        cv = tk.Canvas(self.root, highlightthickness=0, bd=0,
                       bg=self.BG, width=100, height=100)
        cv.place(x=0, y=0, relwidth=1, relheight=1)
        try:
            cv.tag_lower("all")  # 沉到最底层（Tcl 8.6 需参数）
        except Exception:
            pass
        self._bg_canvas = cv
        # 延迟到窗口尺寸确定后绘制（winfo_width 需要 update）
        self.root.after(50, lambda: self._paint_bg(cv))

    def _paint_bg(self, cv):
        try:
            w = cv.winfo_width()
            h = cv.winfo_height()
            if w < 50:
                w, h = 980, 760
            # 右上：淡墨远山（两层，作为横幅下方呼应）
            cv.create_oval(w * 0.70, -h * 0.05, w * 1.06, h * 0.30,
                           fill="#ece5d4", outline="")
            # 左下：山石淡墨（窗口角落透出）
            cv.create_oval(-w * 0.20, h * 0.86, w * 0.26, h * 1.10,
                           fill="#e8e1cf", outline="")
        except Exception:
            pass  # 背景装饰失败不影响功能

    def _build_banner(self):
        """顶部水墨横幅：宣纸深底 + 淡墨远山 + 竹叶 + 趴着的小猫。"""
        try:
            banner = tk.Canvas(self.root, height=70, bg=self.PAPER_DEEP,
                               highlightthickness=0, bd=0)
            banner.pack(fill="x")
            self._banner = banner
            self.root.after(60, lambda: self._paint_banner(banner))
        except Exception:
            pass

    def _paint_banner(self, banner):
        try:
            w = banner.winfo_width()
            if w < 50:
                w = 980
            h = 70
            # 远山剪影（右侧淡墨层叠）
            banner.create_polygon(
                w * 0.52, h, w * 0.60, 18, w * 0.70, h,
                fill="#e0d7c0", outline="")
            banner.create_polygon(
                w * 0.64, h, w * 0.74, 10, w * 0.86, h,
                fill="#d8cdb2", outline="")
            banner.create_polygon(
                w * 0.78, h, w * 0.90, 22, w * 1.02, h,
                fill="#cfc3a4", outline="")
            # 云雾（半透明白椭圆）
            banner.create_oval(w * 0.58, 32, w * 0.80, 46,
                               fill="#f5f0e4", outline="")
            # 竹叶（左侧两丛，compact 横幅版）
            self._draw_bamboo(banner, 26, 14, 0.85, "#5f7f5a", compact=True)
            self._draw_bamboo(banner, 96, 18, 0.55, "#7fa37a", compact=True)
            # 参考图水墨小猫（透明背景 PNG，放在远山上）
            self._load_banner_cat(banner, w, h)
        except Exception:
            pass

    def _load_banner_cat(self, banner, w, h):
        """从参考图裁剪的水墨小猫（透明背景）加载到横幅。"""
        try:
            cat_path = _asset_path("素材_水墨小猫.png")
            if not cat_path.exists():
                # 图片缺失时回退到手绘小猫
                self._draw_cat(banner, w * 0.665, h - 2, 1.0)
                return
            from PIL import Image, ImageTk
            img = Image.open(str(cat_path)).convert("RGBA")
            # 缩放到横幅高度 62px（约 39x62）
            ratio = 62 / img.height
            new_w = max(1, int(img.width * ratio))
            img = img.resize((new_w, 62), Image.LANCZOS)
            photo = ImageTk.PhotoImage(img)
            # 显示在远山右侧（x 中心约 w*0.665，底部贴横幅底）
            x = int(w * 0.665)
            y = h - 4
            banner.create_image(x, y, image=photo, anchor="s")
            # 保存引用防止被 GC
            if not hasattr(self, "_banner_photos"):
                self._banner_photos = []
            self._banner_photos.append(photo)
        except Exception:
            try:
                self._draw_cat(banner, w * 0.665, h - 2, 1.0)
            except Exception:
                pass

    def _draw_cat(self, cv, cx, cy, scale):
        """在横幅上画一只趴着的可爱水墨小猫（头圆、耳朵、眯眼、腮红、前爪、尾巴）。
        cx/cy 为小猫身体中心的横坐标与落地纵坐标（脚底）。"""
        try:
            s = scale
            ink = "#4a4438"      # 墨色描边
            body = "#c9c0b0"     # 身体淡墨灰
            body_dark = "#b3a895"
            blush = "#e8b4a4"    # 腮红
            inner = "#e6c3b5"    # 内耳
            # 尾巴（右侧卷起）
            cv.create_line(cx + 30 * s, cy - 22 * s, cx + 40 * s, cy - 30 * s,
                           cx + 46 * s, cy - 22 * s,
                           smooth=True, width=int(4.5 * s),
                           fill=body_dark, capstyle="round")
            # 身体（趴着的椭圆，横躺）
            cv.create_oval(cx - 26 * s, cy - 24 * s, cx + 26 * s, cy - 4 * s,
                           fill=body, outline=ink, width=int(2 * s))
            # 前爪（两个小椭圆，伸出趴着）
            cv.create_oval(cx - 18 * s, cy - 6 * s, cx - 4 * s, cy + 2 * s,
                           fill=body, outline=ink, width=int(1.8 * s))
            cv.create_oval(cx + 4 * s, cy - 6 * s, cx + 18 * s, cy + 2 * s,
                           fill=body, outline=ink, width=int(1.8 * s))
            # 头（大圆，放在身体前上方）
            cv.create_oval(cx - 22 * s, cy - 52 * s, cx + 22 * s, cy - 8 * s,
                           fill=body, outline=ink, width=int(2 * s))
            # 耳朵（两个三角）
            cv.create_polygon(cx - 20 * s, cy - 44 * s, cx - 12 * s, cy - 62 * s,
                              cx - 2 * s, cy - 46 * s,
                              fill=body, outline=ink, width=int(1.8 * s))
            cv.create_polygon(cx + 2 * s, cy - 46 * s, cx + 12 * s, cy - 62 * s,
                              cx + 20 * s, cy - 44 * s,
                              fill=body, outline=ink, width=int(1.8 * s))
            # 内耳（粉色小三角）
            cv.create_polygon(cx - 16 * s, cy - 45 * s, cx - 12 * s, cy - 56 * s,
                              cx - 7 * s, cy - 46 * s, fill=inner, outline="")
            cv.create_polygon(cx + 7 * s, cy - 46 * s, cx + 12 * s, cy - 56 * s,
                              cx + 16 * s, cy - 45 * s, fill=inner, outline="")
            # 眼睛（眯眼弯线，可爱）
            cv.create_line(cx - 12 * s, cy - 32 * s, cx - 4 * s, cy - 29 * s,
                           smooth=True, width=int(2.2 * s), fill=ink, capstyle="round")
            cv.create_line(cx + 4 * s, cy - 29 * s, cx + 12 * s, cy - 32 * s,
                           smooth=True, width=int(2.2 * s), fill=ink, capstyle="round")
            # 鼻子（小三角）+ 嘴（W 形）
            cv.create_line(cx, cy - 26 * s, cx, cy - 23 * s,
                           width=int(1.6 * s), fill=ink)
            cv.create_line(cx, cy - 23 * s, cx - 4 * s, cy - 19 * s,
                           width=int(1.4 * s), fill=ink)
            cv.create_line(cx, cy - 23 * s, cx + 4 * s, cy - 19 * s,
                           width=int(1.4 * s), fill=ink)
            # 腮红（淡粉椭圆）
            cv.create_oval(cx - 17 * s, cy - 27 * s, cx - 10 * s, cy - 21 * s,
                           fill=blush, outline="")
            cv.create_oval(cx + 10 * s, cy - 27 * s, cx + 17 * s, cy - 21 * s,
                           fill=blush, outline="")
            # 胡须（左右各两根细线）
            for dx in (-1, 1):
                cv.create_line(cx + dx * 18 * s, cy - 26 * s,
                               cx + dx * 30 * s, cy - 24 * s,
                               width=int(1.1 * s), fill="#8d8579")
                cv.create_line(cx + dx * 18 * s, cy - 22 * s,
                               cx + dx * 30 * s, cy - 18 * s,
                               width=int(1.1 * s), fill="#8d8579")
            # 身上淡墨斑纹（两点）
            cv.create_oval(cx - 14 * s, cy - 16 * s, cx - 8 * s, cy - 10 * s,
                           fill=body_dark, outline="")
            cv.create_oval(cx + 8 * s, cy - 16 * s, cx + 14 * s, cy - 10 * s,
                           fill=body_dark, outline="")
        except Exception:
            pass

    def _draw_bamboo(self, cv, x, y, scale, color, compact=False):
        """用粗线条画一组写意竹叶。compact=True 用于横幅（更短更密）。"""
        try:
            s = scale
            if compact:
                # 横幅专用：短竿 + 三片叶
                cv.create_line(x, y + 42 * s, x + 1, y + 10 * s,
                               fill=color, width=int(2.6 * s))
                for dx, dy, r in ((12, 8, 20), (24, 4, 22), (10, -2, 16)):
                    cv.create_line(x + dx * s, y + dy * s,
                                   x + (dx + r * 0.9) * s, y + (dy - 5) * s,
                                   fill=color, width=int(2 * s))
                return
            # 主竿
            cv.create_line(x, y + 120 * s, x + 2, y + 40 * s,
                           fill=color, width=int(3 * s))
            # 叶片（弧线，两三笔）
            for dx, dy, r in ((16, 10, 26), (30, 4, 30), (14, -6, 22), (32, 18, 24)):
                cv.create_line(x + dx * s, y + dy * s,
                               x + (dx + r * 0.9) * s, y + (dy - 8) * s,
                               fill=color, width=int(2.2 * s))
            # 淡色叶片
            for dx, dy, r in ((22, 22, 22), (38, 30, 20)):
                cv.create_line(x + dx * s, y + dy * s,
                               x + (dx + r * 0.9) * s, y + (dy - 6) * s,
                               fill="#8fa88b", width=int(2 * s))
        except Exception:
            pass

    # ---------------- UI ----------------
    def build_ui(self):
        pad = {"padx": 6, "pady": 4}
        font = ("Microsoft YaHei UI", 10)

        # 顶部：水墨横幅（远山 + 竹叶 + 印章）
        self._build_banner()

        # 顶部：目录 / 前缀 / 模型
        top = ttk.Frame(self.root)
        top.pack(fill="x", padx=8, pady=(6, 0))

        top.columnconfigure(1, weight=1)

        ttk.Label(top, text="视频目录：", font=font).grid(row=0, column=0, sticky="e", **pad)
        self.dir_var = tk.StringVar(value=self.cfg.get("dir", ""))
        ttk.Entry(top, textvariable=self.dir_var, font=font).grid(
            row=0, column=1, sticky="ew", **pad)
        ttk.Button(top, text="浏览...", command=self.browse_dir).grid(
            row=0, column=2, **pad)

        # 右上角 zcyx 图标：z=支付宝收款码，x=微信收款码（可点击）
        zcyx = tk.Frame(top, bg=self.CARD, cursor="arrow")
        zcyx.grid(row=0, column=3, sticky="e", padx=(10, 4))
        lbl_z = tk.Label(zcyx, text="z", font=("Arial", 16, "bold"),
                         fg=self.PRIMARY, bg=self.CARD, cursor="hand2")
        lbl_z.pack(side="left")
        lbl_z.bind("<Button-1>", lambda e: self._show_qr("支付宝收款码", ZFB_QR))
        tk.Label(zcyx, text="cy", font=("Arial", 12),
                 fg=self.TEXT_SUB, bg=self.CARD).pack(side="left", pady=(3, 0))
        lbl_x = tk.Label(zcyx, text="x", font=("Arial", 16, "bold"),
                         fg=self.BAMBOO, bg=self.CARD, cursor="hand2")
        lbl_x.pack(side="left")
        lbl_x.bind("<Button-1>", lambda e: self._show_qr("微信收款码", WX_QR))

        ttk.Label(top, text="名称前缀：", font=font).grid(row=1, column=0, sticky="e", **pad)
        self.prefix_var = tk.StringVar(value=self.cfg.get("prefix", ""))
        ttk.Entry(top, textvariable=self.prefix_var, font=font).grid(
            row=1, column=1, sticky="ew", **pad)
        self.btn_scan = ttk.Button(top, text="扫描", command=self.on_scan,
                                   style="Primary.TButton")
        self.btn_scan.grid(row=1, column=2, **pad)
        self.btn_add = ttk.Button(top, text="添加文件...", command=self.on_add_files)
        self.btn_add.grid(row=1, column=3, **pad)

        ttk.Label(top, text="模型目录：", font=font).grid(row=2, column=0, sticky="e", **pad)
        self.model_var = tk.StringVar(value=self.cfg.get("model") or DEFAULT_MODEL_DIR)
        ttk.Entry(top, textvariable=self.model_var, font=font).grid(
            row=2, column=1, sticky="ew", **pad)
        ttk.Button(top, text="浏览...", command=self.browse_model).grid(
            row=2, column=2, **pad)

        ttk.Label(top, text="转换设备：", font=font).grid(row=3, column=0, sticky="e", **pad)
        saved_dev = self.cfg.get("device")
        self.device_var = tk.StringVar(
            value=saved_dev if saved_dev in self.device_options else self.device_options[0])
        self.device_cb = ttk.Combobox(top, textvariable=self.device_var,
                                      values=self.device_options, state="readonly",
                                      width=14, font=font)
        self.device_cb.grid(row=3, column=1, sticky="w", **pad)
        self.device_cb.bind("<<ComboboxSelected>>", lambda e: self._on_device_change())
        ttk.Label(top, text=self.gpu_text, font=("Microsoft YaHei UI", 9),
                  foreground=self.TEXT_SUB).grid(row=3, column=2, columnspan=2,
                                                 sticky="w", **pad)

        # 输出格式 / 语言（记忆上次选择）
        ttk.Label(top, text="输出格式：", font=font).grid(row=4, column=0, sticky="e", **pad)
        fmt_frame = ttk.Frame(top)
        fmt_frame.grid(row=4, column=1, sticky="w", **pad)
        self.fmt_var = tk.StringVar(value=self.cfg.get("fmt", "txt"))
        self.fmt_cb = ttk.Combobox(fmt_frame, textvariable=self.fmt_var,
                                   values=["txt", "srt"], state="readonly",
                                   width=6, font=font)
        self.fmt_cb.pack(side="left")
        self.fmt_cb.bind("<<ComboboxSelected>>", lambda e: self._on_fmt_change())
        ttk.Label(fmt_frame, text="  语言：", font=font).pack(side="left", padx=(10, 0))
        self.lang_var = tk.StringVar(value=self.cfg.get("lang", "中文"))
        self.lang_cb = ttk.Combobox(fmt_frame, textvariable=self.lang_var,
                                    values=["自动检测", "中文", "英文"],
                                    state="readonly", width=10, font=font)
        self.lang_cb.pack(side="left")
        self.lang_cb.bind("<<ComboboxSelected>>", lambda e: self._save_cfg())

        # 中部：文件列表
        mid = ttk.Frame(self.root)
        mid.pack(fill="both", expand=True, padx=8, pady=(4, 4))

        tree_bar = ttk.Frame(mid)
        tree_bar.pack(fill="x", pady=(0, 2))
        self.btn_toggle_all = ttk.Button(tree_bar, text="全选", width=8,
                                         command=self.on_toggle_all)
        self.btn_toggle_all.pack(side="left")
        self.btn_out_all = ttk.Button(tree_bar, text="输出到…", width=8,
                                      command=self.on_set_all_outdir)
        self.btn_out_all.pack(side="left", padx=(6, 0))
        self.btn_out_reset = ttk.Button(tree_bar, text="恢复源目录", width=10,
                                        command=self.on_reset_all_outdir)
        self.btn_out_reset.pack(side="left", padx=(6, 0))
        ttk.Label(tree_bar,
                  text="提示：点击“选择”列勾选/取消；双击“输出目录”列选目录，右键可恢复为源目录",
                  font=("Microsoft YaHei UI", 9)).pack(side="left", padx=8)

        tree_frame = ttk.Frame(mid)
        tree_frame.pack(fill="both", expand=True)

        self.tree = ttk.Treeview(tree_frame,
                                 columns=("check", "name", "dur", "est", "status", "outdir"),
                                 show="headings", height=self._tree_rows,
                                 selectmode="extended")
        self.tree.heading("check", text="选择")
        self.tree.heading("name", text="文件名")
        self.tree.heading("dur", text="时长")
        self.tree.heading("est", text="预计耗时")
        self.tree.heading("status", text="状态")
        self.tree.heading("outdir", text="输出目录")
        self.tree.column("check", width=62, minwidth=52, stretch=False, anchor="center")
        self.tree.column("name", width=330, minwidth=180, stretch=True)
        self.tree.column("dur", width=90, minwidth=70, stretch=False, anchor="center")
        self.tree.column("est", width=90, minwidth=70, stretch=False, anchor="center")
        self.tree.column("status", width=150, minwidth=100, stretch=False, anchor="center")
        self.tree.column("outdir", width=180, minwidth=100, stretch=False, anchor="w")
        # 斑马纹（宣纸层次）
        self.tree.tag_configure("odd", background="#f5efe1")
        self.tree.tag_configure("even", background=self.CARD)
        # 勾选符号放大（默认字号下 ☑/☐ 太小不好看）
        self.tree.tag_configure("checked", font=("Microsoft YaHei UI", 14, "bold"))
        self.tree.tag_configure("unchecked", font=("Microsoft YaHei UI", 14))
        vsb = ttk.Scrollbar(tree_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")

        self.tree.bind("<Button-1>", self.on_tree_click)
        self.tree.bind("<Double-Button-1>", self.on_tree_double_click)
        self.tree.bind("<Button-3>", self.on_tree_right_click)

        # 状态栏：总体 + 当前文件
        status = ttk.Frame(self.root)
        status.pack(fill="x", padx=8, pady=(4, 0))

        ttk.Label(status, text="总体进度：", font=font).grid(
            row=0, column=0, sticky="w")
        self.pbar_overall = ttk.Progressbar(status, maximum=1, value=0)
        self.pbar_overall.grid(row=0, column=1, sticky="ew", padx=6)
        self.lbl_overall = ttk.Label(status, text="第 0/0 个", font=font)
        self.lbl_overall.grid(row=0, column=2, sticky="e")

        ttk.Label(status, text="当前文件：", font=font).grid(
            row=1, column=0, sticky="w", pady=(2, 0))
        self.pbar_seg = ttk.Progressbar(status, maximum=1, value=0)
        self.pbar_seg.grid(row=1, column=1, sticky="ew", padx=6, pady=(2, 0))
        self.lbl_seg = ttk.Label(status, text="段 -/-", font=font)
        self.lbl_seg.grid(row=1, column=2, sticky="e", pady=(2, 0))

        ttk.Label(status, text="预计总耗时：", font=font).grid(
            row=2, column=0, sticky="w", pady=(2, 0))
        self.lbl_est_total = ttk.Label(status, text="--:--:--", font=font)
        self.lbl_est_total.grid(row=2, column=1, columnspan=2, sticky="w",
                                padx=6, pady=(2, 0))

        status.columnconfigure(1, weight=1)

        # 底部：控制按钮 + 日志
        bottom = ttk.Frame(self.root)
        bottom.pack(fill="both", expand=True, padx=8, pady=6)

        btns = ttk.Frame(bottom)
        btns.pack(fill="x", pady=(0, 4))
        self.btn_delete = ttk.Button(btns, text="删除勾选", command=self.on_delete_selected,
                                     width=10)
        self.btn_delete.pack(side="left")
        self.btn_start = ttk.Button(btns, text="开始", command=self.on_start,
                                    style="Primary.TButton", width=10)
        self.btn_start.pack(side="left", padx=6)
        self.btn_stop = ttk.Button(btns, text="停止", command=self.on_stop,
                                   state="disabled", style="Danger.TButton", width=10)
        self.btn_stop.pack(side="left", padx=6)
        self.btn_clean = ttk.Button(btns, text="清理进程", command=self.on_clean_processes,
                                    style="Danger.TButton", width=10)
        self.btn_clean.pack(side="left", padx=6)
        self.btn_retry = ttk.Button(btns, text="重试失败", command=self.on_retry_failed,
                                    width=10)
        self.btn_retry.pack(side="left", padx=6)
        ttk.Button(btns, text="清空日志", command=self.clear_log).pack(side="right")

        self.log = scrolledtext.ScrolledText(
            bottom, font=("Microsoft YaHei UI", 9), height=self._log_rows, wrap="word",
            state="disabled", background="#2f2a24", foreground="#e8e2d5",
            insertbackground="#e8e2d5", relief="flat", bd=0,
            highlightthickness=1, highlightbackground=self.CARD_BORDER,
            highlightcolor=self.CARD_BORDER)
        self.log.pack(fill="both", expand=True)

    # ---------------- 配置记忆 ----------------
    def _load_cfg(self):
        """读取上次配置（settings.json，位于程序目录）。"""
        try:
            p = APP_DIR / "settings.json"
            if p.exists():
                return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            pass
        return {}

    def _save_cfg(self):
        """保存当前界面配置，下次启动自动恢复。"""
        try:
            cfg = {
                "dir": self.dir_var.get().strip(),
                "prefix": self.prefix_var.get().strip(),
                "model": self.model_var.get().strip(),
                "device": self.device_var.get(),
                "fmt": self.fmt_var.get() if hasattr(self, "fmt_var") else "txt",
                "lang": self.lang_var.get() if hasattr(self, "lang_var") else "中文",
            }
            (APP_DIR / "settings.json").write_text(
                json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    # ---------------- 扫描 ----------------
    def browse_dir(self):
        d = filedialog.askdirectory(title="选择视频目录")
        if d:
            self.dir_var.set(d)
            self._save_cfg()

    def browse_model(self):
        d = filedialog.askdirectory(title="选择 faster-whisper 模型目录",
                                    initialdir=os_path_dirname(self.model_var.get()))
        if d:
            self.model_var.set(d)
            self._save_cfg()

    def _detect_gpu(self):
        # CPU 版打包（frozen 且无 cuBLAS 库）→ 直接禁用 GPU，防止选了 GPU 后转写崩溃
        if getattr(sys, "frozen", False) and not list(BUNDLED_NVIDIA_DIR.rglob("cublas64_*.dll")):
            self.gpu_count = 0
            self.gpu_name = ""
            self.gpu_cc = ""
            self.driver_ver = ""
            self.gpu_text = "未检测到 GPU（本版本为 CPU 版），使用 CPU"
            self.device_options = ["CPU"]
            return
        self.gpu_cc = ""
        self.driver_ver = ""
        try:
            import ctranslate2
            self.gpu_count = int(ctranslate2.get_cuda_device_count() or 0)
        except Exception:
            self.gpu_count = 0
        self.gpu_name = ""
        if self.gpu_count > 0:
            try:
                out = subprocess.run(
                    ["nvidia-smi", "--query-gpu=name,driver_version,compute_cap",
                     "--format=csv,noheader"],
                    capture_output=True, text=True, timeout=10,
                    creationflags=NO_WINDOW)
                lines = [ln.strip() for ln in out.stdout.strip().splitlines() if ln.strip()]
                if lines:
                    parts = [p.strip() for p in lines[0].split(",")]
                    self.gpu_name = parts[0] if len(parts) > 0 else ""
                    self.driver_ver = parts[1] if len(parts) > 1 else ""
                    self.gpu_cc = parts[2] if len(parts) > 2 else ""
            except Exception:
                self.gpu_name = ""
        if self.gpu_count > 0:
            extra = f"（驱动 {self.driver_ver}，算力 {self.gpu_cc}）" if self.driver_ver else ""
            self.gpu_text = (f"检测到 GPU：{self.gpu_name}{extra}" if self.gpu_name
                             else f"检测到 GPU（{self.gpu_count} 个）")
            self.device_options = ["GPU (CUDA)", "CPU"]
        else:
            self.gpu_text = "未检测到 GPU，使用 CPU"
            self.device_options = ["CPU"]

    def _txt_tmp_path(self, v):
        """临时结果文件路径（续跑用，统一 .txt.tmp，不随输出格式变化）。"""
        if v.get("out_dir"):
            return pathlib.Path(v["out_dir"]) / (v["path"].stem + ".txt.tmp")
        return v["path"].with_suffix(".txt.tmp")

    def _out_final_path(self, v):
        """根据当前输出格式（txt/srt）计算最终结果文件路径。"""
        ext = ".srt" if self.fmt_var.get() == "srt" else ".txt"
        if v.get("out_dir"):
            return pathlib.Path(v["out_dir"]) / (v["path"].stem + ext)
        return v["path"].with_suffix(ext)

    def _current_speed(self):
        """当前选择的设备对应的转写倍率（实时倍数）。"""
        return SPEED_GPU if self.device_var.get() == "GPU (CUDA)" else SPEED_CPU

    def _est_seconds(self, v):
        """单个视频预计转换秒数（时长 / 倍率），时长未知返回 None。"""
        if not v["dur"] or v["dur"] <= 0:
            return None
        return v["dur"] / self._current_speed()

    def _update_row(self, idx):
        v = self.videos[idx]
        if v["done"]:
            status = "已完成（自动跳过）"
        elif self._txt_tmp_path(v).exists():
            status = "未完成（可续跑）"
        elif v["failed"]:
            status = "失败，可重试"
        else:
            status = "待处理"
        outdir_text = v["out_dir"] if v["out_dir"] else "（源目录）"
        est = self._est_seconds(v)
        est_text = format_dur(est) if est is not None else "--:--:--"
        tag = "odd" if idx % 2 else "even"
        ck_tag = "checked" if v["checked"] else "unchecked"
        self.tree.item(str(idx), values=(
            "☑" if v["checked"] else "☐",
            v["path"].name,
            format_dur(v["dur"]),
            est_text,
            status,
            outdir_text,
        ), tags=(tag, ck_tag))

    def _update_est_total(self):
        """重算并显示勾选且未完成文件的预计总耗时。"""
        total = 0.0
        for v in self.videos:
            if not v["checked"] or v["done"]:
                continue
            est = self._est_seconds(v)
            if est is not None:
                total += est
        self.lbl_est_total.config(text=format_dur(total) if total > 0 else "--:--:--")

    def on_toggle_all(self):
        if self.running or not self.videos:
            return
        if all(v["checked"] for v in self.videos):
            for v in self.videos:
                v["checked"] = False
            self._refresh_tree()
            self.tree.selection_remove(*self.tree.get_children())
        else:
            for v in self.videos:
                v["checked"] = True
            self._refresh_tree()
            self.tree.selection_set(*self.tree.get_children())
        self._update_est_total()

    def _on_device_change(self):
        """设备切换：重算每行预计耗时和总耗时。"""
        self._save_cfg()
        for i in range(len(self.videos)):
            self._update_row(i)
        self._update_est_total()

    def _on_fmt_change(self):
        """输出格式切换：按新格式重算完成状态（txt↔srt 互不影响断点）。"""
        self._save_cfg()
        for i in range(len(self.videos)):
            v = self.videos[i]
            v["done"] = self._out_final_path(v).exists()
            self._update_row(i)
        self._update_est_total()

    # ---------------- 统一输出目录 ----------------
    def on_set_all_outdir(self):
        """把列表里所有文件统一输出到同一个目录。"""
        if self.running or not self.videos:
            return
        d = filedialog.askdirectory(title="选择统一输出目录（应用于全部文件）")
        if not d:
            return
        for v in self.videos:
            v["out_dir"] = d
        self._refresh_tree()
        self.append_log(f"已将全部文件的输出目录设为：{d}")

    def on_reset_all_outdir(self):
        """全部文件恢复为输出到源文件目录。"""
        if self.running or not self.videos:
            return
        for v in self.videos:
            v["out_dir"] = None
        self._refresh_tree()
        self.append_log("已恢复：全部文件输出到各自源目录")

    def _sync_toggle_all(self):
        if not self.videos:
            self.btn_toggle_all.config(text="全选")
        elif all(v["checked"] for v in self.videos):
            self.btn_toggle_all.config(text="全不选")
        else:
            self.btn_toggle_all.config(text="全选")

    def on_tree_click(self, event):
        if self.running:
            return
        if self.tree.identify_region(event.x, event.y) != "cell":
            return
        if self.tree.identify_column(event.x) != "#1":
            return
        iid = self.tree.identify_row(event.y)
        if not iid:
            return
        idx = int(iid)
        self.videos[idx]["checked"] = not self.videos[idx]["checked"]
        self._update_row(idx)
        self._sync_toggle_all()
        self._update_est_total()

    def on_tree_double_click(self, event):
        if self.running:
            return
        if self.tree.identify_region(event.x, event.y) != "cell":
            return
        if self.tree.identify_column(event.x) != "#6":
            return
        iid = self.tree.identify_row(event.y)
        if not iid:
            return
        idx = int(iid)
        v = self.videos[idx]
        d = filedialog.askdirectory(
            title=f"选择输出目录：{v['path'].name}",
            initialdir=v["out_dir"] or str(v["path"].parent))
        if d:
            v["out_dir"] = d
            self._update_row(idx)

    def on_tree_right_click(self, event):
        if self.running:
            return
        if self.tree.identify_region(event.x, event.y) != "cell":
            return
        iid = self.tree.identify_row(event.y)
        if not iid:
            return
        idx = int(iid)
        v = self.videos[idx]
        menu = tk.Menu(self.root, tearoff=0)
        final = self._out_final_path(v)
        if final.exists():
            menu.add_command(label="打开结果文件", command=lambda: self._open_path(final))
        menu.add_command(label="打开所在文件夹",
                         command=lambda: self._open_path(v["path"].parent))
        if v.get("out_dir"):
            menu.add_command(label="恢复为源目录", command=lambda i=idx: self._reset_out_dir(i))
        menu.add_command(label="重置（删除结果，重新转写）",
                         command=lambda i=idx: self._reset_result(i))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _open_path(self, p):
        """用系统默认程序打开文件/文件夹。"""
        try:
            os.startfile(str(p))  # type: ignore[attr-defined]
        except Exception as e:
            messagebox.showwarning("打开失败", f"无法打开：\n{p}\n\n{e}")

    def _reset_result(self, idx):
        """删除该文件的结果文件与断点记录，恢复为完整重新转写。"""
        v = self.videos[idx]
        for p in (self._out_final_path(v), self._txt_tmp_path(v)):
            try:
                if p.exists():
                    p.unlink()
            except Exception:
                pass
        key = hashlib.md5(str(v["path"].resolve()).encode("utf-8")).hexdigest()[:8]
        tmpdir = pathlib.Path(tempfile.gettempdir()) / f"_seg_{key}_{safe_seg_tag(v['path'].stem)}"
        shutil.rmtree(tmpdir, ignore_errors=True)
        v["done"] = False
        v["failed"] = False
        self._update_row(idx)
        self._update_est_total()
        self.append_log(f"已重置：{v['path'].name}（下次将完整重新转写）")

    def _reset_out_dir(self, idx):
        self.videos[idx]["out_dir"] = None
        self._update_row(idx)

    def _probe_duration(self, path):
        """后台读取音视频时长（秒），失败重试 2 次（间隔 1 秒），仍失败返回 0.0。"""
        for attempt in range(3):
            try:
                out = subprocess.run(
                    [find_ffmpeg("ffprobe"), "-v", "error", "-show_entries", "format=duration",
                     "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
                    capture_output=True, text=True, timeout=20,
                    creationflags=NO_WINDOW)
                text = out.stdout.strip()
                if text:
                    return float(text)
            except Exception:
                pass
            if attempt < 2:
                time.sleep(1)
        return 0.0

    def _load_durations_async(self):
        """后台线程逐个读取时长，不回卡 UI 线程。"""
        if self.running or self._dur_loader is not None or not self.videos:
            return
        self._dur_loader = threading.Thread(target=self._load_durations_worker,
                                            daemon=True)
        self._dur_loader.start()

    def _load_durations_worker(self):
        items = list(self.videos)
        self.put(("dur_start",))
        try:
            for i, v in enumerate(items):
                dur = self._probe_duration(v["path"])
                self.put(("dur", i, dur))
        finally:
            self._dur_loader = None
            self.put(("dur_done",))

    # ---------------- "读取中"浮层 ----------------
    def _show_loading(self):
        """显示类似 PS 加载的读取中浮层（无边框、居中、不可交互穿透）。"""
        self._loading_after = None
        if self.loading is not None:
            return
        top = tk.Toplevel(self.root)
        top.withdraw()
        top.overrideredirect(True)  # 无系统边框
        top.attributes("-topmost", True)
        frame = tk.Frame(top, bg="#2f2a24", bd=1, relief="solid",
                         highlightbackground=self.PRIMARY, highlightthickness=1)
        frame.pack(padx=2, pady=2)
        lbl = tk.Label(frame, text="⏳ 正在读取文件信息…", font=("Microsoft YaHei UI", 13),
                       fg="#f0ead9", bg="#2f2a24", padx=28, pady=16)
        lbl.pack()
        top.update_idletasks()
        # 居中于主窗口
        w, h = top.winfo_reqwidth(), top.winfo_reqheight()
        x = self.root.winfo_rootx() + (self.root.winfo_width() - w) // 2
        y = self.root.winfo_rooty() + (self.root.winfo_height() - h) // 2
        top.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        top.deiconify()
        self.loading = top

    def _hide_loading(self):
        # 先取消尚未触发的延迟显示定时器（否则读取完成后浮层才弹出，永远挂着）
        if self._loading_after is not None:
            try:
                self.root.after_cancel(self._loading_after)
            except Exception:
                pass
            self._loading_after = None
        if self.loading is not None:
            try:
                self.loading.destroy()
            except Exception:
                pass
            self.loading = None

    # ---------------- 收款码弹窗 ----------------
    def _show_qr(self, title, img_path):
        """显示收款码图片弹窗；图片不存在则提示存放位置。统一缩放到 320x320 居中裁剪。"""
        img_path = pathlib.Path(img_path)
        if not img_path.exists():
            messagebox.showinfo(
                "未找到收款码图片",
                f"请将收款码图片放到：\n{img_path}\n\n"
                f"文件名必须是：{img_path.name}")
            return
        try:
            from PIL import Image, ImageTk
            img = Image.open(str(img_path))
            img = img.convert("RGB")
            # 居中裁剪为正方形（保证二维码完整且居中）
            w, h = img.size
            s = min(w, h)
            left, top = (w - s) // 2, (h - s) // 2
            img = img.crop((left, top, left + s, top + s))
            # 统一缩放到 320x320（LANCZOS 高质量，不影响扫码）
            img = img.resize((320, 320), Image.LANCZOS)
            photo = ImageTk.PhotoImage(img)
        except Exception as e:
            messagebox.showwarning("图片加载失败", f"无法加载图片：\n{img_path}\n\n{e}")
            return
        win = tk.Toplevel(self.root)
        win.title(title)
        win.resizable(False, False)
        # 圆角卡片式布局
        card = tk.Frame(win, bg="#ffffff", padx=16, pady=16)
        card.pack()
        tk.Label(card, text=title, font=("Microsoft YaHei UI", 13, "bold"),
                 fg="#333333", bg="#ffffff").pack(pady=(0, 12))
        tk.Label(card, image=photo, bg="#ffffff").pack()
        tk.Label(card, text="长按识别二维码，感谢支持 🙏",
                 font=("Microsoft YaHei UI", 9), fg="#999999",
                 bg="#ffffff").pack(pady=(12, 0))
        win.photo = photo  # 防止被垃圾回收
        win.transient(self.root)
        win.grab_set()  # 模态：关掉才能继续操作主窗口

    def on_scan(self):
        if self.running:
            return
        d = self.dir_var.get().strip()
        if not d:
            messagebox.showinfo("提示", "请先选择视频目录")
            return
        d = pathlib.Path(d)
        if not d.is_dir():
            messagebox.showwarning("提示", f"目录不存在：\n{d}")
            return
        prefix = self.prefix_var.get().strip()

        self.videos = []
        for p in sorted(d.iterdir()):
            if p.suffix.lower() not in VIDEO_EXTS:
                continue
            if prefix and not p.name.startswith(prefix):
                continue
            v = {
                "path": p,
                "dur": 0.0,
                "checked": True,
                "out_dir": None,
                "failed": False,
                "row": 0,
            }
            v["done"] = self._out_final_path(v).exists()
            self.videos.append(v)

        self._refresh_tree()
        self._load_durations_async()
        self._save_cfg()  # 记住目录/前缀

        done = sum(1 for v in self.videos if v["done"])
        self.append_log(f"扫描完成：匹配 {len(self.videos)} 个，"
                        f"其中已完成 {done} 个，待转录 {len(self.videos) - done} 个")

    def _refresh_tree(self):
        self.tree.delete(*self.tree.get_children())
        for i in range(len(self.videos)):
            self.videos[i]["row"] = i
            self.tree.insert("", "end", iid=str(i))
            self._update_row(i)
        self._sync_toggle_all()
        self._update_est_total()

    def on_add_files(self):
        if self.running:
            return
        exts = " ".join(f"*{e}" for e in sorted(VIDEO_EXTS))
        files = filedialog.askopenfilenames(
            title="添加视频/音频文件",
            filetypes=[("视频/音频文件", exts), ("所有文件", "*.*")])
        if not files:
            return
        existing = {str(v["path"].resolve()) for v in self.videos}
        added = skipped = 0
        for f in files:
            p = pathlib.Path(f)
            key = str(p.resolve())
            if key in existing:
                skipped += 1
                continue
            existing.add(key)
            v = {
                "path": p,
                "dur": 0.0,
                "checked": True,
                "out_dir": None,
                "failed": False,
                "row": 0,
            }
            v["done"] = self._out_final_path(v).exists()
            self.videos.append(v)
            added += 1
        if added:
            self._refresh_tree()
            self._load_durations_async()
        msg = f"手动添加 {added} 个文件"
        if skipped:
            msg += f"，跳过重复 {skipped} 个"
        self.append_log(msg)

    def on_delete_selected(self):
        """删除所有勾选（☑）的文件——不依赖鼠标高亮选择。"""
        if self.running:
            return
        doomed = [v for v in self.videos if v["checked"]]
        if not doomed:
            messagebox.showinfo("提示", "请先勾选要删除的文件（点击文件名左侧“选择”列打勾）")
            return
        self.videos = [v for v in self.videos if not v["checked"]]
        self._refresh_tree()
        self._update_est_total()
        self.append_log(f"已删除 {len(doomed)} 个勾选文件")

    def on_retry_failed(self):
        """把上次失败的文件的勾选状态恢复为选中，方便一键重跑。"""
        if self.running:
            return
        failed = [v for v in self.videos if v["failed"]]
        if not failed:
            messagebox.showinfo("提示", "当前没有失败的文件")
            return
        for v in failed:
            v["checked"] = True
        self._refresh_tree()
        self.tree.selection_set(*(str(v["row"]) for v in failed))
        self.append_log(f"已重新勾选 {len(failed)} 个失败文件，点击「开始」即可重试")

    # ---------------- 开始 / 停止 ----------------
    def on_start(self):
        if self.running:
            return
        if not self.videos:
            self.append_log("请先点击“扫描”获取文件列表。")
            return

        checked = [v for v in self.videos if v["checked"]]
        if not checked:
            messagebox.showinfo("提示", "没有勾选的文件，请先勾选要转写的文件")
            return

        pending = []
        for v in checked:
            if self._out_final_path(v).exists():
                v["done"] = True
                self.set_status(v["row"], "已完成（自动跳过）")
            else:
                v["failed"] = False
                pending.append(v)
        if not pending:
            self.append_log("没有待转录的文件（勾选的文件均已有 .txt，将自动跳过）。")
            return

        self.running = True
        self.stop_event.clear()
        self.btn_start.config(state="disabled")
        self.btn_stop.config(state="normal")
        self.btn_scan.config(state="disabled")
        self.btn_add.config(state="disabled")
        self.btn_delete.config(state="disabled")

        self.worker = threading.Thread(target=self._work, args=(pending,),
                                       daemon=True)
        self.worker.start()

    def on_stop(self):
        self.stop_event.set()
        self.append_log("已发送停止请求：当前段结束后停止，并清理临时文件…")

    def on_close(self):
        if self.running:
            if not messagebox.askyesno("退出", "任务正在运行，确定要退出吗？"):
                return
            self.stop_event.set()
        self._save_cfg()  # 记住当前配置
        self.root.destroy()

    def _pid_alive(self, pid):
        """检查进程是否存活。"""
        try:
            r = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=15, creationflags=NO_WINDOW)
            return str(pid) in r.stdout
        except Exception:
            return False

    def on_clean_processes(self):
        """强制清理后台残留进程（仅 ffmpeg/ffprobe），然后重启本软件。
        注意：绝不杀 pythonw（GUI 是 shim+real 双进程结构，误杀会导致自己
        提前退出、重启代码来不及执行）；先启动新实例并确认存活，再退出旧的。"""
        if self.running:
            if not messagebox.askyesno(
                    "清理进程", "任务正在运行，清理会终止当前转写并重启软件，确定吗？"):
                return
        elif not messagebox.askyesno(
                "清理进程", "将结束后台残留的 ffmpeg/ffprobe 进程，"
                            "然后自动重启本软件。确定吗？"):
            return
        self.append_log("正在清理后台进程并重启…")
        self.root.update_idletasks()
        # 1. 杀 ffmpeg/ffprobe 残留（转录切段进程）——只杀这两个，绝不碰 pythonw
        for exe in ("ffmpeg.exe", "ffprobe.exe"):
            try:
                subprocess.run(["taskkill", "/F", "/IM", exe],
                               capture_output=True, creationflags=NO_WINDOW)
            except Exception:
                pass
        # 2. 启动新的 GUI（打包版：重启自身 exe；开发版：venv pythonw + main.py）
        new_pid = None
        try:
            if getattr(sys, "frozen", False):
                # 打包版：exe 目录即程序目录，重启自身（nvidia DLL 已由 exe 同级目录注入）
                p = subprocess.Popen([sys.executable], cwd=str(APP_DIR),
                                     creationflags=NO_WINDOW)
            else:
                pythonw = str(APP_DIR / "venv" / "Scripts" / "pythonw.exe")
                nv = APP_DIR / "venv" / "Lib" / "site-packages" / "nvidia"
                ff = r"C:\Users\huany\AppData\Local\Microsoft\WinGet\Packages\Gyan.FFmpeg_Microsoft.Winget.Source_8wekyb3d8bbwe\ffmpeg-8.1.2-full_build\bin"
                env = os.environ.copy()
                env["PYTHONPATH"] = ""
                env["PATH"] = (f"{nv / 'cublas' / 'bin'};{nv / 'cuda_nvrtc' / 'bin'};"
                               f"{ff};{env.get('PATH', '')}")
                p = subprocess.Popen([pythonw, "main.py"], cwd=str(APP_DIR),
                                     env=env, creationflags=NO_WINDOW)
            new_pid = p.pid
        except Exception as e:
            messagebox.showerror(
                "重启失败",
                f"无法启动新实例：{e}\n\n请手动双击「启动转文字工具.bat」启动。")
            return
        # 3. 等待新实例存活确认（shim 起来通常 1-2 秒，最多等 8 秒）
        for _ in range(8):
            time.sleep(1)
            if self._pid_alive(new_pid):
                break
        if not self._pid_alive(new_pid):
            messagebox.showerror(
                "重启失败",
                "新实例未能成功启动。\n\n请手动双击「启动转文字工具.bat」启动。")
            return
        # 4. 新实例确认存活后，退出当前进程
        time.sleep(1)
        try:
            os._exit(0)
        except Exception:
            try:
                self.root.destroy()
            except Exception:
                pass

    # ---------------- 后台工作线程 ----------------
    def _work(self, pending):
        try:
            from faster_whisper import WhisperModel
        except ImportError:
            self.put(("log", "未安装 faster-whisper，请先执行：pip install faster-whisper"))
            self.put(("finish",))
            return

        # 打包版：把内置 nvidia DLL 目录加入搜索路径（GPU 版必需）
        # 注意：ctranslate2 通过 PATH 搜索 cublas DLL，add_dll_directory 无效，必须注入 PATH
        if BUNDLED_NVIDIA_DIR.exists():
            try:
                bins = [str(d / "bin") for d in BUNDLED_NVIDIA_DIR.iterdir()
                        if (d / "bin").exists()]
                if bins:
                    os.environ["PATH"] = ";".join(bins) + ";" + os.environ.get("PATH", "")
            except Exception:
                pass

        model_dir = self.model_var.get().strip() or DEFAULT_MODEL_DIR
        if not pathlib.Path(model_dir).exists():
            self.put(("log", f"模型目录不存在：{model_dir}"))
            self.put(("log", "请把模型文件夹放到程序目录的 models\\faster-whisper-small，"
                             "或在“模型目录”栏选择正确位置。"))
            self.put(("finish",))
            return

        # 语言选择 → faster-whisper 参数（自动检测传 None 由模型判断）
        lang = self.lang_var.get()
        language = None if lang == "自动检测" else {"中文": "zh", "英文": "en"}.get(lang, "zh")

        # 设备与计算精度：Pascal（10 系，算力 6.x）的 FP16 是 1/64 阉割吞吐，
        # 用 float16 反而比 int8 慢 → 按架构自动选精度
        device, compute_type = "cpu", "int8"
        if self.device_var.get() == "GPU (CUDA)":
            device = "cuda"
            compute_type = ("int8" if str(getattr(self, "gpu_cc", "")).startswith("6")
                            else "float16")
        try:
            self.put(("log", f"加载模型：{model_dir}（设备 {device}，compute_type {compute_type}）..."))
            t0 = time.time()
            model = WhisperModel(model_dir, device=device, compute_type=compute_type)
            self.put(("log", f"模型加载完成（{time.time() - t0:.0f}s），"
                             f"实际设备 {device} / compute_type {compute_type}"))
        except Exception as e:
            if device == "cuda":
                # GPU 不可用（驱动太旧 / CUDA 库缺失 / 显存不足）→ 自动降级 CPU，任务照常继续
                self.put(("log", f"GPU 加载失败：{e}"))
                self.put(("log", "正在自动降级为 CPU 转写（速度较慢，但保证能完成）…"))
                self.put(("device_fallback",))
                try:
                    model = WhisperModel(model_dir, device="cpu", compute_type="int8")
                    self.put(("log", "CPU 模型加载成功，开始转写"))
                except Exception as e2:
                    self.put(("log", f"CPU 模型加载也失败：{e2}"))
                    self.put(("finish",))
                    return
            else:
                self.put(("log", f"模型加载失败：{e}"))
                self.put(("finish",))
                return

        ok = fail = 0
        total = len(pending)
        processed = 0
        for i, v in enumerate(pending, 1):
            if self.stop_event.is_set():
                processed = i - 1
                break
            processed = i
            self.put(("overall", i - 1, total))
            self.put(("status", v["row"], "转写中"))
            try:
                self._transcribe_one(v, model, i, total, language)
                ok += 1
                v["done"] = True
                v["failed"] = False
                self.put(("status", v["row"], "已完成"))
            except _StoppedError:
                self.put(("status", v["row"], "已停止（可续跑）"))
                self.put(("log", f"已停止处理：{v['path'].name}"
                                 f"（已转部分已保存，下次可续跑）"))
                break
            except Exception as e:
                fail += 1
                v["failed"] = True
                self.put(("log", f"失败：{v['path'].name}  ->  {e}"))
                self.put(("status", v["row"], "失败"))
            finally:
                self.put(("seg_reset",))

        self.put(("overall", processed, total))
        self.put(("finish", True, ok, fail))

    @staticmethod
    def _fmt_srt_ts(sec):
        """秒 → SRT 时间戳 HH:MM:SS,mmm。"""
        sec = max(0.0, float(sec))
        ms = int(round((sec - int(sec)) * 1000))
        if ms >= 1000:
            ms = 0
            sec += 1
        h, rem = divmod(int(sec), 3600)
        m, s = divmod(rem, 60)
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

    def _transcribe_one(self, v, model, idx, total, language):
        video = v["path"]
        # 段目录用文件路径哈希命名：列表顺序变化也不影响断点续跑定位
        key = hashlib.md5(str(video.resolve()).encode("utf-8")).hexdigest()[:8]
        tmpdir = pathlib.Path(tempfile.gettempdir()) / f"_seg_{key}_{safe_seg_tag(video.stem)}"
        txt_tmp = self._txt_tmp_path(v)
        txt_final = self._out_final_path(v)
        if v.get("out_dir"):
            pathlib.Path(v["out_dir"]).mkdir(parents=True, exist_ok=True)
        is_srt = self.fmt_var.get() == "srt"
        # 纯音频（mp3/wav/m4a 等）：ffmpeg 直接 copy 音频流切段，免解码重编码
        is_audio_src = video.suffix.lower() in AUDIO_EXTS
        seg_suffix = video.suffix.lower() if is_audio_src else ".wav"
        t_video = time.time()
        try:
            # 1. 分段抽音频（段目录尚有段文件 = 上次中断的续跑，跳过 ffmpeg）
            def _list_segs():
                try:
                    return sorted(tmpdir.glob(f"seg_*{seg_suffix}"))
                except OSError:
                    return []

            # 空壳段目录（上次切段失败留下的）：若直接当"续跑"，就会永远跳过
            # ffmpeg、直接扫空目录 → 每次重试都失败。故一律清掉重新切段。
            segs = _list_segs()
            if tmpdir.exists() and not segs and not txt_tmp.exists():
                self.put(("log", "发现上次切段失败留下的空段目录，已清理并重新切段…"))
                shutil.rmtree(tmpdir, ignore_errors=True)

            if tmpdir.exists():
                self.put(("log", f"检测到未完成的转写记录，将从断点续跑：{video.name}"))
            else:
                tmpdir.mkdir()
                cmd = [find_ffmpeg("ffmpeg"), "-y", "-v", "error", "-i", str(video)]
                if is_audio_src:
                    cmd += ["-c:a", "copy"]  # 音频流直接拷贝
                else:
                    cmd += ["-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le"]
                cmd += ["-f", "segment", "-segment_time", str(SEG_SEC),
                        "-reset_timestamps", "1", str(tmpdir / f"seg_%03d{seg_suffix}")]
                try:
                    subprocess.run(cmd, check=True, timeout=900,
                                   capture_output=True, creationflags=NO_WINDOW)
                except subprocess.CalledProcessError as e:
                    err = e.stderr or b""
                    if isinstance(err, bytes):
                        err = err.decode("utf-8", "ignore")
                    detail = " ".join(str(err).split())[:300] or "（ffmpeg 无错误输出）"
                    raise RuntimeError(f"音频切段失败（ffmpeg 退出码 {e.returncode}）：{detail}") from None
                except subprocess.TimeoutExpired:
                    raise RuntimeError("音频切段超时（超过 15 分钟）："
                                       "可能是源文件异常或磁盘读写卡住。") from None
                segs = _list_segs()

            if not segs:
                if txt_tmp.exists():
                    self.put(("log", "段目录为空但已有转写内容：上次已全部转完，直接收尾改名。"))
                else:
                    raise RuntimeError("ffmpeg 未产出任何音频段：请确认源文件能正常播放、"
                                       "临时目录（%TEMP%）可写且磁盘未满。")

            self.put(("seg_total", len(segs)))
            if is_srt and txt_tmp.exists():
                # SRT 序号从已有内容续起（每条字幕含一个 "-->"）
                srt_no = txt_tmp.read_text(encoding="utf-8").count("-->")
            else:
                srt_no = 0

            # 2. 逐段转写：整段转完才落盘 + 删除段文件（=已完成标记）。
            #    停止/失败时该段不写盘、段文件保留，下次续跑重转该段 → 文本不会重复
            with open(txt_tmp, "a", encoding="utf-8", newline="\r\n") as f:
                for j, seg in enumerate(segs, 1):
                    if not seg.exists():
                        continue  # 该段已转写完成（断点续跑跳过）
                    if self.stop_event.is_set():
                        raise _StoppedError("已停止")
                    t_seg = time.time()
                    segments, info = model.transcribe(
                        str(seg), language=language, beam_size=5,
                        vad_filter=True, initial_prompt=INITIAL_PROMPT)
                    lines = []
                    offset = (j - 1) * SEG_SEC  # 每段时间轴从 0 开始，按段号加偏移
                    for s in segments:
                        text = to_simplified(s.text.strip())  # 繁体→简体
                        if not text:
                            continue
                        if is_srt:
                            srt_no += 1
                            lines.append(f"{srt_no}\n")
                            lines.append(f"{self._fmt_srt_ts(offset + s.start)} --> "
                                         f"{self._fmt_srt_ts(offset + s.end)}\n")
                            lines.append(text + "\n\n")
                        else:
                            lines.append(text + "\n")
                    if lines:
                        f.write("".join(lines))
                        f.flush()
                    seg.unlink()  # 段已完成：删除段文件作为续跑标记
                    self.put(("seg", j))
                    self.put(("log", f"[{j}/{len(segs)}] 段{j} "
                                     f"耗时{time.time() - t_seg:.0f}s"
                                     f"（本段音频 {info.duration / 60:.1f} 分）"))

            # 3. 原子改名完成
            txt_tmp.replace(txt_final)
            shutil.rmtree(tmpdir, ignore_errors=True)
            self.put(("log", f"[{idx}/{total}] 完成 {video.name} | {len(segs)}段 "
                             f"| 总耗时 {(time.time() - t_video) / 60:.1f} 分"))
        except _StoppedError:
            # 停止：保留 .tmp 与段目录（已完成的段已删），下次续跑
            raise
        except Exception:
            # 失败：段文件保留（下次重转），已完成的段与 .tmp 也保留
            raise

    # ---------------- UI 线程消息轮询 ----------------
    def put(self, msg):
        self.queue.put(msg)

    def poll_queue(self):
        try:
            while True:
                self.handle(self.queue.get_nowait())
        except queue.Empty:
            pass
        self.root.after(100, self.poll_queue)

    def handle(self, msg):
        kind = msg[0]
        if kind == "log":
            self.append_log(msg[1])
        elif kind == "dur_start":
            self.append_log("正在读取时长…")
            # 延迟 300ms 显示浮层：读取太快就不闪（避免一闪而过）
            self._loading_after = self.root.after(300, self._show_loading)
        elif kind == "dur":
            idx, sec = msg[1], msg[2]
            if 0 <= idx < len(self.videos):
                self.videos[idx]["dur"] = sec
                self._update_row(idx)
                self._update_est_total()
        elif kind == "dur_done":
            self._hide_loading()
            self.append_log("时长读取完成")
        elif kind == "overall":
            done, total = msg[1], msg[2]
            self.pbar_overall.config(maximum=max(total, 1), value=done)
            self.lbl_overall.config(text=f"第 {done}/{total} 个")
        elif kind == "seg_total":
            n = msg[1]
            self.pbar_seg.config(maximum=max(n, 1), value=0)
            self.lbl_seg.config(text=f"段 0/{n}")
        elif kind == "seg":
            j = msg[1]
            self.pbar_seg.config(value=j)
            self.lbl_seg.config(text=f"段 {j}/{int(self.pbar_seg['maximum'])}")
        elif kind == "seg_reset":
            self.pbar_seg.config(maximum=1, value=0)
            self.lbl_seg.config(text="段 -/-")
        elif kind == "status":
            self.set_status(msg[1], msg[2])
        elif kind == "device_fallback":
            # GPU 不可用已自动降级 CPU：同步界面设备选项与预计耗时
            try:
                self.device_var.set("CPU")
                self._on_device_change()
            except Exception:
                pass
        elif kind == "finish":
            if len(msg) > 2:
                ok, fail = msg[2], msg[3]
                self.append_log(f"本次运行结束：成功 {ok}，失败 {fail}。"
                                f"（已完成 .txt 下次自动跳过）")
                # 完成提醒：提示音 + 弹窗（批量任务时间长，人可能不在电脑前）
                try:
                    import winsound
                    winsound.MessageBeep(winsound.MB_ICONASTERISK)
                except Exception:
                    self.root.bell()
                if ok > 0 or fail > 0:
                    messagebox.showinfo(
                        "转写完成",
                        f"全部任务处理完毕：\n\n成功 {ok} 个，失败 {fail} 个。"
                        f"\n\n失败的文件可用「重试失败」按钮重新勾选后重跑。")
            self.running = False
            self.btn_start.config(state="normal")
            self.btn_stop.config(state="disabled")
            self.btn_scan.config(state="normal")
            self.btn_add.config(state="normal")
            self.btn_delete.config(state="normal")

    # ---------------- 辅助 ----------------
    def set_status(self, row, st):
        """按列表行号更新状态列（不同目录的同名文件互不干扰）。"""
        try:
            vals = list(self.tree.item(str(row), "values"))
            if vals and len(vals) > 4:
                vals[4] = st
                self.tree.item(str(row), values=vals)
        except Exception:
            pass  # 行号可能已失效（列表被改动），忽略

    def append_log(self, text):
        self.log.config(state="normal")
        self.log.insert("end", f"[{time.strftime('%H:%M:%S')}] {text}\n")
        self.log.see("end")
        self.log.config(state="disabled")

    def clear_log(self):
        self.log.config(state="normal")
        self.log.delete("1.0", "end")
        self.log.config(state="disabled")

    def check_ffmpeg(self):
        if find_ffmpeg("ffmpeg") != "ffmpeg" or find_ffmpeg("ffprobe") != "ffprobe":
            return
        if shutil.which("ffmpeg") and shutil.which("ffprobe"):
            return
        messagebox.showwarning(
            "缺少 ffmpeg",
            "未在 PATH 中找到 ffmpeg / ffprobe！\n\n"
            "请安装 ffmpeg 并加入系统 PATH 后重启本程序。\n\n"
            "安装方式：winget install ffmpeg\n"
            "或下载：https://www.gyan.dev/ffmpeg/builds/")


def os_path_dirname(p):
    """取目录部分，供浏览模型目录的 initialdir 使用。"""
    try:
        return str(pathlib.Path(p).parent)
    except Exception:
        return None


def main():
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
