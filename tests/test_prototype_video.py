"""octo-lite's round video recorder fails a recording that would skip a step or hide a press, naming the step, and
records real use of a prototype, each step action as a person does it. Spec: spec/domains/octo-lite.spec.html
#delivery-round-video, #delivery-round-video-actions; criteria #acceptance-video-unknown-action, -check, -drag, -hold,
-hold-slide, -menu, -hover, -hover-links, -edge, -scroll-whole, -covered, -covered-fail, -key, -signed-in, -select, -busy,
-length, -stepless, -commit, -viewport, and -viewport-only. The recorder reads a mockup file in its browser, so these tests need its pinned driver
and browser, as the installer adds them (install.spec.html #install-recorder): run `npm ci &&
PLAYWRIGHT_SKIP_BROWSER_GC=1 npx playwright-core install chromium` at the clone root once per clone. The check reads
crops of frames the recorder recorded, kept as fixtures."""

from __future__ import annotations

import functools
import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from tests import progress

ROOT = Path(__file__).resolve().parents[1]
RECORDER = ROOT / "skills" / "implement-spec" / "assets" / "prototype-video"
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "prototype-video"

# Valid HTML a hand-written parser misreads: each item's end tag implied, a named entity in a caption.
MOCKUP = """<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="mockup-prototype" content="/plan/week">
<title>Week plan - mockup</title>
<ol data-mockup-steps>
<li data-step="week">The week with its open cards
<li data-step="planned" data-illustrates="plan-drop">The card sits on Tuesday &rarr; planned<ul><li data-press=".card"><li data-drag=".card" data-to=".day[data-day=tue]"></ul>
</ol>
"""

# The fixture site's week: its card opens Tuesday, whose link leads back. A trailing button over the card's right removes
# it instead: on a desktop it shows only once the cursor rests on the card, on a phone always. Both presses open another
# page.
ROUND = """<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="mockup-prototype" content="/week/">
<title>Week - mockup</title>
<ol data-mockup-steps>
<li data-step="week">The week with Tuesday's card
<li data-step="day">Tuesday opens &rarr; its plan<ul><li data-press=".card"></ul>
<li data-step="back">Back to the week<ul><li data-press="a.back"></ul>
</ol>
"""

COVERED = """<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="mockup-prototype" content="/covered/">
<ol data-mockup-steps>
<li data-step="tile">A tile
<li data-step="open">The tile opens<ul><li data-press=".tile"></ul>
</ol>
"""

def mockup(route, *steps):
    """A prototype mockup file of the route whose walkthrough is the steps, each its name, caption, and actions."""
    items = "\n".join(f'<li data-step="{name}">{caption}' + (f"<ul>{actions}</ul>" if actions else "")
                      for name, caption, actions in steps)
    return (f'<!doctype html>\n<html lang="en">\n<meta charset="utf-8">\n<meta name="mockup-prototype" content="{route}">\n'
            f"<ol data-mockup-steps>\n{items}\n</ol>\n")


# Reads crops kept as binary PGM, one byte of luma a pixel, and hands each step's press to the check.
CHECK = """
import { readFileSync } from 'node:fs'
const [check, viewport, ...steps] = process.argv.slice(1)
const { verify } = await import(check)
const crop = file => {
  const data = readFileSync(file)
  const [header, size] = data.toString('latin1').match(/^P5\\s+(\\d+)\\s+\\d+\\s+255\\s/)
  return { size: Number(size), luma: data.subarray(header.length), off: new Uint8Array(size ** 2) }
}
for (const step of steps) {
  const [name, file] = step.split('=')
  verify(viewport, name, [{ action: 'press .card', crops: [crop(file)] }])
}
"""


# Runs the recorder on its arguments, logging each input it sends and every frame its video is made of, as its
# screencast hands them over, for the test's own lines after it to read: `inputs`, each mouse move, down, and up with
# its button, each touch, with its point and time, and each scroll a script asks of the page, as the recorder's look
# does, whether or not it can start; each touch, drag, menu, and click event the page gets, as `page:<type>`; `frames`;
# and helpers that read a frame at a point.
HARNESS = """
import { readdirSync, readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
const [dir, ...argv] = process.argv.slice(1)
const require = createRequire(`${dir}/recorder.mjs`)
const { chromium } = require('playwright-core')
const { jpegjs } = require('playwright-core/lib/utilsBundle')
const { SHAPES, crop, drawn } = await import(`${dir}/check.mjs`)
const { main } = await import(`${dir}/recorder.mjs`)
const frames = []
const inputs = []
const log = (type, { x, y }, more) => inputs.push({ type, x, y, at: Date.now(), ...more })
const launch = chromium.launch.bind(chromium)
chromium.launch = async options => {
  const browser = await launch(options)
  const newContext = browser.newContext.bind(browser)
  browser.newContext = async options => {
    const context = await newContext(options)
    await context.exposeBinding('harnessScroll', (source, name) => log('scroll', {}, { name }))
    await context.exposeBinding('harnessPage', (source, event) => inputs.push(event))
    await context.addInitScript(() => {
      for (const type of ['touchmove', 'touchend', 'touchcancel', 'dragstart', 'dragover', 'drop', 'dragend',
        'contextmenu', 'click']) {
        addEventListener(type, e => {
          const { clientX: x, clientY: y } = e.changedTouches?.[0] ?? e
          harnessPage({ type: `page:${type}`, x, y, at: Date.now() })
        }, { capture: true, passive: true })
      }
      for (const [on, names] of [[Element.prototype, ['scroll', 'scrollBy', 'scrollTo', 'scrollIntoView']],
        [window, ['scroll', 'scrollBy', 'scrollTo']]]) {
        for (const name of names) {
          const call = on[name]
          on[name] = function (...args) {
            harnessScroll(name)
            return call.apply(this, args)
          }
        }
      }
    })
    const newCDPSession = context.newCDPSession.bind(context)
    context.newCDPSession = async page => {
      const session = await newCDPSession(page)
      const send = session.send.bind(session)
      session.send = (method, params) => {
        if (method === 'Input.dispatchTouchEvent') {
          log(params.type, params.touchPoints[0] ?? inputs.findLast(input => input.type.startsWith('touch')))
        }
        return send(method, params)
      }
      return session
    }
    context.on('page', page => {
      const { mouse, screencast } = page
      let at = { x: 0, y: 0 }
      const [move, down, up] = [mouse.move, mouse.down, mouse.up].map(call => call.bind(mouse))
      mouse.move = (x, y, ...rest) => (at = { x, y }, log('move', at), move(x, y, ...rest))
      mouse.down = options => (log('down', at, { button: options?.button ?? 'left' }), down(options))
      mouse.up = options => (log('up', at, { button: options?.button ?? 'left' }), up(options))
      const { keyboard } = page
      const [keyDown, keyUp] = [keyboard.down, keyboard.up].map(call => call.bind(keyboard))
      keyboard.down = (key, ...rest) => (log('keyDown', at, { key }), keyDown(key, ...rest))
      keyboard.up = (key, ...rest) => (log('keyUp', at, { key }), keyUp(key, ...rest))
      const start = screencast.start.bind(screencast)
      screencast.start = ({ onFrame, ...rest }) =>
        start({ ...rest, onFrame: frame => (frames.push(frame), onFrame(frame)) })
    })
    return context
  }
  return browser
}
await main(argv)
const videos = `${argv[0]}.review/videos`
const of = type => inputs.filter(input => input.type === type)
const before = at => frames.findLast(frame => frame.timestamp < at)
const after = at => frames.find(frame => frame.timestamp > at)
const decode = frame => jpegjs.decode(frame.data, { useTArray: true, formatAsRGBA: true })
const shape = (frame, { x, y }, probes) => drawn(crop(decode(frame), x, y), probes)
const color = (frame, { x, y }) => {
  const { width, data } = decode(frame)
  const k = 4 * (Math.round(y) * width + Math.round(x))
  return [...data.subarray(k, k + 3)]
}
const like = (rgb, hex) => rgb.every((value, n) => Math.abs(value - parseInt(hex.slice(1 + 2 * n, 3 + 2 * n), 16)) < 48)
// What `read`, run with `arg` on a page holding a video and a canvas, reads of the spool's video `webm` at /video.webm.
const play = async (webm, read, arg) => {
  const browser = await launch()
  try {
    const page = await browser.newPage()
    await page.route('http://video.test/**', route => route.request().url().endsWith('.webm')
      ? route.fulfill({ path: `${videos}/${webm}`, contentType: 'video/webm' })
      : route.fulfill({ contentType: 'text/html', body: '<video muted></video><canvas></canvas>' }))
    await page.goto('http://video.test/')
    return await page.evaluate(read, arg)
  } finally {
    await browser.close()
  }
}
"""

