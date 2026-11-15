// Local dashboard QA helper: run Playwright flows on the shared ego lite instance.
//
// ego lite is the only browser on this machine (user directive 2026-11-07).
// These scripts only exercise localhost dashboard pages, so they connect over
// CDP to the running ego instance and open a background-free tab of their own;
// only when ego is unreachable do they fall back to a throwaway headless Chrome.
//
// TMALL_LOCAL_BROWSER=chrome forces the old headless path.
const { chromium } = require('playwright');
const { spawn } = require('child_process');
const fs = require('fs');

const EGO_EXE = process.env.TMALL_EGO_EXE || 'C:\\Program Files\\Citro Labs\\ego lite\\Application\\ego.exe';

function egoPort() {
  return Number(process.env.TMALL_EGO_APP_PORT || 9222);
}

// ego lite is the only allowed browser: start the app itself instead of a
// throwaway Chrome when the debug port is closed.
async function startEgo(port) {
  if (!fs.existsSync(EGO_EXE)) return false;
  try {
    const child = spawn(EGO_EXE, [`--remote-debugging-port=${port}`, '--restore-last-session'], {
      detached: true,
      stdio: 'ignore',
    });
    child.unref();
  } catch {
    return false;
  }
  const deadline = Date.now() + 20000;
  while (Date.now() < deadline) {
    await new Promise((r) => setTimeout(r, 500));
    if (await probeEgoPorts()) return true;
  }
  return false;
}

async function probeEgoPorts() {
  const ports = [Number(process.env.TMALL_EGO_APP_PORT || 9222)];
  for (const port of ports) {
    try {
      const res = await fetch(`http://127.0.0.1:${port}/json/version`, { signal: AbortSignal.timeout(1200) });
      if (res.ok) return port;
    } catch {
      // not listening
    }
  }
  return null;
}

async function launchLocalBrowser({ executablePath, headless = true } = {}) {
  const forceChrome = String(process.env.TMALL_LOCAL_BROWSER || '').toLowerCase() === 'chrome';
  let port = forceChrome ? null : await probeEgoPorts();
  if (!port && !forceChrome && (await startEgo(egoPort()))) port = egoPort();
  if (port) {
    const browser = await chromium.connectOverCDP(`http://127.0.0.1:${port}`);
    const context = browser.contexts()[0] || (await browser.newContext());
    const opened = [];
    const wrapper = {
      mode: 'ego',
      endpoint: `http://127.0.0.1:${port}`,
      async newPage(options = {}) {
        const page = await context.newPage();
        if (options.viewport) await page.setViewportSize(options.viewport);
        opened.push(page);
        return page;
      },
      async close() {
        for (const page of opened) await page.close().catch(() => {});
        await browser.close().catch(() => {});
      },
    };
    return wrapper;
  }
  const browser = await chromium.launch({ executablePath, headless });
  return {
    mode: 'chrome',
    newPage: (options = {}) => browser.newPage(options),
    close: () => browser.close(),
  };
}

module.exports = { launchLocalBrowser };
