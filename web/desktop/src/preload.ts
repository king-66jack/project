import { contextBridge, ipcRenderer } from 'electron';
import type { SetupConsent, SetupProgress, SetupSnapshot, StudyHackDesktopBridge } from './protocol';

// Mirrored from ./protocol.ts DESKTOP_CHANNELS. A sandboxed preload can only
// require electron and a few built-ins, so the channel strings must be inlined.
const DESKTOP_CHANNELS = {
  getState: 'studyhack:setup:get-state',
  chooseDirectory: 'studyhack:setup:choose-directory',
  useDirectory: 'studyhack:setup:use-directory',
  reopenSetup: 'studyhack:setup:reopen',
  retry: 'studyhack:setup:retry',
  openData: 'studyhack:setup:open-data',
  quit: 'studyhack:setup:quit',
  stateChanged: 'studyhack:setup:state-changed',
  check: 'studyhack:setup:check',
  plan: 'studyhack:setup:plan',
  consent: 'studyhack:setup:consent',
  installStart: 'studyhack:setup:install-start',
  installCancel: 'studyhack:setup:install-cancel',
  progress: 'studyhack:setup:progress',
  // T-037 §10：新增通道，名称与 payload 冻结。
  runtimeDirectory: 'studyhack:setup:runtime-directory',
} as const;

const bridge: StudyHackDesktopBridge = {
  getState: () => ipcRenderer.invoke(DESKTOP_CHANNELS.getState),
  chooseDataDirectory: () => ipcRenderer.invoke(DESKTOP_CHANNELS.chooseDirectory),
  useDataDirectory: (directory, acknowledgeSwitch) =>
    ipcRenderer.invoke(DESKTOP_CHANNELS.useDirectory, directory, acknowledgeSwitch),
  reopenSetup: () => ipcRenderer.invoke(DESKTOP_CHANNELS.reopenSetup),
  retry: () => ipcRenderer.invoke(DESKTOP_CHANNELS.retry),
  openDataDirectory: (target) => ipcRenderer.invoke(DESKTOP_CHANNELS.openData, target),
  quit: () => ipcRenderer.invoke(DESKTOP_CHANNELS.quit),
  runEnvironmentCheck: () => ipcRenderer.invoke(DESKTOP_CHANNELS.check),
  loadInstallPlan: () => ipcRenderer.invoke(DESKTOP_CHANNELS.plan),
  grantInstallConsent: (planId, accepted): Promise<SetupConsent> =>
    ipcRenderer.invoke(DESKTOP_CHANNELS.consent, planId, accepted),
  startInstall: (planId): Promise<{ run_id: string }> =>
    ipcRenderer.invoke(DESKTOP_CHANNELS.installStart, planId),
  cancelInstall: (runId): Promise<{ cancelled: boolean }> =>
    ipcRenderer.invoke(DESKTOP_CHANNELS.installCancel, runId),
  chooseRuntimeDirectory: (): Promise<string | null> =>
    ipcRenderer.invoke(DESKTOP_CHANNELS.runtimeDirectory, { directory: null, accepted: false }),
  useRuntimeDirectory: (directory, accepted): Promise<SetupSnapshot> =>
    ipcRenderer.invoke(DESKTOP_CHANNELS.runtimeDirectory, { directory, accepted }),
  onSetupProgress: (listener) => {
    const handler = (_event: unknown, progress: SetupProgress) => listener(progress);
    ipcRenderer.on(DESKTOP_CHANNELS.progress, handler);
    return () => ipcRenderer.removeListener(DESKTOP_CHANNELS.progress, handler);
  },
};

contextBridge.exposeInMainWorld('studyHackDesktop', bridge);

ipcRenderer.on(DESKTOP_CHANNELS.stateChanged, (_event, snapshot: SetupSnapshot) => {
  window.dispatchEvent(new CustomEvent('studyhack:setup-state', { detail: snapshot }));
});

ipcRenderer.on(DESKTOP_CHANNELS.progress, (_event, progress: SetupProgress) => {
  window.dispatchEvent(new CustomEvent('studyhack:setup-progress', { detail: progress }));
});
