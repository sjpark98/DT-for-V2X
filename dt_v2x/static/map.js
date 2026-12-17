// All pointer events use degrees. The server reprojects and validates the exact point.
export class Plan {
  constructor(canvas, onBox, onPoint) {
    this.el = canvas
    this.base = document.createElement('canvas')
    this.ctx = this.base.getContext('2d')
    this.sites = []
    this.frame = null
    this.detail = false
    new ResizeObserver(() => this.draw()).observe(canvas)
    let down
    const position = (e) => {
      const rect = canvas.getBoundingClientRect()
      return [
        this.lat - (e.clientY - rect.top - this.h / 2) / this.my,
        this.lon + (e.clientX - rect.left - this.w / 2) / this.mx,
      ]
    }
    canvas.onpointerdown = (e) => {
      if (!this.data || e.button !== 0) return
      canvas.setPointerCapture(e.pointerId)
      down = position(e)
    }
    canvas.onpointermove = (e) => {
      if (!this.data) return
      const [a, b] = position(e)
      document.getElementById('coords').textContent = a.toFixed(6) + '°, ' + b.toFixed(6) + '°'
      if (!down || this.detail) return
      onBox([a, b])
      this.paint()
    }
    canvas.onpointerup = (e) => {
      if (!down) return
      const p = position(e)
      down = null
      if (this.detail) onPoint(p)
      else onBox(p)
    }
    canvas.onpointercancel = () => {
      down = null
    }
    canvas.onwheel = (e) => {
      e.preventDefault()
      if (!this.data) return
      const [a, b] = position(e)
      this.zoom(e.deltaY < 0 ? 1.25 : 0.8, a, b)
    }
  }
  load(data, detail, bounds) {
    this.data = data
    this.detail = detail
    this.sites = []
    this.frame = null
    this.bounds = bounds
    const pts = data.points
    let s = 90,
      w = 180,
      n = -90,
      e = -180
    for (const [lat, lon] of pts) {
      s = Math.min(s, lat)
      n = Math.max(n, lat)
      w = Math.min(w, lon)
      e = Math.max(e, lon)
    }
    this.extent = detail
      ? bounds
      : data.coverage || [
          Math.min(s, bounds[0]),
          Math.min(w, bounds[1]),
          Math.max(n, bounds[2]),
          Math.max(e, bounds[3]),
        ]
    this.fit()
  }
  fit(box = this.extent) {
    if (!box) return
    const [s, w, n, e] = box
    this.lat = (n + s) / 2
    this.lon = (w + e) / 2
    this.width = Math.max(80, (e - w) * 111320 * Math.cos((this.lat * Math.PI) / 180))
    this.height = Math.max(80, (n - s) * 111320)
    this.factor = this.detail ? 0.89 : 0.9
    this.draw()
  }
  zoom(k, a = this.lat, b = this.lon) {
    if (!this.data) return
    const old = this.factor
    this.factor = Math.min(60, Math.max(0.4, old * k))
    this.lat = a + ((this.lat - a) * old) / this.factor
    this.lon = b + ((this.lon - b) * old) / this.factor
    this.draw()
  }
  xy([a, b]) {
    return [this.w / 2 + (b - this.lon) * this.mx, this.h / 2 - (a - this.lat) * this.my]
  }
  rect([s, w, n, e]) {
    const [x, y] = this.xy([n, w])
    return [x, y, (e - w) * this.mx, (n - s) * this.my]
  }
  line(points) {
    const ctx = this.ctx
    points.forEach((p, i) => (i ? ctx.lineTo(...this.xy(p)) : ctx.moveTo(...this.xy(p))))
  }
  draw() {
    if (!this.data || !this.el.clientWidth) return
    const c = this.ctx
    this.dpr = Math.min(2, window.devicePixelRatio || 1)
    this.w = this.el.clientWidth
    this.h = this.el.clientHeight
    for (const cnv of [this.base, this.el]) {
      cnv.width = this.w * this.dpr
      cnv.height = this.h * this.dpr
      cnv.getContext('2d').scale(this.dpr, this.dpr)
    }
    const s = this.factor * Math.min(this.w / this.width, this.h / this.height)
    this.my = 111320 * s
    this.mx = this.my * Math.cos((this.lat * Math.PI) / 180)
    c.fillStyle = '#eaf1ee'
    c.fillRect(0, 0, this.w, this.h)
    c.strokeStyle = '#d5e3df'
    c.lineWidth = 0.65
    c.beginPath()
    for (let i = (this.w / 2) % 48; i < this.w; i += 48) {
      c.moveTo(i, 0)
      c.lineTo(i, this.h)
    }
    for (let j = (this.h / 2) % 48; j < this.h; j += 48) {
      c.moveTo(0, j)
      c.lineTo(this.w, j)
    }
    c.stroke()
    if (this.data.plan) {
      c.fillStyle = '#d0ddd9'
      this.data.plan.blocks.forEach((p) => {
        c.beginPath()
        this.line(p)
        c.fill()
      })
      c.lineCap = c.lineJoin = 'round'
      for (const [extra, color] of [
        [1.5, '#c9d6d3'],
        [0, '#fcfdfc'],
      ]) {
        c.strokeStyle = color
        for (const [width, points] of this.data.plan.streets) {
          c.beginPath()
          this.line(points)
          c.lineWidth = Math.max(0.65, width * s) + extra
          c.stroke()
        }
      }
    }
    if (this.detail) {
      c.fillStyle = '#f8f9f3'
      c.fillRect(...this.rect(this.bounds))
      for (const [kind, fill] of Object.entries({
        water: '#abd6ee',
        roads: '#85969d',
        buildings: '#cbd3d3',
      })) {
        c.fillStyle = fill
        for (const poly of this.data.overlay[kind]) {
          c.beginPath()
          for (const line of poly) {
            this.line(line)
            c.closePath()
          }
          c.fill('evenodd')
        }
      }
    }
    const q = this.detail ? 2.2 : 2.5
    c.fillStyle = this.detail ? '#00af8f99' : '#047e6d66'
    for (const p of this.data.points) {
      const [x, y] = this.xy(p)
      c.fillRect(x - q / 2, y - q / 2, q, q)
    }
    const dist = [1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 50000, 100000]
      .filter((v) => v * s < 95)
      .pop()
    if (dist) {
      const y = this.h - 23
      c.fillStyle = '#173443'
      c.fillRect(19, y, dist * s, 2)
      c.font = 'bold 11px monospace'
      c.fillText(dist >= 1000 ? dist / 1000 + ' km' : dist + ' m', 19, y - 6)
    }
    this.paint()
  }
  marker(c, point, name, color, r) {
    const [x, y] = this.xy(point)
    c.fillStyle = color
    c.strokeStyle = 'white'
    c.lineWidth = 2
    c.beginPath()
    c.arc(x, y, r, 0, Math.PI * 2)
    c.fill()
    c.stroke()
    if (name) {
      c.font = 'bold 12px system-ui'
      const w = c.measureText(name).width + 22
      const left = Math.min(this.w - w, Math.max(0, x - w / 2)),
        top = Math.max(0, y - 39)
      c.fillStyle = color
      c.beginPath()
      c.roundRect(left, top, w, 24, 5)
      c.fill()
      c.fillStyle = 'white'
      c.fillText(name, left + 11, top + 16)
    }
  }
  paint() {
    if (!this.data) return
    const c = this.el.getContext('2d')
    c.drawImage(this.base, 0, 0, this.w, this.h)
    const [left, top, w, h] = this.rect(this.bounds)
    const x = left + w / 2,
      y = top + h / 2
    c.beginPath()
    c.rect(0, 0, this.w, this.h)
    c.moveTo(left + w, y)
    c.ellipse(x, y, w / 2, h / 2, 0, 0, Math.PI * 2)
    c.fillStyle = '#214a4227'
    c.fill('evenodd')
    c.beginPath()
    c.ellipse(x, y, w / 2, h / 2, 0, 0, Math.PI * 2)
    c.strokeStyle = '#007c69'
    c.lineWidth = 1.8
    c.stroke()
    if (!this.detail) {
      c.fillStyle = '#5fe1b01a'
      c.fill()
      c.beginPath()
      c.arc(x, y, 5, 0, 2 * Math.PI)
      c.fillStyle = 'white'
      c.fill()
      c.stroke()
    }
    if (this.frame)
      for (const car of this.frame.cars) this.marker(c, [car.lat, car.lon], '', '#005649', 4.5)
    for (const site of this.sites)
      this.marker(
        c,
        [site.lat, site.lon],
        'BS ' + (site.id + 1),
        site.id === this.active ? '#164bd5' : '#40578d',
        7,
      )
  }
}
