Option Explicit
Dim fs, shell, root, exe, python, title
Set fs = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
root = fs.GetParentFolderName(WScript.ScriptFullName)
title = ChrW(&H8BD1) & ChrW(&H5E55)
Dim current, release, pattern
release = "Yimu"
If fs.FileExists(root & "\dist\current.txt") Then
  Set current = fs.OpenTextFile(root & "\dist\current.txt", 1)
  release = Trim(current.ReadLine)
  current.Close
  Set pattern = New RegExp
  pattern.Pattern = "^Yimu-[0-9]{8}-[0-9]{6}$"
  If Not pattern.Test(release) Then WScript.Quit 1
End If
exe = root & "\dist\" & release & "\" & title & ".exe"
python = root & "\.venv\Scripts\pythonw.exe"
shell.CurrentDirectory = root
If fs.FileExists(exe) Then
  shell.Run Chr(34) & exe & Chr(34) & " --select-version", 1, False
ElseIf fs.FileExists(python) Then
  shell.Run Chr(34) & python & Chr(34) & " " & Chr(34) & root & "\scripts\restore_release.py" & Chr(34), 1, False
Else
  MsgBox "Please open the backup directly. See RESTORE.md.", 48, title
  WScript.Quit 1
End If
