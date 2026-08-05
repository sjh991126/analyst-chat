/* Shade Tracker HK — client.
 *
 * The server owns the solar and shade maths. The client owns the picture:
 * it pulls the whole city's geometry once and the day's sun path once, then
 * projects shadows itself on every frame. That is what makes dragging the
 * time slider feel instant, and it is why panning anywhere on the map always
 * shows the city rather than a blank void.
 *
 * Rendering is a painter's pipeline over one canvas:
 *   ground tint (time of day) → harbour → street ribbons → shadows →
 *   tree canopy → covered structures → buildings in 2.5D → route →
 *   labels → picked-spot pulse → night wash → scale bar
 *
 * A single requestAnimationFrame loop drives everything that moves: the
 * camera fly-to, the day time-lapse, the route's marching dashes and the
 * pick marker's pulse. Static frames skip the redraw.
 */
'use strict';

const $ = (sel) => document.querySelector(sel);
const api = async (path) => {
  const res = await fetch(path);
  const body = await res.json();
  if (!res.ok) throw new Error(body.detail || body.error || res.statusText);
  return body;
};

const S = {
  meta: null,
  proj: null,
  district: 'central',
  geometry: null,          // whole city, fetched once
  network: null,
  sunpath: null,
  minutes: 15 * 60,        // float while the time-lapse runs
  date: null,
  view: { cx: 0, cy: 0, scale: 0.55 },
  layers: { shadow: true, cover: true, network: true, canopy: true, labels: true },
  pick: null,
  routes: null,
  selectedRoute: 0,
  weather: null,
  playing: false,
  cameraAnim: null,        // {from:{cx,cy,scale}, to:{...}, t0, ms}
  dashOffset: 0,
  pulse: 0,
  bounds: null,            // world-metre bbox of everything drawable
  streetLabels: [],        // [{name, x, y, angle}] derived from the network
  drawnObstacles: [],      // painter-sorted copy of geometry.obstacles
  hinted: false,
};

/* ---------------------------------------------------------- projection */
const toXY = (lat, lon) => [
  (lon - S.proj.origin_lon) * S.proj.m_per_deg_lon,
  (lat - S.proj.origin_lat) * S.proj.m_per_deg_lat,
];
const toLatLon = (x, y) => [
  y / S.proj.m_per_deg_lat + S.proj.origin_lat,
  x / S.proj.m_per_deg_lon + S.proj.origin_lon,
];

const cv = $('#map');
const ctx = cv.getContext('2d');
// Shadows render into an offscreen layer first. Two reasons, both load-
// bearing: (a) each sweep piece is filled as its own path, so the nonzero
// winding of one piece can never cancel another (a single Path2D holding
// footprint + translate + side quads self-cancels where windings oppose,
// which is why shadows silently vanished for rotated footprints); and
// (b) the layer is opaque and composited once at the shadow alpha, so
// overlapping shadows read as one tone instead of stacking darker.
const shadowLayer = document.createElement('canvas');
const shadowCtx = shadowLayer.getContext('2d');
let dpr = 1;
let needsDraw = true;

function resize() {
  dpr = window.devicePixelRatio || 1;
  const r = cv.getBoundingClientRect();
  cv.width = Math.round(r.width * dpr);
  cv.height = Math.round(r.height * dpr);
  shadowLayer.width = cv.width;
  shadowLayer.height = cv.height;
  needsDraw = true;
}

const sx = (x) => (x - S.view.cx) * S.view.scale + cv.width / (2 * dpr);
const sy = (y) => -(y - S.view.cy) * S.view.scale + cv.height / (2 * dpr);
const wx = (px) => (px - cv.width / (2 * dpr)) / S.view.scale + S.view.cx;
const wy = (py) => -(py - cv.height / (2 * dpr)) / S.view.scale + S.view.cy;

/* ------------------------------------------------------------- palette */
const darkScheme = window.matchMedia('(prefers-color-scheme: dark)');

function palette() {
  if (darkScheme.matches) {
    return {
      // Ground leans warm-neutral so the sun wash lightens it instead of
      // turning it olive; shadows go deep blue-black so "sun vs shade" is
      // readable from across the room — that contrast IS the product.
      ground: '#262a31',
      water: '#12283f', waterEdge: '#2a4a6e', waterLabel: 'rgba(120,165,210,0.55)',
      street: 'rgba(215,225,240,0.13)', streetCovered: 'rgba(69,198,163,0.55)',
      streetIndoor: 'rgba(69,198,163,0.95)',
      shadowColor: '#040a1c', shadowAlpha: 0.72,
      canopyShadowColor: '#082a18', canopyShadowAlpha: 0.58,
      canopy: 'rgba(74,152,90,0.38)', canopyEdge: 'rgba(96,190,116,0.6)',
      coverFill: 'rgba(69,198,163,0.10)', coverEdge: 'rgba(69,198,163,0.7)',
      roofLo: '#4a5b78', roofHi: '#8ba3cc', wallShade: 0.62,
      blockRoof: '#39485f', blockWall: '#2b374a',
      label: 'rgba(236,242,250,0.95)', labelHalo: 'rgba(0,0,0,0.65)',
      streetName: 'rgba(180,196,218,0.75)', streetNameHalo: 'rgba(10,15,25,0.8)',
      nightWash: 'rgba(6,10,22,0.5)',
    };
  }
  return {
    ground: '#e9edf3',
    water: '#bad3ea', waterEdge: '#8fb4d6', waterLabel: 'rgba(70,110,155,0.6)',
    street: 'rgba(255,255,255,0.85)', streetCovered: 'rgba(23,150,117,0.6)',
    streetIndoor: 'rgba(23,150,117,0.95)',
    shadowColor: '#2d4173', shadowAlpha: 0.34,
    canopyShadowColor: '#285f37', canopyShadowAlpha: 0.28,
    canopy: 'rgba(110,180,120,0.45)', canopyEdge: 'rgba(70,140,85,0.7)',
    coverFill: 'rgba(23,150,117,0.10)', coverEdge: 'rgba(23,150,117,0.65)',
    roofLo: '#b4c0d4', roofHi: '#7d92b8', wallShade: 0.72,
    blockRoof: '#c6cfdd', blockWall: '#a5b1c4',
    label: 'rgba(25,35,52,0.95)', labelHalo: 'rgba(255,255,255,0.8)',
    streetName: 'rgba(75,92,115,0.85)', streetNameHalo: 'rgba(255,255,255,0.85)',
    nightWash: 'rgba(15,22,45,0.42)',
  };
}

