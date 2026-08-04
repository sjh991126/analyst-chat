/* Shade Tracker HK — client.
 *
 * The server owns the solar and shade maths. The client owns the picture:
 * it pulls the district's geometry once and the day's sun path once, then
 * projects shadows itself on every frame. That is what makes dragging the
 * time slider feel instant instead of firing a request per frame.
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
  sunpath: null,
  minutes: 15 * 60,
  date: null,
  view: { cx: 0, cy: 0, scale: 0.55 },   // scale = screen px per metre
  layers: { shadow: true, cover: true, network: true, canopy: true, labels: true },
  network: null,
  pick: null,
  routes: null,
  selectedRoute: 0,
  weather: null,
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
let dpr = 1;

function resize() {
  dpr = window.devicePixelRatio || 1;
  const r = cv.getBoundingClientRect();
  cv.width = Math.round(r.width * dpr);
  cv.height = Math.round(r.height * dpr);
  draw();
}

const sx = (x) => (x - S.view.cx) * S.view.scale + cv.width / (2 * dpr);
const sy = (y) => -(y - S.view.cy) * S.view.scale + cv.height / (2 * dpr);
const wx = (px) => (px - cv.width / (2 * dpr)) / S.view.scale + S.view.cx;
const wy = (py) => -(py - cv.height / (2 * dpr)) / S.view.scale + S.view.cy;

/* ------------------------------------------------------------- sun path */
function sunAt(minutes) {
  const sp = S.sunpath;
  if (!sp || !sp.samples.length) return { altitude: 0, azimuth: 180 };
  const step = sp.step;
  const i = Math.max(0, Math.min(sp.samples.length - 2, Math.floor(minutes / step)));
  const a = sp.samples[i], b = sp.samples[i + 1];
  const t = Math.max(0, Math.min(1, (minutes - a[0]) / (b[0] - a[0] || 1)));
  // Azimuth wraps; interpolate the short way round or the dial spins backwards.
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

/* --------------------------------------------------------------- drawing */
function css(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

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

function draw() {
  if (!S.proj) return;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  const w = cv.width / dpr, h = cv.height / dpr;
  ctx.clearRect(0, 0, w, h);
  ctx.fillStyle = css('--bg-2');
  ctx.fillRect(0, 0, w, h);

  const g = S.geometry;
  if (!g) return;
  const sun = sunAt(S.minutes);
  const night = sun.altitude <= 0;

  // Wash the open ground warm while the sun is up. Without it the map reads
  // as "dark shapes on grey" rather than "this bit is in the sun and that
  // bit is not", which is the only question the map exists to answer.
  if (!night) {
    ctx.fillStyle = `rgba(245,196,81,${(0.05 + 0.10 * Math.min(1, sun.altitude / 60)).toFixed(3)})`;
    ctx.fillRect(0, 0, w, h);
  }
  const tanAlt = Math.tan(sun.altitude * Math.PI / 180);
  const bearing = (sun.azimuth + 180) * Math.PI / 180;
  const ux = Math.sin(bearing), uy = Math.cos(bearing);

  /* shadows first, as one path so overlaps do not stack alpha */
  if (S.layers.shadow && !night && sun.altitude > 3) {
    const hard = new Path2D(), soft = new Path2D();
    for (const o of g.obstacles) {
      if (o.kind === 'canopy' && !S.layers.canopy) continue;
      const target = o.kind === 'canopy' ? soft : hard;
      for (const piece of shadowPieces(o.poly_m, o.base, o.height, tanAlt, ux, uy)) {
        polyPath(target, piece);
      }
    }
    ctx.fillStyle = 'rgba(28,48,88,0.62)';
    ctx.fill(hard, 'nonzero');
    ctx.fillStyle = 'rgba(38,86,56,0.42)';
    ctx.fill(soft, 'nonzero');
  }

  /* tree canopy footprints */
  if (S.layers.canopy) {
    const p = new Path2D();
    for (const o of g.obstacles) if (o.kind === 'canopy') polyPath(p, o.poly_m);
    ctx.fillStyle = 'rgba(79,157,93,0.30)';
    ctx.fill(p, 'nonzero');
    ctx.strokeStyle = 'rgba(79,157,93,0.55)';
    ctx.lineWidth = 1;
    ctx.stroke(p);
  }

  /* built form */
  const blocks = new Path2D(), towers = new Path2D();
  for (const o of g.obstacles) {
    if (o.kind === 'canopy') continue;
    polyPath(o.kind === 'building' ? towers : blocks, o.poly_m);
  }
  ctx.fillStyle = 'rgba(52,66,90,0.92)';
  ctx.fill(blocks, 'nonzero');
  ctx.fillStyle = 'rgba(70,88,119,0.97)';
  ctx.fill(towers, 'nonzero');
  ctx.strokeStyle = 'rgba(140,165,200,0.35)';
  ctx.lineWidth = 1;
  ctx.stroke(towers);

  /* walking network */
  if (S.layers.network && S.network) {
    ctx.lineCap = 'round';
    for (const e of S.network.edges) {
      if (e.covered && !S.layers.cover) continue;
      const a = toXY(e.a[0], e.a[1]), b = toXY(e.b[0], e.b[1]);
      ctx.beginPath();
      ctx.moveTo(sx(a[0]), sy(a[1]));
      ctx.lineTo(sx(b[0]), sy(b[1]));
      if (e.indoor) { ctx.strokeStyle = 'rgba(69,198,163,0.95)'; ctx.lineWidth = 3.4; }
      else if (e.covered) { ctx.strokeStyle = 'rgba(69,198,163,0.62)'; ctx.lineWidth = 2.8; }
      else { ctx.strokeStyle = 'rgba(157,171,190,0.34)'; ctx.lineWidth = 1.6; }
      ctx.stroke();
    }
  }

  /* covered structures, drawn over the network they follow */
  if (S.layers.cover) {
    const p = new Path2D();
    for (const c of g.covers) polyPath(p, c.poly_m);
    ctx.strokeStyle = 'rgba(69,198,163,0.75)';
    ctx.lineWidth = 1.2;
    ctx.stroke(p);
    ctx.fillStyle = 'rgba(69,198,163,0.13)';
    ctx.fill(p, 'nonzero');
  }

  drawRoute();

  /* labels for the buildings big enough to matter */
  if (S.layers.labels && S.view.scale > 0.35) {
    ctx.font = '11px system-ui, sans-serif';
    ctx.textAlign = 'center';
    // Tallest first, then drop anything that would collide with a label
    // already placed -- in Central the towers are close enough together that
    // unfiltered labels are unreadable mush.
    const placed = [];
    const candidates = g.obstacles
      .filter((o) => o.kind === 'building' && o.height >= 110)
      .sort((a, b) => b.height - a.height);
    for (const o of candidates) {
      let cx = 0, cy = 0;
      for (const [x, y] of o.poly_m) { cx += x; cy += y; }
      cx /= o.poly_m.length; cy /= o.poly_m.length;
      const px = sx(cx), py = sy(cy);
      // Keep clear of the frame edges and of the floating HUD panels.
      if (px < 60 || py < 24 || px > w - 60 || py > h - 70) continue;
      if (px < 250 && py < 200) continue;
      if (px > w - 190 && py < 190) continue;
      if (placed.some((q) => Math.abs(q[0] - px) < 96 && Math.abs(q[1] - py) < 15)) continue;
      const label = o.name.replace(/[^\x00-\x7F]+/g, '').replace(/\s*\(.*$/, '').trim();
      if (!label) continue;
      placed.push([px, py]);
      ctx.fillStyle = 'rgba(0,0,0,0.6)';
      ctx.fillText(label, px + 1, py + 1);
      ctx.fillStyle = 'rgba(238,243,250,0.95)';
      ctx.fillText(label, px, py);
    }
    ctx.textAlign = 'start';
  }

  if (S.pick) {
    const [x, y] = toXY(S.pick.lat, S.pick.lon);
    const px = sx(x), py = sy(y);
    ctx.beginPath();
    ctx.arc(px, py, 8, 0, Math.PI * 2);
    ctx.strokeStyle = css('--sun');
    ctx.lineWidth = 2.5;
    ctx.stroke();
    ctx.beginPath();
    ctx.arc(px, py, 2.5, 0, Math.PI * 2);
    ctx.fillStyle = css('--sun');
    ctx.fill();
  }

  if (night) {
    ctx.fillStyle = 'rgba(8,12,22,0.45)';
    ctx.fillRect(0, 0, w, h);
  }
  drawScale(w, h);
}

function drawRoute() {
  if (!S.routes || !S.routes.routes[S.selectedRoute]) return;
  const r = S.routes.routes[S.selectedRoute];
  ctx.lineCap = 'round';
  ctx.lineJoin = 'round';
  let i = 0;
  for (const leg of r.legs) {
    const a = toXY(leg.from[0], leg.from[1]), b = toXY(leg.to[0], leg.to[1]);
    ctx.beginPath();
    ctx.moveTo(sx(a[0]), sy(a[1]));
    ctx.lineTo(sx(b[0]), sy(b[1]));
    ctx.lineWidth = 6;
    ctx.strokeStyle = leg.covered ? 'rgba(69,198,163,0.95)'
      : (leg.lit_fraction > 0.6 ? 'rgba(245,196,81,0.95)' : 'rgba(120,160,235,0.95)');
    ctx.stroke();
    i++;
  }
  for (const [pt, col] of [[r.coords[0], '#45c6a3'], [r.coords[r.coords.length - 1], '#f5c451']]) {
    const p = toXY(pt[0], pt[1]);
    ctx.beginPath();
    ctx.arc(sx(p[0]), sy(p[1]), 7, 0, Math.PI * 2);
    ctx.fillStyle = col;
    ctx.fill();
    ctx.strokeStyle = '#0d1117';
    ctx.lineWidth = 2;
    ctx.stroke();
  }
}

function drawScale(w, h) {
  const targetPx = 90;
  const raw = targetPx / S.view.scale;
  const nice = [10, 20, 50, 100, 200, 500, 1000].reduce(
    (best, v) => (Math.abs(v - raw) < Math.abs(best - raw) ? v : best), 100);
  const px = nice * S.view.scale;
  const x0 = w - px - 18, y0 = h - 74;   // clear of the time bar
  ctx.strokeStyle = 'rgba(157,171,190,0.8)';
  ctx.lineWidth = 1.5;
  ctx.beginPath();
  ctx.moveTo(x0, y0 - 4); ctx.lineTo(x0, y0); ctx.lineTo(x0 + px, y0);
  ctx.lineTo(x0 + px, y0 - 4);
  ctx.stroke();
  ctx.fillStyle = 'rgba(157,171,190,0.9)';
  ctx.font = '11px ui-monospace, monospace';
  ctx.fillText(nice + ' m', x0 + px / 2 - 14, y0 - 7);
}

/* --------------------------------------------------------------- loading */
async function loadDistrict(id) {
  S.district = id;
  const d = S.meta.districts.find((x) => x.id === id) || S.meta.districts[0];
  const [cx, cy] = toXY(d.lat, d.lon);
  S.view.cx = cx; S.view.cy = cy;
  S.view.scale = Math.min(cv.width / dpr, cv.height / dpr) / (d.span * 1.5);
  const bbox = bboxParam(d);
  [S.geometry, S.network] = await Promise.all([
    api('/api/geometry?bbox=' + bbox),
    api('/api/network'),
  ]);
  await loadSunPath();
  draw();
  renderAbout();
}

function bboxParam(d) {
  const dLat = d.span / S.proj.m_per_deg_lat, dLon = d.span / S.proj.m_per_deg_lon;
  return [d.lat - dLat, d.lon - dLon, d.lat + dLat, d.lon + dLon].join(',');
}

async function loadSunPath() {
  const d = S.meta.districts.find((x) => x.id === S.district) || S.meta.districts[0];
  S.sunpath = await api(`/api/sunpath?lat=${d.lat}&lon=${d.lon}&date=${S.date}&step=5`);
}

/* ------------------------------------------------------------ interaction */
let drag = null;
cv.addEventListener('pointerdown', (e) => {
  cv.setPointerCapture(e.pointerId);
  drag = { x: e.offsetX, y: e.offsetY, cx: S.view.cx, cy: S.view.cy, moved: 0 };
});
cv.addEventListener('pointermove', (e) => {
  if (!drag) return;
  const dx = e.offsetX - drag.x, dy = e.offsetY - drag.y;
  drag.moved = Math.max(drag.moved, Math.abs(dx) + Math.abs(dy));
  S.view.cx = drag.cx - dx / S.view.scale;
  S.view.cy = drag.cy + dy / S.view.scale;
  draw();
});
cv.addEventListener('pointerup', (e) => {
  const wasDrag = drag && drag.moved > 5;
  drag = null;
  if (!wasDrag) pickPoint(e.offsetX, e.offsetY);
});
cv.addEventListener('wheel', (e) => {
  e.preventDefault();
  const before = [wx(e.offsetX), wy(e.offsetY)];
  S.view.scale = Math.max(0.08, Math.min(6, S.view.scale * Math.exp(-e.deltaY * 0.0015)));
  const after = [wx(e.offsetX), wy(e.offsetY)];
  S.view.cx += before[0] - after[0];
  S.view.cy += before[1] - after[1];
  draw();
}, { passive: false });

function stamp() {
  return `${S.date}T${clock(S.minutes)}`;
}

async function pickPoint(px, py) {
  const [lat, lon] = toLatLon(wx(px), wy(py));
  S.pick = { lat, lon };
  draw();
  renderSpot({ loading: true });
  try {
    const data = await api(`/api/shade?lat=${lat.toFixed(6)}&lon=${lon.toFixed(6)}&t=${stamp()}`);
    renderSpot(data);
    if ($('#pane-day').classList.contains('active')) loadDay();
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
    <div class="verdict ${cls}">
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
    // Drop spells too short to plan around, then re-merge neighbours that
    // are now adjacent -- otherwise two "Shade" rows appear back to back
    // with an invisible two-minute sunbeam between them.
    const kept = [];
    for (const x of d.intervals.filter((v) => v.to_minutes - v.from_minutes >= 20)) {
      const prev = kept[kept.length - 1];
      if (prev && prev.sun === x.sun) { prev.to = x.to; prev.to_minutes = x.to_minutes; }
      else kept.push({ ...x });
    }
    const iv = kept.map((x) => `<li><span class="${x.sun ? 'lit' : 'dark'}">${x.sun ? 'Sun' : 'Shade'}</span>
        <span>${x.from}–${x.to}</span></li>`).join('');
    el.innerHTML = `
      <div class="tl">${bars}</div>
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
      return `<div class="route ${i === 0 ? 'sel' : ''}" data-i="${i}">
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
      draw();
    }));
    fitToRoute(data.routes[0]);
    draw();
  } catch (err) {
    el.innerHTML = `<p class="err">${err.message}</p>`;
  }
}

