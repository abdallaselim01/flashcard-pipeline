Set WshShell = CreateObject("WScript.Shell")
Set Fso = CreateObject("Scripting.FileSystemObject")
' The supervisor sits next to this file, wherever the project folder is.
Dim here
here = Fso.GetParentFolderName(WScript.ScriptFullName)
WshShell.Run "cmd /c """ & here & "\run_listener_supervised.bat""", 0, False
