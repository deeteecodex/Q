' Silent launcher for Q: runs main.py with pythonw.exe (no console window flash).
' Double-click this file, or drop a shortcut to it into shell:startup to launch Q at login.
' Console output and crash tracebacks are written to logs\<timestamp>.log automatically.

Option Explicit
Dim shell, fso, here, pyw, mainPy
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")

here = fso.GetParentFolderName(WScript.ScriptFullName)
pyw = here & "\.venv\Scripts\pythonw.exe"
mainPy = here & "\main.py"

shell.CurrentDirectory = here
shell.Run """" & pyw & """ """ & mainPy & """", 0, False
