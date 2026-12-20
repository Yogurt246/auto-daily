' run_admin.vbs -- 以管理员身份启动同目录的「以管理员运行.pyw」
'
' 为什么要有这个文件：.bat 自身没有提权原语，shell 级只有 ShellExecute 的
' "runas" 参数能触发 UAC。所以 bat 只做转发，提权在这里完成。
'
' 注意：本文件必须以 ANSI/GBK 保存（VBScript 不认无 BOM 的 UTF-8 中文）。
'
' 用法（命令行参数会原样转发给 python 启动器）：
'     wscript run_admin.vbs --check
Option Explicit

Dim fso, here, target, shellApp, args, i, rc

Set fso = CreateObject("Scripting.FileSystemObject")
here   = fso.GetParentFolderName(WScript.ScriptFullName)
target = fso.BuildPath(here, ChrW(&H4EE5) & ChrW(&H7BA1) & ChrW(&H7406) & ChrW(&H5458) & ChrW(&H8FD0) & ChrW(&H884C) & ".pyw")

If Not fso.FileExists(target) Then
    MsgBox "找不到启动器:" & vbCrLf & target, 16, "游戏日常编排器"
    WScript.Quit 2
End If

args = ""
For i = 0 To WScript.Arguments.Count - 1
    args = args & " " & Quote(WScript.Arguments(i))
Next

Set shellApp = CreateObject("Shell.Application")
On Error Resume Next
shellApp.ShellExecute target, args, here, "runas", 1
rc = Err.Number
If rc <> 0 Then
    MsgBox "提权启动失败（可能你在 UAC 提示里点了 否）:" & vbCrLf & Err.Description, 48, "游戏日常编排器"
    WScript.Quit 5
End If
On Error GoTo 0

WScript.Quit 0

Function Quote(s)
    Quote = """" & Replace(s, """", "") & """"
End Function
