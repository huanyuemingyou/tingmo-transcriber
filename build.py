# -*- coding: utf-8 -*-
"""
打包脚本：批量转文字工具
用法：venv\Scripts\python.exe build.py cpu|gpu
  cpu  → CPU 版（不带 NVIDIA 库，任何电脑可跑）
  gpu  → CPU+GPU 双持版（带 cuBLAS/nvrtc，有 N 卡自动加速）
输出：dist\听墨转写_CPU版\ / dist\听墨转写_GPU版\
"""
import pathlib
import shutil
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent
VENV_PY = ROOT / "venv" / "Scripts" / "python.exe"
WIN_FFMPEG_BIN = pathlib.Path(
    r"C:\Users\huany\AppData\Local\Microsoft\WinGet\Packages"
    r"\Gyan.FFmpeg_Microsoft.Winget.Source_8wekyb3d8bbwe\ffmpeg-8.1.2-full_build\bin")
MODEL_SRC = pathlib.Path(r"C:\Users\huany\whisper-models\faster-whisper-small")
NVIDIA_SRC = ROOT / "venv" / "Lib" / "site-packages" / "nvidia"


def main():
    mode = (sys.argv[1] if len(sys.argv) > 1 else "cpu").lower()
    assert mode in ("cpu", "gpu"), "用法: build.py cpu|gpu"
    tag = "CPU版" if mode == "cpu" else "GPU版"
    dist = ROOT / "dist" / f"听墨转写_{tag}"
    build = ROOT / "build"

    print(f"=== 开始打包：{tag} ===")

    # 1. PyInstaller 打包（onedir）
    cmd = [
        str(VENV_PY), "-m", "PyInstaller",
        "--noconfirm", "--clean",
        "--onedir",
        "--name", f"听墨转写_{tag}",
        "--windowed",  # GUI 无控制台
        "--icon", str(ROOT / "软件图标.ico"),
        "--collect-all", "faster_whisper",
        "--collect-all", "ctranslate2",
        "--collect-all", "opencc",  # 简体转换字典（config+dictionary 数据）
        "--collect-submodules", "av",
        "--distpath", str(ROOT / "dist"),
        "--workpath", str(build),
        "--specpath", str(build),
        str(ROOT / "main.py"),
    ]
    # CPU 版排除 nvidia GPU 库
    if mode == "cpu":
        cmd += ["--exclude-module", "nvidia"]
    print("运行:", " ".join(cmd))
    r = subprocess.run(cmd, cwd=str(ROOT))
    if r.returncode != 0:
        print("!! PyInstaller 失败")
        sys.exit(1)

    # 2. 复制模型（faster-whisper-small 目录）
    target_models = dist / "models" / "faster-whisper-small"
    print("复制模型...")
    shutil.copytree(MODEL_SRC, target_models, dirs_exist_ok=True)

    # 3. 复制 ffmpeg / ffprobe（精简：只要两个 exe）
    target_ff = dist / "ffmpeg" / "bin"
    target_ff.mkdir(parents=True, exist_ok=True)
    print("复制 ffmpeg...")
    for exe in ("ffmpeg.exe", "ffprobe.exe"):
        shutil.copy2(WIN_FFMPEG_BIN / exe, target_ff / exe)

    # 4. 复制素材（收款码放 support/ 子目录，与仓库结构一致；图标 + 横幅小猫在根目录）
    print("复制素材...")
    qr_dir = dist / "support"
    qr_dir.mkdir(exist_ok=True)
    for f in ("支付宝收款码.png", "微信收款码.png"):
        src = ROOT / "support" / f
        if src.exists():
            shutil.copy2(src, qr_dir / f)
    for f in ("软件图标.png", "软件图标.ico", "素材_水墨小猫.png"):
        src = ROOT / f
        if src.exists():
            shutil.copy2(src, dist / f)

    # 5. GPU 版：复制 nvidia 库（cublas + nvrtc，cuDNN 不需要）
    if mode == "gpu":
        target_nv = dist / "nvidia"
        for pkg in ("cublas", "cuda_nvrtc"):
            src = NVIDIA_SRC / pkg
            if src.exists():
                print(f"复制 nvidia/{pkg}...")
                shutil.copytree(src, target_nv / pkg, dirs_exist_ok=True)

    # 6. 写使用说明
    readme = dist / "使用说明.txt"
    readme.write_text(
        "【听墨·转写】批量视频/音频转文字工具\n"
        "=====================================\n\n"
        "使用方法：\n"
        "1. 双击「听墨转写_XX版.exe」即可打开软件（无需安装任何东西）\n"
        "2. 选择视频目录 → 扫描 → 勾选文件 → 点「开始」\n"
        "3. 转写完成后的 .txt/.srt 与视频同名，保存在源目录或你指定的输出目录\n\n"
        f"本版本：{tag}\n"
        + ("GPU 版：电脑有 NVIDIA 显卡时自动用 GPU 加速（快约 9 倍）；"
           "没有显卡或驱动太旧时自动改用 CPU。\n"
           "     - 显卡驱动低于 531（2023 年 3 月前）可能无法用 GPU，请更新驱动\n"
           "     - 10 系老卡（1050 Ti 等）自动使用 int8 精度，速度依然可观\n"
           "     - 40/30/20 系显卡速度约 15~30 倍实时，1 小时视频约 2~5 分钟转完\n"
           if mode == "gpu" else
           "CPU 版：任何电脑都能运行，速度约为实时 4 倍（40 分钟视频约 10 分钟转完）。\n"
           "     - 如果电脑有 NVIDIA 显卡，建议换用 GPU 版，速度快好几倍\n")
        + "\n界面说明（简要）：\n"
        "- 顶部：视频目录（选文件夹）/ 名称前缀（只扫指定开头的文件）/ 模型目录（一般不用动）\n"
        "- 输出格式：txt=纯文字稿，srt=带时间码字幕；语言：自动/中文/英文\n"
        "- 列表：点击☑列打勾；双击「输出目录」列单独指定目录；右键有快捷菜单\n"
        "- 「输出到…」统一设置输出目录；「删除勾选」把打勾文件移出列表\n"
        "- 「开始」转写；「停止」保留进度可续跑；「重试失败」一键重跑失败文件\n"
        "- 「清理进程」卡死时用（会重启软件）\n"
        "- 日志带时间戳，出问题看日志最上面几行\n\n"
        "贴心功能：\n"
        "- 已完成文件自动跳过；中断后可断点续跑；繁体自动转简体\n"
        "- 配置自动记忆；全部完成有提示音+弹窗\n\n"
        "常见问题：\n"
        "- 杀毒软件可能误报，请添加信任或允许运行\n"
        "- 首次打开较慢属正常（加载模型）\n"
        "- 支持格式：mp4/mkv/mov/avi/flv/wmv/ts/webm/mp3/wav/m4a/aac/flac/ogg\n",
        encoding="utf-8")

    # 7. 统计体积
    total = sum(f.stat().st_size for f in dist.rglob("*") if f.is_file())
    print(f"=== 完成：{dist}")
    print(f"总大小：{total / 1024 / 1024:.0f} MB")


if __name__ == "__main__":
    main()
