// A prototype mockup file's route and walkthrough, read as Spec Chat reads them (mockups #prototype-file,
// #prototype-steps, #markup-steps): the browser parses the file and its DOM is read as Spec Chat's walkthroughOf reads
// it, for the route in <meta name="mockup-prototype"> and each [data-step] of [data-mockup-steps] with its caption,
// its text outside its lists, and the actions that reach it from the step before, the items of a list in it, each
// Spec Chat's step action (mockups #prototype-step-actions) with the selector of the part it acts on: data-press,
// data-type with data-text, data-hold with an optional data-to, data-menu, and data-hover; or data-key, which names a
// key, not a part (mockups #step-action-key). Each may name in data-viewport the one viewport it is for.
// An action the recorder does not know, a key Spec Chat's key action does not list, or a viewport it does not frame,
// fails here, naming its step and the action, key, or viewport, before any recording starts (octo-lite
// #delivery-round-video), so no video skips one.
// A screen with one state holds no walkthrough (mockups #walkthrough), so a viewport with no step, the file's or left
// for it, gets one step the route reaches as it loads, named and captioned by the screen's name, its <title> before
// Spec Chat's " - mockup" (octo-lite #delivery-round-video): the recorder holds it as a last step's result, one still
// screen.

// The keys Spec Chat's key action lists (mockups #step-action-key), each with the cap Stageshow's act.key shows for it.
export const KEYS = { Escape: 'esc' }

// The sizes Spec Chat frames a prototype at (mockups #frame-viewports).
export const VIEWPORTS = { desktop: { width: 1440, height: 900 }, phone: { width: 390, height: 844 } }

// The steps of one viewport's video: each with its actions for that viewport, without a step whose every action is for
// the other (mockups #prototype-steps); with none, the still screen of the screen's `name`.
export function stepsAt({ name, steps }, viewport) {
  const left = steps
    .map(step => ({ ...step, actions: step.actions.filter(action => (action.viewport ?? viewport) === viewport) }))
    .filter((step, n) => step.actions.length || !steps[n].actions.length)
  return left.length ? left : [{ name, caption: name, actions: [] }]
}

export async function walkthrough(browser, html) {
  const page = await browser.newPage()
  let read
  try {
    read = await page.evaluate(readSteps, html)
  } finally {
    await page.close()
  }
  if (!read.route) throw new Error('the mockup file names no route in <meta name="mockup-prototype">')
  for (const step of read.steps) {
    const unknown = step.actions.find(action => action.unknown)
    if (unknown) throw new Error(`step "${step.name}" is reached by the action "${unknown.unknown}", which the recorder does not know`)
    const key = step.actions.find(action => action.kind === 'key' && !Object.hasOwn(KEYS, action.key))
    if (key) throw new Error(`step "${step.name}" is reached by the key "${key.key}", which Spec Chat's key action does not list`)
    const other = step.actions.find(action => action.viewport !== null && !Object.hasOwn(VIEWPORTS, action.viewport))
    if (other) throw new Error(`step "${step.name}" has an action for the viewport "${other.viewport}", which Spec Chat does not frame`)
  }
  return read
}

// Runs in the browser, which parses the file as Spec Chat's page does.
function readSteps(html) {
  const doc = new DOMParser().parseFromString(html, 'text/html')
  const text = (node, skip) => {
    const parts = []
    const walk = parent => {
      for (const child of parent.childNodes) {
        if (child.nodeType === 3) parts.push(child.nodeValue)
        else if (child.nodeType === 1 && !child.matches(skip)) walk(child)
      }
    }
    walk(node)
    return parts.join('').split(/\s+/).filter(Boolean).join(' ')
  }
  const kinds = ['press', 'type', 'hold', 'menu', 'hover', 'key']
  const action = el => {
    const kind = kinds.find(kind => el.hasAttribute(`data-${kind}`))
    if (!kind) return { unknown: el.getAttributeNames().find(name => name.startsWith('data-') && name !== 'data-viewport')?.slice(5) || text(el, 'script,style') || `<${el.localName}>` }
    const value = el.getAttribute(`data-${kind}`).trim()
    const viewport = el.getAttribute('data-viewport')
    if (kind === 'key') return { kind, viewport, key: value }
    return { kind, viewport, selector: value, text: el.getAttribute('data-text') || '', to: el.getAttribute('data-to')?.trim() || null }
  }
  const list = doc.querySelector('[data-mockup-steps]')
  return {
    route: doc.querySelector('meta[name="mockup-prototype"]')?.content.trim(),
    name: doc.title.replace(/ - mockup$/, ''),
    steps: list ? [...list.querySelectorAll('[data-step]')].map(item => ({
      name: item.getAttribute('data-step').trim(),
      caption: text(item, 'script,style,ul,ol'),
      actions: [...item.querySelectorAll(`:is(ul, ol) > li, ${kinds.map(kind => `[data-${kind}]`)}`)].map(action)
        .filter(a => a.unknown || a.key || a.selector),
    })).filter(step => step.name) : [],
  }
}
