/* Shade Tracker HK — client.
 *
 * The server owns the solar and shade maths. The client owns the picture and
 * the motion: whole-city geometry and the day's sun path load once, shadows
 * are projected client-side per frame, and one rAF loop drives the camera,
 * the day time-lapse, the walk simulator and the follow-me mode.
 *
 * Colour rules (these came out of a review with pixel measurements, keep
 * them honest): SHADE owns blue — shadows are the only blue-violet wash on
 * the map. Buildings are warm-neutral grey so "dark blue = shadow" never
 * points at a tower. Water is teal with a bright shoreline drawn AFTER the
 * shadow pass so the coast survives a 17:00 shadow field. Sunlit ground is
 * a warm amber wash. The legend swatches are generated from this palette at
 * runtime, so they always match what is actually painted.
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
  geometry: null,
  network: null,
  sunpath: null,
  minutes: 15 * 60,
  date: null,
  view: { cx: 0, cy: 0, scale: 0.55 },
  layers: { shadow: true, cover: true, network: true, canopy: true, labels: true },
  pick: null,
  routes: null,
  selectedRoute: 0,
  weather: null,
  playing: false,
  cameraAnim: null,
  dashOffset: 0,
  pulse: 0,
  pulseT: 0,             // pick pulse runs a few seconds, then rests
  antsT: 0,              // route dashes march for a while, then rest
  bounds: null,
  streetLabels: [],
  drawnObstacles: [],
  hinted: false,
  // live position (real GPS or simulator)
  me: null,              // {lat, lon, acc, heading, source}
  lastFix: null,         // previous GPS fix, for deriving heading
  followWatch: null,
  sim: null,             // {pts:[{ll,d}], total, pos, speed, playing, startMin}
  lastRadar: { x: 0, y: 0, ms: 0 },
  radarBusy: false,
  bannerKey: null,
  _lastState: null,
  // client clock: server "now" + elapsed since boot = real HK time
  nowBase: null,         // {dateStr, minutes, bootMs}
};

const seq = { spot: 0, day: 0, sunpath: 0 };   // stale-response guards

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
// Offscreen layer: each shadow piece fills separately (a single Path2D
// self-cancels under nonzero winding for rotated footprints), and the layer
// composites once at the shadow alpha so overlaps don't stack darker.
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
      ground: '#2a2d33',
      sunWash: [244, 186, 96], sunWashA: (k) => 0.12 + 0.24 * k,
      goldenWash: [246, 140, 62], goldenA: (k) => 0.18 + 0.10 * k,
      water: '#0e3a52', waterEdge: '#4a7d99', waterLabel: 'rgba(130,180,215,0.6)',
      street: 'rgba(220,228,240,0.13)', streetCovered: 'rgba(69,198,163,0.6)',
      streetIndoor: 'rgba(69,198,163,0.95)',
      shadowColor: '#181d33', shadowAlpha: 0.82,
      canopyShadowColor: '#10281a', canopyShadowAlpha: 0.6,
      canopy: 'rgba(122,158,74,0.4)', canopyEdge: 'rgba(152,190,96,0.6)',
      coverFill: 'rgba(69,198,163,0.10)', coverEdge: 'rgba(69,198,163,0.75)',
      roofLo: '#5c6066', roofHi: '#a2a6ad', wallShade: 0.58,
      blockRoof: '#4b4f56', blockWall: '#393d44',
      label: 'rgba(238,243,250,0.95)', labelHalo: 'rgba(0,0,0,0.65)',
      streetName: 'rgba(190,200,215,0.78)', streetNameHalo: 'rgba(10,15,25,0.8)',
      nightWash: 'rgba(6,10,22,0.5)',
      routeShade: '#8ab4ff',
      casing: 'rgba(8,12,20,0.85)',
    };
  }
  return {
    ground: '#eef0ec',
    sunWash: [250, 200, 95], sunWashA: (k) => 0.10 + 0.20 * k,
    goldenWash: [246, 150, 74], goldenA: (k) => 0.16 + 0.08 * k,
    water: '#a8cbe0', waterEdge: '#5b8fb3', waterLabel: 'rgba(60,100,145,0.65)',
    street: 'rgba(255,255,255,0.9)', streetCovered: 'rgba(23,150,117,0.65)',
    streetIndoor: 'rgba(23,150,117,0.95)',
    shadowColor: '#56648c', shadowAlpha: 0.45,
    canopyShadowColor: '#3f7048', canopyShadowAlpha: 0.32,
    canopy: 'rgba(140,175,90,0.45)', canopyEdge: 'rgba(105,140,60,0.7)',
    coverFill: 'rgba(23,150,117,0.10)', coverEdge: 'rgba(23,150,117,0.7)',
    roofLo: '#e5e2db', roofHi: '#b6b2a9', wallShade: 0.8,
    blockRoof: '#dbd8d1', blockWall: '#bab7b0',
    label: 'rgba(25,35,52,0.95)', labelHalo: 'rgba(255,255,255,0.8)',
    streetName: 'rgba(75,92,115,0.85)', streetNameHalo: 'rgba(255,255,255,0.85)',
    nightWash: 'rgba(15,22,45,0.42)',
    routeShade: '#3f6bd6',
    casing: 'rgba(255,255,255,0.9)',
  };
}

function mix(hexA, hexB, t) {
  const a = parseInt(hexA.slice(1), 16), b = parseInt(hexB.slice(1), 16);
  const ch = (sh) => Math.round(((a >> sh) & 255) + (((b >> sh) & 255) - ((a >> sh) & 255)) * t);
  return `rgb(${ch(16)},${ch(8)},${ch(0)})`;
}
function darken(color, f) {
  const m = color.match(/(\d+),\s*(\d+),\s*(\d+)/);
  if (m) return `rgb(${Math.round(m[1] * f)},${Math.round(m[2] * f)},${Math.round(m[3] * f)})`;
  const v = parseInt(color.slice(1), 16);
  return `rgb(${Math.round(((v >> 16) & 255) * f)},${Math.round(((v >> 8) & 255) * f)},${Math.round((v & 255) * f)})`;
}
/** hex under an [r,g,b] wash at alpha — used to keep the legend honest. */
function washOver(hex, rgb, a) {
  const v = parseInt(hex.slice(1), 16);
  const ch = (base, top) => Math.round(base * (1 - a) + top * a);
  return `rgb(${ch((v >> 16) & 255, rgb[0])},${ch((v >> 8) & 255, rgb[1])},${ch(v & 255, rgb[2])})`;
}
function hexOver(baseRgbStr, hexTop, a) {
  const m = baseRgbStr.match(/(\d+),\s*(\d+),\s*(\d+)/);
  const t = parseInt(hexTop.slice(1), 16);
  const ch = (base, top) => Math.round(base * (1 - a) + top * a);
  return `rgb(${ch(+m[1], (t >> 16) & 255)},${ch(+m[2], (t >> 8) & 255)},${ch(+m[3], t & 255)})`;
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

/** Real Hong Kong time right now, from the server clock plus elapsed. */
function hkNowMinutes() {
  if (!S.nowBase) return S.minutes;
  const elapsed = (Date.now() - S.nowBase.bootMs) / 60000;
  return (S.nowBase.minutes + elapsed) % 1440;
}

/* --------------------------------------------------------- draw helpers */
function polyPath(path, poly, close = true) {
  if (!poly.length) return;
  path.moveTo(sx(poly[0][0]), sy(poly[0][1]));
  for (let i = 1; i < poly.length; i++) path.lineTo(sx(poly[i][0]), sy(poly[i][1]));
  if (close) path.closePath();
}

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

  /* ground + sun wash */
  ctx.fillStyle = P.ground;
  ctx.fillRect(0, 0, w, h);
  if (!night) {
    const k = Math.min(1, sun.altitude / 55);
    const [wash, alpha] = golden
      ? [P.goldenWash, P.goldenA(1 - sun.altitude / 12)]
      : [P.sunWash, P.sunWashA(k)];
    ctx.fillStyle = `rgba(${wash[0]},${wash[1]},${wash[2]},${alpha.toFixed(3)})`;
    ctx.fillRect(0, 0, w, h);
  }

  /* harbour fill (shoreline stroke comes after the shadow pass) */
  const waterPaths = [];
  for (const water of S.geometry.water || []) {
    const p = new Path2D();
    polyPath(p, water.poly_m);
    waterPaths.push([p, water]);
    ctx.fillStyle = P.water;
    ctx.fill(p);
  }

  /* street ribbons */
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
        ctx.lineWidth = Math.max(2.2, ribbon * 0.5);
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

  /* shoreline over the shadows, so the coast never disappears at 17:00 */
  for (const [p, water] of waterPaths) {
    ctx.strokeStyle = P.waterEdge;
    ctx.lineWidth = 1.6;
    ctx.stroke(p);
    if (water.label_at && S.view.scale < 0.8) {
      const [lx, ly] = toXY(water.label_at[0], water.label_at[1]);
      ctx.font = `italic ${Math.max(13, 15 * Math.min(1, S.view.scale * 2))}px Georgia, serif`;
      ctx.textAlign = 'center';
      ctx.fillStyle = P.waterLabel;
      ctx.fillText(water.name.split(' ').slice(0, 2).join(' '), sx(lx), sy(ly));
      ctx.textAlign = 'start';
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

  /* covered structures */
  if (S.layers.cover) {
    const p = new Path2D();
    for (const c of S.geometry.covers) polyPath(p, c.poly_m);
    ctx.fillStyle = P.coverFill;
    ctx.fill(p, 'nonzero');
    ctx.strokeStyle = P.coverEdge;
    ctx.lineWidth = 1.1;
    ctx.stroke(p);
  }

  /* buildings, 2.5D, warm-neutral so blue stays reserved for shade */
  for (const o of S.drawnObstacles) {
    const lift = liftPx(o.height);
    const roof = o.kind === 'building'
      ? mix(P.roofLo, P.roofHi, Math.min(1, o.height / 260))
      : P.blockRoof;
    const wall = o.kind === 'building' ? darken(roof, P.wallShade) : P.blockWall;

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
    ctx.beginPath();
    ctx.moveTo(top[0][0], top[0][1]);
    for (let i = 1; i < top.length; i++) ctx.lineTo(top[i][0], top[i][1]);
    ctx.closePath();
    ctx.fillStyle = roof;
    ctx.fill();
    ctx.strokeStyle = darkScheme.matches ? 'rgba(200,205,215,0.25)' : 'rgba(90,95,105,0.3)';
    ctx.lineWidth = 0.8;
    ctx.stroke();
  }

  drawRoute(P);
  drawLabels(P, w, h);
  drawPick();
  if (night) {
    ctx.fillStyle = P.nightWash;
    ctx.fillRect(0, 0, w, h);
  }
  drawMe();               // the live dot stays bright even at night
  drawScale(P, w, h);
  checkOffmap();
}

function drawRoute(P) {
  if (!S.routes || !S.routes.routes[S.selectedRoute]) return;
  const r = S.routes.routes[S.selectedRoute];
  ctx.lineCap = 'round';
  ctx.lineJoin = 'round';
  ctx.beginPath();
  for (const leg of r.legs) {
    const a = toXY(leg.from[0], leg.from[1]), b = toXY(leg.to[0], leg.to[1]);
    ctx.moveTo(sx(a[0]), sy(a[1]));
    ctx.lineTo(sx(b[0]), sy(b[1]));
  }
  ctx.strokeStyle = P.casing;
  ctx.lineWidth = 9;
  ctx.stroke();
  for (const leg of r.legs) {
    const a = toXY(leg.from[0], leg.from[1]), b = toXY(leg.to[0], leg.to[1]);
    ctx.beginPath();
    ctx.moveTo(sx(a[0]), sy(a[1]));
    ctx.lineTo(sx(b[0]), sy(b[1]));
    ctx.lineWidth = 5.5;
    ctx.strokeStyle = leg.covered ? '#45c6a3'
      : (leg.lit_fraction > 0.6 ? '#f5c451' : P.routeShade);
    ctx.stroke();
  }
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
      if (ang > Math.PI / 2 || ang < -Math.PI / 2) ang += Math.PI;
      ctx.rotate(ang);
      ctx.fillStyle = P.streetNameHalo;
      ctx.fillText(sl.name, 1, -3);
      ctx.fillStyle = P.streetName;
      ctx.fillText(sl.name, 0, -4);
      ctx.restore();
    }
  }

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
      if (px < 250 && py < 200) continue;
      if (px > w - 190 && py < 190) continue;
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

function drawPick() {
  if (!S.pick) return;
  const [x, y] = toXY(S.pick.lat, S.pick.lon);
  const px = sx(x), py = sy(y);
  if (performance.now() - S.pulseT < 6000) {
    const t = (S.pulse % 1);
    ctx.beginPath();
    ctx.arc(px, py, 7 + t * 16, 0, Math.PI * 2);
    ctx.strokeStyle = `rgba(245,196,81,${(0.7 * (1 - t)).toFixed(3)})`;
    ctx.lineWidth = 2.5;
    ctx.stroke();
  }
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

/** The live position dot: accuracy halo, heading wedge, blue dot. */
function drawMe() {
  if (!S.me) return;
  const [x, y] = toXY(S.me.lat, S.me.lon);
  const px = sx(x), py = sy(y);
  if (S.me.acc > 0 && S.me.acc < 500) {
    ctx.beginPath();
    ctx.arc(px, py, Math.max(8, S.me.acc * S.view.scale), 0, Math.PI * 2);
    ctx.fillStyle = 'rgba(66,133,244,0.12)';
    ctx.fill();
  }
  if (S.me.heading != null) {
    const a = (S.me.heading - 90) * Math.PI / 180;
    ctx.beginPath();
    ctx.moveTo(px, py);
    ctx.arc(px, py, 22, a - 0.42, a + 0.42);
    ctx.closePath();
    ctx.fillStyle = 'rgba(66,133,244,0.30)';
    ctx.fill();
  }
  const t = (S.pulse % 1);
  ctx.beginPath();
  ctx.arc(px, py, 8 + t * 10, 0, Math.PI * 2);
  ctx.strokeStyle = `rgba(66,133,244,${(0.5 * (1 - t)).toFixed(3)})`;
  ctx.lineWidth = 2;
  ctx.stroke();
  ctx.beginPath();
  ctx.arc(px, py, 7, 0, Math.PI * 2);
  ctx.fillStyle = '#4285f4';
  ctx.fill();
  ctx.strokeStyle = '#ffffff';
  ctx.lineWidth = 2.5;
  ctx.stroke();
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
    S.minutes = (S.minutes + dt * 75) % 1440;
    $('#time').value = Math.round(S.minutes);
    $('#clock').value = clock(S.minutes);
    updateDial();
    animating = true;
  }

  if (S.sim && S.sim.playing) {
    stepSim(dt);
    animating = true;
  }

  // Decaying animations: dashes march for a minute, pulses for six seconds,
  // then the map goes still and stops burning battery.
  if (S.routes && ts - S.antsT < 60000) { S.dashOffset += dt * 26; animating = true; }
  if ((S.pick && ts - S.pulseT < 6000) || S.me) {
    S.pulse = (S.pulse + dt * 0.8) % 1;
    animating = true;
  }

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

  S.drawnObstacles = S.geometry.obstacles
    .filter((o) => o.kind !== 'canopy')
    .map((o) => {
      let cy = 0;
      for (const pt of o.poly_m) cy += pt[1];
      return { ...o, _cy: cy / o.poly_m.length };
    })
    .sort((a, b) => b._cy - a._cy);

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
  const my = ++seq.sunpath;
  const d = S.meta.districts.find((x) => x.id === S.district) || S.meta.districts[0];
  try {
    const sp = await api(`/api/sunpath?lat=${d.lat}&lon=${d.lon}&date=${S.date}&step=5`);
    if (my !== seq.sunpath) return;      // a newer request superseded this one
    S.sunpath = sp;
    needsDraw = true;
  } catch (err) { /* keep the previous curve; the next change retries */ }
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
  const m = 900;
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
// Multi-pointer aware: one finger pans (or taps), two fingers pinch-zoom.
// Mouse: left button only; wheel zooms; double-click zooms in.
const pointers = new Map();
let drag = null;
let pinch = null;

function pointerMid() {
  const pts = [...pointers.values()];
  return [(pts[0].x + pts[1].x) / 2, (pts[0].y + pts[1].y) / 2];
}
function pointerDist() {
  const pts = [...pointers.values()];
  return Math.hypot(pts[0].x - pts[1].x, pts[0].y - pts[1].y);
}

cv.addEventListener('pointerdown', (e) => {
  if (e.pointerType === 'mouse' && e.button !== 0) return;
  dismissHint();
  S.cameraAnim = null;
  cv.setPointerCapture(e.pointerId);
  pointers.set(e.pointerId, { x: e.offsetX, y: e.offsetY });
  if (pointers.size === 1) {
    drag = { x: e.offsetX, y: e.offsetY, cx: S.view.cx, cy: S.view.cy, moved: 0 };
    pinch = null;
  } else if (pointers.size === 2) {
    drag = null;                       // second finger cancels pan AND tap
    const [mx, my] = pointerMid();
    pinch = { d0: pointerDist(), scale0: S.view.scale, wx: wx(mx), wy: wy(my) };
  }
});
cv.addEventListener('pointermove', (e) => {
  if (!pointers.has(e.pointerId)) return;
  pointers.set(e.pointerId, { x: e.offsetX, y: e.offsetY });
  if (pinch && pointers.size >= 2) {
    const d = pointerDist();
    S.view.scale = Math.max(0.06, Math.min(6, pinch.scale0 * d / (pinch.d0 || 1)));
    const [mx, my] = pointerMid();
    S.view.cx += pinch.wx - wx(mx);
    S.view.cy += pinch.wy - wy(my);
    needsDraw = true;
  } else if (drag && pointers.size === 1) {
    const dx = e.offsetX - drag.x, dy = e.offsetY - drag.y;
    drag.moved = Math.max(drag.moved, Math.abs(dx) + Math.abs(dy));
    S.view.cx = drag.cx - dx / S.view.scale;
    S.view.cy = drag.cy + dy / S.view.scale;
    needsDraw = true;
  }
});
function endPointer(e, cancelled) {
  if (!pointers.has(e.pointerId)) return;
  pointers.delete(e.pointerId);
  if (pointers.size < 2) pinch = null;
  if (pointers.size === 0) {
    const wasDrag = drag && drag.moved > 5;
    const wasTap = drag && drag.moved <= 5 && !cancelled;
    drag = null;
    if (wasDrag) syncDistrictToView();
    else if (wasTap) pickPoint(e.offsetX, e.offsetY);
  }
}
cv.addEventListener('pointerup', (e) => endPointer(e, false));
cv.addEventListener('pointercancel', (e) => endPointer(e, true));
cv.addEventListener('dblclick', (e) => {
  e.preventDefault();
  zoomAt(e.offsetX, e.offsetY, 1.6);
});
cv.addEventListener('wheel', (e) => {
  e.preventDefault();
  dismissHint();
  S.cameraAnim = null;
  zoomAt(e.offsetX, e.offsetY, Math.exp(-e.deltaY * 0.0015));
}, { passive: false });

function zoomAt(px, py, factor) {
  const before = [wx(px), wy(py)];
  S.view.scale = Math.max(0.06, Math.min(6, S.view.scale * factor));
  S.view.cx += before[0] - wx(px);
  S.view.cy += before[1] - wy(py);
  needsDraw = true;
}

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
  S.pulseT = performance.now();
  needsDraw = true;
  // Respect what the user is doing: refresh the Day tab in place, leave the
  // Route tab alone, and only jump to Spot from Spot/About.
  const active = document.querySelector('.tab.active')?.dataset.tab;
  if (active === 'day') loadDay();
  else if (active !== 'route') activateTab('spot');
  refreshSpot();
  if (window.innerWidth < 900 && active !== 'route') {
    $('.panel').scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  }
}

/** Re-fetch the spot report for the current pick at the current time. */
async function refreshSpot() {
  if (!S.pick) return;
  const my = ++seq.spot;
  renderSpot({ loading: true });
  try {
    const data = await api(
      `/api/shade?lat=${S.pick.lat.toFixed(6)}&lon=${S.pick.lon.toFixed(6)}&t=${stamp()}`);
    if (my !== seq.spot) return;
    renderSpot(data);
  } catch (err) {
    if (my === seq.spot) renderSpot({ error: err.message });
  }
}

let timeDebounce = null;
function timeChanged() {
  updateDial();
  needsDraw = true;
  clearTimeout(timeDebounce);
  timeDebounce = setTimeout(() => {
    if (S.pick && $('#pane-spot').classList.contains('active')) refreshSpot();
  }, 350);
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

function mapLinks(lat, lon) {
  const g = `https://www.google.com/maps?q=${lat.toFixed(6)},${lon.toFixed(6)}`;
  const a = `https://maps.apple.com/?ll=${lat.toFixed(6)},${lon.toFixed(6)}&q=Shade%20spot`;
  return `<p class="maplinks">
    <a href="${g}" target="_blank" rel="noopener">Open in Google Maps ↗</a>
    <a href="${a}" target="_blank" rel="noopener">Apple Maps ↗</a></p>`;
}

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
       shadows fall towards ${data.sun.shadow_bearing.toFixed(0)}°.</p>
    ${mapLinks(data.point.lat, data.point.lon)}`;
}

async function loadDay() {
  if (!S.pick) return;
  const el = $('#day');
  const my = ++seq.day;
  el.innerHTML = '<p class="hint">Computing the day…</p>';
  try {
    const d = await api(`/api/timeline?lat=${S.pick.lat.toFixed(6)}&lon=${S.pick.lon.toFixed(6)}&date=${S.date}&step=10`);
    if (my !== seq.day) return;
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
    if (my === seq.day) el.innerHTML = `<p class="err">${err.message}</p>`;
  }
}

async function runRoute() {
  const el = $('#routes');
  el.innerHTML = '<p class="hint">Comparing…</p>';
  try {
    const data = await api(`/api/route?from=${$('#from').value}&to=${$('#to').value}&t=${stamp()}`);
    S.routes = data; S.selectedRoute = 0;
    S.pick = null;                       // the amber ring would be noise now
    S.antsT = performance.now();
    stopSim();
    const from = data.from, to = data.to;
    const gUrl = `https://www.google.com/maps/dir/?api=1&origin=${from.lat},${from.lon}&destination=${to.lat},${to.lon}&travelmode=walking`;
    const aUrl = `https://maps.apple.com/?saddr=${from.lat},${from.lon}&daddr=${to.lat},${to.lon}&dirflg=w`;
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
    el.innerHTML = cards + `
      <button id="btn-sim" class="ghost simbtn">🚶 Simulate this walk — live shade alerts</button>
      <p class="maplinks">
        <a href="${gUrl}" target="_blank" rel="noopener">Open in Google Maps ↗</a>
        <a href="${aUrl}" target="_blank" rel="noopener">Apple Maps ↗</a></p>`;
    el.querySelectorAll('.route').forEach((node) => node.addEventListener('click', () => {
      S.selectedRoute = +node.dataset.i;
      S.antsT = performance.now();
      el.querySelectorAll('.route').forEach((n) => n.classList.toggle('sel', n === node));
      needsDraw = true;
    }));
    $('#btn-sim').addEventListener('click', startSim);
    fitToRoute(data.routes[0]);
  } catch (err) {
    el.innerHTML = `<p class="err">${err.message}</p>`;
  }
}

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

