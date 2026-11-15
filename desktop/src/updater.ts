import { app, type BrowserWindow, dialog, shell } from 'electron'
import { execFile } from 'node:child_process'
import { rm } from 'node:fs/promises'
import { promisify } from 'node:util'
import { autoUpdater } from 'electron-updater'
import {
  isMacSignatureError,
  isWindowsLockError,
  parseCodesignSignature,
  pendingUpdateDirectories,
  type MacSignatureKind,
} from './updater-helpers'
import { zhCN } from './i18n'

const UPDATE_FEEDS = [
  'https://gitcode.com/owen891/tmall-dashboard/releases/latest/download',
  'https://github.com/owen891/tmall-dashboard/releases/latest/download',
] as const

const MANUAL_DOWNLOAD_URL = 'https://github.com/owen891/tmall-dashboard/releases/latest'

const runFile = promisify(execFile)

// ad-hoc 签名的 App 无法被 Squirrel.Mac 安装，先探明签名类型再决定走自动更新还是下载页。
async function macSignatureKind(): Promise<MacSignatureKind> {
  if (process.platform !== 'darwin' || !app.isPackaged) return 'unknown'
  try {
    const { stderr } = await runFile('codesign', ['-dv', '--verbose=2', process.execPath])
    return parseCodesignSignature(stderr)
  } catch (error) {
    const stderr = (error as { stderr?: unknown }).stderr
    return typeof stderr === 'string' ? parseCodesignSignature(stderr) : 'unknown'
  }
}

export type UpdateStatus =
  | { state: 'checking' }
  | { state: 'available'; version: string }
  | { state: 'not-available' }
  | { state: 'downloading'; percent: number }
  | { state: 'downloaded'; version: string }
  | { state: 'error'; message: string }
  | { state: 'development' }

interface UpdaterOptions {
  beforeQuitAndInstall: () => Promise<void>
  getWindow: () => BrowserWindow | null
  onStatus: (status: UpdateStatus) => void
}

export interface DesktopUpdater {
  checkForUpdates: (manual?: boolean) => Promise<UpdateStatus>
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}

async function clearPendingUpdateCache(): Promise<void> {
  await Promise.all(pendingUpdateDirectories().map(directory => rm(directory, { recursive: true, force: true })))
}

export function createDesktopUpdater(options: UpdaterOptions): DesktopUpdater {
  const { beforeQuitAndInstall } = options
  let feedIndex = 0
  autoUpdater.setFeedURL({ provider: 'generic', url: UPDATE_FEEDS[feedIndex] })
  autoUpdater.autoDownload = false
  autoUpdater.autoInstallOnAppQuit = true

  let manualCheck = false
  let checking = false
  let lastStatus: UpdateStatus = { state: 'not-available' }

  const publish = (status: UpdateStatus): UpdateStatus => {
    lastStatus = status
    options.onStatus(status)
    return status
  }

  const showMessage = async (messageOptions: Electron.MessageBoxOptions) => {
    const window = options.getWindow()
    return window ? dialog.showMessageBox(window, messageOptions) : dialog.showMessageBox(messageOptions)
  }

  autoUpdater.on('checking-for-update', () => publish({ state: 'checking' }))
  autoUpdater.on('update-not-available', () => {
    publish({ state: 'not-available' })
    if (manualCheck) {
      void showMessage({ type: 'info', title: zhCN.updateTitle, message: zhCN.alreadyLatest, buttons: [zhCN.confirm] })
    }
  })
  const openDownloadPage = async (version?: string) => {
    const result = await showMessage({
      type: 'info',
      title: zhCN.updateTitle,
      message: version
        ? zhCN.updateNeedsManualDownload.replace('{version}', version)
        : zhCN.updateNeedsManualDownload.replace('{version}', ''),
      buttons: [zhCN.openDownloadPage, zhCN.later],
      defaultId: 0,
      cancelId: 1,
    })
    if (result.response === 0) await shell.openExternal(MANUAL_DOWNLOAD_URL)
  }

  const offerUpdate = async (version: string) => {
    if (process.platform === 'darwin' && (await macSignatureKind()) !== 'developer-id') {
      await openDownloadPage(version)
      return
    }
    const result = await showMessage({
      type: 'info',
      title: zhCN.updateTitle,
      message: zhCN.updateAvailable.replace('{version}', version),
      buttons: [zhCN.downloadUpdate, zhCN.later],
      defaultId: 0,
      cancelId: 1,
    })
    if (result.response === 0) void autoUpdater.downloadUpdate()
  }

  autoUpdater.on('update-available', info => {
    publish({ state: 'available', version: info.version })
    void offerUpdate(info.version)
  })
  autoUpdater.on('download-progress', progress => {
    publish({ state: 'downloading', percent: Math.max(0, Math.min(100, progress.percent)) })
  })
  autoUpdater.on('update-downloaded', info => {
    publish({ state: 'downloaded', version: info.version })
    void showMessage({
      type: 'info',
      title: zhCN.updateTitle,
      message: zhCN.updateDownloaded.replace('{version}', info.version),
      buttons: [zhCN.restartAndInstall, zhCN.installLater],
      defaultId: 0,
      cancelId: 1,
    }).then(async result => {
      if (result.response !== 0) return
      await beforeQuitAndInstall()
      autoUpdater.quitAndInstall()
    })
  })
  autoUpdater.on('error', error => {
    publish({ state: 'error', message: errorMessage(error) })
    if (isMacSignatureError(error)) {
      void openDownloadPage()
      return
    }
    if (!isWindowsLockError(error)) return
    void clearPendingUpdateCache().then(() => showMessage({
      type: 'warning',
      title: zhCN.updateTitle,
      message: zhCN.updateFileLocked,
      buttons: [zhCN.retry, zhCN.cancel],
      defaultId: 0,
      cancelId: 1,
    })).then(result => {
      if (result.response === 0) void checkForUpdates(true)
    })
  })

  async function checkForUpdates(manual = true): Promise<UpdateStatus> {
    manualCheck = manual
    if (!app.isPackaged) return publish({ state: 'development' })
    if (checking) return lastStatus
    checking = true
    try {
      try {
        await autoUpdater.checkForUpdates()
        return lastStatus
      } catch (error) {
        if (feedIndex !== 0) return publish({ state: 'error', message: errorMessage(error) })
        feedIndex = 1
        autoUpdater.setFeedURL({ provider: 'generic', url: UPDATE_FEEDS[feedIndex] })
        try {
          await autoUpdater.checkForUpdates()
          return lastStatus
        } catch (fallbackError) {
          return publish({ state: 'error', message: errorMessage(fallbackError) })
        }
      }
    } catch (error) {
      return publish({ state: 'error', message: errorMessage(error) })
    } finally {
      checking = false
    }
  }

  return { checkForUpdates }
}
