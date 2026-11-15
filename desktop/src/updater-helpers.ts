import { win32 } from 'node:path'

interface ErrorWithCode {
  code?: unknown
  message?: unknown
}

export function isWindowsLockError(error: unknown): boolean {
  if (!error || typeof error !== 'object') return false
  const candidate = error as ErrorWithCode
  const code = typeof candidate.code === 'string' ? candidate.code.toUpperCase() : ''
  if (['EBUSY', 'EPERM', 'EACCES'].includes(code)) return true
  const message = typeof candidate.message === 'string' ? candidate.message.toLowerCase() : ''
  return message.includes('resource busy') || message.includes('file is being used') || message.includes('access is denied')
}

export type MacSignatureKind = 'adhoc' | 'developer-id' | 'unsigned' | 'unknown'

// codesign 把诊断信息写到 stderr，这里只做纯文本判定，便于单测。
export function parseCodesignSignature(output: string): MacSignatureKind {
  const text = output.toLowerCase()
  if (text.includes('signature=adhoc')) return 'adhoc'
  if (text.includes('authority=developer id application')) return 'developer-id'
  if (text.includes('code object is not signed at all')) return 'unsigned'
  return 'unknown'
}

// Squirrel.Mac 用运行中 App 的 designated requirement 校验新包，
// ad-hoc 签名的 DR 绑死 cdhash，任何新版本都过不了，只能引导手动下载。
export function isMacSignatureError(error: unknown, platform: NodeJS.Platform = process.platform): boolean {
  if (platform !== 'darwin') return false
  if (!error || typeof error !== 'object') return false
  const candidate = error as ErrorWithCode
  const message = typeof candidate.message === 'string' ? candidate.message.toLowerCase() : ''
  return [
    'code signature',
    'did not pass validation',
    'code failed to satisfy',
    'signature validation',
    'sqrl',
  ].some(hint => message.includes(hint))
}

export function pendingUpdateDirectories(
  environment: NodeJS.ProcessEnv = process.env,
  platform: NodeJS.Platform = process.platform,
): string[] {
  if (platform !== 'win32') return []
  const directories: string[] = []
  if (environment.LOCALAPPDATA) {
    directories.push(win32.join(environment.LOCALAPPDATA, 'TmallDashboard-updater', 'pending'))
  }
  if (environment.APPDATA) {
    directories.push(win32.join(environment.APPDATA, 'TmallDashboard', 'updater', 'pending'))
  }
  return directories
}
