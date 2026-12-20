@echo off
rem ===================================================================
rem  run_auto_daily.bat -- 启动「游戏日常编排器」（双击即可）
rem
rem  需要管理员权限：要操作游戏窗口、结束进程、执行关机。
rem  提权由同目录的「以管理员运行.pyw」自己做（ShellExecuteW runas），
rem  本 bat 只负责转发，不再自己拼 powershell Start-Process。
rem
rem  【重要】本文件必须存成 ANSI/GBK 编码！
rem  存成 UTF-8 时，cmd.exe 按 936 代码页解码会把中文字节和后面的 CRLF
rem  一起吃成双字节字符，整个文件被当成一行 —— 双击后毫无反应，或报一堆
rem  "不是内部或外部命令"。
rem
rem  用法：双击本文件。也可带参数，例如：
rem      run_auto_daily.bat --check
rem ===================================================================
setlocal EnableExtensions
set "HERE=%~dp0"
cscript //nologo //E:vbscript "%HERE%run_admin.vbs" %*
endlocal