const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("electronAPI", {
  platform: process.platform,
  projects: {
    ready: () => ipcRenderer.invoke('projects-ready'),
    progress: (id, state) => ipcRenderer.invoke('projects-progress', id, state),
    setDirty: (dirty) => ipcRenderer.invoke('projects-dirty', dirty),
    closeAnswer: (id, accepted) => ipcRenderer.invoke('projects-close-answer', id, accepted),
    onClose: (listener) => {
      const handler = (_event, id) => listener(id);
      ipcRenderer.on('project-close-request', handler);
      return () => ipcRenderer.removeListener('project-close-request', handler);
    },
    open: (requestId) => ipcRenderer.invoke('projects-open', requestId),
    openEntry: (fileEntryId) => ipcRenderer.invoke('projects-open-entry', fileEntryId),
    complete: (requestId, state, metadata) => ipcRenderer.invoke('projects-complete', requestId, state, metadata),
    save: (payload) => ipcRenderer.invoke('projects-save', payload),
    catalog: () => ipcRenderer.invoke('projects-catalog'),
    updateEntry: (id, change) => ipcRenderer.invoke('projects-update-entry', id, change),
    onOpen: (listener) => {
      const forward = (_event, value) => listener(value);
      ipcRenderer.on('project-open', forward);
      return () => ipcRenderer.removeListener('project-open', forward);
    },
  },
  libraryBridge: {
    ready: () => ipcRenderer.invoke('library-bridge-ready'),
    progress: (requestId, state) => ipcRenderer.invoke('library-image-import-progress', requestId, state),
    complete: (requestId, state, detail) => ipcRenderer.invoke('library-image-import-complete', requestId, state, detail),
    onImageImport: (listener) => {
      const forward = (_event, value) => listener(value);
      ipcRenderer.on('library-image-import', forward);
      return () => ipcRenderer.removeListener('library-image-import', forward);
    },
  },
  alignTrafficLights: (centerY, controlsHeight) => ipcRenderer.invoke("align-traffic-lights", centerY, controlsHeight),
  setTitlebarTheme: (theme, scrimmed) => ipcRenderer.send("set-titlebar-theme", theme, scrimmed === true),
  setApplicationMenuState: (state) => ipcRenderer.send("application-menu-state", state),
  onApplicationMenuCommand: (listener) => {
    const forward = (_event, command) => listener(command);
    ipcRenderer.on("application-menu-command", forward);
    return () => ipcRenderer.removeListener("application-menu-command", forward);
  },
  supportsGeneratedSvgSave: true,
  saveGeneratedFile: (payload) => ipcRenderer.invoke("save-generated-file", payload),
  setGeneratedFileDirectory: (directory) =>
    ipcRenderer.invoke("set-generated-file-directory", directory),
  pickGeneratedFileDirectory: () =>
    ipcRenderer.invoke("pick-generated-file-directory"),
  getInterfaceScale: () => ipcRenderer.invoke("get-interface-scale"),
  setInterfaceScale: (preference) =>
    ipcRenderer.invoke("set-interface-scale", preference),
  onInterfaceScaleChanged: (listener) => {
    const forward = (_event, payload) => listener(payload);
    ipcRenderer.on("interface-scale-changed", forward);
    return () => ipcRenderer.removeListener("interface-scale-changed", forward);
  },
  setLanguage: (lang) => ipcRenderer.send("set-language", lang),
  getAppVersion: () => ipcRenderer.invoke("get-app-version"),
  getNativeBedModel: (deviceProfileId) =>
    ipcRenderer.invoke("get-native-bed-model", deviceProfileId),
  getWorkshopRuntimeMode: () =>
    ipcRenderer.invoke("get-workshop-runtime-mode"),
  openWiki: (url) => ipcRenderer.invoke("open-wiki", url),
  openGradientModel: (url) => ipcRenderer.invoke("open-gradient-model", url),
  openCommunityPage: (url) => ipcRenderer.invoke("open-community-page", url),
  pickOpenFiles: (options) => ipcRenderer.invoke("pick-open-files", options),
  pickWorkshopImage: () =>
    ipcRenderer.invoke("pick-workshop-image"),
  serial: {
    status: () => ipcRenderer.invoke("workshop-serial-status"),
    requestProbeLease: () =>
      ipcRenderer.invoke("workshop-serial-request-lease", { ownerInstanceId: "host.hardware-probe" }),
    requestPluginLease: (ownerInstanceId) =>
      ipcRenderer.invoke("workshop-serial-request-plugin-lease", { ownerInstanceId }),
    registerPluginOwner: (payload) =>
      ipcRenderer.invoke("workshop-serial-register-owner", {
        moduleId: payload?.moduleId,
        version: payload?.version,
      }),
    revokePluginOwner: (ownerInstanceId) =>
      ipcRenderer.invoke("workshop-serial-revoke-owner", ownerInstanceId),
    open: (leaseHandle, options) =>
      ipcRenderer.invoke("workshop-serial-open", leaseHandle, options),
    write: (leaseHandle, bytes) =>
      ipcRenderer.invoke("workshop-serial-write", leaseHandle, bytes),
    pauseLease: (leaseHandle) =>
      ipcRenderer.invoke("workshop-serial-pause-lease", leaseHandle),
    handoff: (leaseHandle, payload) =>
      ipcRenderer.invoke("workshop-serial-handoff", leaseHandle, payload),
    resumeLease: (leaseHandle) =>
      ipcRenderer.invoke("workshop-serial-resume-lease", leaseHandle),
    close: (leaseHandle) =>
      ipcRenderer.invoke("workshop-serial-close", leaseHandle),
    releaseProbeLeases: () =>
      ipcRenderer.invoke("workshop-serial-release-owner", "host.hardware-probe"),
    subscribeLease: (leaseHandle, listener) => {
      if (typeof leaseHandle !== "string" || leaseHandle.length < 16 || typeof listener !== "function") {
        return () => {};
      }
      const channel = `workshop-serial-lease:${leaseHandle}`;
      const forward = (_event, payload) => listener(payload);
      ipcRenderer.on(channel, forward);
      return () => ipcRenderer.removeListener(channel, forward);
    },
  },
});
