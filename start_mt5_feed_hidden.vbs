' Runs start_mt5_feed.bat with no window (used by the scheduled task). Extra copies exit by themselves (lock file).
Set sh = CreateObject("WScript.Shell")
dir = Left(WScript.ScriptFullName, InStrRev(WScript.ScriptFullName, "\"))
sh.Run "cmd /c """ & dir & "start_mt5_feed.bat""", 0, False
