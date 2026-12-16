// The report skill's screen capture (SKILL.md, Pictures): node capture.mjs <url> <file.png> [--width 1280] [--dark]
// One page captured whole, top to bottom, at a desktop's width, into the report folder; the same browser as self-check.mjs.
// A page still loading after a minute is captured as it is; a page it cannot reach is no screen: it writes nothing and exits 1.
import { chromium, errors } from 'playwright-core'

const args = process.argv.slice(2), [url, file] = args.filter(a => !a.startsWith('--') && !/^\d+$/.test(a))
if (!url || !file) { console.error('usage: node capture.mjs <url> <file.png> [--width 1280] [--dark]'); process.exit(2) }
const width = Number(args[args.indexOf('--width') + 1]) || 1280
const browser = await chromium.launch(process.env.CHROME_PATH ? { executablePath: process.env.CHROME_PATH } : {})
const page = await browser.newPage({ viewport: { width, height: 800 }, colorScheme: args.includes('--dark') ? 'dark' : 'light' })
try { await page.goto(url, { waitUntil: 'networkidle', timeout: 60000 }) } catch (e) {
  console.error(e.message.split('\n')[0])
  if (!(e instanceof errors.TimeoutError)) { await browser.close(); process.exit(1) }
}
await page.screenshot({ path: file, fullPage: true })
await browser.close()
console.log(file)