/* ------------------------------------------------- live position & alerts */
function showBanner(kind, html, ms = 6000, key = null) {
  if (key && key === S.bannerKey) return;      // don't repeat the same alert
  S.bannerKey = key;
  const el = $('#alert-banner');
  el.className = 'alert-banner ' + kind;
  el.innerHTML = html;
  clearTimeout(el._t);
  el._t = setTimeout(() => {
    el.className = 'alert-banner hidden';
    S.bannerKey = null;
  }, ms);
  if (navigator.vibrate && kind === 'sun') navigator.vibrate([90, 40, 90]);
  if (document.hidden && 'Notification' in window
      && Notification.permission === 'granted') {
    try { new Notification('Shade Tracker HK', { body: el.textContent }); }
    catch (err) { /* notification constructor unavailable on this platform */ }
  }
}

function relDir(bearingTo, heading) {
  if (heading == null) return compass(bearingTo);
  const rel = (bearingTo - heading + 360) % 360;
  if (rel < 30 || rel > 330) return 'ahead';
  if (rel < 150) return 'to your right';
  if (rel < 210) return 'behind you';
  return 'to your left';
}
function compass(b) {
  return ['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW'][Math.round(((b % 360) / 45)) % 8];
}

/** Shared pipeline for real GPS fixes and simulator steps. */
async function onPosition(lat, lon, heading, acc, source) {
  S.me = { lat, lon, heading, acc, source };
  needsDraw = true;

  // Follow the dot unless the user is mid-gesture.
  if (!drag && !pinch && !S.cameraAnim) {
    const [x, y] = toXY(lat, lon);
    if (Math.hypot(x - S.view.cx, y - S.view.cy) > 30) flyTo(x, y, S.view.scale, 450);
  }

  // Throttle the radar: every 12 m of movement or 5 s, whichever first.
  const [x, y] = toXY(lat, lon);
  const now = performance.now();
  const moved = Math.hypot(x - S.lastRadar.x, y - S.lastRadar.y);
  if (S.radarBusy || (moved < 12 && now - S.lastRadar.ms < 5000)) return;
  S.lastRadar = { x, y, ms: now };
  S.radarBusy = true;
  try {
    const h = heading != null ? `&heading=${heading.toFixed(0)}` : '';
    const r = await api(`/api/lookahead?lat=${lat.toFixed(6)}&lon=${lon.toFixed(6)}${h}&t=${stamp()}`);
    handleRadar(r);
  } catch (err) { /* transient — the next fix retries */ }
  S.radarBusy = false;
}