function mix(hexA, hexB, t) {
  const a = parseInt(hexA.slice(1), 16), b = parseInt(hexB.slice(1), 16);
  const ch = (sh) => Math.round(((a >> sh) & 255) + (((b >> sh) & 255) - ((a >> sh) & 255)) * t);
  return `rgb(${ch(16)},${ch(8)},${ch(0)})`;
}
function darken(rgbStr, f) {
  const m = rgbStr.match(/(\d+),(\d+),(\d+)/);
  return `rgb(${Math.round(m[1] * f)},${Math.round(m[2] * f)},${Math.round(m[3] * f)})`;
}

/* ------------------------------------------------------------- sun path */
function sunAt(minutes) {
  const sp = S.sunpath;
  if (!sp || !sp.samples.length) return { altitude: 0, azimuth: 180 };
  const step = sp.step;
  const i = Math.max(0, Math.min(sp.samples.length - 2, Math.floor(minutes / step)));
  const a = sp.samples[i], b = sp.samples[i + 1];
  const t = Math.max(0, Math.min(1, (minutes - a[0]) / (b[0] - a[0] || 1)));
  let da = b[2] - a[2];
  if (da > 180) da -= 360;
  if (da < -180) da += 360;
  return {
    altitude: a[1] + (b[1] - a[1]) * t,
    azimuth: (a[2] + da * t + 360) % 360,
  };
}

const clock = (m) => String(Math.floor(m / 60) % 24).padStart(2, '0') + ':' +
                     String(Math.floor(m % 60)).padStart(2, '0');

/* --------------------------------------------------------- draw helpers */
function polyPath(path, poly, close = true) {
  if (!poly.length) return;
  path.moveTo(sx(poly[0][0]), sy(poly[0][1]));
  for (let i = 1; i < poly.length; i++) path.lineTo(sx(poly[i][0]), sy(poly[i][1]));
  if (close) path.closePath();
}

/** Ground shadow of one prism, as the pieces whose union is the true shape. */
function shadowPieces(poly, base, height, tanAlt, ux, uy) {
  const dLo = base / tanAlt, dHi = (base + height) / tanAlt;
  const ox = ux * dLo, oy = uy * dLo;
  const sxx = ux * (dHi - dLo), syy = uy * (dHi - dLo);
  const A = poly.map(([x, y]) => [x + ox, y + oy]);
  const B = A.map(([x, y]) => [x + sxx, y + syy]);
  const out = [A, B];
  for (let i = 0; i < A.length; i++) {
    const j = (i + 1) % A.length;
    out.push([A[i], A[j], B[j], B[i]]);
  }
  return out;
}

/** Screen-space lift for the 2.5D extrusion, px. Capped so ICC stays sane. */
function liftPx(height) {
  return Math.min(height, 260) * 0.28 * S.view.scale;
}

