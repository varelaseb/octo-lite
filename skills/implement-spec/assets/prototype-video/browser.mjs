// The one way octo-lite's scripts find a browser driver and a browser, with nothing set by hand (install.spec.html
// #install-recorder): the round video recorder here, and the report skill's self-check and screen capture.

import { existsSync, readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { homedir } from 'node:os'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const require = createRequire(import.meta.url)
// The clone this file is in, whatever link it was reached through.
const CLONE = fileURLToPath(new URL('../../../..', import.meta.url))

// playwright-core, or its module `part`: of this clone, else of the clone the box's onboarding file names. Each clone's
// own packages only, never ones a folder above it holds.
export function driver(part = '') {
  const boxs = afterPull().slice(0, 1).map(script => dirname(dirname(script)))
  const installed = [CLONE, ...boxs].map(clone => join(clone, 'node_modules/playwright-core')).find(existsSync)
  if (!installed) throw new Error(`playwright-core is not installed: run ${installer()}`)
  return require(join(installed, part))
}

// The browser CHROME_PATH names, else the driver's own Chromium, as install-octo-lite installs it, else the box's Chrome.
export async function launch() {
  const { chromium } = driver()
  const { CHROME_PATH } = process.env
  try {
    return await chromium.launch(CHROME_PATH ? { executablePath: CHROME_PATH } : {})
  } catch (e) {
    if (!CHROME_PATH) {
      try {
        return await chromium.launch({ channel: 'chrome' })
      } catch {} // the driver's own Chromium is the one the installer installs, so its error is the one named
    }
    throw new Error(`no browser starts (${e.message.split('\n')[0]}): run ${installer()}, or set CHROME_PATH`)
  }
}

// The installer's own fix line, with the prefix and project it last ran with; with none published, the installer alone.
function installer() {
  return afterPull().filter(arg => arg !== '--after-pull').join(' ') || 'install-octo-lite'
}

// The after-pull step the installer publishes in the box's onboarding file (install.spec.html #install-after-pull), its
// first argument the installer in the clone the box runs from; empty with none.
function afterPull() {
  const onboarding = join(process.env.XDG_STATE_HOME || join(homedir(), '.local/state'), 'octo-lite/onboarding.toml')
  try {
    return JSON.parse(readFileSync(onboarding, 'utf8').match(/^after_pull = (.*)$/m)[1])
  } catch {
    return []
  }
}
