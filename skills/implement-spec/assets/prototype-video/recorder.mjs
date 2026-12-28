// octo-lite's one round video recorder (octo-lite #delivery-round-video), which every prototype worker runs and none
// writes for its lane. It reads the screen's mockup file, loads its route on the worker's running prototype, and
// reaches each walkthrough step by its actions as Spec Chat does (mockups #prototype-steps), as a person would, at the
// pace of Stageshow's motion rules: the cursor, on a phone a touch, travels to each part an action names, the page
// first scrolling the whole part into view and out from under any part over it, rests on its middle so its hover shows,
// and does that action there, judged with the hover it will have, on what Spec Chat acts on
// (#delivery-round-video-actions): it presses, holds, carries, right-clicks, picks an option, or only rests, with a mark
// wherever it pressed, types one key at a time, and presses a key with its cap showing. Each change plays at the
// product's own speed and each step's result holds before the next.
// A screen with one state holds no walkthrough, so its mockup records as one still screen (mockup.mjs).
// It checks the video as it records it, each action on a part against the frames the video shows at it (check.mjs),
// and keeps every viewport's, with captions timed to its own frames, where Spec Chat reads them (mockups
// #round-video-store), only once all pass, each named by the commit of the prototype code it recorded: the head of the
// worktree it runs in, the worker's, which runs the prototype, never the head of the folder holding the mockup file,
// which a lane's spec-only commit moves past that code. A route that shows only to a signed-in user opens signed in by
// the sign-in setup the worker passes (`--setup`): a module whose default export, an async function, takes a page of
// each viewport's browser and the prototype address, and signs that browser in there before the route loads, off the
// video.

