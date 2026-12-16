Option Explicit
Dim fs, shell, root, title, exe, python, selector, choice, tag, folder, backup
Set fs = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
root = fs.GetParentFolderName(WScript.ScriptFullName)
shell.CurrentDirectory = root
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
selector = root & "\backups\selected.txt"
tag = "latest"
If fs.FileExists(selector) Then
  Set choice = fs.OpenTextFile(selector, 1, False, -1)
  tag = Trim(choice.ReadAll)
  choice.Close
End If
If tag <> "latest" Then
  backup = ""
  For Each folder In fs.GetFolder(root & "\backups").SubFolders
    If folder.Name = tag And fs.FileExists(folder.Path & "\VERIFIED") Then backup = folder.Path
  Next
  If backup = "" Then
    MsgBox "Selected backup is unavailable. Please run the version selector again.", 48, title
    WScript.Quit 1
  End If
  exe = backup & "\project\dist\Yimu\" & title & ".exe"
  If Not fs.FileExists(exe) Then
    MsgBox "The selected backup is incomplete.", 48, title
    WScript.Quit 1
  End If
End If
If WScript.Arguments.Count = 1 Then
  If WScript.Arguments(0) = "--print-target" Then
    WScript.Echo exe
    WScript.Quit 0
  End If
End If
If fs.FileExists(exe) Then
  shell.CurrentDirectory = fs.GetParentFolderName(exe)
  shell.Run Chr(34) & exe & Chr(34), 1, False
ElseIf fs.FileExists(python) Then
  shell.Run Chr(34) & python & Chr(34) & " " & Chr(34) & root & "\main.py" & Chr(34), 1, False
Else
  MsgBox "Please run setup.ps1 first.", 48, title
End If
