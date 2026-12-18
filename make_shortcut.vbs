' Puts a "Postround" shortcut with the app icon on your Desktop.
' Double-click this file once. It starts the app with no console window.
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
here = fso.GetParentFolderName(WScript.ScriptFullName)
desktop = sh.SpecialFolders("Desktop")
Set link = sh.CreateShortcut(desktop & "\Postround.lnk")
link.TargetPath = here & "\start_app_hidden.vbs"
link.WorkingDirectory = here
link.IconLocation = here & "\assets\overlay_icon.ico"
link.Description = "CS2 demo overlay"
link.Save
MsgBox "Done. Look for 'Postround' on your Desktop.", 64, "Postround"