function handleRadar(r) {
  const cover = r.nearest_cover;
  const coverHint = cover && cover.distance_m <= 150 && cover.open_now
    ? `<small>Covered: <b>${cover.name}</b> ${cover.distance_m} m ${relDir(cover.bearing, r.heading)}</small>`
    : '';

  const sunAhead = r.events.find((e) => e.type === 'sun_ahead');
  const shadeAhead = r.events.find((e) => e.type === 'shade_ahead');

  if (sunAhead) {
    const len = sunAhead.open_ended ? `${sunAhead.length_m}+ m` : `${sunAhead.length_m} m`;
    showBanner('sun',
      `☀️ <b>Sun ahead</b> — exposed for ${len}, starting in ${sunAhead.at_m} m ${coverHint}`,
      7000, `sun@${Math.round(sunAhead.at_m / 50)}`);
  } else if (r.here.state === 'sun' && shadeAhead) {
    showBanner('info',
      `⛅ Shade in <b>${shadeAhead.at_m} m</b> (${shadeAhead.state === 'cover' ? 'covered walkway' : 'building shadow'}) ${coverHint}`,
      6000, `shade@${Math.round(shadeAhead.at_m / 50)}`);
  } else if (S._lastState && S._lastState !== 'sun' && r.here.state === 'sun') {
    showBanner('sun', `☀️ <b>You've stepped into the sun</b> ${coverHint}`, 5000, 'entered-sun');
  } else if (S._lastState === 'sun' && r.here.state !== 'sun') {
    const what = r.here.cover ? `under ${r.here.cover}` : 'in shade';
    showBanner('cool', `✓ You're ${what} now`, 4000, 'entered-shade');
  }
  S._lastState = r.here.state;
}

