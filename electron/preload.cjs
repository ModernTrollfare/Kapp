const {contextBridge, ipcRenderer} = require("electron");

contextBridge.exposeInMainWorld("kapp", Object.freeze({
  getRuntime: () => ipcRenderer.invoke("kapp:get-runtime"),
  exportDiagnostics: () => ipcRenderer.invoke("kapp:export-diagnostics"),
  showConfigFile: () => ipcRenderer.invoke("kapp:show-config-file"),
  openThirdPartyNotices: () => ipcRenderer.invoke("kapp:open-notices"),
  retryBackend: () => ipcRenderer.invoke("kapp:retry-backend"),
  quit: () => ipcRenderer.invoke("kapp:quit"),
  mobile: Object.freeze({
    interfaces: () => ipcRenderer.invoke("kapp:mobile-interfaces"),
    openPairing: (address) => ipcRenderer.invoke("kapp:mobile-open-pairing", address),
    closePairing: () => ipcRenderer.invoke("kapp:mobile-close-pairing"),
    publishSnapshot: (snapshot) => ipcRenderer.invoke("kapp:mobile-publish-snapshot", snapshot),
    publishClock: (clock) => ipcRenderer.send("kapp:mobile-publish-clock", clock),
    resolveCommand: (result) => ipcRenderer.invoke("kapp:mobile-command-result", result),
    onCommand: (callback) => {
      const listener = (_event, command) => callback(command);
      ipcRenderer.on("kapp:mobile-command", listener);
      return () => ipcRenderer.removeListener("kapp:mobile-command", listener);
    },
    onPairingUpdate: (callback) => {
      const listener = (_event, info) => callback(info);
      ipcRenderer.on("kapp:mobile-pairing-update", listener);
      return () => ipcRenderer.removeListener("kapp:mobile-pairing-update", listener);
    }
  })
}));
