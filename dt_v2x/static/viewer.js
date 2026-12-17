import * as T from 'three'
import { OrbitControls } from '/vendor/OrbitControls.js'

const vector = ([x, y, z]) => new T.Vector3(x, z, -y)
const palette = {
  ground: 0xe1e8dc,
  building_wall: 0xd4d8d4,
  building_roof: 0xfafaf7,
  road: 0x536875,
  vegetation: 0x669870,
  water: 0x71b3d5,
  park: 0x96bd96,
}

export class Viewer {
  constructor(host) {
    this.el = host
    this.renderer = new T.WebGLRenderer({ antialias: true, preserveDrawingBuffer: true })
    this.renderer.setPixelRatio(Math.min(devicePixelRatio, 2))
    host.append(this.renderer.domElement)
    this.tags = []
    this.tips = []
    this.scene = new T.Scene()
    this.scene.background = new T.Color(0xe2ebe9)
    this.camera = new T.PerspectiveCamera(43, 1, 0.45, 15000)
    this.control = new OrbitControls(this.camera, this.renderer.domElement)
    this.control.maxPolarAngle = 1.46
    this.control.minDistance = 14
    this.control.addEventListener('change', () => this.render())
    this.scene.add(new T.HemisphereLight(0xf9fdff, 0xf2eedb, 1.85))
    const sun = new T.DirectionalLight(0xfff8ec, 1.68)
    sun.position.set(-170, 240, -80)
    this.scene.add(sun)
    this.city = new T.Group()
    this.motion = new T.Group()
    this.scene.add(this.city, this.motion)
    this.lines = new T.LineSegments(
      new T.BufferGeometry(),
      new T.LineBasicMaterial({ color: 0xffbb00, depthTest: false, transparent: true, opacity: 0.94 }),
    )
    this.lines.renderOrder = 4
    this.lines.frustumCulled = false
    this.scene.add(this.lines)
    new ResizeObserver(() => this.resize()).observe(host)
  }
  async load(area, result) {
    this.result = result
    if (this.key !== area.key) {
      const response = await fetch('/api/file/' + area.key + '/geometry.bin')
      if (!response.ok) throw Error('Rebuild this selection to refresh the scene.')
      const buffer = await response.arrayBuffer()
      for (const obj of this.city.children) {
        obj.geometry.dispose()
        obj.material.dispose()
      }
      this.city.clear()
      let offset = 0
      for (const m of area.meshes) {
        const g = new T.BufferGeometry()
        g.setAttribute(
          'position',
          new T.BufferAttribute(new Float32Array(buffer, offset, m.vertices * 3), 3),
        )
        offset += m.vertices * 12
        g.setIndex(new T.BufferAttribute(new Uint32Array(buffer, offset, m.indices), 1))
        offset += m.indices * 4
        g.rotateX(-Math.PI / 2)
        g.computeVertexNormals()
        const mat = new T.MeshLambertMaterial({
          color: palette[m.kind] || 0xced6cb,
          side: T.DoubleSide,
          flatShading: true,
          polygonOffset: m.kind === 'ground',
          polygonOffsetFactor: 2,
          polygonOffsetUnits: 2,
        })
        this.city.add(new T.Mesh(g, mat))
      }
      this.key = area.key
    }
    for (const tag of this.tags) tag.remove()
    this.motion.traverse((obj) => {
      obj.geometry?.dispose()
      obj.material?.dispose()
    })
    this.motion.clear()
    this.endpoints = []
    this.tags = Array.from({ length: result.vehicles + result.sites.length }, (_, i) => {
      const el = document.createElement('span')
      const site = i - result.vehicles
      el.className = site >= 0 ? 'siteTag' : 'carTag'
      if (site >= 0) el.textContent = 'BS ' + (site + 1)
      el.hidden = true
      this.el.append(el)
      return el
    })
    this.cars = Array.from({ length: result.vehicles }, () => {
      const car = new T.Group()
      const box = (w, h, d, y, col) => {
        const obj = new T.Mesh(new T.BoxGeometry(w, h, d), new T.MeshLambertMaterial({ color: col }))
        obj.position.y = y
        car.add(obj)
        return obj
      }
      box(2, 1, 4.8, 0.65, 0x00f4ca)
      box(1.78, 0.63, 2.65, 1.4, 0x143642)
      box(1.72, 0.12, 1.85, 1.75, 0x00efbb)
      box(1.66, 0.25, 0.14, 0.65, 0xff7440).position.z = 2.4
      this.motion.add(car)
      return car
    })
    const span = new T.Box3()
    this.tips = result.sites.map((site) => {
      const bs = vector(site.xyz),
        height = result.radio.site_height_m
      const tower = new T.Mesh(
        new T.CylinderGeometry(0.72, 1.0, height, 12),
        new T.MeshLambertMaterial({ color: 0x1546cc }),
      )
      const tip = new T.Mesh(
        new T.SphereGeometry(1.5, 18, 12),
        new T.MeshBasicMaterial({ color: 0x3569ff, depthTest: false }),
      )
      tip.renderOrder = 5
      this.motion.add(tower, tip)
      tower.position.copy(bs)
      tower.position.y -= height / 2
      tip.position.copy(bs)
      span.expandByPoint(bs)
      return bs
    })
    for (const frame of result.frames) for (const car of frame.cars) span.expandByPoint(vector(car.xyz))
    this.center = span.getCenter(new T.Vector3())
    this.range = Math.max(125, span.getSize(new T.Vector3()).length())
    this.allBounds = span.clone()
    for (const frame of result.frames)
      for (const r of frame.rays) for (const v of r.bounce) this.allBounds.expandByPoint(vector(v))
    this.fit(false)
  }
  fit(all = true) {
    const center = all ? this.allBounds.getCenter(new T.Vector3()) : this.center
    const length = all ? this.allBounds.getSize(new T.Vector3()).length() : this.range
    this.control.target.copy(center)
    const ratio = this.el.clientWidth / Math.max(1, this.el.clientHeight)
    const distance = Math.max(120, length) * (all ? 1.64 : Math.max(1.24, 1.58 / ratio))
    this.camera.position
      .copy(center)
      .addScaledVector(new T.Vector3(-0.86, 1.24, 0.58).normalize(), distance)
    this.control.update()
    this.resize()
  }
  zoom(f) {
    this.camera.position.lerp(this.control.target, 1 - 1 / f)
    this.control.update()
  }
  resize() {
    const w = this.el.clientWidth,
      h = this.el.clientHeight
    if (!w || !h) return
    this.camera.aspect = w / h
    this.camera.updateProjectionMatrix()
    this.renderer.setSize(w, h, false)
    this.render()
  }
  update(frame) {
    this.cars.forEach((car) => (car.visible = false))
    const endpoints = []
    for (const fix of frame.cars) {
      const car = this.cars[fix.id]
      car.visible = true
      endpoints[fix.id] = vector(fix.xyz)
      car.position.copy(endpoints[fix.id])
      car.position.y -= this.result.radio.vehicle_height_m
      car.rotation.y = -T.MathUtils.degToRad(fix.heading)
      // Enlarge markers in overview only. Path endpoints always use the true antenna.
      car.scale.setScalar(Math.min(3, Math.max(1, this.range / 240)))
    }
    this.endpoints = endpoints
    const segments = []
    for (const ray of frame.rays) {
      let last = this.tips[ray.bs]
      for (const end of [...ray.bounce.map(vector), endpoints[ray.id]]) {
        segments.push(last, end)
        last = end
      }
    }
    this.lines.geometry.dispose()
    this.lines.geometry = new T.BufferGeometry().setFromPoints(segments)
    this.render()
  }
  render() {
    if (this.el.hidden) return
    this.renderer.render(this.scene, this.camera)
    this.tags.forEach((tag, i) => {
      const pos = i >= this.result.vehicles ? this.tips[i - this.result.vehicles] : this.endpoints?.[i]
      tag.hidden = true
      if (!pos) return
      const v = pos.clone().project(this.camera)
      if (Math.abs(v.z) > 1 || Math.abs(v.x) > 1 || Math.abs(v.y) > 1) return
      tag.hidden = false
      tag.style.left = (v.x + 1) * 50 + '%'
      tag.style.top = (1 - v.y) * 50 + '%'
    })
  }
}