function toggleFollow() {
  const btn = $('#btn-follow');
  if (S.followWatch != null) {
    navigator.geolocation.clearWatch(S.followWatch);
    S.followWatch = null;
    S.me = null;
    S.lastFix = null;
    S._lastState = null;
    btn.classList.remove('active');
    btn.setAttribute('aria-pressed', 'false');
    needsDraw = true;
    return;
  }
  if (!('geolocation' in navigator)) {
    showBanner('info', 'This browser has no location support — try the walk simulator on a route instead.', 6000);
    return;
  }
  if ('Notification' in window && Notification.permission === 'default') {
    Notification.requestPermission().catch(() => {});
  }
  // Following means live: snap the clock to real Hong Kong time.
  jumpToNow();
  let hadFix = false;
  S.followWatch = navigator.geolocation.watchPosition((pos) => {
    const { latitude, longitude, heading, accuracy } = pos.coords;
    if (!hadFix) {
      hadFix = true;
      const [x, y] = toXY(latitude, longitude);
      const inside = S.bounds &&
        x > S.bounds[0] - 5000 && x < S.bounds[2] + 5000 &&
        y > S.bounds[1] - 5000 && y < S.bounds[3] + 5000;
      if (inside) {
        flyTo(x, y, Math.max(S.view.scale, 0.7), 800);
      } else {
        showBanner('info',
          'You are outside the mapped Hong Kong districts — the dot is live, but shade data only covers the mapped area. Try the walk simulator on a route.',
          9000);
      }
    }
    // Phones report heading=NaN below ~1 m/s; walking pace often qualifies.
    // Derive it from the movement vector instead, so the radar still knows
    // which way you are going.
    let hdg = Number.isFinite(heading) ? heading : null;
    if (hdg == null && S.lastFix) {
      const a = toXY(S.lastFix.lat, S.lastFix.lon);
      const b = toXY(latitude, longitude);
      const d = Math.hypot(b[0] - a[0], b[1] - a[1]);
      if (d > 8) hdg = (Math.atan2(b[0] - a[0], b[1] - a[1]) * 180 / Math.PI + 360) % 360;
    }
    S.lastFix = { lat: latitude, lon: longitude };
    onPosition(latitude, longitude, hdg, accuracy, 'gps');
  }, (err) => {
    if (err.code === 1) {
      // Denied is final; transient GPS noise (unavailable/timeout) is not —
      // real phones emit those constantly, so keep the watch alive.
      showBanner('info', 'Location permission denied. You can still use the walk simulator on any route.', 8000);
      toggleFollow();
      return;
    }
    showBanner('info', 'Weak location signal — still trying…', 4000, 'gps-weak');
  }, { enableHighAccuracy: true, maximumAge: 3000, timeout: 15000 });
  btn.classList.add('active');
  btn.setAttribute('aria-pressed', 'true');
}

