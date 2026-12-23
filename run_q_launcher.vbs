' Silent launcher for q_launcher.pyw: guarantees ZERO console window (window style 0 = hidden).
' Start Q Launcher.lnk points at wscript.exe with this file; copy Start Q Launcher.lnk to shell:startup when ready.

Option Explicit
Dim shell, fso, here, pyw, launcherPy
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")

here = fso.GetParentFolderName(WScript.ScriptFullName)
pyw = here & "\.venv\Scripts\pythonw.exe"
launcherPy = here & "\q_launcher.pyw"

shell.CurrentDirectory = here
shell.Run """" & pyw & """ """ & launcherPy & """", 0, False