/** Frame the whole route, since it usually leaves the district's own view. */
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
  S.view.cx = (x0 + x1) / 2;
  S.view.cy = (y0 + y1) / 2;
  S.view.scale = Math.max(0.08, Math.min(6,
    Math.min((w - pad * 2) / Math.max(60, x1 - x0),
             (h - pad * 2) / Math.max(60, y1 - y0))));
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
function bindUI() {
  const dsel = $('#district');
  dsel.innerHTML = S.meta.districts
    .map((d) => `<option value="${d.id}">${d.name} ${d.name_zh || ''}</option>`).join('');
  dsel.value = S.district;
  dsel.addEventListener('change', () => loadDistrict(dsel.value));

  const opts = S.meta.places
    .map((p) => `<option value="${p.id}">${p.name}</option>`).join('');
  $('#from').innerHTML = opts;
  $('#to').innerHTML = opts;
  $('#from').value = 'western_market_poi';
  $('#to').value = 'pacific_place_poi';
  $('#btn-route').addEventListener('click', runRoute);

  $('#time').value = S.minutes;
  $('#time').addEventListener('input', (e) => {
    S.minutes = +e.target.value;
    $('#clock').value = clock(S.minutes);
    updateDial();
    draw();
  });
  $('#date').value = S.date;
  $('#date').addEventListener('change', async (e) => {
    S.date = e.target.value;
    await loadSunPath();
    updateDial();
    draw();
    if ($('#pane-day').classList.contains('active')) loadDay();
  });
  $('#btn-now').addEventListener('click', () => {
    const now = new Date(S.meta.now);
    S.date = S.meta.now.slice(0, 10);
    S.minutes = now.getHours() * 60 + now.getMinutes();
    $('#date').value = S.date;
    $('#time').value = S.minutes;
    $('#clock').value = clock(S.minutes);
    loadSunPath().then(() => { updateDial(); draw(); });
  });

  for (const [key, id] of Object.entries({
    shadow: '#ly-shadow', cover: '#ly-cover', network: '#ly-network',
    canopy: '#ly-canopy', labels: '#ly-labels',
  })) {
    $(id).addEventListener('change', (e) => { S.layers[key] = e.target.checked; draw(); });
  }

  document.querySelectorAll('.tab').forEach((tab) => tab.addEventListener('click', () => {
    document.querySelectorAll('.tab').forEach((t) => t.classList.toggle('active', t === tab));
    document.querySelectorAll('.tabpane').forEach((p) => {
      p.classList.toggle('active', p.id === 'pane-' + tab.dataset.tab);
    });
    if (tab.dataset.tab === 'day') loadDay();
  }));

  window.addEventListener('resize', resize);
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
    await loadDistrict(S.district);
    updateDial();
    draw();
    api('/api/weather').then((w) => { S.weather = w; renderConditions(); }).catch(() => {});
  } catch (err) {
    document.body.insertAdjacentHTML('afterbegin',
      `<p class="err" style="padding:16px">Could not start: ${err.message}</p>`);
  }
})();