/* ------------------------------------------------------------ walk simulator */
function startSim() {
  const r = S.routes && S.routes.routes[S.selectedRoute];
  if (!r) return;
  stopPlaying();
  const pts = [];
  let total = 0;
  for (let i = 0; i < r.coords.length; i++) {
    const [lat, lon] = r.coords[i];
    if (i > 0) {
      const a = toXY(...pts[i - 1].ll), b = toXY(lat, lon);
      total += Math.hypot(b[0] - a[0], b[1] - a[1]);
    }
    pts.push({ ll: [lat, lon], d: total });
  }
  S.sim = { pts, total, pos: 0, speed: 16, playing: true, startMin: S.minutes };
  S._lastState = null;
  $('#sim-hud').classList.remove('hidden');
  showBanner('info', `🚶 Walking ${Math.round(total)} m at ${S.sim.speed}× speed — watch for alerts`, 4000);
}

function stepSim(dt) {
  const sim = S.sim;
  sim.pos += 1.25 * sim.speed * dt;             // 1.25 m/s walking pace, sped up
  S.minutes = (sim.startMin + (sim.pos / 1.25) / 60) % 1440;
  $('#time').value = Math.round(S.minutes);
  $('#clock').value = clock(S.minutes);
  if (sim.pos >= sim.total) {
    const walkMin = Math.round((sim.total / 1.25) / 60);
    showBanner('cool', `🏁 Arrived — ${Math.round(sim.total)} m, ~${walkMin} min of real walking`, 7000);
    stopSim();
    return;
  }
  let i = 1;
  while (i < sim.pts.length && sim.pts[i].d < sim.pos) i++;
  const a = sim.pts[i - 1], b = sim.pts[Math.min(i, sim.pts.length - 1)];
  const span = (b.d - a.d) || 1;
  const t = Math.max(0, Math.min(1, (sim.pos - a.d) / span));
  const lat = a.ll[0] + (b.ll[0] - a.ll[0]) * t;
  const lon = a.ll[1] + (b.ll[1] - a.ll[1]) * t;
  const A = toXY(...a.ll), B = toXY(...b.ll);
  const heading = (Math.atan2(B[0] - A[0], B[1] - A[1]) * 180 / Math.PI + 360) % 360;
  $('#sim-progress').style.width = (100 * sim.pos / sim.total).toFixed(1) + '%';
  $('#sim-label').textContent =
    `${Math.round(sim.pos)} / ${Math.round(sim.total)} m · ${clock(S.minutes)}`;
  onPosition(lat, lon, heading, 8, 'sim');
  updateDial();
}