/* ------------------------------------------------------------------ draw */
function draw() {
  if (!S.proj || !S.geometry) return;
  const P = palette();
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  const w = cv.width / dpr, h = cv.height / dpr;

  const sun = sunAt(S.minutes);
  const night = sun.altitude <= 0;
  const golden = !night && sun.altitude < 12;

  /* ground */
  ctx.fillStyle = P.ground;
  ctx.fillRect(0, 0, w, h);
  if (!night) {
    // Warm wash scaled by sun height; golden hour leans orange. This is what
    // makes "this bit is in the sun" legible at a glance.
    const k = Math.min(1, sun.altitude / 55);
    ctx.fillStyle = golden
      ? `rgba(246,148,74,${(0.16 + 0.08 * (1 - sun.altitude / 12)).toFixed(3)})`
      : `rgba(250,200,95,${(0.08 + 0.16 * k).toFixed(3)})`;
    ctx.fillRect(0, 0, w, h);
  }

  /* harbour */
  for (const water of S.geometry.water || []) {
    const p = new Path2D();
    polyPath(p, water.poly_m);
    ctx.fillStyle = P.water;
    ctx.fill(p);
    ctx.strokeStyle = P.waterEdge;
    ctx.lineWidth = 1.5;
    ctx.stroke(p);
    if (water.label_at && S.view.scale < 0.8) {
      const [lx, ly] = toXY(water.label_at[0], water.label_at[1]);
      ctx.font = `italic ${Math.max(13, 15 * Math.min(1, S.view.scale * 2))}px Georgia, serif`;
      ctx.textAlign = 'center';
      ctx.fillStyle = P.waterLabel;
      ctx.fillText(water.name.split(' ')[0] + ' ' + water.name.split(' ')[1], sx(lx), sy(ly));
      ctx.textAlign = 'start';
    }
  }

  /* street ribbons — the ground people actually walk on */
  if (S.layers.network && S.network) {
    ctx.lineCap = 'round';
    const ribbon = Math.max(2, Math.min(12, 9 * S.view.scale));
    for (const e of S.network.edges) {
      const a = toXY(e.a[0], e.a[1]), b = toXY(e.b[0], e.b[1]);
      ctx.beginPath();
      ctx.moveTo(sx(a[0]), sy(a[1]));
      ctx.lineTo(sx(b[0]), sy(b[1]));
      ctx.strokeStyle = P.street;
      ctx.lineWidth = ribbon;
      ctx.stroke();
    }
    if (S.layers.cover) {
      for (const e of S.network.edges) {
        if (!e.covered) continue;
        const a = toXY(e.a[0], e.a[1]), b = toXY(e.b[0], e.b[1]);
        ctx.beginPath();
        ctx.moveTo(sx(a[0]), sy(a[1]));
        ctx.lineTo(sx(b[0]), sy(b[1]));
        ctx.strokeStyle = e.indoor ? P.streetIndoor : P.streetCovered;
        ctx.lineWidth = Math.max(1.6, ribbon * 0.4);
        ctx.stroke();
      }
    }
  }

  /* shadows */
  const tanAlt = Math.tan(sun.altitude * Math.PI / 180);
  const bearing = (sun.azimuth + 180) * Math.PI / 180;
  const ux = Math.sin(bearing), uy = Math.cos(bearing);
  if (S.layers.shadow && !night && sun.altitude > 3) {
    for (const [kindWanted, color, alpha] of [
        ['hard', P.shadowColor, P.shadowAlpha],
        ['soft', P.canopyShadowColor, P.canopyShadowAlpha]]) {
      shadowCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
      shadowCtx.clearRect(0, 0, w, h);
      shadowCtx.fillStyle = color;
      let any = false;
      for (const o of S.geometry.obstacles) {
        const soft = o.kind === 'canopy';
        if (soft !== (kindWanted === 'soft')) continue;
        if (soft && !S.layers.canopy) continue;
        for (const piece of shadowPieces(o.poly_m, o.base, o.height, tanAlt, ux, uy)) {
          const path = new Path2D();
          polyPath(path, piece);
          shadowCtx.fill(path);
          any = true;
        }
      }
      if (any) {
        ctx.save();
        ctx.setTransform(1, 0, 0, 1, 0, 0);
        ctx.globalAlpha = alpha;
        ctx.drawImage(shadowLayer, 0, 0);
        ctx.restore();
      }
    }
  }

  /* tree canopy */
  if (S.layers.canopy) {
    const p = new Path2D();
    for (const o of S.geometry.obstacles) if (o.kind === 'canopy') polyPath(p, o.poly_m);
    ctx.fillStyle = P.canopy;
    ctx.fill(p, 'nonzero');
    ctx.strokeStyle = P.canopyEdge;
    ctx.lineWidth = 1.2;
    ctx.stroke(p);
  }

  /* covered structures (footprint outlines under the buildings) */
  if (S.layers.cover) {
    const p = new Path2D();
    for (const c of S.geometry.covers) polyPath(p, c.poly_m);
    ctx.fillStyle = P.coverFill;
    ctx.fill(p, 'nonzero');
    ctx.strokeStyle = P.coverEdge;
    ctx.lineWidth = 1.1;
    ctx.stroke(p);
  }

  /* buildings, extruded — painter order: back of screen first */
  for (const o of S.drawnObstacles) {
    if (o.kind === 'canopy') continue;
    const lift = liftPx(o.height);
    const roofBase = o.kind === 'building'
      ? mix(palette().roofLo.startsWith('#') ? P.roofLo : P.roofLo, P.roofHi,
            Math.min(1, o.height / 260))
      : P.blockRoof;
    const roof = roofBase.startsWith('#') ? roofBase : roofBase;
    const wall = o.kind === 'building'
      ? darken(roof.startsWith('rgb') ? roof : mix(roof, roof, 0), P.wallShade)
      : P.blockWall;

    // walls: connect each footprint edge to its lifted copy
    const pts = o.poly_m.map(([x, y]) => [sx(x), sy(y)]);
    const top = pts.map(([px, py]) => [px, py - lift]);
    ctx.beginPath();
    for (let i = 0; i < pts.length; i++) {
      const j = (i + 1) % pts.length;
      ctx.moveTo(pts[i][0], pts[i][1]);
      ctx.lineTo(pts[j][0], pts[j][1]);
      ctx.lineTo(top[j][0], top[j][1]);
      ctx.lineTo(top[i][0], top[i][1]);
      ctx.closePath();
    }
    ctx.fillStyle = wall;
    ctx.fill();
    // roof
    ctx.beginPath();
    ctx.moveTo(top[0][0], top[0][1]);
    for (let i = 1; i < top.length; i++) ctx.lineTo(top[i][0], top[i][1]);
    ctx.closePath();
    ctx.fillStyle = roof.startsWith('#') ? mix(roof, roof, 0) : roof;
    ctx.fill();
    ctx.strokeStyle = darkScheme.matches ? 'rgba(160,185,220,0.28)' : 'rgba(60,80,110,0.3)';
    ctx.lineWidth = 0.8;
    ctx.stroke();
  }

  drawRoute();
  drawLabels(P, w, h);
  drawPick(P);

  if (night) {
    ctx.fillStyle = P.nightWash;
    ctx.fillRect(0, 0, w, h);
  }
  drawScale(P, w, h);
  checkOffmap();
}

function drawRoute() {
  if (!S.routes || !S.routes.routes[S.selectedRoute]) return;
  const r = S.routes.routes[S.selectedRoute];
  ctx.lineCap = 'round';
  ctx.lineJoin = 'round';
  // casing for contrast on any background
  ctx.beginPath();
  for (const leg of r.legs) {
    const a = toXY(leg.from[0], leg.from[1]), b = toXY(leg.to[0], leg.to[1]);
    ctx.moveTo(sx(a[0]), sy(a[1]));
    ctx.lineTo(sx(b[0]), sy(b[1]));
  }
  ctx.strokeStyle = darkScheme.matches ? 'rgba(8,12,20,0.85)' : 'rgba(255,255,255,0.9)';
  ctx.lineWidth = 9;
  ctx.stroke();
  for (const leg of r.legs) {
    const a = toXY(leg.from[0], leg.from[1]), b = toXY(leg.to[0], leg.to[1]);
    ctx.beginPath();
    ctx.moveTo(sx(a[0]), sy(a[1]));
    ctx.lineTo(sx(b[0]), sy(b[1]));
    ctx.lineWidth = 5.5;
    ctx.strokeStyle = leg.covered ? '#45c6a3'
      : (leg.lit_fraction > 0.6 ? '#f5c451' : '#7aa2eb');
    ctx.stroke();
  }
  // marching dashes show direction of travel
  ctx.beginPath();
  for (const leg of r.legs) {
    const a = toXY(leg.from[0], leg.from[1]), b = toXY(leg.to[0], leg.to[1]);
    ctx.moveTo(sx(a[0]), sy(a[1]));
    ctx.lineTo(sx(b[0]), sy(b[1]));
  }
  ctx.setLineDash([3, 14]);
  ctx.lineDashOffset = -S.dashOffset;
  ctx.strokeStyle = darkScheme.matches ? 'rgba(255,255,255,0.9)' : 'rgba(20,30,50,0.85)';
  ctx.lineWidth = 2.5;
  ctx.stroke();
  ctx.setLineDash([]);

  for (const [pt, col, lbl] of [[r.coords[0], '#45c6a3', 'A'],
                                [r.coords[r.coords.length - 1], '#f5c451', 'B']]) {
    const p = toXY(pt[0], pt[1]);
    ctx.beginPath();
    ctx.arc(sx(p[0]), sy(p[1]), 9, 0, Math.PI * 2);
    ctx.fillStyle = col;
    ctx.fill();
    ctx.strokeStyle = darkScheme.matches ? '#0d1117' : '#ffffff';
    ctx.lineWidth = 2.5;
    ctx.stroke();
    ctx.fillStyle = '#141a24';
    ctx.font = 'bold 11px system-ui, sans-serif';
    ctx.textAlign = 'center';
    ctx.fillText(lbl, sx(p[0]), sy(p[1]) + 4);
    ctx.textAlign = 'start';
  }
}

