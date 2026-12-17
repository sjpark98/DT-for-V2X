import { Plan } from './map.js'
const $ = (id) => document.getElementById(id)
const show = (id, on) => ($(id).hidden = !on)
const text = (id, value) => ($(id).textContent = value)
const fields = ['centerLat', 'centerLon', 'radius', 'stations', 'vehicles']
let data,
  area,
  run,
  viewer,
  mode = 'plan',
  busy = false,
  playing = false,
  selection = null,
  dirty = false
const map = new Plan($('map'), recenter, (point) => edit(point))
const center = () => [+$('centerLat').value, +$('centerLon').value]
const bounds = () => {
  const [lat, lon] = center(),
    dy = +$('radius').value / 111319.49,
    dx = dy / Math.cos((lat * Math.PI) / 180)
  return [lat - dy, lon - dx, lat + dy, lon + dx]
}
const validFields = () =>
  fields.every((id) => $(id).value !== '' && $(id).checkValidity()) &&
  Math.abs(center()[0]) < 85 &&
  Math.abs(center()[1]) < 180
const num = (n) => n.toLocaleString('en-US')
const labelTime = (t) => new Date(t).toISOString().replace('T', ' ').slice(0, 23)
function alertUser(message = '') {
  text('alert', message)
}
async function api(action, cfg) {
  const opts = cfg
    ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(cfg) }
    : {}
  const res = await fetch('/api/' + action, opts)
  const body = await res.json()
  if (!res.ok) throw Error(body.error || 'Unable to process request')
  return body
}
async function wait(message, work) {
  if (busy) return
  alertUser()
  busy = true
  show('busy', true)
  text('progress', message)
  const paused = [
    ...document.querySelectorAll('aside input,aside button,aside select,.tools button,.tabs button'),
  ].filter((el) => !el.disabled)
  paused.forEach((el) => (el.disabled = true))
  try {
    await work()
  } catch (err) {
    alertUser(err.message)
  } finally {
    busy = false
    show('busy', false)
    paused.forEach((el) => (el.disabled = false))
    $('three').disabled = !run || !viewer
    if (data) $('terrain').disabled = data.synthetic
    $('build').disabled = !data || !validFields()
  }
}
function recenter(point) {
  if (busy) return
  $('centerLat').value = Number(point[0].toFixed(8))
  $('centerLon').value = Number(point[1].toFixed(8))
  refreshBounds()
}
function refreshBounds() {
  $('build').disabled = !validFields()
  if (!validFields()) return
  text('size', Math.round(+$('radius').value * 2) + ' m diameter')
  map.bounds = bounds()
  map.paint()
}
function region() {
  const i = +$('regions').value,
    r = data.regions[i]
  $('radius').value = r.radius
  $('centerLat').value = r.center[0]
  $('centerLon').value = r.center[1]
  map.load(data, false, bounds())
  refreshBounds()
  alertUser()
  if (i > 0 || Math.max(map.width, map.height) > 12000) map.fit(bounds())
}
function tab(next) {
  if (next === 'three' && !run) return
  mode = next
  const flat = mode === 'plan'
  show('map', flat)
  show('webgl', !flat)
  show('north', flat)
  show('rayKey', !flat)
  show('areaKey', flat && !area)
  show('roadKey', flat && !!area)
  show('bsKey', !!area)
  $('plan').classList.toggle('active', flat)
  $('three').classList.toggle('active', !flat)
  text('coords', '')
  text('resetView', flat ? 'Fit' : 'Fit rays')
  show('focus', !flat)
  text(
    'hint',
    flat
      ? area
        ? 'Click open land to place the selected station'
        : 'Click the map to set the center'
      : 'Drag to orbit · Scroll to zoom',
  )
  document.querySelector('.fix').parentNode.lastChild.textContent = flat ? 'BSM track' : 'Vehicle'
  if (flat) map.draw()
  else viewer?.resize()
}
function invalidate() {
  stop()
  run = null
  map.frame = null
  $('three').disabled = true
  show('playbar', false)
  show('results', false)
  tab('plan')
}
function stationFields() {
  const site = map.sites[map.active]
  $('station').value = map.active
  $('lat').value = site?.lat.toFixed(8) ?? ''
  $('lon').value = site?.lon.toFixed(8) ?? ''
  dirty = false
  map.paint()
}
function preview(placement, manual) {
  selection = { count: placement.sites.length, seed: placement.placement_seed, manual }
  map.sites = placement.sites
  $('station').replaceChildren(
    ...map.sites.map(
      (s) => new Option('BS ' + (s.id + 1) + ' · ' + (s.mode === 'auto' ? 'Auto' : 'Manual'), s.id),
    ),
  )
  stationFields()
}
async function assign(manual, seed) {
  const cfg = { key: area.key, count: +$('stations').value, manual, seed }
  const placement = await api('site', cfg)
  invalidate()
  preview(placement, manual)
}
async function prepare() {
  await wait('Building terrain, streets and buildings…', async () => {
    const cfg = { center: center(), radius: +$('radius').value, terrain: $('terrain').checked }
    area = await api('prepare', cfg)
    const preset = cfg.center.every((v, i) => Math.abs(v - data.regions[0].center[i]) < 1e-8)
    const manual = Array.from({ length: +$('stations').value }, (_, i) =>
      preset ? (data.manual?.[i] ?? null) : null,
    )
    show('choose', false)
    show('trace', true)
    map.load(area, true, area.bounds)
    map.active = 0
    invalidate()
    const times = [...area.windows]
    if (data.start != null && preset) times.unshift(data.start)
    $('windows').replaceChildren(...times.map((t) => new Option(labelTime(t), t)))
    $('start').value = times[0]
    text(
      'setup',
      $('stations').value +
        ' BS · Up to ' +
        $('vehicles').value +
        ' vehicles · ' +
        (data.frequency_hz / 1e9).toFixed(2) +
        ' GHz' +
        (data.policy ? ' · ' + data.policy : ''),
    )
    selection = { manual, count: manual.length, seed: data.seed }
    $('station').replaceChildren(...manual.map((v, i) => new Option('BS ' + (i + 1), i)))
    stationFields()
    try {
      await assign(manual, data.seed)
    } catch (err) {
      selection.manual = manual.map(() => null)
      throw Error(err.message + ' Set a site or shuffle to try again.')
    }
  })
}
function edit(pos, shuffle = false) {
  return wait('Checking station clearance…', async () => {
    const manual = [...selection.manual]
    if (!shuffle) manual[map.active] = pos
    try {
      await assign(manual, shuffle ? null : selection.seed)
    } catch (err) {
      stationFields()
      throw err
    }
  })
}
function display(i) {
  if (!run) return
  const frame = run.frames[i]
  $('frame').value = i
  text('clock', (frame.ms / 1000).toFixed(1) + ' s')
  text('metrics', frame.cars.length + ' vehicles · ' + frame.rays.length + ' paths')
  map.frame = frame
  if (mode === 'three') viewer?.update(frame)
  else map.paint()
}
function stop() {
  playing = false
  text('play', '▶ Play')
}
function play() {
  if (playing) {
    stop()
    return
  }
  playing = true
  text('play', 'Ⅱ Pause')
  const t0 = performance.now() - Number($('frame').value) * run.step_ms
  let prev = -1
  function tick() {
    if (!playing || !run) return
    const i = Math.floor((performance.now() - t0) / run.step_ms) % run.frames.length
    if (i !== prev) {
      display(i)
      prev = i
    }
    requestAnimationFrame(tick)
  }
  tick()
}
function typed() {
  if (!$('lat').value && !$('lon').value) return null
  if (!$('lat').value || !$('lon').value)
    throw Error('Enter both coordinates or clear both for auto placement.')
  return [+$('lat').value, +$('lon').value]
}
function solve() {
  return wait('Tracing radio paths and transmitting packets…', async () => {
    if (dirty)
      await assign(
        selection.manual.map((v, i) => (i === map.active ? typed() : v)),
        selection.seed,
      )
    if (!$('start').value) throw Error('Choose a timestamp.')
    invalidate()
    run = await api('trace', {
      key: area.key,
      start: Number($('start').value),
      seconds: +$('duration').value,
      vehicles: +$('vehicles').value,
      ...selection,
    })
    preview(run, selection.manual)
    $('download').href = '/api/file/' + area.key + '/bundle.zip'
    text('serverPath', run.server_path)
    const first =
      run.frames.find((frame) => frame.rays.length) ?? run.frames.find((frame) => frame.cars.length)
    const bs = first.rays[0]?.bs ?? 0
    const vehicle = first.rays[0]?.id ?? first.cars[0].id
    $('python').value = [
      'from dt_v2x.channel import get_channel, load_snapshot',
      'folder = ' + JSON.stringify(run.server_path),
      'link = dict(vehicle=' + vehicle + ', bs=' + bs + ', frame_ms=' + first.ms + ')',
      'ch = get_channel(folder, **link)',
      'print(ch.a, ch.delay_s, ch.doppler_hz)',
      'print(ch.gain_db(), ch.rms_delay_ns)',
      'scene = load_snapshot(folder, **link)',
    ].join('\n')
    show('python', false)
    text('copyPython', 'Copy Python code')
    const stats = run.summary
    const n =
      stats.min_active === stats.max_active
        ? stats.min_active
        : stats.min_active + '–' + stats.max_active
    text(
      'summary',
      n +
        ' active vehicles · ' +
        num(stats.tx) +
        ' packets sent · ' +
        num(stats.links) +
        ' receptions checked · ' +
        num(stats.status.ok || 0) +
        ' intact · ' +
        num(stats.status.corrupt || 0) +
        ' corrupt · ' +
        num(stats.status.no_signal || 0) +
        ' without signal',
    )
    show('results', true)
    show('playbar', true)
    $('frame').max = run.frames.length - 1
    try {
      const { Viewer } = await import('./viewer.js')
      viewer ??= new Viewer($('webgl'))
      tab('three')
      await viewer.load(area, run)
    } catch (err) {
      viewer = null
      tab('plan')
      alertUser('3D unavailable. Use a WebGL 2 browser or download the scene. ' + err.message)
    }
    if (!run.frames.some((f) => f.rays.length))
      alertUser('No paths detected. Try a different station or window.')
    else if (stats.min_active < run.vehicles)
      alertUser(
        'Some frames have fewer valid vehicle fixes than requested. Choose another time or expand the radius.',
      )
    display(0)
    play()
  })
}
$('build').onclick = prepare
$('run').onclick = solve
$('apply').onclick = () => {
  try {
    edit(typed())
  } catch (err) {
    alertUser(err.message)
  }
}
$('random').onclick = () => edit(null, true)
$('auto').onclick = () => edit(null)
$('station').onchange = () => {
  if (dirty) {
    $('station').value = map.active
    alertUser('Set the coordinates or reset to auto first.')
    return
  }
  map.active = +$('station').value
  stationFields()
  tab('plan')
}
$('regions').onchange = region
$('back').onclick = () => {
  area = null
  selection = null
  dirty = false
  invalidate()
  show('trace', false)
  show('choose', true)
  alertUser()
  map.load(data, false, bounds())
}
$('windows').onchange = () => {
  $('start').value = $('windows').value
  invalidate()
}
for (const id of ['start', 'duration']) $(id).oninput = invalidate
for (const id of ['lat', 'lon'])
  $(id).oninput = () => {
    dirty = true
    invalidate()
  }