function stopSim() {
  if (S.sim) S.sim.playing = false;
  S.sim = null;
  $('#sim-hud').classList.add('hidden');
  if (S.me && S.me.source === 'sim') { S.me = null; needsDraw = true; }
}

/* -------------------------------------------------------------- controls */
const LEGEND = [
  { key: null, label: 'Sunlit ground', paint: (P) => washOver(P.ground, P.sunWash, P.sunWashA(0.9)) },
  { key: 'shadow', label: 'Building shadow',
    paint: (P) => hexOver(washOver(P.ground, P.sunWash, P.sunWashA(0.9)), P.shadowColor, P.shadowAlpha) },
  { key: 'canopy', label: 'Tree canopy', paint: () => 'rgba(122,158,74,0.9)' },
  { key: 'cover', label: 'Covered walk', paint: () => '#45c6a3' },
  { key: 'network', label: 'Streets', paint: null },
  { key: 'labels', label: 'Labels', paint: null },
];

function buildLegend() {
  const el = $('#legend');
  const P = palette();
  el.innerHTML = LEGEND.map((item) => `
    <button class="lg ${item.key ? '' : 'fixed'} ${item.key && !S.layers[item.key] ? 'off' : ''}"
            data-key="${item.key || ''}"
            ${item.key ? `aria-pressed="${S.layers[item.key]}" title="Show or hide ${item.label.toLowerCase()}"` : 'tabindex="-1"'}>
      <i class="${item.paint ? '' : (item.key === 'network' ? 'sw-street' : 'sw-label')}"
         ${item.paint ? `style="background:${item.paint(P)}"` : ''}></i>
      <span>${item.label}</span>
    </button>`).join('');
  el.querySelectorAll('.lg').forEach((btn) => {
    const key = btn.dataset.key;
    if (!key) return;
    btn.addEventListener('click', () => {
      S.layers[key] = !S.layers[key];
      btn.classList.toggle('off', !S.layers[key]);
      btn.setAttribute('aria-pressed', String(S.layers[key]));
      needsDraw = true;
    });
  });
}

