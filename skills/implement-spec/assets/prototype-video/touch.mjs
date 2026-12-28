// What a phone's browser makes of a touch held down, which Chromium makes of no touch a driver sends it: a long press
// that opens the part's menu, and the native drag of a part it drags. No switch gives both: its touch drag setting
// changes nothing for a driver's touch, and the touch it emulates from a mouse, which does make a long press, either
// never drags or drags a held card in place of opening its menu, on a timer of its own that a loaded box outruns. So the
// recorder sends the page these events as Spec Chat's phone frame does (mockups #prototype-step-actions; its runtime's
// pressDown, carryTo, and release), so one step has one result in both; the touch itself stays the browser's own.

// How long, in ms, a touch held still takes to open its part's menu, as Spec Chat's frame holds it.
export const LONG_PRESS = 500

// Runs in the page just before the touch goes down, and answers for that one touch.
export function heldTouch() {
  let start = null // its touchstart, whose default the page may prevent
  let path = [] // what it went down on, innermost first
  let long = false
  let drag = null
  const over = new AbortController()
  const options = { capture: true, signal: over.signal }
  addEventListener('touchstart', e => {
    start = e
    path = e.composedPath()
  }, { ...options, once: true, passive: true })
  // Letting go after a long press clicks nothing: the browser taps for no touchend prevented.
  addEventListener('touchend', e => {
    if (long) e.preventDefault()
    over.abort()
  }, { ...options, passive: false })
  addEventListener('touchcancel', () => over.abort(), options)

  // What lies at a point, inside open shadow roots too.
  const partAt = ({ x, y }) => {
    let el = null
    for (let root = document; root;) {
      const hit = root.elementFromPoint(x, y)
      if (!hit || hit === el) break
      el = hit
      root = el.shadowRoot
    }
    return el ?? document.documentElement
  }
  // True when the page did not prevent the event's default.
  const fire = (target, type, { x, y }, more) => target.dispatchEvent(new (type === 'contextmenu' ? PointerEvent : DragEvent)(type,
    { bubbles: true, cancelable: true, composed: true, view: window, clientX: x, clientY: y, ...more }))
  const dragOver = at => {
    const { source, dataTransfer, part: was } = drag
    const part = partAt(at)
    fire(source, 'drag', at, { dataTransfer })
    if (part !== was) {
      fire(part, 'dragenter', at, { dataTransfer, relatedTarget: was })
      if (was) fire(was, 'dragleave', at, { dataTransfer, relatedTarget: part })
    }
    drag.part = part
    drag.drops = !fire(part, 'dragover', at, { dataTransfer }) // a part that takes the drop says so
  }
  return {
    longPress(at) {
      if (!path.length) return
      long = true
      fire(path[0], 'contextmenu', at, { pointerId: 1, pointerType: 'touch', isPrimary: true, button: 2 })
    },
    // Whether the touch, as it first moves, starts a drag: it went down in a part the browser drags, and the page
    // prevents neither its touchstart nor the dragstart.
    dragStart(at) {
      const source = start && !start.defaultPrevented && path.find(el => el.draggable)
      const dataTransfer = new DataTransfer()
      if (!source || !fire(source, 'dragstart', at, { dataTransfer })) return false
      drag = { source, dataTransfer, part: null, drops: false }
      return true
    },
    dragOver,
    // Dropped on what lies there now, as a browser asks of it until the drop.
    drop(at) {
      dragOver(at)
      const { source, dataTransfer, part, drops } = drag
      fire(part, drops ? 'drop' : 'dragleave', at, { dataTransfer })
      fire(source, 'dragend', at, { dataTransfer })
    },
  }
}
