# -*- coding: utf-8 -*-
"""压缩 dist 下的打包目录为 zip（zip 方式，Windows 原生可解压）。"""
import pathlib
import zipfile

ROOT = pathlib.Path(__file__).resolve().parent
DIST = ROOT / "dist"


def zip_dir(src: pathlib.Path, zf: zipfile.ZipFile, arc_prefix: str):
    for p in sorted(src.rglob("*")):
        # 跳过 .zip：避免把上一次生成的压缩包打进新压缩包（zip 套 zip）
        if p.is_file() and p.suffix.lower() != ".zip":
            zf.write(p, arc_prefix + p.relative_to(src).as_posix())


def main():
    for d in sorted(DIST.iterdir()):
        if not d.is_dir():
            continue
        zip_name = DIST / (d.name + ".zip")
        print(f"压缩 {d.name} → {zip_name}")
        with zipfile.ZipFile(zip_name, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            zip_dir(d, zf, d.name + "/")
        size_mb = zip_name.stat().st_size / 1048576
        print(f"  完成：{size_mb:.0f} MB")
        # 打印 zip 内文件数
        with zipfile.ZipFile(zip_name) as zf:
            print(f"  内含 {len(zf.namelist())} 个文件")


if __name__ == "__main__":
    main()