for (const id of fields) $(id).oninput = refreshBounds
$('plan').onclick = () => tab('plan')
$('three').onclick = () => {
  tab('three')
  display(+$('frame').value)
}
$('frame').oninput = () => {
  stop()
  display(+$('frame').value)
}
$('play').onclick = play
$('zoomIn').onclick = () => (mode === 'plan' ? map : viewer).zoom(1.4)
$('zoomOut').onclick = () => (mode === 'plan' ? map : viewer).zoom(0.71)
$('focus').onclick = () => viewer.fit(false)
$('resetView').onclick = () => (mode === 'plan' ? map : viewer).fit()
await wait('Reading BSM locations…', async () => {
  data = await api('catalog')
  text(
    'source',
    (data.synthetic ? 'Synthetic demo' : data.recording || 'Recorded data') +
      '  ·  ' +
      num(data.count) +
      ' BSMs  ·  ' +
      data.senders +
      ' vehicles',
  )
  $('regions').replaceChildren(
    ...data.regions.map(({ center, custom }, i) => {
      let nearest = '',
        best = Infinity
      for (const [width, pts, name] of data.plan?.streets ?? []) {
        if (!name || width < 6) continue
        for (const [lat, lon] of pts) {
          const d = (lat - center[0]) ** 2 + ((lon - center[1]) * Math.cos((lat * Math.PI) / 180)) ** 2
          if (d < best) {
            best = d
            nearest = name
          }
        }
      }
      if (best < 0.005 ** 2)
        return new Option(
          (custom ? 'Preset' : String(i + 1).padStart(2, '0')) +
            ' · ' +
            nearest +
            ' · ' +
            center.map((x) => x.toFixed(3)).join(', '),
          i,
        )
      return new Option(
        (custom ? 'Preset' : 'Area ' + (i + 1)) +
          ' · ' +
          center.map((x) => x.toFixed(4) + '°').join(', '),
        i,
      )
    }),
  )
  $('regions').disabled = false
  $('vehicles').max = data.senders
  $('vehicles').value = data.vehicles
  $('stations').value = data.stations
  $('duration').value = data.seconds
  text('capacity', data.senders + ' recorded vehicles')
  $('terrain').disabled = data.synthetic
  $('terrain').checked = data.terrain
  text(
    'network',
    data.synthetic
      ? 'Offline sample · Synthetic roads and BSMs.'
      : data.online
        ? 'SceneBaker requests OSM for your bounds. SRTM can fetch elevation tiles.'
        : 'Local OSM extract · SRTM can fetch missing elevation tiles.',
  )
  if (data.synthetic) text('attribution', 'Synthetic example · Local data')
  else
    $('attribution').innerHTML =
      '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap contributors</a> · SRTM when enabled'
  region()
})

$('copyPython').onclick = async () => {
  const box = $('python')
  try {
    await navigator.clipboard.writeText(box.value)
    text('copyPython', 'Code copied')
  } catch {
    show('python', true)
    box.focus()
    box.select()
    const copied = document.execCommand('copy')
    text('copyPython', copied ? 'Code copied' : 'Code selected · Copy with Ctrl+C or ⌘C')
  }
}