function drawLabels(P, w, h) {
  if (!S.layers.labels) return;
  ctx.textAlign = 'center';

  /* street names, rotated along the street */
  if (S.view.scale > 0.42) {
    ctx.font = '10.5px system-ui, sans-serif';
    const placed = [];
    for (const sl of S.streetLabels) {
      const px = sx(sl.x), py = sy(sl.y);
      if (px < 40 || py < 30 || px > w - 40 || py > h - 80) continue;
      if (placed.some((q) => Math.abs(q[0] - px) < 130 && Math.abs(q[1] - py) < 22)) continue;
      placed.push([px, py]);
      ctx.save();
      ctx.translate(px, py);
      let ang = sl.angle;
      if (ang > Math.PI / 2 || ang < -Math.PI / 2) ang += Math.PI;   // never upside down
      ctx.rotate(ang);
      ctx.fillStyle = P.streetNameHalo;
      ctx.fillText(sl.name, 1, -3);
      ctx.fillStyle = P.streetName;
      ctx.fillText(sl.name, 0, -4);
      ctx.restore();
    }
  }

  /* building names on the roofs, tallest first, collision-pruned */
  if (S.view.scale > 0.3) {
    ctx.font = '11px system-ui, sans-serif';
    const placed = [];
    const candidates = S.geometry.obstacles
      .filter((o) => o.kind === 'building' && o.height >= 110)
      .sort((a, b) => b.height - a.height);
    for (const o of candidates) {
      let cx = 0, cy = 0;
      for (const [x, y] of o.poly_m) { cx += x; cy += y; }
      cx /= o.poly_m.length; cy /= o.poly_m.length;
      const px = sx(cx), py = sy(cy) - liftPx(o.height) - 5;
      if (px < 60 || py < 24 || px > w - 60 || py > h - 70) continue;
      if (px < 250 && py < 200) continue;                 // HUD corner
      if (px > w - 190 && py < 190) continue;             // legend corner
      if (placed.some((q) => Math.abs(q[0] - px) < 100 && Math.abs(q[1] - py) < 16)) continue;
      const label = o.name.replace(/[^\x00-\x7F]+/g, '').replace(/\s*\(.*$/, '').trim();
      if (!label) continue;
      placed.push([px, py]);
      ctx.fillStyle = P.labelHalo;
      ctx.fillText(label, px + 1, py + 1);
      ctx.fillStyle = P.label;
      ctx.fillText(label, px, py);
    }
  }
  ctx.textAlign = 'start';
}

function drawPick(P) {
  if (!S.pick) return;
  const [x, y] = toXY(S.pick.lat, S.pick.lon);
  const px = sx(x), py = sy(y);
  // pulse: expanding, fading ring
  const t = (S.pulse % 1);
  ctx.beginPath();
  ctx.arc(px, py, 7 + t * 16, 0, Math.PI * 2);
  ctx.strokeStyle = `rgba(245,196,81,${(0.7 * (1 - t)).toFixed(3)})`;
  ctx.lineWidth = 2.5;
  ctx.stroke();
  ctx.beginPath();
  ctx.arc(px, py, 7, 0, Math.PI * 2);
  ctx.strokeStyle = '#f5c451';
  ctx.lineWidth = 2.5;
  ctx.stroke();
  ctx.beginPath();
  ctx.arc(px, py, 2.5, 0, Math.PI * 2);
  ctx.fillStyle = '#f5c451';
  ctx.fill();
}

function drawScale(P, w, h) {
  const targetPx = 90;
  const raw = targetPx / S.view.scale;
  const nice = [10, 20, 50, 100, 200, 500, 1000, 2000].reduce(
    (best, v) => (Math.abs(v - raw) < Math.abs(best - raw) ? v : best), 100);
  const px = nice * S.view.scale;
  const x0 = w - px - 18, y0 = h - 74;
  ctx.strokeStyle = P.streetName;
  ctx.lineWidth = 1.5;
  ctx.beginPath();
  ctx.moveTo(x0, y0 - 4); ctx.lineTo(x0, y0); ctx.lineTo(x0 + px, y0);
  ctx.lineTo(x0 + px, y0 - 4);
  ctx.stroke();
  ctx.fillStyle = P.streetName;
  ctx.font = '11px ui-monospace, monospace';
  ctx.fillText(nice >= 1000 ? (nice / 1000) + ' km' : nice + ' m',
               x0 + px / 2 - 14, y0 - 7);
}

/* ---------------------------------------------------- animation master */
let lastTs = 0;
function frame(ts) {
  const dt = Math.min(0.1, (ts - lastTs) / 1000 || 0);
  lastTs = ts;
  let animating = false;

  if (S.cameraAnim) {
    const a = S.cameraAnim;
    const t = Math.min(1, (ts - a.t0) / a.ms);
    const e = t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2;
    S.view.cx = a.from.cx + (a.to.cx - a.from.cx) * e;
    S.view.cy = a.from.cy + (a.to.cy - a.from.cy) * e;
    S.view.scale = a.from.scale + (a.to.scale - a.from.scale) * e;
    if (t >= 1) S.cameraAnim = null;
    animating = true;
  }

  if (S.playing) {
    S.minutes = (S.minutes + dt * 75) % 1440;   // whole day in ~19 s
    $('#time').value = Math.round(S.minutes);
    $('#clock').value = clock(S.minutes);
    updateDial();
    animating = true;
  }

  if (S.routes) { S.dashOffset += dt * 26; animating = true; }
  if (S.pick) { S.pulse = (S.pulse + dt * 0.8) % 1; animating = true; }

  if (needsDraw || animating) {
    draw();
    needsDraw = false;
  }
  requestAnimationFrame(frame);
}

function flyTo(cx, cy, scale, ms = 750) {
  S.cameraAnim = {
    from: { cx: S.view.cx, cy: S.view.cy, scale: S.view.scale },
    to: { cx, cy, scale },
    t0: performance.now(), ms,
  };
}

/* --------------------------------------------------------------- loading */
async function loadAll() {
  [S.geometry, S.network] = await Promise.all([
    api('/api/geometry?all=1'),
    api('/api/network'),
  ]);

  // painter order for the 2.5D pass: back of screen (large world y) first
  S.drawnObstacles = S.geometry.obstacles
    .filter((o) => o.kind !== 'canopy')
    .map((o) => {
      let cy = 0;
      for (const pt of o.poly_m) cy += pt[1];
      return { ...o, _cy: cy / o.poly_m.length };
    })
    .sort((a, b) => b._cy - a._cy);

  // world bounds of everything drawable, for the off-map hint
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  const eat = (poly) => {
    for (const [x, y] of poly) {
      x0 = Math.min(x0, x); y0 = Math.min(y0, y);
      x1 = Math.max(x1, x); y1 = Math.max(y1, y);
    }
  };
  for (const o of S.geometry.obstacles) eat(o.poly_m);
  for (const wtr of S.geometry.water || []) eat(wtr.poly_m);
  S.bounds = [x0, y0, x1, y1];

  // one label per street name, on its longest segment
  const byName = {};
  for (const e of S.network.edges) {
    if (e.kind !== 'street' && e.kind !== 'promenade') continue;
    if (!byName[e.name] || e.length > byName[e.name].length) byName[e.name] = e;
  }
  S.streetLabels = Object.values(byName).map((e) => {
    const a = toXY(e.a[0], e.a[1]), b = toXY(e.b[0], e.b[1]);
    return {
      name: e.name,
      x: (a[0] + b[0]) / 2, y: (a[1] + b[1]) / 2,
      angle: -Math.atan2(b[1] - a[1], b[0] - a[0]),
    };
  });
}

async function loadSunPath() {
  const d = S.meta.districts.find((x) => x.id === S.district) || S.meta.districts[0];
  S.sunpath = await api(`/api/sunpath?lat=${d.lat}&lon=${d.lon}&date=${S.date}&step=5`);
  needsDraw = true;
}

function flyToDistrict(id, ms = 750) {
  S.district = id;
  const d = S.meta.districts.find((x) => x.id === id) || S.meta.districts[0];
  const [cx, cy] = toXY(d.lat, d.lon);
  const scale = Math.min(cv.width / dpr, cv.height / dpr) / (d.span * 1.5);
  flyTo(cx, cy, scale, ms);
  loadSunPath();
  renderAbout();
}

/* ------------------------------------------------------------ off-map hint */
function checkOffmap() {
  const el = $('#offmap');
  if (!el || !S.bounds) return;
  const m = 900;   // grace margin, metres
  const off = S.view.cx < S.bounds[0] - m || S.view.cx > S.bounds[2] + m ||
              S.view.cy < S.bounds[1] - m || S.view.cy > S.bounds[3] + m;
  el.classList.toggle('hidden', !off);
}

function syncDistrictToView() {
  let best = null, bestD = Infinity;
  for (const d of S.meta.districts) {
    const [x, y] = toXY(d.lat, d.lon);
    const dist = Math.hypot(x - S.view.cx, y - S.view.cy);
    if (dist < bestD) { bestD = dist; best = d; }
  }
  if (best && bestD < 1300 && best.id !== S.district) {
    S.district = best.id;
    $('#district').value = best.id;
    loadSunPath();
    renderAbout();
  }
}

/* ------------------------------------------------------------ interaction */
let drag = null;
cv.addEventListener('pointerdown', (e) => {
  dismissHint();
  S.cameraAnim = null;
  cv.setPointerCapture(e.pointerId);
  drag = { x: e.offsetX, y: e.offsetY, cx: S.view.cx, cy: S.view.cy, moved: 0 };
});
cv.addEventListener('pointermove', (e) => {
  if (!drag) return;
  const dx = e.offsetX - drag.x, dy = e.offsetY - drag.y;
  drag.moved = Math.max(drag.moved, Math.abs(dx) + Math.abs(dy));
  S.view.cx = drag.cx - dx / S.view.scale;
  S.view.cy = drag.cy + dy / S.view.scale;
  needsDraw = true;
});
cv.addEventListener('pointerup', (e) => {
  const wasDrag = drag && drag.moved > 5;
  drag = null;
  if (wasDrag) syncDistrictToView();
  else pickPoint(e.offsetX, e.offsetY);
});
cv.addEventListener('wheel', (e) => {
  e.preventDefault();
  dismissHint();
  S.cameraAnim = null;
  const before = [wx(e.offsetX), wy(e.offsetY)];
  S.view.scale = Math.max(0.06, Math.min(6, S.view.scale * Math.exp(-e.deltaY * 0.0015)));
  const after = [wx(e.offsetX), wy(e.offsetY)];
  S.view.cx += before[0] - after[0];
  S.view.cy += before[1] - after[1];
  needsDraw = true;
}, { passive: false });

function dismissHint() {
  if (S.hinted) return;
  S.hinted = true;
  const el = $('#hint');
  if (el) el.classList.add('hidden');
}

function stamp() {
  return `${S.date}T${clock(S.minutes)}`;
}

async function pickPoint(px, py) {
  const [lat, lon] = toLatLon(wx(px), wy(py));
  S.pick = { lat, lon };
  S.pulse = 0;
  needsDraw = true;
  // jump the panel to the Spot tab so the tap visibly did something
  activateTab('spot');
  renderSpot({ loading: true });
  try {
    const data = await api(`/api/shade?lat=${lat.toFixed(6)}&lon=${lon.toFixed(6)}&t=${stamp()}`);
    renderSpot(data);
  } catch (err) {
    renderSpot({ error: err.message });
  }
}

/* ----------------------------------------------------------- rendering UI */
const STATE_COPY = {
  sun: ['In full sun', 'Nothing is blocking the beam here.', 'sun'],
  building: ['In building shadow', '', 'shade'],
  block: ['In building shadow', '', 'shade'],
  canopy: ['Under tree canopy', 'Foliage scatters some light through.', 'shade'],
  cover: ['Under cover', '', 'cover'],
  terrain: ['Behind the hills', 'The ridge has taken the sun early here.', 'shade'],
  twilight: ['Twilight', 'The sun is below the horizon.', 'shade'],
  night: ['Night', 'The sun is well below the horizon.', 'shade'],
};

function renderSpot(data) {
  const el = $('#spot');
  if (data.loading) { el.innerHTML = '<p class="hint">Reading…</p>'; return; }
  if (data.error) { el.innerHTML = `<p class="err">${data.error}</p>`; return; }

  const [title, blurb, cls] = STATE_COPY[data.state] || ['—', '', 'shade'];
  let detail = blurb;
  if (data.cover) {
    detail = `${data.cover.name}${data.cover.aircon ? ' — air-conditioned' : ''}`;
  } else if (data.blocked_by && data.blocked_by.length) {
    detail = `Blocked by ${data.blocked_by[0].name} (${Math.round(data.blocked_by[0].height)} m)`;
  }

  const heat = data.heat || {};
  const ben = data.shade_benefit || {};
  const bandCls = { amber: 'warn', red: 'alert', black: 'alert' }[heat.band] || '';

  el.innerHTML = `
    <div class="verdict ${cls} pop-in">
      <h3>${title}</h3>
      <p>${detail || ''}</p>
    </div>
    <div class="stats">
      <div class="stat"><span>Exposure index</span><b>${data.exposure_index}</b></div>
      <div class="stat"><span>Sky view factor</span><b>${(data.sky_view_factor ?? 0).toFixed(2)}</b></div>
      <div class="stat"><span>Direct beam</span><b>${Math.round(data.load.beam)} W/m²</b></div>
      <div class="stat"><span>Diffuse skylight</span><b>${Math.round(data.load.diffuse)} W/m²</b></div>
    </div>

    <h4 class="sec">Modelled heat stress</h4>
    <div class="stats">
      <div class="stat"><span>Heat index here</span><b class="${bandCls}">${heat.hkhi ?? '—'}</b></div>
      <div class="stat"><span>Mean radiant temp</span><b>${heat.tmrt ?? '—'} °C</b></div>
    </div>
    ${ben.delta !== undefined ? `<p class="note">Stepping from open sun into shade at this spot
      drops the modelled heat index by <b>${ben.delta} °C</b>
      (radiant temperature ${ben.tmrt_delta} °C lower)${
        ben.sun.band !== ben.shade.band
          ? `, crossing out of the <b>${ben.sun.band}</b> heat-stress band`
          : ''}.</p>` : ''}
    <p class="note">${data.heat_note || ''}</p>
    <p class="note">Sun ${data.sun.altitude.toFixed(1)}° up, bearing ${data.sun.azimuth.toFixed(0)}°;
       shadows fall towards ${data.sun.shadow_bearing.toFixed(0)}°.</p>`;
}

async function loadDay() {
  if (!S.pick) return;
  const el = $('#day');
  el.innerHTML = '<p class="hint">Computing the day…</p>';
  try {
    const d = await api(`/api/timeline?lat=${S.pick.lat.toFixed(6)}&lon=${S.pick.lon.toFixed(6)}&date=${S.date}&step=10`);
    const bars = d.series.map((s) => {
      const c = s.state === 'sun' ? '#f5c451'
        : s.state === 'night' || s.state === 'twilight' ? '#1b2436'
        : s.state === 'cover' ? '#45c6a3'
        : s.state === 'canopy' ? '#4f9d5d' : '#3f5f9e';
      return `<i style="background:${c}" title="${s.t} ${s.state}"></i>`;
    }).join('');
    const kept = [];
    for (const x of d.intervals.filter((v) => v.to_minutes - v.from_minutes >= 20)) {
      const prev = kept[kept.length - 1];
      if (prev && prev.sun === x.sun) { prev.to = x.to; prev.to_minutes = x.to_minutes; }
      else kept.push({ ...x });
    }
    const iv = kept.map((x) => `<li><span class="${x.sun ? 'lit' : 'dark'}">${x.sun ? 'Sun' : 'Shade'}</span>
        <span>${x.from}–${x.to}</span></li>`).join('');
    el.innerHTML = `
      <div class="tl pop-in">${bars}</div>
      <div class="tl-axis"><span>00:00</span><span>06:00</span><span>12:00</span><span>18:00</span><span>24:00</span></div>
      <div class="stats" style="margin-top:14px">
        <div class="stat"><span>Shaded share of daylight</span><b>${Math.round(d.shade_share * 100)}%</b></div>
        <div class="stat"><span>Sunrise → sunset</span><b>${d.sun_times.sunrise}–${d.sun_times.sunset}</b></div>
      </div>
      ${d.sun_is_north_at_noon ? `<p class="note flag">Today the midday sun is NORTH of the zenith —
        shadows fall south, so the north pavement of an east-west street is the shaded one.</p>` : ''}
      <h4 class="sec">Sun and shade windows</h4>
      <ul class="intervals">${iv || '<li>No long spells either way.</li>'}</ul>`;
  } catch (err) {
    el.innerHTML = `<p class="err">${err.message}</p>`;
  }
}

async function runRoute() {
  const el = $('#routes');
  el.innerHTML = '<p class="hint">Comparing…</p>';
  try {
    const data = await api(`/api/route?from=${$('#from').value}&to=${$('#to').value}&t=${stamp()}`);
    S.routes = data; S.selectedRoute = 0;
    const cards = data.routes.map((r, i) => {
      const legs = r.legs.map((l) => `<li class="${l.covered ? 'covered' : (l.lit_fraction > 0.6 ? 'exposed' : '')}">${l.instruction}</li>`).join('');
      return `<div class="route pop-in ${i === 0 ? 'sel' : ''}" data-i="${i}" style="animation-delay:${i * 70}ms">
        <header><h5>${r.label}</h5>
          <span class="num">${r.minutes} min · ${r.distance} m</span></header>
        <div class="bar"><i style="width:${Math.round(r.shade_share * 100)}%"></i></div>
        <span class="num">${Math.round(r.shade_share * 100)}% shaded ·
          ${Math.round(r.covered_share * 100)}% under cover · ${r.dose_kj} kJ/m²</span>
        ${r.extra_minutes > 0 ? `<div class="gain">+${r.extra_minutes} min for ${Math.round(r.dose_cut * 100)}% less sun</div>` : ''}
        <ul class="legs">${legs}</ul>
      </div>`;
    }).join('');
    el.innerHTML = cards;
    el.querySelectorAll('.route').forEach((node) => node.addEventListener('click', () => {
      S.selectedRoute = +node.dataset.i;
      el.querySelectorAll('.route').forEach((n) => n.classList.toggle('sel', n === node));
      needsDraw = true;
    }));
    fitToRoute(data.routes[0]);
  } catch (err) {
    el.innerHTML = `<p class="err">${err.message}</p>`;
  }
}

/** Frame the whole route with an animated fly-to. */
function fitToRoute(route) {
  if (!route || !route.coords.length) return;
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  for (const [lat, lon] of route.coords) {
    const [x, y] = toXY(lat, lon);
    x0 = Math.min(x0, x); y0 = Math.min(y0, y);
    x1 = Math.max(x1, x); y1 = Math.max(y1, y);
  }
  const w = cv.width / dpr, h = cv.height / dpr;
  const pad = 90;
  flyTo((x0 + x1) / 2, (y0 + y1) / 2,
        Math.max(0.06, Math.min(6,
          Math.min((w - pad * 2) / Math.max(60, x1 - x0),
                   (h - pad * 2) / Math.max(60, y1 - y0)))),
        850);
}

function renderConditions() {
  const w = S.weather;
  if (!w) return;
  const c = w.current;
  const bits = [];
  bits.push(`<span class="chip"><span>Air</span><b>${c.temperature ?? '—'}°C</b></span>`);
  if (w.uv) {
    const cls = w.uv.index >= 8 ? 'alert' : (w.uv.index >= 6 ? 'warn' : '');
    bits.push(`<span class="chip ${cls}"><span>UV</span><b>${w.uv.index}</b><span>${w.uv.band}</span></span>`);
  }
  if (w.heat_stress && w.heat_stress.in_force) {
    bits.push(`<span class="chip alert"><b>${w.heat_stress.band || ''} heat stress warning</b></span>`);
  }
  bits.push(`<span class="chip modelled">${c.source === 'hko' ? 'live HKO' : 'monthly normal'}</span>`);
  $('#conditions').innerHTML = bits.join('');
}

function renderAbout() {
  const st = S.meta.stats;
  const d = S.meta.districts.find((x) => x.id === S.district);
  $('#about').innerHTML = `
    <h3>Hong Kong breaks the usual shade rules</h3>
    <p>Hong Kong sits at 22.3°N — <b>inside</b> the Tropic of Cancer. For about
       five weeks around late June the sun passes <b>north</b> of the zenith,
       not just at noon but from sunrise to sunset, so shadows fall south and
       the shaded pavement of an east–west street is the <b>north</b> one. Most
       of the year it is the south one. Apps built for temperate cities quietly
       assume the second case all year.</p>

    <h3>Near noon in summer, facades stop working</h3>
    <p>At the June solstice the midday sun is 88.9° up, so a 30 m building
       casts a shadow about <b>0.6 m</b> long. From roughly 11:00 to 14:00 in
       June and July, building shadow is simply not available at street level —
       only awnings, arcades, footbridges and tree crowns are. That is why this
       app treats the covered network as a first-class layer instead of an
       afterthought.</p>

    <h3>The covered network is the real asset</h3>
    <p>The dataset carries <b>${(st.covered_metres / 1000).toFixed(1)} km</b> of
       covered walking out of ${(st.network_metres / 1000).toFixed(1)} km mapped:
       elevated walkways, podium malls, MTR subways, shophouse arcades and the
       Central–Mid-Levels Escalator. Routing prices these in and reports how much
       of a route is roofed and how much is air-conditioned.</p>

    <h3>Heat, not just light</h3>
    <p>At 80% humidity sweat barely evaporates, so radiant load is the lever
       shade can actually pull. The spot readout models the <b>Hong Kong Heat
       Index</b> — the WBGT-family measure behind the Labour Department's
       Amber/Red/Black Heat Stress at Work Warning — for both sun and shade at
       the point you tapped. Those numbers are modelled, not official readings.</p>

    <h3>Terrain counts too</h3>
    <p>Victoria Peak is 552 m and barely 2 km from Central, so on a winter
       afternoon the hill takes the sun well before the almanac's sunset. The
       engine carries ${st.peaks} ridges and reports that as its own kind of shade.</p>

    ${d ? `<h3>${d.name} ${d.name_zh || ''}</h3><p>${d.blurb}</p>` : ''}

    <h3>What this data is</h3>
    <p>Landmark towers carry real heights and hand-placed footprints; the
       ribbons lining each street are generalised blocks at typical district
       heights, broken at every cross-street. It is good enough to answer
       "which side of the street", and it is not a LiDAR surface model. Point
       <code>/api/import</code> at Lands Department or OpenStreetMap building
       polygons to replace it with surveyed data.</p>`;
}

/* -------------------------------------------------------------- controls */
const LEGEND = [
  { key: null, label: 'Sunlit ground', swatch: 'sw-sun' },
  { key: 'shadow', label: 'Building shadow', swatch: 'sw-shadow' },
  { key: 'canopy', label: 'Tree canopy', swatch: 'sw-canopy' },
  { key: 'cover', label: 'Covered walk', swatch: 'sw-cover' },
  { key: 'network', label: 'Streets', swatch: 'sw-street' },
  { key: 'labels', label: 'Labels', swatch: 'sw-label' },
];

function buildLegend() {
  const el = $('#legend');
  el.innerHTML = LEGEND.map((item) => `
    <button class="lg ${item.key ? '' : 'fixed'}" data-key="${item.key || ''}">
      <i class="${item.swatch}"></i><span>${item.label}</span>
    </button>`).join('');
  el.querySelectorAll('.lg').forEach((btn) => {
    const key = btn.dataset.key;
    if (!key) return;
    btn.addEventListener('click', () => {
      S.layers[key] = !S.layers[key];
      btn.classList.toggle('off', !S.layers[key]);
      needsDraw = true;
    });
  });
}

function activateTab(name) {
  document.querySelectorAll('.tab').forEach((t) =>
    t.classList.toggle('active', t.dataset.tab === name));
  document.querySelectorAll('.tabpane').forEach((p) =>
    p.classList.toggle('active', p.id === 'pane-' + name));
  if (name === 'day') loadDay();
}

function bindUI() {
  const dsel = $('#district');
  dsel.innerHTML = S.meta.districts
    .map((d) => `<option value="${d.id}">${d.name} ${d.name_zh || ''}</option>`).join('');
  dsel.value = S.district;
  dsel.addEventListener('change', () => flyToDistrict(dsel.value));

  const opts = S.meta.places
    .map((p) => `<option value="${p.id}">${p.name}</option>`).join('');
  $('#from').innerHTML = opts;
  $('#to').innerHTML = opts;
  $('#from').value = 'western_market_poi';
  $('#to').value = 'pacific_place_poi';
  $('#btn-route').addEventListener('click', runRoute);

  $('#time').value = S.minutes;
  $('#time').addEventListener('input', (e) => {
    stopPlaying();
    S.minutes = +e.target.value;
    $('#clock').value = clock(S.minutes);
    updateDial();
    needsDraw = true;
  });
  $('#date').value = S.date;
  $('#date').addEventListener('change', async (e) => {
    S.date = e.target.value;
    await loadSunPath();
    updateDial();
    if ($('#pane-day').classList.contains('active')) loadDay();
  });
  $('#btn-now').addEventListener('click', () => {
    stopPlaying();
    const now = new Date(S.meta.now);
    S.date = S.meta.now.slice(0, 10);
    S.minutes = now.getHours() * 60 + now.getMinutes();
    $('#date').value = S.date;
    $('#time').value = S.minutes;
    $('#clock').value = clock(S.minutes);
    loadSunPath().then(updateDial);
  });

  $('#play').addEventListener('click', () => {
    S.playing ? stopPlaying() : startPlaying();
  });

  buildLegend();

  document.querySelectorAll('.tab').forEach((tab) =>
    tab.addEventListener('click', () => activateTab(tab.dataset.tab)));

  // off-map rescue buttons: one per district
  const om = $('#offmap-btns');
  om.innerHTML = S.meta.districts
    .map((d) => `<button data-d="${d.id}">${d.name}</button>`).join('');
  om.querySelectorAll('button').forEach((b) =>
    b.addEventListener('click', () => {
      $('#district').value = b.dataset.d;
      flyToDistrict(b.dataset.d);
    }));

  window.addEventListener('resize', resize);
  darkScheme.addEventListener('change', () => { needsDraw = true; });
}

function startPlaying() {
  S.playing = true;
  $('#play').textContent = '⏸';
  $('#play').title = 'Pause the day';
  dismissHint();
}
function stopPlaying() {
  if (!S.playing) return;
  S.playing = false;
  S.minutes = Math.round(S.minutes);
  $('#play').textContent = '▶';
  $('#play').title = 'Play the whole day';
}

function updateDial() {
  const sun = sunAt(S.minutes);
  const r = 45;
  const a = (sun.azimuth - 90) * Math.PI / 180;
  const x = Math.cos(a) * r, y = Math.sin(a) * r;
  $('#dial-ray').setAttribute('x2', x.toFixed(1));
  $('#dial-ray').setAttribute('y2', y.toFixed(1));
  const dot = $('#dial-sun');
  dot.setAttribute('cx', x.toFixed(1));
  dot.setAttribute('cy', y.toFixed(1));
  dot.classList.toggle('down', sun.altitude <= 0);
  const ratio = sun.altitude > 3 ? (1 / Math.tan(sun.altitude * Math.PI / 180)) : null;
  $('#sundial-read').innerHTML = sun.altitude <= 0
    ? '<b>Sun down</b>'
    : `<b>${sun.altitude.toFixed(0)}° up</b>az ${sun.azimuth.toFixed(0)}°<br>` +
      `shadow ${ratio ? ratio.toFixed(2) + '×h' : '—'}`;
}

/* ------------------------------------------------------------------ boot */
(async function boot() {
  try {
    S.meta = await api('/api/meta');
    S.proj = S.meta.projection;
    const now = new Date(S.meta.now);
    S.date = S.meta.now.slice(0, 10);
    S.minutes = now.getHours() * 60 + now.getMinutes();
    bindUI();
    $('#time').value = S.minutes;
    $('#clock').value = clock(S.minutes);
    resize();

    await loadAll();
    // initial camera: straight to the district, no animation on first paint
    const d = S.meta.districts.find((x) => x.id === S.district);
    const [cx, cy] = toXY(d.lat, d.lon);
    S.view.cx = cx; S.view.cy = cy;
    S.view.scale = Math.min(cv.width / dpr, cv.height / dpr) / (d.span * 1.5);
    await loadSunPath();
    updateDial();
    renderAbout();
    needsDraw = true;
    requestAnimationFrame(frame);
    api('/api/weather').then((w) => { S.weather = w; renderConditions(); }).catch(() => {});
  } catch (err) {
    document.body.insertAdjacentHTML('afterbegin',
      `<p class="err" style="padding:16px">Could not start: ${err.message}</p>`);
  }
})();