import { execFileSync } from 'node:child_process'
import { mkdirSync, readFileSync, realpathSync, renameSync, rmSync, writeFileSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { pathToFileURL } from 'node:url'
import { parseArgs } from 'node:util'
import { driver, launch } from './browser.mjs'
import { crop, shows, verify } from './check.mjs'
import { KEYS, walkthrough } from './mockup.mjs'
import { ARROW, EDGE, MARK, TOUCH, overlay } from './overlay.mjs'
import { LONG_PRESS, heldTouch } from './touch.mjs'

const USAGE = 'usage: prototype-video <mockup.html> <prototype-address> [--viewport desktop|phone]... [--spool <mockup>.review]'
  + ' [--setup <sign-in module>]'
// The sizes Spec Chat frames a prototype at (mockups #frame-viewports).
const VIEWPORTS = { desktop: { width: 1440, height: 900 }, phone: { width: 390, height: 844 } }
// Stageshow motion.md, Pace and easing: travel's curve, and a person's timing in ms.
const TRAVEL = [0.45, 0, 0.1, 1]
const PACE = { open: 1200, reach: 500, rest: 400, press: 90, key: 90, hold: 1400, last: 2200 }
// Stageshow's act.key, in ms: its cap shows this long before the key goes down, the key stays down this long, and the
// cap stays this long over what the key does.
const CAP = { show: 180, down: 140, linger: 600 }
// How far, in px, a press still down sets off as a drag starts, past the browser's own threshold.
const LIFT = 12
// How long, in ms, a part may take to show and take a press, however loaded the box.
const WAIT = { part: 30000 }
// What acts of its own when pressed, as Spec Chat tells a press through a prototype from a click on nothing that acts
// (its runtime's PROTOTYPE_ACTS).
const ACTS = 'a[href],button,input,select,textarea,label,summary,[role=button],[role=link],[role=tab],[role=menuitem],'
  + '[role=checkbox],[role=radio],[role=switch],[contenteditable]'

const sleep = ms => new Promise(done => setTimeout(done, ms))

export async function main(argv) {
  let args
  try {
    args = parseArgs({ args: argv, allowPositionals: true, options: { viewport: { type: 'string', multiple: true },
      spool: { type: 'string' }, setup: { type: 'string' } } })
  } catch (e) {
    return fail(`${e.message}\n${USAGE}`, 2)
  }
  const [mockup, address, ...extra] = args.positionals
  const viewports = args.values.viewport ?? ['desktop']
  const unknown = viewports.find(viewport => !VIEWPORTS[viewport])
  if (!mockup || !address || extra.length || unknown) return fail(unknown ? `no viewport "${unknown}"\n${USAGE}` : USAGE, 2)
  let browser
  let files = []
  try {
    const setup = args.values.setup && (await import(pathToFileURL(resolve(args.values.setup)).href)).default
    browser = await launch()
    const { route, steps } = await walkthrough(browser, readFileSync(mockup, 'utf8'))
    const commit = execFileSync('git', ['rev-parse', 'HEAD'], { encoding: 'utf8' }).trim()
    const url = new URL(route.replace(/^\/+/, ''), address.replace(/\/*$/, '/')).href
    const videos = join(args.values.spool ?? `${realpathSync(mockup)}.review`, 'videos')
    files = viewports.map(viewport => ({ viewport, part: join(videos, `.${commit}-${viewport}.part.webm`), name: join(videos, `${commit}-${viewport}`) }))
    mkdirSync(videos, { recursive: true })
    const signIn = args.values.setup && (async page => setup(page, address))
    for (const file of files) file.captions = await record(browser, url, steps, file.viewport, file.part, signIn)
    for (const { part, name, captions } of files) {
      writeFileSync(`${name}.vtt`, captions)
      renameSync(part, `${name}.webm`)
      console.log(`${name}.webm`)
    }
  } catch (e) {
    for (const { part } of files) rmSync(part, { force: true })
    fail(e.message, 1)
  } finally {
    await browser?.close()
  }
}

function fail(message, code) {
  console.error(`prototype-video: ${message}`)
  process.exitCode = code
}

// One viewport's video into `file`, each action checked as it plays, its browser first signed in by `signIn`; returns
// its captions.
async function record(browser, url, steps, viewport, file, signIn) {
  const size = VIEWPORTS[viewport]
  const touch = viewport === 'phone'
  const { jpegjs } = driver('lib/utilsBundle')
  const context = await browser.newContext({ viewport: size, ...(touch && { isMobile: true, hasTouch: true }) })
  try {
    // The pointer the overlay draws (overlay.mjs): where it is, whether a phone's finger is on the screen, since when a
    // press is down, where and when the last let go, and the cap of the key pressed. The video opens on the first step's
    // finished screen, the cursor resting below the middle of it; a phone's finger is on the screen from when it
    // reaches a part until it lets go of it, or reaches the next.
    const pointer = { x: Math.round(size.width * 0.62), y: Math.round(size.height * 0.68), finger: false, down: null, lifted: null, key: null }
    const now = () => ({
      ...pointer,
      down: pointer.down === null ? null : Date.now() - pointer.down,
      lifted: pointer.lifted && { x: pointer.lifted.x, y: pointer.lifted.y, since: Date.now() - pointer.lifted.at },
    })
    await context.exposeBinding('octoLiteRecorder', now)
    await context.addInitScript(overlay, { ARROW, EDGE, MARK, TOUCH, touch })
    const page = await context.newPage()
    await signIn?.(page).catch(e => {
      throw new Error(`the sign-in setup fails at the ${viewport} viewport: ${e.message}`)
    })
    // The fetches the page has sent that have not answered yet, which each step's result may wait on (settle); an event
    // stream answers for as long as the page reads it, so none counts once it starts, as annotateanything's QA settle
    // never counts one busy (jev-capture #jc-ac-settle).
    const pending = new Set()
    page.on('request', request => ['fetch', 'xhr'].includes(request.resourceType()) && pending.add(request))
    for (const end of ['requestfinished', 'requestfailed']) page.on(end, request => pending.delete(request))
    page.on('response', answer => /^text\/event-stream/i.test(answer.headers()['content-type'] ?? '')
      && pending.delete(answer.request()))
    // A document the action opens asks for the pointer as it starts, so one this misses still draws it.
    const show = () => page.evaluate(state => dispatchEvent(new CustomEvent('octo-lite-recorder', { detail: state })), now())
      .catch(() => {})
    // A phone's touches are the browser's own touch events, as Playwright's tap sends them, so one can stay down.
    const cdp = touch && await context.newCDPSession(page)
    const finger = (type, { x, y } = pointer) =>
      cdp.send('Input.dispatchTouchEvent', { type, touchPoints: /End|Cancel/.test(type) ? [] : [{ x, y }] })
    const mouse = (x, y) => page.mouse.move(x, y)
    let frames = []
    let first = null // the first frame's time, where the video's own timeline starts
    let latest = 0
    let held = null // the hold still down, let go before the next action
    let touched = null // on a phone, the touch a hold keeps down (hold)

    // Waits for a frame of the video, from now, that shows the pointer at its point, with `mark` its press mark too,
    // however long a loaded box takes the page to draw it. A screenshot waits for the page to draw the pointer as it is
    // now; once the overlay's own motion into it has ended, its mark's growth the longest, another shows what each frame
    // from then on shows: a step whose screen does not show it fails, naming the step and its viewport; else such a
    // frame comes, as the overlay keeps the page drawing.
    const seen = async (step, action, mark) => {
      const { x, y } = pointer
      const since = Date.now()
      const read = data => crop(jpegjs.decode(data, { useTArray: true, formatAsRGBA: true }), x, y)
      const screen = () => page.screenshot({ type: 'jpeg', quality: 90, caret: 'initial', timeout: 0 })
      await screen()
      await sleep(MARK.grow)
      verify(viewport, step.name, [{ action, crops: [read(await screen())], mark }])
      await until(() => {
        const frame = frames.splice(0).findLast(frame => frame.timestamp >= since) // the newest, as the pointer stays
        return frame && shows(viewport, read(frame.data), mark)
      })
    }

    // A phone's touch goes down to stay down, and the recorder sends the page what a phone's browser makes of it
    // (touch.mjs): held as long as a long press (`due`), it opens the part's menu (`long`), once; it moves as the native
    // drag of a part the page lets it drag, the touch then cancelled as a phone cancels a drag's, else as a touch, which
    // opens no menu; and it lets go by dropping what it drags, else by lifting. A page that leaves for another as it is
    // told so answers nothing.
    const hold = async () => {
      const inPage = await page.evaluateHandle(heldTouch)
      const tell = (what, { x, y }) => inPage.evaluate((held, { what, at }) => held[what](at), { what, at: { x, y } }).catch(() => {})
      await finger('touchStart')
      const since = Date.now()
      const from = { x: pointer.x, y: pointer.y }
      let still = true // neither long nor moved yet
      let drags = null
      return {
        due: () => still && Date.now() - since >= LONG_PRESS,
        long: async () => {
          await sleep(since + LONG_PRESS - Date.now())
          still = false
          await tell('longPress', from)
        },
        move: async (x, y) => {
          still = false
          if (drags === null) {
            drags = Boolean(await tell('dragStart', from))
            if (drags) await finger('touchCancel')
          }
          await (drags ? tell('dragOver', { x, y }) : finger('touchMove', { x, y }))
        },
        up: () => drags ? tell('drop', pointer) : finger('touchEnd'),
      }
    }

    // The pointer goes to the part `selector` names once it shows, the page first scrolling the whole part into view,
    // inside the frame and every scroller holding it, when any of it lies outside them, and rests on its middle, or the
    // middle of what the frame shows of a part larger than it (sight), in place of Stageshow's aim off a part's words,
    // so a part at the frame's edge is pressed inside the frame. When another part lies over that point, as a bar fixed
    // to the frame's edge, the page first scrolls the part to the middle of the frame, as far as the scrollers holding
    // it scroll; one that stays there fails the recording, named. The part shows once a press there lands on it, as Spec
    // Chat's click on it does, however the page hid it until then; a hover, which presses nothing, lands on it over a
    // link inside it too. The pointer rests there, judged again once it rests, as its hover may show a part over that
    // point, or the page, still drawing, may have moved the part; else it goes again. A press still down travels there
    // by `move`, first setting off toward where the part lies off the screen before the page scrolls it in, as a drag
    // starts, so what it lifts goes along; while it waits on the part to show, it stays still, on a phone a long press once
    // it has as long. A phone's tap hovers the
    // point before it presses there, so the mouse hovers it, the finger resting there as the cause of that hover.
    const reach = async (step, selector, doing, hover = false, move = !touch && mouse) => {
      const target = page.locator(selector).first()
      const look = (by, scroll) => target.evaluate(sight, scroll && Math.max(1, by - Date.now()),
        { timeout: Math.max(1, by - Date.now()) }).catch(() => null)
      let shown = false
      let setOff = false
      let over = null
      for (const by = Date.now() + WAIT.part; Date.now() < by;) {
        // A look waits for a part not in the page yet, which a touch held never does: its long press may be what puts the
        // part there.
        const absent = touched && !await target.count().catch(() => 0)
        let view = absent ? null : await look(by)
        shown ||= Boolean(view)
        if (view && (!view.whole || view.over)) {
          if (view.away && !setOff && pointer.down !== null) { // the pointer, on the screen, is never at that middle
            const [dx, dy] = [view.away.x - pointer.x, view.away.y - pointer.y]
            const off = LIFT / Math.hypot(dx, dy)
            await travel(pointer, { x: Math.round(pointer.x + dx * off), y: Math.round(pointer.y + dy * off) }, move)
            setOff = true
          }
          view = await look(by, true)
        }
        if (view) over = view.over // as it last showed: a look the deadline cuts short sees nothing
        const point = view && { x: view.x, y: view.y }
        if (!point || !await lands(target, point, hover)) {
          if (touched?.due()) await touched.long()
          await sleep(20)
          continue
        }
        if (move) {
          await travel(pointer, point, move)
        } else {
          if (pointer.finger) {
            pointer.finger = false // the finger leaves the part it rested on
            await show()
          }
          await sleep(PACE.reach)
          Object.assign(pointer, point, { finger: true })
          await show()
          await mouse(point.x, point.y)
        }
        await sleep(PACE.rest)
        if (await lands(target, point, hover)) return target
      }
      if (!shown) throw new Error(`step "${step.name}": nothing on the route matches "${selector}", or the first part it matches never shows`)
      if (over) throw new Error(`step "${step.name}": ${doing} on "${selector}" never lands on it at the ${viewport} viewport: `
        + `"${over}" lies over it as far as the page scrolls it`)
      throw new Error(`step "${step.name}": ${doing} on "${selector}" never lands on it: it does not show there `
        + 'or lets presses through, or another part lies over it or acts inside it')
    }

    // The press goes down where the pointer is, its mark drawn first, so the video shows both before the page answers
    // it, however long the page then takes to draw; with no button, the mark alone. It comes up as `up` lets go. A
    // tap's touch ends without waiting on a page busy with its start, as Playwright's tap does; one that `holds` stays
    // down as the touch a phone holds (hold).
    const press = async (step, label, button, holds) => {
      pointer.down = Date.now()
      await show()
      await seen(step, label, true)
      if (touch && holds) touched = await hold()
      const down = button && !touched && (touch ? finger('touchStart') : await page.mouse.down({ button }))
      return async () => {
        if (touched) await touched.up()
        else if (button && touch) await Promise.all([down, finger('touchEnd')])
        else if (button) await page.mouse.up({ button })
        touched = null
        await sleep(pointer.down + MARK.grow + MARK.full - Date.now())
        pointer.down = null
        pointer.lifted = { x: pointer.x, y: pointer.y, at: Date.now() }
        pointer.finger = false
        await show()
      }
    }

    // A hold lets go before the next action, and as the next step starts, which opens on what letting go does.
    const letGo = async () => {
      if (!held) return
      await held.up()
      held = null
      await settle(page, pending)
    }

    // A key, as Stageshow's act.key shows one: its cap shows, drawn by the page before it takes the key, so the video
    // shows the cap before what the key does however slow the page is to draw; then the key goes down and up on what has
    // focus, and the cap stays over what it does, then fades; the cursor rests where it was.
    const key = async name => {
      pointer.key = KEYS[name]
      await show()
      await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))))
      await sleep(CAP.show)
      await page.keyboard.down(name)
      await sleep(CAP.down)
      await page.keyboard.up(name)
      await settle(page, pending)
      await sleep(CAP.linger)
      pointer.key = null
      await show()
    }

    // One action, as a person does it (#delivery-round-video-actions); then the motion it starts ends, as Spec Chat waits
    // (mockups #prototype-steps).
    const act = async (step, action) => {
      await letGo()
      if (action.kind === 'key') return key(action.key)
      const hover = action.kind === 'hover'
      const target = await reach(step, action.selector, hover ? 'the pointer' : 'a press', hover)
      const label = {
        press: `press ${action.selector}`, type: `type into ${action.selector}`, menu: `open the menu of ${action.selector}`,
        hover: `hover ${action.selector}`, hold: `hold ${action.selector}${action.to ? ` to ${action.to}` : ''}`,
      }[action.kind]
      if (hover) return seen(step, label, false)
      // A select picks its option with no list open: the list a browser draws apart from the page shows in no recording.
      const select = action.kind === 'type' && await target.evaluate(el => el.localName === 'select')
      const holds = action.kind === 'hold' || (action.kind === 'menu' && touch)
      const up = await press(step, label, select ? null : action.kind === 'menu' && !touch ? 'right' : 'left', holds)
      if (select) {
        await target.selectOption(action.text)
      } else if (holds) {
        if (!action.to) {
          held = { step, label, up }
          await touched?.long()
          return settle(page, pending)
        }
        // Held until the part `data-to` names shows, then carried there still down and let go on it.
        await reach(step, action.to, 'letting go', false, touched ? touched.move : mouse)
        await show()
        await seen(step, label, true)
      } else {
        await sleep(PACE.press)
      }
      await up()
      if (action.kind === 'type' && !select) {
        await sleep(PACE.rest)
        if (await target.inputValue().catch(() => '')) await page.keyboard.press('ControlOrMeta+A')
        await page.keyboard.type(action.text, { delay: PACE.key })
      }
      await settle(page, pending)
    }

    await page.goto(url)
    await settle(page, pending)
    if (!touch) await page.mouse.move(pointer.x, pointer.y)
    const cues = []
    await page.screencast.start({ path: file, size, onFrame: frame => {
      frames.push(frame)
      first ??= frame.timestamp
      latest = frame.timestamp
    } })
    for (const [n, step] of steps.entries()) {
      cues.push({ step, at: Date.now() })
      if (!n) await sleep(PACE.open)
      await letGo()
      for (const action of step.actions) await act(step, action)
      await settle(page, pending) // a step the screen reaches on its own plays with the cursor at rest
      await sleep(n === steps.length - 1 ? PACE.last : PACE.hold)
      if (held) await seen(held.step, held.label, true) // a hold shows down for as long as it is down
      frames = []
    }
    // Every frame to the end of the last step reaches the video before it stops, so it holds that step's result.
    const end = Date.now()
    await until(() => latest >= end)
    await page.screencast.stop()
    return captions(cues, first, duration(file))
  } finally {
    await context.close()
  }
}

// What the frame shows of `part`, none while it has no box: whether it lies whole inside every scroller holding it a
// person can scroll, on each side it scrolls, and the frame, within a px of their edges as layout rounds; where its
// middle lies (`away`) when off the frame; and the middle of what shows of it, x and y, inside every box that clips it
// too, as one that hides what overflows it, which no person scrolls. The body is such a box only while html hides what
// overflows it, else CSS hands the body's overflow to the frame. It names, as a selector does, the part over that
// middle (`over`) when another lies there: the outermost box there not holding the part. With nothing of it showing,
// that middle lies off it, so none lies over it. A part inside an open shadow root reads as one in the document: the
// root's host holds what the root holds, and what lies at a point is read as the part's own root reads it (actsOn).
// With `ms`, when it lies not whole, the page first scrolls it smoothly to the middle of each of those scrollers it does
// not lie whole in once those inside have moved it, or of each, so of the frame, when it lies whole under another part,
// as far as each scrolls, the innermost first, moving no other box, then tells what shows; the scroll ends as each that
// moves ends, at once when none moves, as for a part larger than the frame already at its middle, and at the latest in
// `ms`.
async function sight(part, ms) {
  const box = part.getBoundingClientRect()
  if (!box.width || !box.height) return null
  const axes = [
    { from: 'left', to: 'right', overflow: 'overflowX', at: 'scrollLeft', length: 'scrollWidth', size: 'clientWidth' },
    { from: 'top', to: 'bottom', overflow: 'overflowY', at: 'scrollTop', length: 'scrollHeight', size: 'clientHeight' },
  ]
  const frame = { left: 0, top: 0, right: innerWidth, bottom: innerHeight }
  const shows = { ...frame }
  const scrollers = []
  const root = document.documentElement
  const end = getComputedStyle(root).overflow === 'visible' ? document.body : root
  const up = el => el.parentElement ?? el.getRootNode().host
  const holders = []
  for (let el = up(part); el; el = up(el)) holders.push(el)
  for (const el of holders) {
    if (el === end) break
    const style = getComputedStyle(el)
    const { left, top } = el.getBoundingClientRect()
    const sides = { left: left + el.clientLeft, top: top + el.clientTop }
    Object.assign(sides, { right: sides.left + el.clientWidth, bottom: sides.top + el.clientHeight })
    const scrolls = axes.filter(axis => /auto|scroll/.test(style[axis.overflow]))
    if (scrolls.length) scrollers.push({ el, sides, axes: scrolls })
    for (const { from, to, overflow } of axes) {
      if (style[overflow] === 'visible') continue
      shows[from] = Math.max(shows[from], sides[from])
      shows[to] = Math.min(shows[to], sides[to])
    }
  }
  scrollers.push({ el: document.scrollingElement, sides: frame, axes })
  const inside = ({ sides, axes }, moved = { left: 0, top: 0 }) =>
    axes.every(({ from, to }) => box[from] - moved[from] >= sides[from] - 1 && box[to] - moved[from] <= sides[to] + 1)
  const whole = scrollers.every(scroller => inside(scroller))
  const seen = { left: Math.max(box.left, shows.left), right: Math.min(box.right, shows.right),
    top: Math.max(box.top, shows.top), bottom: Math.min(box.bottom, shows.bottom) }
  const x = Math.round((seen.left + seen.right) / 2)
  const y = Math.round((seen.top + seen.bottom) / 2)
  let over = seen.left < seen.right && seen.top < seen.bottom ? part.getRootNode().elementFromPoint(x, y) : null
  if (over && (part.contains(over) || holders.includes(over))) over = null
  while (over && !holders.includes(up(over))) over = up(over)
  if (ms && (!whole || over)) {
    const moved = { left: 0, top: 0 } // how far the scrollers inside one move the part
    const ends = []
    for (const scroller of scrollers) {
      if (!(whole && over) && inside(scroller, moved)) continue
      const { el, sides, axes } = scroller
      const by = {}
      for (const { from, to, at, length, size } of axes) {
        const off = (box[from] + box[to] - sides[from] - sides[to]) / 2 - moved[from]
        by[from] = Math.round(Math.max(-el[at], Math.min(el[length] - el[size] - el[at], off)))
        moved[from] += by[from]
      }
      if (!by.left && !by.top) continue
      const on = el === document.scrollingElement ? document : el
      ends.push(new Promise(done => on.addEventListener('scrollend', done, { once: true })))
      el.scrollBy({ ...by, behavior: 'smooth' })
    }
    await Promise.race([Promise.all(ends), new Promise(done => setTimeout(done, ms))])
    return sight(part)
  }
  const middle = { x: (box.left + box.right) / 2, y: (box.top + box.bottom) / 2 }
  return {
    whole,
    away: middle.x < 0 || middle.y < 0 || middle.x >= innerWidth || middle.y >= innerHeight ? middle : null,
    x,
    y,
    over: over && over.localName + (over.id ? `#${over.id}` : '') + [...over.classList].map(name => `.${name}`).join(''),
  }
}

function lands(target, point, hover) {
  return target.evaluate(actsOn, { ...point, acts: hover ? null : ACTS })
}

// Whether the pointer at x, y acts on the part as Spec Chat's click on it does: what lies there is the part or inside
// it, with nothing between that acts of its own, unless `acts` is none, as for a hover, which presses nothing. What
// lies there is read as the part's own root reads it, the document or the open shadow root holding the part, as the
// document reads a part in it: a shadow root inside that root reads as its host.
function actsOn(part, { x, y, acts }) {
  const hit = part.getRootNode().elementFromPoint(x, y)
  const own = acts && hit?.closest(acts)
  return Boolean(hit && part.contains(hit) && (!own || own === part || !part.contains(own)))
}

async function until(done, ms = Infinity) {
  for (const by = Date.now() + ms; !await done() && Date.now() < by;) await sleep(20)
}

// The pointer travels on a slight arc, departing and arriving softly, in more time the further it goes.
async function travel(from, to, move) {
  const dx = to.x - from.x
  const dy = to.y - from.y
  const ms = Math.min(1100, 420 + Math.hypot(dx, dy) * 0.45)
  const begun = Date.now()
  for (let t = 0; t < 1;) {
    await sleep(12)
    t = Math.min(1, (Date.now() - begun) / ms)
    const along = ease(t)
    const bow = Math.sin(Math.PI * along) * 0.06
    await move(...(t < 1 ? [from.x + dx * along - dy * bow, from.y + dy * along + dx * bow] : [to.x, to.y]))
  }
  Object.assign(from, to)
}

function ease(t) {
  const [x1, y1, x2, y2] = TRAVEL
  const curve = (a, b, u) => 3 * a * u * (1 - u) ** 2 + 3 * b * u * u * (1 - u) + u ** 3
  let [lo, hi] = [0, 1]
  for (let i = 0; i < 30; i++) {
    const mid = (lo + hi) / 2
    if (curve(x1, x2, mid) < t) lo = mid
    else hi = mid
  }
  return curve(y1, y2, (lo + hi) / 2)
}

// As Spec Chat's frames settle: a page an action opens loads, the fetches still `pending` answer, fonts arrive, and each
// finite motion the page started ends; then again while an answer, once drawn, sent another, as a step's result comes
// back over several slow answers, until all have answered or the wait a part has ends.
async function settle(page, pending) {
  await sleep(50)
  const by = Date.now() + WAIT.part
  const answered = () => pending.size === 0
  for (let tries = 0; ;) {
    await until(answered, by - Date.now())
    try {
      await page.waitForLoadState()
      await page.evaluate(async () => {
        await document.fonts.ready
        await new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))
        const moving = document.getAnimations()
          .filter(a => a.id !== 'octo-lite-recorder' && Number.isFinite(a.effect?.getComputedTiming().endTime))
        await Promise.race([Promise.all(moving.map(a => a.finished.catch(() => {}))), new Promise(done => setTimeout(done, 5000))])
      })
    } catch (e) {
      if (tries++) throw e // the page the action opened replaced the one asked; asked once more
      continue
    }
    if (answered() || Date.now() >= by) return
  }
}

// The video's length in ms, as Playwright's encoder writes it in the Segment Info of its Matroska file (Duration), its
// time starting at its first frame.
function duration(file) {
  const data = readFileSync(file)
  const vint = at => {
    let n = 1
    while (n < 8 && !(data[at] & (0x80 >> (n - 1)))) n++
    let value = data[at] & (0xff >> n)
    for (let i = 1; i < n; i++) value = value * 256 + data[at + i]
    return { n, value }
  }
  const info = { scale: 1e6 }
  for (let at = 0; at < data.length && info.length === undefined;) {
    const id = vint(at)
    const size = vint(at + id.n)
    const body = at + id.n + size.n
    const element = data.readUIntBE(at, id.n)
    if (element === 0x18538067 || element === 0x1549a966) { // Segment and Info, read inside
      at = body
      continue
    }
    if (element === 0x2ad7b1) info.scale = data.readUIntBE(body, size.value)
    if (element === 0x4489) info.length = size.value === 4 ? data.readFloatBE(body) : data.readDoubleBE(body)
    at = body + size.value
  }
  return info.length * info.scale / 1e6
}

// mockups #round-video-store: the step captions, each timed on the video's own timeline, which starts at its first
// frame (`origin`), from its step's start to the next's, the last to the video's end.
function captions(cues, origin, length) {
  const time = ms => new Date(ms).toISOString().slice(11, 23)
  const text = caption => caption.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
  return ['WEBVTT', ...cues.map(({ step, at }, n) =>
    `${step.name}\n${time(n && at - origin)} --> ${time(n + 1 < cues.length ? cues[n + 1].at - origin : length)}\n${text(step.caption)}`)]
    .join('\n\n') + '\n'
}
