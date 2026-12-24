; SoluxHub finds the installed app only through this key. The installer writes it after every
; file is in place, and the uninstaller deletes it. ${BUNDLEID} is the identifier of
; tauri.conf.json, ${VERSION} its version.
!macro NSIS_HOOK_POSTINSTALL
  WriteRegStr HKCU "Software\SoluxHub\Apps\${BUNDLEID}" "Version" "${VERSION}"
  WriteRegStr HKCU "Software\SoluxHub\Apps\${BUNDLEID}" "Program" "$INSTDIR\${MAINBINARYNAME}.exe"
!macroend

!macro NSIS_HOOK_POSTUNINSTALL
  DeleteRegKey HKCU "Software\SoluxHub\Apps\${BUNDLEID}"
!macroend