function activateTab(name) {
  document.querySelectorAll('.tab').forEach((t) => {
    const on = t.dataset.tab === name;
    t.classList.toggle('active', on);
    t.setAttribute('aria-selected', String(on));
  });
  document.querySelectorAll('.tabpane').forEach((p) =>
    p.classList.toggle('active', p.id === 'pane-' + name));
  if (name === 'day') loadDay();
}

function jumpToNow() {
  stopPlaying();
  const nowMin = hkNowMinutes();
  S.minutes = nowMin;
  if (S.nowBase) {
    // Roll the date forward if the session has crossed midnight.
    const daysOver = Math.floor((S.nowBase.minutes +
      (Date.now() - S.nowBase.bootMs) / 60000) / 1440);
    if (daysOver > 0) {
      const d = new Date(S.nowBase.dateStr + 'T00:00:00');
      d.setDate(d.getDate() + daysOver);
      S.date = d.toISOString().slice(0, 10);
      $('#date').value = S.date;
      loadSunPath();
    }
  }
  $('#time').value = Math.round(S.minutes);
  $('#clock').value = clock(S.minutes);
  timeChanged();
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
    timeChanged();
  });
  $('#date').value = S.date;
  $('#date').addEventListener('change', async (e) => {
    S.date = e.target.value;
    await loadSunPath();
    updateDial();
    if (S.pick && $('#pane-spot').classList.contains('active')) refreshSpot();
    if ($('#pane-day').classList.contains('active')) loadDay();
  });
  $('#btn-now').addEventListener('click', jumpToNow);
  $('#btn-follow').addEventListener('click', toggleFollow);
  $('#zoom-in').addEventListener('click', () =>
    zoomAt(cv.width / (2 * dpr), cv.height / (2 * dpr), 1.5));
  $('#zoom-out').addEventListener('click', () =>
    zoomAt(cv.width / (2 * dpr), cv.height / (2 * dpr), 1 / 1.5));
  $('#sim-stop').addEventListener('click', stopSim);

  $('#play').addEventListener('click', () => {
    S.playing ? stopPlaying() : startPlaying();
  });

  buildLegend();

  const tabs = [...document.querySelectorAll('.tab')];
  tabs.forEach((tab) => tab.addEventListener('click', () => activateTab(tab.dataset.tab)));
  $('.tabs').addEventListener('keydown', (e) => {
    if (e.key !== 'ArrowRight' && e.key !== 'ArrowLeft') return;
    const i = tabs.findIndex((t) => t.classList.contains('active'));
    const next = tabs[(i + (e.key === 'ArrowRight' ? 1 : tabs.length - 1)) % tabs.length];
    activateTab(next.dataset.tab);
    next.focus();
  });

  const om = $('#offmap-btns');
  om.innerHTML = S.meta.districts
    .map((d) => `<button data-d="${d.id}">${d.name}</button>`).join('');
  om.querySelectorAll('button').forEach((b) =>
    b.addEventListener('click', () => {
      $('#district').value = b.dataset.d;
      flyToDistrict(b.dataset.d);
    }));

  window.addEventListener('resize', resize);
  darkScheme.addEventListener('change', () => { buildLegend(); needsDraw = true; });
}

