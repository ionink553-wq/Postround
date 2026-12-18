' Starts the Postround app with no console window at all.
' Double-click this file. Close the app window to quit it.
' If the app can't start, a message box says why (also saved in start_error.txt).
' Other messages go to cache\app.log.
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
here = fso.GetParentFolderName(WScript.ScriptFullName)
sh.CurrentDirectory = here
' pyw has no console window of its own. Window style 1 (normal): style 0 would also hide
' the app's own window (Windows passes it on to the app's first window).
On Error Resume Next
sh.Run "pyw -3.12 """ & here & "\app.py""", 1, False
If Err.Number <> 0 Then
    MsgBox "Could not run Python (pyw). Is Python 3.12 installed from python.org?" & vbCrLf & _
           "Try start_app.bat to see the error.", 16, "Postround"
End If
