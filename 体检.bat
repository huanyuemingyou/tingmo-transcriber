@echo off
cd /d "%~dp0"
echo ============================================
echo   听墨转写 环境体检（运行后把结果截图发回）
echo ============================================
echo.
echo [1] 系统信息:
wmic os get Caption,Version 2>nul | %SystemRoot%\System32\findstr.exe /v "^$"
echo.
echo [2] _internal 关键文件检查:
set DIR=_internal
if not exist "%DIR%" (
    echo    找不到 _internal 目录！请确认脚本和听墨转写_XX版文件夹放在一起
    ping 127.0.0.1 -n 8 >nul
    exit /b
)
set MISSING=0
for %%F in (python312.dll python3.dll vcruntime140.dll base_library.zip libffi-8.dll tcl86t.dll tk86t.dll) do (
    if exist "%DIR%\%%F" (echo    [OK] %%F) else (echo    [缺失] %%F ^& set MISSING=1)
)
echo.
echo [3] 文件统计:
dir /s _internal 2>nul | %SystemRoot%\System32\findstr.exe /C:"个文件" /C:"File(s)"
echo    （若文件数只有几十个，说明解压不完整）
echo.
echo [4] exe 文件:
if exist "听墨转写_GPU版.exe" (echo    [OK] 听墨转写_GPU版.exe) else (echo    [缺失] 听墨转写_GPU版.exe)
if exist "听墨转写_CPU版.exe" (echo    [OK] 听墨转写_CPU版.exe) else (echo    [缺失] 听墨转写_CPU版.exe)
echo    （只装了一个版本时，另一个显示缺失属正常）
echo.
if %MISSING%==1 (
    echo [结论] 有文件缺失！多半是解压不完整，或杀毒软件删除了文件。
    echo    解决步骤:
    echo    1. 打开 Windows安全中心 - 病毒和威胁防护 - 保护历史记录，有拦截就点还原
    echo    2. 暂时关闭微软电脑管家和Defender的实时防护
    echo    3. 重新解压（用7-Zip或系统自带）
    echo    4. 解压后把整个文件夹加入信任区，再双击exe
) else (
    echo [结论] 关键文件齐全。若仍报错:
    echo    1. 右键exe-以管理员身份运行
    echo    2. 查看安全中心-保护历史记录有无拦截
    echo    3. 确认exe和_internal文件夹在同一层（不能只拷exe）
)
echo.
ping 127.0.0.1 -n 8 >nul