# Whether any frame before the first hover shows the touch at the page's corner, where the page's own first hover at
# 0, 0 lands, by the probes on the frame there; and for each tap, whether the touch shows at its point in the last
# frame before the tap, and in the last frame before the next hover, or the video's last, once the finger has lifted.
TAPS = HARNESS + """
const corner = SHAPES.phone.cursor.filter(([dx, dy]) => dx >= 0 && dy >= 0)
const moves = of('move')
console.log(JSON.stringify({
  corner: frames.filter(frame => frame.timestamp < moves[0].at).some(frame => shape(frame, { x: 0, y: 0 }, corner)),
  taps: of('touchStart').map(tap => {
    const next = moves.find(move => move.at > tap.at)
    return {
      rested: shape(before(tap.at), tap, SHAPES.phone.cursor),
      after: shape(next ? before(next.at) : frames.at(-1), tap, SHAPES.phone.cursor),
    }
  }),
}))
"""

# Runs the recorder on its arguments with its clock, Date.now, standing still, so each wait it bounds (recorder.mjs
# WAIT) ends only on what it waits for, never on its bound.
STILL = """
const [dir, ...argv] = process.argv.slice(1)
const still = Date.now()
Date.now = () => still
const { main } = await import(`${dir}/recorder.mjs`)
await main(argv)
"""