function startPlaying() {
  S.playing = true;
  stopSim();
  const b = $('#play');
  b.textContent = '⏸';
  b.setAttribute('aria-pressed', 'true');
  b.setAttribute('aria-label', 'Pause the day time-lapse');
  dismissHint();
}
function stopPlaying() {
  if (!S.playing) return;
  S.playing = false;
  S.minutes = Math.round(S.minutes);
  const b = $('#play');
  b.textContent = '▶';
  b.setAttribute('aria-pressed', 'false');
  b.setAttribute('aria-label', 'Play the whole day as a time-lapse');
  timeChanged();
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

    <h3>Live mode</h3>
    <p>The 📍 button follows your real position (browser location — works on
       phones over HTTPS or localhost) and warns you <i>before</i> you walk
       into a long sunny stretch, pointing at the nearest covered walkway.
       No Google or Apple account needed; the map links under routes hand the
       same walk to Google/Apple Maps if you want turn-by-turn.</p>

    <h3>Heat, not just light</h3>
    <p>At 80% humidity sweat barely evaporates, so radiant load is the lever
       shade can actually pull. The spot readout models the <b>Hong Kong Heat
       Index</b> — the WBGT-family measure behind the Labour Department's
       Amber/Red/Black Heat Stress at Work Warning — for both sun and shade at
       the point you tapped. Those numbers are modelled, not official readings.</p>

    ${d ? `<h3>${d.name} ${d.name_zh || ''}</h3><p>${d.blurb}</p>` : ''}

    <h3>What this data is</h3>
    <p>Landmark towers carry real heights and hand-placed footprints; the
       ribbons lining each street are generalised blocks at typical district
       heights, broken at every cross-street. It is good enough to answer
       "which side of the street", and it is not a LiDAR surface model. Point
       <code>/api/import</code> at Lands Department or OpenStreetMap building
       polygons to replace it with surveyed data.</p>`;
}

/* ------------------------------------------------------------------ boot */
(async function boot() {
  try {
    S.meta = await api('/api/meta');
    S.proj = S.meta.projection;
    const now = new Date(S.meta.now);
    S.date = S.meta.now.slice(0, 10);
    S.minutes = now.getHours() * 60 + now.getMinutes();
    S.nowBase = { dateStr: S.date, minutes: S.minutes, bootMs: Date.now() };
    bindUI();
    $('#time').value = S.minutes;
    $('#clock').value = clock(S.minutes);
    resize();

    await loadAll();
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
