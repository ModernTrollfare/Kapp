!include "StdUtils.nsh"

!macro customInstall
  DetailPrint "Installing Microsoft Visual C++ Runtime..."
  ${StdUtils.ExecShellWaitEx} $0 $1 "$INSTDIR\resources\prerequisites\vc_redist.x64.exe" "runas" '/install /passive /norestart /log "$TEMP\Kapp-vc-redist.log"'
  StrCmp $0 "ok" vc_redist_wait vc_redist_launch_failed

vc_redist_wait:
  ${StdUtils.WaitForProcEx} $2 $1
  StrCmp $2 "0" vc_redist_done
  StrCmp $2 "3010" vc_redist_done
  StrCmp $2 "1638" vc_redist_done
  MessageBox MB_OK|MB_ICONSTOP "Microsoft Visual C++ Runtime setup failed with code $2. Kapp installation cannot continue. See $TEMP\Kapp-vc-redist.log for details."
  Abort

vc_redist_launch_failed:
  MessageBox MB_OK|MB_ICONSTOP "Microsoft Visual C++ Runtime setup could not start (error $1). Kapp installation cannot continue."
  Abort

vc_redist_done:
  DetailPrint "Microsoft Visual C++ Runtime is ready."
!macroend

!macro customUnInstall
  MessageBox MB_YESNO|MB_ICONQUESTION "Remove Kapp preferences and diagnostic reports?" IDNO keep_user_data
  SetShellVarContext current
  RMDir /r "$APPDATA\Kapp"
  RMDir /r "$LOCALAPPDATA\Kapp"
keep_user_data:
!macroend