class Site(ThreadingHTTPServer):
    """The fixture prototype, served on a free port; /answer?ms=N answers after N ms, as a slow fixture does, and
    /stream is an event stream that sends a message every 0.5 s until the page leaves."""

    class Handler(SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            url = urlsplit(self.path)
            if url.path == "/stream":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                try:
                    while True:
                        self.wfile.write(b"data: tick\n\n")
                        time.sleep(0.5)
                except OSError:
                    return
            if url.path != "/answer":
                return super().do_GET()
            time.sleep(int(parse_qs(url.query)["ms"][0]) / 1000)
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

    def __init__(self):
        super().__init__(("127.0.0.1", 0), functools.partial(self.Handler, directory=FIXTURES / "site"))
        threading.Thread(target=self.serve_forever, daemon=True).start()

    @property
    def address(self):
        return f"http://127.0.0.1:{self.server_address[1]}/"


class UnknownActionTest(unittest.TestCase):
    def test_unknown_action_fails_naming_its_step_and_action(self):
        with tempfile.TemporaryDirectory() as tmp:
            mockup = Path(tmp) / "week.mockup.html"
            mockup.write_text(MOCKUP)
            result = subprocess.run([str(RECORDER / "prototype-video"), str(mockup), "http://127.0.0.1:9/"],
                                    capture_output=True, text=True, cwd=tmp)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertIn('step "planned" is reached by the action "drag"', result.stderr)
            self.assertFalse((Path(tmp) / "week.mockup.html.review").exists())

    def test_key_spec_chat_does_not_list_fails_naming_its_step_and_key(self):
        """#delivery-round-video: Spec Chat's key action lists Escape alone, so Enter fails before any recording."""
        with tempfile.TemporaryDirectory() as tmp:
            screen = Path(tmp) / "export.mockup.html"
            screen.write_text(mockup("/dialog/", ("dialog", "The dialog", ""),
                                     ("sent", "Entered &rarr; sent", '<li data-key="Enter">')))
            result = subprocess.run([str(RECORDER / "prototype-video"), str(screen), "http://127.0.0.1:9/"],
                                    capture_output=True, text=True, cwd=tmp)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertIn('step "sent" is reached by the key "Enter", which Spec Chat\'s key action does not list',
                          result.stderr)
            self.assertFalse((Path(tmp) / "export.mockup.html.review").exists())

    def test_viewport_spec_chat_does_not_frame_fails_naming_its_step(self):
        """#delivery-round-video: an action's data-viewport is desktop or phone, so any other value, an empty one too,
        fails before any recording, at whichever viewport is recorded."""
        for value in ("tablet", ""):
            with self.subTest(value=value), tempfile.TemporaryDirectory() as tmp:
                screen = Path(tmp) / "drawer.mockup.html"
                screen.write_text(mockup("/drawer/", ("page", "The page", ""),
                                         ("menu", "The drawer", f'<li data-press=".menu" data-viewport="{value}">')))
                result = subprocess.run([str(RECORDER / "prototype-video"), str(screen), "http://127.0.0.1:9/"],
                                        capture_output=True, text=True, cwd=tmp)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(f'step "menu" has an action for the viewport "{value}", which Spec Chat does not frame',
                              result.stderr)
                self.assertFalse((Path(tmp) / "drawer.mockup.html.review").exists())

    def test_unknown_action_for_one_viewport_is_named_by_its_action(self):
        with tempfile.TemporaryDirectory() as tmp:
            screen = Path(tmp) / "drawer.mockup.html"
            screen.write_text(mockup("/drawer/", ("menu", "The drawer", '<li data-viewport="phone" data-drag=".menu">')))
            result = subprocess.run([str(RECORDER / "prototype-video"), str(screen), "http://127.0.0.1:9/"],
                                    capture_output=True, text=True, cwd=tmp)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertIn('step "menu" is reached by the action "drag"', result.stderr)


class LaunchHintTest(unittest.TestCase):
    """With no browser starting, the recorder's fix is the installer's own line with the box's scope, as the installer
    publishes it in its after-pull step (install.spec.html #install-after-pull), so following it keeps that scope."""

    def test_no_browser_names_the_installer_with_the_box_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            env = {**os.environ, "XDG_STATE_HOME": str(state), "CHROME_PATH": str(Path(tmp) / "no-chrome")}
            argv = [str(RECORDER / "prototype-video"), "screen.mockup.html", "http://127.0.0.1:9/"]
            installer, prefix, project = "/clone/scripts/install-octo-lite", "/box", "/work/project"
            for published, fix in (
                    (None, "install-octo-lite"),
                    ([installer, "--after-pull", "--prefix", prefix, "--project", project],
                     f"{installer} --prefix {prefix} --project {project}")):
                with self.subTest(fix=fix):
                    if published:
                        (state / "octo-lite").mkdir(parents=True)
                        quoted = ", ".join(f'"{arg}"' for arg in published)
                        (state / "octo-lite/onboarding.toml").write_text(
                            f'status = "pending"\nafter_pull = [{quoted}]\ncheck = []\ncommit = ""\n')
                    result = subprocess.run(argv, capture_output=True, text=True, cwd=tmp, env=env)
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertTrue(result.stderr.rstrip().endswith(f": run {fix}, or set CHROME_PATH"), result.stderr)


class VideoCheckTest(unittest.TestCase):
    """A real recording's frames at a press: one showing the cursor, on a phone the touch, and its mark, and one from
    a page that hid the drawn cursor as that press landed."""

    def check(self, viewport, *steps):
        return subprocess.run(["node", "--input-type=module", "-e", CHECK, str(RECORDER / "check.mjs"), viewport,
                               *(f"{name}={FIXTURES / f'{viewport}-{shown}.pgm'}" for name, shown in steps)],
                              capture_output=True, text=True)

    def test_second_press_not_shown_fails_naming_step_and_viewport(self):
        for viewport, shape in (("desktop", "cursor"), ("phone", "touch")):
            with self.subTest(viewport=viewport):
                result = self.check(viewport, ("team-open", "shown"), ("export", "hidden"))
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(f'the {viewport} video does not show the {shape} and its press mark at step "export"',
                              result.stderr)

    def test_every_press_shown_passes(self):
        for viewport in ("desktop", "phone"):
            with self.subTest(viewport=viewport):
                result = self.check(viewport, ("team-open", "shown"), ("export", "shown"))
                self.assertEqual(result.returncode, 0, result.stderr)


class RecordingTest(unittest.TestCase):
    """A round recorded from the fixture site at each viewport, from a mockup committed in a repo of its own."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        self.site = Site()
        self.addCleanup(self.site.server_close)
        self.addCleanup(self.site.shutdown)

    @staticmethod
    def commit(repo, message):
        """Commits everything in `repo`, a repository once it is, and returns its head."""
        env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
               "GIT_COMMITTER_EMAIL": "t@t"}
        for argv in (["init", "-q"], ["add", "-A"], ["commit", "-q", "--allow-empty", "-m", message]):
            subprocess.run(["git", "-C", str(repo), *argv], check=True, env=env)
        return subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True,
                              check=True).stdout.strip()

    def record(self, mockup, *viewports, program=None, args=(), cwd=None):
        """The recorder's run on the mockup, with `args`, or `program`'s, which runs it (TAPS, STILL), from
        `cwd`, the mockup's repo unless given."""
        (self.repo / "screen.mockup.html").write_text(mockup)
        self.commit(self.repo, "screen")
        recorder = ["node", "--input-type=module", "-e", program, str(RECORDER)] if program else [
            str(RECORDER / "prototype-video")]
        return progress.run([*recorder, str(self.repo / "screen.mockup.html"),
                             self.site.address, *(f"--viewport={v}" for v in viewports), *args], cwd=cwd or self.repo)

    def test_presses_that_open_pages_record_and_pass_their_check(self):
        """The card's press lands on the card, not the button over its right, on a desktop judged once the cursor
        rests there, where the card's hover shows that button; each press opens a page, through which the cursor, on a
        phone the touch, and its mark still show."""
        result = self.record(ROUND, "desktop", "phone")
        self.assertEqual(result.returncode, 0, result.stderr)
        videos = self.repo / "screen.mockup.html.review" / "videos"
        commit = subprocess.run(["git", "-C", str(self.repo), "rev-parse", "HEAD"], capture_output=True,
                                text=True).stdout.strip()
        self.assertEqual(sorted(p.name for p in videos.iterdir()),
                         [f"{commit}-{v}.{ext}" for v in ("desktop", "phone") for ext in ("vtt", "webm")])
        cues = (videos / f"{commit}-phone.vtt").read_text().split("\n\n")[1:]
        self.assertEqual([cue.splitlines()[2] for cue in cues],
                         ["The week with Tuesday's card", "Tuesday opens \u2192 its plan", "Back to the week"])

    def test_mockup_with_no_walkthrough_records_one_still_screen_per_viewport(self):
        """#acceptance-video-stepless: a screen with one state holds no walkthrough, its mockup no step list or an
        empty one; the recorder refuses neither and records the route as it loads at each viewport, nothing pressed,
        the cursor at rest, held as a last step's result is, its captions one cue with the screen's name, the title
        before Spec Chat's " - mockup"."""
        for steps in ("", "<ol data-mockup-steps>\n</ol>\n"):
            with self.subTest(steps=steps or "none"):
                screen = ROUND.split("<ol data-mockup-steps>")[0] + steps
                result = self.record(screen, "desktop", "phone", program=HARNESS + """
console.log(JSON.stringify({ pressed: of('down').length + of('touchStart').length, moved: of('move').length }))
""")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout.splitlines()[-1]), {"pressed": 0, "moved": 1})
                videos = self.repo / "screen.mockup.html.review" / "videos"
                commit = subprocess.run(["git", "-C", str(self.repo), "rev-parse", "HEAD"], capture_output=True,
                                        text=True).stdout.strip()
                for viewport in ("desktop", "phone"):
                    self.assertTrue((videos / f"{commit}-{viewport}.webm").exists())
                    cues = (videos / f"{commit}-{viewport}.vtt").read_text().split("\n\n")[1:]
                    self.assertEqual(len(cues), 1, cues)
                    name, timing, caption = cues[0].splitlines()
                    self.assertEqual((name, caption), ("Week", "Week"))
                    held = timing.split(" --> ")[1].split(":")
                    self.assertGreaterEqual(float(held[2]) + 60 * int(held[1]), 3)

    def test_video_named_by_the_head_of_the_worktree_the_recorder_runs_in(self):
        """#acceptance-video-commit: the mockup sits in the lane's repo, whose head a spec-only commit moved past the
        prototype code; the recorder runs in the prototype's repo, whose head differs, and names the video by that
        head, in the spool beside the mockup, never by the mockup folder's."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        prototype = Path(tmp.name)
        (prototype / "screen.js").write_text("")
        code = self.commit(prototype, "screen drawn")
        result = self.record(ROUND, "desktop", cwd=prototype)
        self.assertEqual(result.returncode, 0, result.stderr)
        lane = subprocess.run(["git", "-C", str(self.repo), "rev-parse", "HEAD"], capture_output=True,
                              text=True).stdout.strip()
        self.assertNotEqual(code, lane)
        videos = self.repo / "screen.mockup.html.review" / "videos"
        self.assertEqual(sorted(p.name for p in videos.iterdir()), [f"{code}-desktop.vtt", f"{code}-desktop.webm"])

    def test_phone_tap_judged_with_the_hover_it_applies(self):
        """On a phone a tap hovers where it lands, so an ungated hover that shows the button over the card's right
        is judged before the tap: the touch presses the card's middle and Tuesday opens."""
        result = self.record(ROUND.replace("/week/", "/ungated/"), "phone")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_phone_touch_rests_from_its_hover_until_its_tap(self):
        """On a phone the recorder hovers a part before it taps it, which shows the part's hover, so the touch rests on
        that point from the hover until the tap: every change has a cause on screen. Before its first hover no finger
        rests, so the page's own hover at 0, 0 draws no touch at the corner. The tap lifts the finger, so once it has
        lifted no touch shows there, on a page the tap opens either: Tuesday, which the card opens only once its press
        mark has run, and the week, which the back link opens while it runs."""
        result = self.record(ROUND.replace("/week/", "/wait/"), "phone", program=TAPS)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout.splitlines()[-1]),
                         {"corner": False, "taps": [{"rested": True, "after": False}] * 2})

    def probe(self, mockup, viewport, program, args=()):
        """The harness's run of the recorder (HARNESS), passing, and what `program` read of it."""
        result = self.record(mockup, viewport, program=HARNESS + program, args=args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout.splitlines()[-1])

    def test_drag_lifts_the_card_under_the_cursor_and_drops_it_on_the_day(self):
        """#acceptance-video-drag: the browser draws the card a native drag lifts outside the page, so the recorder
        draws it, lifted under the cursor where the press took it up: as the cursor rests on Tuesday before it lets go,
        the card lies over Monday to its left and Wednesday to its right, where the page shows no card; then the card
        sits on Tuesday where the cursor let go. With ?busy the page is too busy to draw on the first move after the
        press, as on a loaded box, so the drag starts far from the press."""
        for route in ("/calendar/", "/calendar/?busy"):
            with self.subTest(route=route):
                seen = self.probe(mockup(route, ("week", "The week with its pitch deck", ""),
                                         ("planned", "The deck sits on Tuesday",
                                          '<li data-hold=".tray .card" data-to=".day[data-day=tue]">')), "desktop", """
const [up] = of('up')
// The newest frame before the let-go, which shows the cursor resting on Tuesday with its mark, as the recorder waits for
// one; frames can arrive slightly out of order.
const rest = frames.filter(frame => frame.timestamp < up.at).reduce((a, b) => b.timestamp > a.timestamp ? b : a)
const blue = (frame, dx, dy) => like(color(frame, { x: up.x + dx, y: up.y + dy }), '#2563eb') // below the card's words
console.log(JSON.stringify({
  lifted: blue(rest, -120, 24) && blue(rest, 120, 24),
  dropped: blue(frames.at(-1), -30, 30),
}))
""")
                self.assertEqual(seen, {"lifted": True, "dropped": True})

    def test_drag_to_a_day_far_below_scrolls_it_into_view_and_rests_there(self):
        """#delivery-round-video: the card held, the page first scrolls Tuesday, 1600 px below, into view, and the
        cursor rests on it before it lets go there, which drops the card on Tuesday."""
        seen = self.probe(mockup("/far/", ("week", "The week with its pitch deck", ""),
                                 ("planned", "The deck sits on Tuesday, far below",
                                  '<li data-hold=".tray .card" data-to=".day[data-day=tue]">')), "desktop", """
const [up] = of('up')
const last = of('move').findLast(move => move.at < up.at)
console.log(JSON.stringify({
  rested: up.at - last.at >= 400,
  dropped: like(color(frames.at(-1), { x: up.x - 30, y: up.y + 20 }), '#2563eb'),
}))
""")
        self.assertEqual(seen, {"rested": True, "dropped": True})

    def test_phone_drag_to_a_day_far_below_lifts_the_card_and_drops_it_there(self):
        """#delivery-round-video-actions on a phone: the touch holds the card, the page first scrolls Tuesday, 1600 px
        below, into view, the card travels lifted under the touch, which rests on Tuesday with its mark, and drops there,
        by the events Spec Chat's phone frame sends (mockups #prototype-step-actions): no menu, no click, the touch
        cancelled as the drag starts. With ?remount the page draws a new card on the drop, as a framework does, and
        the lifted one still goes."""
        for route in ("/far/", "/far/?remount"):
            with self.subTest(route=route):
                seen = self.probe(mockup(route, ("week", "The week with its pitch deck", ""),
                                         ("planned", "The deck sits on Tuesday, far below",
                                          '<li data-hold=".tray .card" data-to=".day[data-day=tue]">')), "phone", """
const [drop] = of('page:drop')
const blue = (frame, dx, dy) => like(color(frame, { x: drop.x + dx, y: drop.y + dy }), '#2563eb') // off the card's words
const rest = drop && before(drop.at)
const last = frames.at(-1)
console.log(JSON.stringify({
  events: [...new Set(inputs.map(input => input.type).filter(type => type.startsWith('page:')))],
  touches: of('touchStart').length,
  lifted: Boolean(drop) && blue(rest, -120, 24) && blue(rest, 120, 24),
  touch: Boolean(drop) && shape(rest, drop, SHAPES.phone.cursor) && shape(rest, drop, SHAPES.phone.mark),
  dropped: Boolean(drop) && blue(last, -30, 20),
  left: Boolean(drop) && blue(last, -120, 24),
}))
""")
                self.assertEqual(seen, {"events": ["page:dragstart", "page:touchcancel", "page:dragover", "page:drop",
                                                   *([] if "remount" in route else ["page:dragend"])],
                                        "touches": 1, "lifted": True, "touch": True, "dropped": True, "left": False})

    def test_phone_carry_the_page_makes_its_own_stays_a_touch(self):
        """#delivery-round-video-actions on a phone: a page that prevents the card's touchstart, or its dragstart, gets
        no drag but the touch itself, which slides to Tuesday, rests on it with no card lifted, and lifts there, and
        carries the card by its own code."""
        for prevents in ("touchstart", "dragstart"):
            with self.subTest(prevents=prevents):
                seen = self.probe(mockup(f"/far/?prevent={prevents}", ("week", "The week with its pitch deck", ""),
                                         ("planned", "The deck carried to Tuesday, far below",
                                          '<li data-hold=".tray .card" data-to=".day[data-day=tue]">')), "phone", """
const starts = of('touchStart')
const [end] = of('touchEnd')
const slides = of('touchMove')
console.log(JSON.stringify({
  stillDown: starts.length === 1 && slides.length > 0 && slides.every(slide => slide.at < end.at),
  rested: end.at - slides.at(-1).at >= 400,
  drags: of('page:dragover').length + of('page:drop').length,
  lifted: [-120, 120].some(dx => like(color(before(end.at), { x: end.x + dx, y: end.y + 24 }), '#2563eb')),
  dropped: like(color(frames.at(-1), { x: end.x - 30, y: end.y + 20 }), '#2563eb'),
}))
""")
                self.assertEqual(seen, {"stillDown": True, "rested": True, "drags": 0, "lifted": False, "dropped": True})

    def test_drag_the_page_refuses_lifts_no_card(self):
        """#delivery-round-video-actions on a desktop: a page that prevents the card's dragstart gets no drag, so the
        cursor rests on Tuesday with no card lifted under it, and the card stays where it was."""
        seen = self.probe(mockup("/far/?prevent=dragstart", ("week", "The week with its pitch deck", ""),
                                 ("refused", "The deck stays in its tray",
                                  '<li data-hold=".tray .card" data-to=".day[data-day=tue]">')), "desktop", """
const [up] = of('up')
console.log(JSON.stringify({
  refused: of('page:dragstart').length === 1 && of('page:dragover').length === 0,
  rested: shape(before(up.at), up, SHAPES.desktop.cursor),
  lifted: [-120, 120].some(dx => like(color(before(up.at), { x: up.x + dx, y: up.y + 24 }), '#2563eb')),
}))
""")
        self.assertEqual(seen, {"refused": True, "rested": True, "lifted": False})

    def test_phone_touch_held_opens_the_menu_and_clicks_nothing(self):
        """#delivery-round-video-actions on a phone: the touch held on the card as long as a long press opens its menu,
        by a menu step or a hold alone, and letting go, as the next step starts, clicks nothing. A hold carried to an
        item of that menu waits for the menu it opens. The next step's tap, on the menu, still clicks."""
        for held, to in (("data-menu", ""), ("data-hold", ""), ("data-hold", ' data-to=".menu .move"')):
            with self.subTest(held=held, to=to):
                seen = self.probe(mockup("/cards/", ("cards", "A saved card", ""),
                                         ("menu", "Held &rarr; its menu", f'<li {held}=".card"{to}>'),
                                         ("still", "Let go &rarr; its menu stays", ""),
                                         ("moved", "Move to a collection", '<li data-press=".menu .move">')), "phone", """
const [start, tap] = of('touchStart')
const [end] = of('touchEnd')
const menus = of('page:contextmenu')
console.log(JSON.stringify({
  menus: menus.length,
  long: menus[0]?.at - start.at >= 500 && menus[0].at < end.at,
  clicks: of('page:click').map(click => click.at > tap.at),
}))
""")
                self.assertEqual(seen, {"menus": 1, "long": True, "clicks": [True]})

    def test_phone_touch_held_carries_to_an_item_of_a_menu_the_page_mounts(self):
        """#delivery-round-video-actions on a phone: the page holds no menu until the long press opens it, so the touch
        opens it while it waits for the item to carry to, then rests on that item and lets go there."""
        seen = self.probe(mockup("/cards/?mount", ("cards", "A saved card", ""),
                                 ("menu", "Held &rarr; an item of its menu",
                                  '<li data-hold=".card" data-to=".menu .move">')), "phone", """
const [start] = of('touchStart')
const [end] = of('touchEnd')
const menus = of('page:contextmenu')
const slides = of('touchMove')
console.log(JSON.stringify({
  menus: menus.length,
  long: menus[0]?.at - start.at >= 500,
  carried: slides.length > 0 && slides.every(slide => slide.at > menus[0].at && slide.at < end.at),
  rested: shape(before(end.at), end, SHAPES.phone.cursor),
}))
""")
        self.assertEqual(seen, {"menus": 1, "long": True, "carried": True, "rested": True})

    def test_hold_shows_the_touch_down_while_the_full_text_shows_then_lifts(self):
        """#acceptance-video-hold: the touch holds the title, its mark full, through the step whose full text shows
        only while it is down, and lifts as the next step starts, which shows the full text gone and no touch."""
        seen = self.probe(mockup("/title/", ("list", "The reel's title, cut short", ""),
                                 ("peek", "Held &rarr; the full title", '<li data-hold=".title">'),
                                 ("let-go", "Let go &rarr; cut short again", "")), "phone", """
const [start] = of('touchStart')
const [end] = of('touchEnd')
const held = before(end.at)
const last = frames.at(-1)
const full = { x: 180, y: 230 }
console.log(JSON.stringify({
  held: shape(held, start, SHAPES.phone.cursor) && shape(held, start, SHAPES.phone.mark) && like(color(held, full), '#f59e0b'),
  after: shape(last, start, SHAPES.phone.cursor) || like(color(last, full), '#f59e0b'),
  down: end.at - start.at >= 1400,
}))
""")
        self.assertEqual(seen, {"held": True, "after": False, "down": True})

    def test_hold_slides_still_down_to_the_item_its_menu_opened_and_picks_it(self):
        """#acceptance-video-hold-slide: the touch holds Save until its menu shows, 500 ms after it goes down, however
        the page hides it until then, slides still down to Trips, and lifts there, which saves to Trips. The page fits
        the screen, so no look asks it for a scroll, which could not start: none holds the touch on Save while the
        menu opens."""
        for hide in ("opacity", "visibility", "display"):
            with self.subTest(hide=hide):
                seen = self.probe(mockup(f"/save/?hide={hide}", ("reel", "The reel with Save", ""),
                                         ("saved", "Held &rarr; its collections; slid to Trips &rarr; saved there",
                                          '<li data-hold=".save" data-to=".menu [data-collection=trips]">')), "phone", """
const starts = of('touchStart')
const [end] = of('touchEnd')
const slides = of('touchMove')
console.log(JSON.stringify({
  heldUntilOpen: slides.length > 0 && slides[0].at - starts[0].at >= 500,
  stillDown: starts.length === 1 && slides.every(slide => slide.at < end.at),
  scrolls: of('scroll').length,
  picked: like(color(frames.at(-1), { x: 180, y: 450 }), '#16a34a'),
}))
""")
                self.assertEqual(seen, {"heldUntilOpen": True, "stillDown": True, "scrolls": 0, "picked": True})

    def test_menu_right_clicks_the_card_which_opens_its_menu(self):
        """#acceptance-video-menu: on a desktop the card's menu opens by a right-click, its mark checked by the
        recorder; the next step rests on the menu's item, which shows only once the menu opened."""
        seen = self.probe(mockup("/cards/", ("cards", "A saved card", ""),
                                 ("menu", "Right-clicked &rarr; its menu", '<li data-menu=".card">'),
                                 ("move", "Move to a collection", '<li data-hover=".menu .move">')), "desktop", """
console.log(JSON.stringify(of('down').map(down => down.button)))
""")
        self.assertEqual(seen, ["right"])

    def test_hover_rests_with_no_press_mark_while_the_tip_shows(self):
        """#acceptance-video-hover: the cursor rests on Export, pressing nothing, and no frame from then shows a
        press mark there, while its tip shows."""
        seen = self.probe(mockup("/tip/", ("toolbar", "The toolbar", ""),
                                 ("tip", "Resting on Export &rarr; its tip", '<li data-hover=".export">')), "desktop", """
const rest = of('move').at(-1)
const since = frames.filter(frame => frame.timestamp > rest.at)
console.log(JSON.stringify({
  presses: of('down').length,
  cursor: shape(frames.at(-1), rest, SHAPES.desktop.cursor),
  mark: since.some(frame => shape(frame, rest, SHAPES.desktop.mark)),
  tip: like(color(frames.at(-1), { x: 190, y: 330 }), '#7c3aed'),
}))
""")
        self.assertEqual(seen, {"presses": 0, "cursor": True, "mark": False, "tip": True})

    def test_hover_rests_on_the_middle_of_a_section_of_links(self):
        """#acceptance-video-hover-links: the cursor rests on the middle of a section of link cards, which lies on a
        link, pressing nothing, and no frame from then shows a press mark there, while the section shows highlighted."""
        seen = self.probe(mockup("/links/", ("page", "The comparisons", ""),
                                 ("more", "Resting on the comparisons &rarr; highlighted", '<li data-hover=".more">')),
                          "desktop", """
const rest = of('move').at(-1)
const since = frames.filter(frame => frame.timestamp > rest.at)
console.log(JSON.stringify({
  rest: [rest.x, rest.y],
  presses: of('down').length,
  mark: since.some(frame => shape(frame, rest, SHAPES.desktop.mark)),
  highlighted: like(color(frames.at(-1), { x: 48, y: 48 }), '#7c3aed'),
}))
""")
        self.assertEqual(seen, {"rest": [340, 136], "presses": 0, "mark": False, "highlighted": True})

    def test_phone_taps_the_middle_of_a_close_button_at_the_screen_edge(self):
        """#acceptance-video-edge: the touch taps the close button's middle, 28 px in from the screen's right edge, so
        its press mark lies whole inside the screen, and the sheet closes on the page under it."""
        seen = self.probe(mockup("/edge/", ("sheet", "The sheet", ""),
                                 ("closed", "Closed &rarr; the page", '<li data-press=".close">')), "phone", """
const [tap] = of('touchStart')
console.log(JSON.stringify({ tap: [tap.x, tap.y], closed: like(color(frames.at(-1), { x: 200, y: 400 }), '#16a34a') }))
""")
        self.assertEqual(seen, {"tap": [362, 30], "closed": True})

    def test_action_for_one_viewport_is_done_in_that_viewports_video_alone(self):
        """#acceptance-video-viewport, #acceptance-video-viewport-only: the phone opens the drawer, then presses the
        button in it; the desktop, which has no drawer, presses the button alone. A step whose every action is for the
        other viewport is left out with its caption; one with no action stays in both."""
        phone, desktop = 'data-viewport="phone"', 'data-viewport="desktop"'
        steps = (("page", "The page", ""),
                 ("drawer", "The drawer opens", f'<li data-press=".menu" {phone}>'),
                 ("settings", "Settings opens", f'<li data-press=".menu" {phone}><li data-press=".settings">'),
                 ("rail", "The rail stays", f'<li data-hover=".rail" {desktop}>'),
                 ("rest", "The page rests", ""))
        for viewport, press, presses, captions in (
                ("desktop", "down", 1, ["The page", "Settings opens", "The rail stays", "The page rests"]),
                ("phone", "touchStart", 3, ["The page", "The drawer opens", "Settings opens", "The page rests"])):
            with self.subTest(viewport=viewport):
                seen = self.probe(mockup("/drawer/", *steps), viewport, f"""
const captions = readFileSync(`${{videos}}/${{readdirSync(videos).find(name => name.endsWith('{viewport}.vtt'))}}`, 'utf8')
console.log(JSON.stringify({{
  presses: of('{press}').length,
  opened: like(color(frames.at(-1), {{ x: 380, y: 600 }}), '#7c3aed'),
  captions: captions.trim().split('\\n\\n').slice(1).map(cue => cue.split('\\n')[2]),
}}))
""")
                self.assertEqual(seen, {"presses": presses, "opened": True, "captions": captions})

    def test_viewport_left_with_no_step_records_one_still_screen(self):
        """#delivery-round-video: every step is for the phone, so the desktop has no walkthrough and records as a screen
        with none does: the route as it loads, nothing pressed, the screen's name its one caption."""
        screen = "<title>Drawer - mockup</title>\n" + mockup(
            "/drawer/", ("drawer", "The drawer opens", '<li data-press=".menu" data-viewport="phone">'))
        seen = self.probe(screen, "desktop", """
const captions = readFileSync(`${videos}/${readdirSync(videos).find(name => name.endsWith('desktop.vtt'))}`, 'utf8')
console.log(JSON.stringify({ presses: of('down').length, cues: captions.trim().split('\\n\\n').slice(1).map(cue => cue.split('\\n')) }))
""")
        self.assertEqual(seen["presses"], 0)
        self.assertEqual([(cue[0], cue[2]) for cue in seen["cues"]], [("Drawer", "Drawer")])
        held = seen["cues"][0][1].split(" --> ")[1].split(":")
        self.assertGreaterEqual(float(held[2]) + 60 * int(held[1]), 3)

    def test_phone_tap_on_a_card_a_tab_bar_covers_scrolls_it_to_the_middle_and_lands(self):
        """#acceptance-video-covered: the seventh card shows whole, its middle under the tab bar fixed to the screen's
        bottom; the page scrolls the card to the middle of the screen, and the touch taps its middle there, which opens
        it."""
        seen = self.probe(mockup("/tabbar/", ("saved", "The saved reels", ""),
                                 ("opened", "The seventh reel opened", '<li data-press=".seventh">')), "phone", """
const [tap] = of('touchStart')
console.log(JSON.stringify({ tap: [tap.x, tap.y], opened: like(color(frames.at(-1), { x: tap.x - 150, y: tap.y }), '#16a34a') }))
""")
        self.assertEqual(seen, {"tap": [195, 422], "opened": True})

    def test_press_on_a_card_the_tab_bar_covers_wherever_the_page_scrolls_fails_naming_the_bar(self):
        """#acceptance-video-covered-fail: the page keeps no room below its last card for the tab bar, so the bar lies
        over the card's middle however far the page scrolls; the recording fails, naming the step, the viewport, and
        the bar, not the tab inside it at that point."""
        result = self.record(mockup("/tabbar/", ("saved", "The saved reels", ""),
                                    ("opened", "The last reel opened", '<li data-press=".last">')), "phone")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('step "opened": a press on ".last" never lands on it at the phone viewport: "nav.tabs" lies over'
                      ' it as far as the page scrolls it', result.stderr)

    def test_press_on_a_part_taller_than_the_screen_a_veil_covers_fails_naming_the_veil(self):
        """#acceptance-video-covered-fail: a poster taller than the phone's screen lies under a veil fixed over the
        whole screen, so the veil lies over the middle of what the screen shows of it however far the page scrolls; the
        recording fails, naming the step, the viewport, and the veil."""
        result = self.record(mockup("/veil/", ("poster", "The poster", ""),
                                    ("pressed", "The poster pressed", '<li data-press=".poster">')), "phone")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('step "pressed": a press on ".poster" never lands on it at the phone viewport: "div.veil" lies'
                      ' over it as far as the page scrolls it', result.stderr)

    def test_press_on_a_part_a_collapsed_fold_hides_fails_naming_no_part_over_it(self):
        """#delivery-round-video: a collapsed accordion's fold, 0 px tall, hides its button whole, the next section
        lying where the button's middle would show; nothing of the button shows, so no part lies over it, and the
        recording fails as for a part that does not show, not naming that section."""
        result = self.record(mockup("/fold/", ("order", "The order", ""),
                                    ("more", "More shown", '<li data-press=".more">')), "phone")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('step "more": a press on ".more" never lands on it: it does not show there or lets presses'
                      ' through, or another part lies over it or acts inside it', result.stderr)

    def test_press_on_a_button_inside_open_shadow_roots_low_in_a_scrolling_feed_lands(self):
        """octo-lite #494: Save lies inside a toolbar's open shadow root, inside a panel's, low in a feed that scrolls,
        below its bottom; the step names it by a selector the browser reads through open roots. The feed scrolls until
        Save shows whole, and the press lands on it, its mark checked, which turns it green."""
        seen = self.probe(mockup("/shadow/", ("panel", "The panel", ""),
                                 ("saved", "Saved", '<li data-press=".save">')), "desktop", """
const [down] = of('down')
console.log(JSON.stringify({ saved: like(color(frames.at(-1), { x: down.x - 80, y: down.y }), '#16a34a') }))
""")
        self.assertEqual(seen, {"saved": True})

    def test_press_on_a_host_inside_an_open_shadow_root_lands_on_what_its_own_root_holds(self):
        """octo-lite #494: the step names the toolbar, a host inside the panel's open shadow root, its Save inside the
        toolbar's own root. What lies at the toolbar's middle is read as the panel's root reads it, where the toolbar's
        root reads as the toolbar, so the press lands on it and turns Save green; a read down to the deepest root finds
        Save's words, which the toolbar does not hold as the document reads it, and fails as never landing on it."""
        seen = self.probe(mockup("/shadow/", ("panel", "The panel", ""),
                                 ("saved", "Saved", '<li data-press="tool-bar">')), "desktop", """
const [down] = of('down')
console.log(JSON.stringify({ down: [down.x, down.y],
  saved: like(color(frames.at(-1), { x: down.x - 80, y: down.y }), '#16a34a') }))
""")
        self.assertEqual(seen, {"down": [140, 296], "saved": True})

    def test_press_on_a_card_a_tab_bar_in_its_shadow_root_covers_scrolls_it_to_the_middle_and_lands(self):
        """octo-lite #494, as #acceptance-video-covered: inside an open shadow root, the fifth card shows whole, its
        middle under the tab bar the same root fixes to the screen's bottom; the page scrolls the card to the middle
        of the screen, and the cursor presses its middle there, which opens it."""
        seen = self.probe(mockup("/shadow/", ("reels", "The reels", ""),
                                 ("opened", "The fifth reel opened", '<li data-press=".fifth">')), "desktop", """
const [down] = of('down')
console.log(JSON.stringify({ down: [down.x, down.y],
  opened: like(color(frames.at(-1), { x: down.x - 150, y: down.y }), '#16a34a') }))
""")
        self.assertEqual(seen, {"down": [240, 450], "opened": True})

    def test_press_at_the_screen_bottom_edge_is_judged_by_what_of_it_shows(self):
        """#delivery-round-video: the cursor presses the middle of the footer's Terms, 8 px above the screen's bottom
        edge, so its arrow and mark run past that edge; the check judges what of them shows, and the recording passes."""
        result = self.record(mockup("/edge/", ("sheet", "The sheet", ""),
                                    ("terms", "Terms", '<li data-press=".foot button">')), "desktop")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_item_partly_hidden_in_a_list_is_scrolled_whole_into_view_and_rested_on_its_middle(self):
        """#acceptance-video-scroll-whole: the fifth reel lies partly below the bottom of its scrolling list; the list
        scrolls until the whole reel shows, and the cursor rests on its middle, where its hover shows across it."""
        seen = self.probe(mockup("/list/", ("reels", "The reels", ""),
                                 ("reel", "Resting on the fifth reel", '<li data-hover=".list .fifth">')), "desktop", """
const rest = of('move').at(-1)
const green = (dx, dy) => like(color(frames.at(-1), { x: rest.x + dx, y: rest.y + dy }), '#16a34a')
console.log(JSON.stringify(green(0, -28) && green(0, 28) && green(-190, 0) && green(190, 0)))
""")
        self.assertTrue(seen)

    def test_link_a_card_cuts_short_is_rested_on_with_no_scroll_of_the_card(self):
        """#delivery-round-video: the title's 300 px link is cut short by its 200 px card, which hides what overflows
        it and no person can scroll; on the screen, or below it once the page scrolls it into view, the cursor rests on
        what shows of it with no scroll of the card, which would slide the title with no cause on screen, and its tip
        shows."""
        for route in ("/clipped/", "/clipped/?below"):
            with self.subTest(route=route):
                seen = self.probe(mockup(route, ("title", "The reel's title, cut short", ""),
                                         ("tip", "Resting on the title &rarr; its tip", '<li data-hover=".title a">')),
                                  "desktop", """
const last = frames.at(-1)
console.log(JSON.stringify({ scrolled: like(color(last, { x: 600, y: 400 }), '#dc2626'),
                             tip: like(color(last, { x: 190, y: 240 }), '#7c3aed') }))
""")
                self.assertEqual(seen, {"scrolled": False, "tip": True})

    def test_press_far_down_a_body_that_scrolls_scrolls_it_into_view_and_lands(self):
        """#delivery-round-video: Go lies 1500 px down a body that scrolls, as html hides what overflows it, or, where
        html shows it, the frame scrolls in the body's place; either scrolls Go into view, and its press turns it green."""
        for route in ("/body/", "/body/?frame"):
            with self.subTest(route=route):
                seen = self.probe(mockup(route, ("chat", "The chat", ""),
                                         ("sent", "Go, far below &rarr; sent", '<li data-press=".go">')), "desktop", """
const press = of('down').at(-1)
console.log(JSON.stringify(like(color(frames.at(-1), { x: press.x - 200, y: press.y }), '#16a34a')))
""")
                self.assertTrue(seen)

    def test_item_partly_hidden_in_a_fixed_modal_list_scrolls_only_the_list(self):
        """#delivery-round-video: the sixth reel lies partly below the bottom of a list that scrolls in a fixed modal;
        the list scrolls it whole into view, and the page behind, under which it already lies whole, stays still."""
        seen = self.probe(mockup("/modal/", ("reels", "The reels", ""),
                                 ("picked", "The sixth reel picked", '<li data-press=".list .sixth">')), "desktop", """
const press = of('down').at(-1)
const last = frames.at(-1)
console.log(JSON.stringify({ scrolled: like(color(last, { x: 100, y: 100 }), '#dc2626'),
                             picked: like(color(last, { x: press.x - 150, y: press.y }), '#16a34a') }))
""")
        self.assertEqual(seen, {"scrolled": False, "picked": True})

    def test_key_shows_its_cap_while_down_then_the_dialog_closes(self):
        """#acceptance-video-key: Escape goes down and up with the cursor at rest; the video shows its cap at the
        screen's bottom middle while the dialog is still open, then the dialog closed on the page under it, the cap still
        over it, then the cap gone. The video is read in its own order, as a loaded box draws a frame well after the
        input it shows."""
        seen = self.probe(mockup("/dialog/", ("page", "The page", ""),
                                 ("dialog", "Export &rarr; its dialog", '<li data-press=".open">'),
                                 ("closed", "Escape &rarr; closed", '<li data-key="Escape">')), "desktop", """
const [down] = of('keyDown')
const [up] = of('keyUp')
const cap = frame => Array.from({ length: 9 }, (_, n) => color(frame, { x: 716 + n, y: 859 }))
  .every(([r, g, b]) => 0.299 * r + 0.587 * g + 0.114 * b < 70)
const open = frames.findLastIndex(frame => like(color(frame, { x: 720, y: 450 }), '#7c3aed'))
console.log(JSON.stringify({
  keys: [down.key, up.key],
  rested: of('move').every(move => move.at < down.at),
  cap: open > 0 && cap(frames[open]) && cap(frames[open + 1]),
  gone: !cap(frames.at(-1)),
  closed: like(color(frames.at(-1), { x: 720, y: 450 }), '#16a34a'),
}))
""")
        self.assertEqual(seen, {"keys": ["Escape", "Escape"], "rested": True, "cap": True, "gone": True,
                                "closed": True})

    def test_route_the_setup_signs_in_to_opens_signed_in(self):
        """#acceptance-video-signed-in: the worker's sign-in setup signs the browser in before the route loads, off the
        video, so every frame of the video shows the home signed in, and none the sign-in."""
        (self.repo / "sign-in.mjs").write_text("export default async (page, address) => {\n"
                                               "  await page.goto(new URL('signin/', address).href)\n"
                                               "  await page.click('button')\n"
                                               "}\n")
        seen = self.probe(mockup("/private/", ("home", "The home, signed in", "")), "desktop", """
console.log(JSON.stringify(frames.length > 0 && frames.every(frame => like(color(frame, { x: 100, y: 100 }), '#16a34a'))))
""", args=("--setup", "sign-in.mjs"))
        self.assertTrue(seen)

    def test_setup_with_no_default_export_fails_rather_than_record_signed_out(self):
        (self.repo / "sign-in.mjs").write_text("export const signIn = async () => {}\n")
        result = self.record(mockup("/private/", ("home", "The home, signed in", "")), "desktop",
                             args=("--setup", "sign-in.mjs"))
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("the sign-in setup fails at the desktop viewport", result.stderr)

    def test_select_picks_its_option_with_a_mark_and_no_list_opened(self):
        """#acceptance-video-select: the cursor presses the select, its mark checked by the recorder, with no press
        sent that opens the list the browser draws apart from the page; the next step rests on the reels in the order
        picked, which shows only once the option is."""
        seen = self.probe(mockup("/sort/", ("reels", "Reels, oldest first", ""),
                                 ("sorted", "Newest first",
                                  """<li data-type="select[aria-label='Sort reels']" data-text="Newest first">"""),
                                 ("newest", "The newest reel on top", '<li data-hover=".reels[data-sort=newest] li">')),
                          "desktop", """
console.log(JSON.stringify(of('down').length))
""")
        self.assertEqual(seen, 0)

    def test_select_picks_the_option_whose_value_the_step_gives(self):
        """octo-lite#485: a select step gives its option's value, as Spec Chat mockups do, not its label; the recording
        passes, its next step resting on the reels in the order picked, which shows only once the option is."""
        result = self.record(mockup("/sort/", ("reels", "Reels, oldest first", ""),
                                    ("sorted", "Newest first",
                                     """<li data-type="select[aria-label='Sort reels']" data-text="newest">"""),
                                    ("newest", "The newest reel on top",
                                     '<li data-hover=".reels[data-sort=newest] li">')), "desktop")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_press_on_a_page_busy_after_it_shows_its_mark(self):
        """#acceptance-video-busy: the page is too busy to draw for 1.5 s from the press, yet the recording passes,
        its check finding the cursor, on a phone the touch, and its mark at the press, which still opens Tuesday."""
        result = self.record(mockup("/busy/", ("card", "Tuesday's card", ""),
                                    ("open", "Pressed &rarr; Tuesday done", '<li data-press=".card">'),
                                    ("done", "Tuesday done", '<li data-hover=".card.done">')), "desktop", "phone")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_press_on_a_page_that_draws_its_mark_late_shows_its_mark(self):
        """#delivery-round-video: the page draws nothing for 12 s from when the press's mark is put in it, as a loaded
        box keeps a page from drawing for seconds; the recorder waits for the page to draw it, so the recording passes,
        its check finding the touch and its mark at the press, which still opens Tuesday."""
        result = self.record(mockup("/busy/?stall=12000", ("card", "Tuesday's card", ""),
                                    ("open", "Pressed &rarr; Tuesday done", '<li data-press=".card">'),
                                    ("done", "Tuesday done", '<li data-hover=".card.done">')), "phone")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_video_lasts_as_long_as_its_captions_to_the_last_step_result(self):
        """#acceptance-video-length: the last step scrolls to Send far below and presses it, then nothing moves; the
        video, read back as a browser plays it, lasts as long as its captions, and its last frame shows Send sent."""
        seen = self.probe(mockup("/long/", ("chat", "The chat", ""),
                                 ("sent", "Send, far below &rarr; sent", '<li data-press=".send">')), "desktop", """
const webm = readdirSync(videos).find(name => name.endsWith('-desktop.webm'))
const vtt = readFileSync(`${videos}/${webm.replace(/webm$/, 'vtt')}`, 'utf8')
const [h, m, sec] = vtt.match(/--> (\\S+)\\n[^\\n]*\\n?$/)[1].split(':').map(Number)
const press = of('down').at(-1)
const played = await play(webm, async ({ x, y }) => {
  const video = document.querySelector('video')
  video.src = '/video.webm'
  await new Promise(done => video.addEventListener('loadedmetadata', done, { once: true }))
  video.playbackRate = 8 // played through: a seek may show the frame it decodes from, not the last
  await video.play()
  await new Promise(done => video.addEventListener('ended', done, { once: true }))
  const canvas = document.querySelector('canvas')
  Object.assign(canvas, { width: video.videoWidth, height: video.videoHeight })
  const context = canvas.getContext('2d')
  context.drawImage(video, 0, 0)
  return { duration: video.duration, rgb: [...context.getImageData(x, y, 1, 1).data.slice(0, 3)] }
}, { x: press.x - 200, y: press.y })
console.log(JSON.stringify({ drift: Math.abs(played.duration - (h * 3600 + m * 60 + sec)) < 0.05, sent: like(played.rgb, '#16a34a') }))
""")
        self.assertEqual(seen, {"drift": True, "sent": True})

    def test_press_again_on_a_part_taller_than_the_screen_waits_on_no_scroll(self):
        """#delivery-round-video: a part taller than the screen never fits in view, so the page scrolls it no further
        once the pointer can rest on it there: its first press scrolls it to the middle of the screen, and its second
        asks the page for no scroll, so it waits on none, which could not start."""
        seen = self.probe(mockup("/tall/", ("poster", "The poster", ""),
                                 ("once", "Pressed once", '<li data-press=".poster">'),
                                 ("twice", "Pressed twice", '<li data-press=".poster">')), "desktop", """
const [once, twice] = of('down')
const [up] = of('up')
const scrolls = sent => sent.filter(input => input.type === 'scroll').length
console.log(JSON.stringify({
  once: scrolls(inputs.slice(0, inputs.indexOf(once))) > 0,
  twice: Boolean(twice) && scrolls(inputs.slice(inputs.indexOf(up))),
}))
""")
        self.assertEqual(seen, {"once": True, "twice": 0})

    def test_part_that_shows_long_after_its_press_is_waited_for(self):
        """#delivery-round-video: a loaded box can take a page seconds to draw what a press shows, so a working step
        never fails on it: the result that shows 8 s after its search is still reached and pressed."""
        result = self.record(mockup("/late/", ("search", "The search", ""),
                                    ("searched", "Searched", '<li data-press=".search">'),
                                    ("opened", "Its result, shown late &rarr; opened", '<li data-press=".result">')),
                             "desktop")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_press_on_a_part_the_page_still_moves_lands_where_it_ends(self):
        """#delivery-round-video: the week's days arrive in pieces for 6 s after Load, each pushing Tuesday down while
        the pointer travels and rests on it, as a loaded box commits a render late; the pointer goes again to where
        Tuesday is until it rests on it, so its press opens Tuesday."""
        for viewport in ("desktop", "phone"):
            with self.subTest(viewport=viewport):
                seen = self.probe(mockup("/arriving/", ("week", "The week, not loaded", ""),
                                         ("loading", "Loading its days", '<li data-press=".load">'),
                                         ("opened", "Tuesday, once its days arrived &rarr; opened",
                                          '<li data-press=".tuesday">')), viewport, """
const press = [...of('down'), ...of('touchStart')].at(-1)
console.log(JSON.stringify(like(color(frames.at(-1), { x: press.x - 150, y: press.y }), '#16a34a')))
""")
                self.assertTrue(seen)

    def test_last_step_holds_its_result_that_slow_answers_bring(self):
        """#delivery-round-video: the last step's search runs again and its counts come back only after three slow
        answers, each read once the one before has drawn, 5.3 s after the press, longer than the last step holds; the
        video holds until they have, so its last frame shows the counts back."""
        seen = self.probe(mockup("/counts/", ("results", "The results", ""),
                                 ("again", "Searched again &rarr; its counts back", '<li data-press=".again">')),
                          "desktop", """
const press = of('down').at(-1)
console.log(JSON.stringify(like(color(frames.at(-1), { x: press.x - 150, y: press.y }), '#16a34a')))
""")
        self.assertTrue(seen)

    def test_phone_tab_a_track_clips_is_scrolled_into_view_and_tapped(self):
        """#delivery-round-video: the board's tab track, narrower than the screen, clips Edited where the screen
        would still show it; the track first scrolls it into view, so the touch rests on it and taps it."""
        result = self.record(mockup("/tabs/", ("ready", "The board on Ready", ""),
                                    ("edited", "Edited", '<li data-press="[role=tab][data-column=edited]">')), "phone")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_phone_row_wider_than_the_screen_is_pressed_where_it_shows(self):
        """#delivery-round-video: the plan's row, wider than a phone's screen in a table that scrolls sideways, never
        shows whole, however the table scrolls; once scrolled to its middle, the touch presses the middle of what the
        screen shows of it."""
        result = self.record(mockup("/wide/", ("plan", "The plan", ""),
                                    ("opened", "Tuesday's row opened", '<li data-press=".row">')), "phone")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_hold_at_the_middle_of_a_part_off_the_screen_reaches_it(self):
        """#delivery-round-video: the pointer holds the meeting's grip, resting at the exact middle of its day, which
        lies taller than the screen, and lets go on it."""
        result = self.record(mockup("/column/", ("day", "The day", ""),
                                    ("moved", "The meeting held &rarr; let go on its day",
                                     '<li data-hold=".grip" data-to=".day">')), "desktop")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_event_stream_kept_open_holds_no_step(self):
        """#delivery-round-video: the chat reads an event stream by fetch that never ends, so a step's result waits on
        no answer from it, as annotateanything's QA settle never counts one busy (jev-capture #jc-ac-settle): with the
        recorder's clock standing still (STILL), the recording ends, however slow the box, where a step waiting on the
        stream never would, as no bound ends that wait."""
        result = self.record(mockup("/stream/", ("chat", "The chat", "")), "desktop", program=STILL)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_part_no_press_reaches_fails_naming_its_step(self):
        result = self.record(COVERED, "desktop")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('step "open": a press on ".tile" never lands on it: it does not show there or lets presses through,'
                      ' or another part lies over it'
                      ' or acts inside it', result.stderr)


if __name__ == "__main__":
    unittest.main()
