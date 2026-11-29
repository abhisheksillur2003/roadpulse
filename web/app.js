'use strict';
// Display simulation events and replay an imported drive.
(() => {
  const MAX_MSG_CHARS = 20000, MAX_LIST = 40, MAX_TOASTS = 2, MAX_PER_FRAME = 500, VEHICLE_TTL_MS = 60000;
  const STATUSES = new Set(['suspected', 'confirmed', 'resolved']);
  const KINDS = new Set(['pothole', 'speed_breaker']);
  const theme = getComputedStyle(document.documentElement);
  const color = (name) => theme.getPropertyValue(`--${name}`).trim();
  const COLOR = {
    vehicle: color('vehicle'), suspected: color('suspected'), confirmed: color('confirmed'),
    resolved: color('resolved'), speed_breaker: color('breaker'), surface: color('surface'),
  };

  // ── map ───────────────────────────────────────────────────────────
  const map = L.map('map', {
    preferCanvas: true, zoomAnimation: false, fadeAnimation: false, zoomSnap: 0.25,
  }).setView([15.0, 76.3], 6);
  const esriServices = 'https://server.arcgisonline.com/ArcGIS/rest/services';
  const satelliteMap = L.layerGroup([
    L.tileLayer(`${esriServices}/World_Imagery/MapServer/tile/{z}/{y}/{x}`, {
      maxZoom: 19,
      attribution: 'Imagery: <a href="https://goto.arcgisonline.com/maps/World_Imagery">Esri</a>, Vantor, Earthstar Geographics, and the GIS User Community',
    }),
    L.tileLayer(`${esriServices}/Reference/World_Boundaries_and_Places/MapServer/tile/{z}/{y}/{x}`, {
      maxZoom: 19,
      zIndex: 2,
      attribution: 'Labels: <a href="https://goto.arcgisonline.com/maps/Reference/World_Boundaries_and_Places">Esri</a>, HERE, Garmin, &copy; OpenStreetMap contributors, and the GIS User Community',
    }),
  ]).addTo(map);

  map.createPane('routes').style.zIndex = '350';
  const simulationRoutes = L.layerGroup().addTo(map);
  const replayPath = L.polyline([], { color: COLOR.vehicle, weight: 4, opacity: 0.9, smoothFactor: 0, pane: 'routes', interactive: false });
  let fitArea = () => map.setView([15.0, 76.3], 6, { animate: false });
  let coverageReady = false;

  async function showCoverage() {
    try {
      const responses = await Promise.all([fetch('/data/karnataka.geojson'), fetch('/routes?include_names=true')]);
      if (responses.some(response => !response.ok)) throw new Error('Coverage data unavailable');
      const [boundary, routes] = await Promise.all(responses.map(response => response.json()));
      const border = L.geoJSON(boundary, {
        pane: 'routes', interactive: false, style: { color: '#dcc184', weight: 2, fill: false },
      }).addTo(map);
      map.attributionControl.addAttribution('Boundary &copy; <a href="https://www.geoboundaries.org/api/current/gbOpen/IND/ADM1/">DataMeet / geoBoundaries</a>');
      map.attributionControl.addAttribution('Road geometry &copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap contributors</a> · <a href="https://www.openstreetmap.org/fixthemap">Map corrections</a>');
      const picker = $('map-area');
      const routeBounds = new Map();
      for (const [id, route] of Object.entries(routes).sort((a, b) => a[1].name.localeCompare(b[1].name))) {
        const line = L.polyline(route.points, {
          color: '#efe0b1', weight: 3, opacity: 0.9, smoothFactor: 0, pane: 'routes', interactive: false,
        }).addTo(simulationRoutes);
        routeBounds.set(id, line.getBounds());
        picker.add(new Option(route.name, id));
      }
      fitArea = () => map.fitBounds(routeBounds.get(picker.value) || border.getBounds(), {
        padding: [24, 24], maxZoom: 16, animate: false,
      });
      picker.addEventListener('change', fitArea);
      coverageReady = true;
      if (!replay) {
        picker.disabled = false;
        fitArea();
      }
    } catch (error) {
      console.warn('Could not load Karnataka coverage', error);
    }
  }

  // ── safe helpers (never put received text into innerHTML) ─────────
  const $ = (id) => document.getElementById(id);
  const isNum = (v) => typeof v === 'number' && Number.isFinite(v);
  const str = (v, max = 64) => (typeof v === 'string' ? v.slice(0, max) : '');
  const hasCoordinates = (lat, lon) => isNum(lat) && isNum(lon) && Math.abs(lat) <= 90 && Math.abs(lon) <= 180;
  const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = String(text); return e; };
  const timeStr = (stamp) => new Date(isNum(stamp) ? stamp * 1000 : Date.now())
    .toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });

  // ── state ─────────────────────────────────────────────────────────
  const vehicles = new Map();   // id → { marker, seen }
  const hazards = new Map();    // cell → { circle, status, kind }
  const tickets = new Map();    // ticket_id → ticket
  const alerts = [];
  let replay = null;

  // ── handlers: one per message type ────────────────────────────────
  function onPosition(d) {
    const id = str(d.vehicle_id, 32);
    if (!id || !hasCoordinates(d.lat, d.lon)) return;
    let v = vehicles.get(id);
    if (!v) {
      const marker = L.circleMarker([d.lat, d.lon], { radius: 4, color: COLOR.surface, weight: 1, fillColor: COLOR.vehicle, fillOpacity: 1 }).addTo(map);
      marker.bringToBack();
      marker.bindTooltip(el('span', null, id), { direction: 'top', offset: [0, -6] });
      v = { marker, seen: 0, flashUntil: 0 };
      vehicles.set(id, v);
      renderStats();
    }
    v.marker.setLatLng([d.lat, d.lon]);
    v.seen = Date.now();
    if (d.shock === true) { v.flashUntil = v.seen + 600; v.marker.setStyle({ radius: 9, fillColor: COLOR.suspected }); }
    else if (v.flashUntil && v.seen > v.flashUntil) { v.flashUntil = 0; v.marker.setStyle({ radius: 4, fillColor: COLOR.vehicle }); }
  }

  function onHazard(d) {
    const cell = str(d.cell, 32), status = str(d.status, 16), kind = KINDS.has(d.kind) ? d.kind : 'pothole';
    if (!cell || !STATUSES.has(status) || !hasCoordinates(d.lat, d.lon)) return;
    const cars = isNum(d.distinct_vehicles) ? Math.max(0, Math.round(d.distinct_vehicles)) : 0;
    const color = kind === 'speed_breaker' ? COLOR.speed_breaker : COLOR[status];
    const confirmed = status === 'confirmed' && kind === 'pothole';
    const style = {
      radius: confirmed ? 6 : 5, color: confirmed ? COLOR.surface : color, weight: 2,
      fillColor: confirmed ? color : COLOR.surface, fillOpacity: 1,
      dashArray: kind === 'speed_breaker' ? '3 2' : null,
    };
    let h = hazards.get(cell);
    if (!h) {
      const circle = L.circleMarker([d.lat, d.lon], style).addTo(map);
      h = { circle, status: null, kind };
      hazards.set(cell, h);
    } else h.circle.setLatLng([d.lat, d.lon]).setStyle(style).setRadius(style.radius);
    const label = kind === 'speed_breaker' ? 'Speed breaker (ignored)' : `${status[0].toUpperCase()}${status.slice(1)} pothole · ${cars} car${cars === 1 ? '' : 's'}`;
    h.circle.unbindTooltip().bindTooltip(el('span', null, label), { direction: 'top' });
    if (h.status !== status && kind === 'pothole') {
      if (status === 'confirmed') toast(`Pothole confirmed (${cars} cars)`, 'confirmed');
      if (status === 'resolved' && h.status === 'confirmed') toast('Pothole resolved', 'resolved');
    }
    h.status = status; h.kind = kind;
    renderStats();
  }

  function onAlert(d) {
    const id = str(d.vehicle_id, 32);
    if (!id) return;
    const message = str(d.message, 120) || 'Pothole ahead';
    alerts.unshift({ id, message, at: timeStr(d.ts) });
    alerts.length = Math.min(alerts.length, MAX_LIST);
    const v = vehicles.get(id);
    if (v) { v.flashUntil = Date.now() + 1500; v.marker.setStyle({ radius: 10, fillColor: COLOR.suspected }); }
    toast(`${id}: ${message}`);
    renderAlerts();
  }

  function onTicket(d) {
    const ticketId = str(d.ticket_id, 32), action = d.action === 'close' ? 'close' : d.action === 'open' ? 'open' : '';
    if (!ticketId || !action) return;
    const prev = tickets.get(ticketId) || {};
    tickets.set(ticketId, {
      id: ticketId, cell: str(d.cell, 32) || prev.cell || '',
      open: action === 'open',
      hits: isNum(d.hits) ? Math.round(d.hits) : prev.hits,
      rank: isNum(d.severity_rank) ? Math.round(d.severity_rank) : prev.rank,
      at: timeStr(d.ts),
    });
    if (tickets.size > MAX_LIST) tickets.delete(tickets.keys().next().value);
    renderTickets();
  }

  function onSource(d) {
    setStatus(d.connected === true ? 'live' : 'off', str(d.message));
  }

  const HANDLERS = { position: onPosition, hazard: onHazard, alert: onAlert, ticket: onTicket, source: onSource };
  function dispatch(m) {
    if (!m || typeof m !== 'object' || typeof m.type !== 'string') return;
    const h = HANDLERS[m.type];
    if (h && m.data && typeof m.data === 'object') h(m.data);
  }

  // ── rendering (lists are rebuilt with textContent only) ───────────
  function renderStats() {
    let s = 0, c = 0, r = 0;
    for (const h of hazards.values()) if (h.kind === 'pothole') { if (h.status === 'suspected') s++; else if (h.status === 'confirmed') c++; else r++; }
    $('stat-vehicles').textContent = vehicles.size; $('stat-suspected').textContent = s; $('stat-confirmed').textContent = c; $('stat-resolved').textContent = r;
  }
  function renderTickets() {
    const ul = $('tickets'); ul.replaceChildren();
    const list = [...tickets.values()].sort((a, b) => (b.open - a.open) || ((a.rank ?? 99) - (b.rank ?? 99)));
    if (!list.length) { ul.append(el('li', 'empty', 'No tickets yet')); return; }
    for (const t of list) {
      const li = el('li'), row = el('div', 'row');
      row.append(el('span', 'title', t.id), el('span', `badge ${t.open ? 'badge-open' : 'badge-closed'}`, t.open ? 'Open' : 'Closed'));
      const meta = [t.cell && `cell ${t.cell}`, t.hits != null && `${t.hits} hits`, t.rank != null && `rank ${t.rank}`, t.at].filter(Boolean).join(' · ');
      li.append(row, el('div', 'meta', meta)); ul.append(li);
    }
  }
  function renderAlerts() {
    const ul = $('alerts'); ul.replaceChildren();
    if (!alerts.length) { ul.append(el('li', 'empty', 'No warnings yet')); return; }
    for (const a of alerts) {
      const li = el('li'), row = el('div', 'row');
      row.append(el('span', 'title', a.id), el('span', 'meta', a.at));
      li.append(row, el('div', 'meta', a.message)); ul.append(li);
    }
  }
  function toast(text, kind = '') {
    const box = $('toasts'), t = el('div', `toast ${kind}`, text);
    box.append(t);
    while (box.children.length > MAX_TOASTS) box.firstChild.remove();
    setTimeout(() => t.remove(), 4000);
  }
  function setStatus(kind, message) {
    const s = $('status');
    s.className = `status status-${kind}`;
    s.textContent = message || { live: 'Simulation running', off: 'Disconnected · retrying' }[kind];
  }

  // ── message queue: apply at most MAX_PER_FRAME per animation frame ─
  const inbox = [];
  function pump(now) {
    if (replay) {
      advanceReplay(now);
    } else {
      for (let n = 0; n < MAX_PER_FRAME && inbox.length; n++) dispatch(inbox.shift());
    }
    requestAnimationFrame(pump);
  }
  requestAnimationFrame(pump);
  function enqueue(m) { if (Array.isArray(m)) m.slice(0, MAX_PER_FRAME).forEach((x) => inbox.push(x)); else inbox.push(m); if (inbox.length > 5000) inbox.splice(0, inbox.length - 5000); }

  // drop vehicles that stopped reporting
  setInterval(() => {
    if (replay) return;
    const now = Date.now();
    for (const [id, v] of vehicles) {
      if (now - v.seen > VEHICLE_TTL_MS) { v.marker.remove(); vehicles.delete(id); }
    }
    renderStats();
  }, 10000);

  // ── live connection with backoff ──────────────────────────────────
  let backoff = 1000;
  let liveSocket = null;
  let reconnectTimer = null;
  function connect() {
    if (replay || liveSocket) return;
    const url = `${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws`;
    let ws;
    try { ws = new WebSocket(url); } catch { return retry(); }
    liveSocket = ws;
    ws.onopen = () => { if (liveSocket === ws) backoff = 1000; };
    ws.onmessage = (ev) => {
      if (liveSocket !== ws || typeof ev.data !== 'string' || ev.data.length > MAX_MSG_CHARS) return;
      let m; try { m = JSON.parse(ev.data); } catch { return; }
      enqueue(m);
    };
    ws.onclose = () => {
      if (liveSocket !== ws) return;
      liveSocket = null;
      setStatus('off');
      retry();
    };
    ws.onerror = () => ws.close();
  }
  function retry() { reconnectTimer = setTimeout(connect, backoff); backoff = Math.min(backoff * 2, 10000); }

  function clearMapEvents() {
    for (const vehicle of vehicles.values()) vehicle.marker.remove();
    for (const hazard of hazards.values()) hazard.circle.remove();
    vehicles.clear();
    hazards.clear();
    tickets.clear();
    alerts.length = 0;
    inbox.length = 0;
    $('toasts').replaceChildren();
    renderStats();
    renderTickets();
    renderAlerts();
  }

  function startReplay(result, demo) {
    clearTimeout(reconnectTimer);
    const socket = liveSocket;
    liveSocket = null;
    socket?.close();
    satelliteMap.remove();
    simulationRoutes.remove();
    replayPath.setLatLngs(result.paths).setStyle({ color: demo ? '#efe0b1' : COLOR.vehicle }).addTo(map);
    $('map-controls').hidden = true;
    map.fitBounds(replayPath.getBounds(), {
      paddingTopLeft: [24, 24], paddingBottomRight: [24, demo ? 72 : 24], maxZoom: 16, animate: false,
    });
    if (demo) satelliteMap.addTo(map);
    $('map-heading').textContent = demo ? 'Bengaluru demo map' : 'Recorded route';
    $('map-area').disabled = true;
    $('replay-controls').hidden = false;
    replay = {
      demo,
      events: result.events,
      seconds: result.duration,
      displayMs: Math.max(1, Math.min(30000, result.duration * 1000)),
    };
    restartReplay();
  }

  function restartReplay() {
    clearMapEvents();
    Object.assign(replay, { index: 0, elapsed: 0, started: performance.now(), playing: true });
    $('replay-progress').value = 0;
    $('replay-toggle').textContent = 'Pause replay';
    setReplayStatus('Replaying drive', 'Synthetic demo playing');
  }

  function setReplayStatus(recordingStatus, demoStatus) {
    setStatus('replay', replay.demo ? demoStatus : recordingStatus);
  }

  function advanceReplay(now) {
    if (!replay.playing) return;
    const fraction = Math.min(1, (replay.elapsed + Math.max(0, now - replay.started)) / replay.displayMs);
    const until = fraction * replay.seconds;
    for (let n = 0; n < MAX_PER_FRAME && replay.events[replay.index]?.offset <= until; n++) {
      dispatch(replay.events[replay.index++]);
    }
    $('replay-progress').value = fraction;
    if (replay.index === replay.events.length) {
      replay.playing = false;
      $('replay-progress').value = 1;
      $('replay-toggle').textContent = 'Replay again';
      setReplayStatus('Replay complete', 'Synthetic demo complete');
    }
  }

  $('replay-toggle').addEventListener('click', () => {
    if (replay.index === replay.events.length) { restartReplay(); return; }
    if (replay.playing) replay.elapsed += performance.now() - replay.started;
    else replay.started = performance.now();
    replay.playing = !replay.playing;
    $('replay-toggle').textContent = replay.playing ? 'Pause replay' : 'Resume replay';
    if (replay.playing) setReplayStatus('Replaying drive', 'Synthetic demo playing');
    else setReplayStatus('Replay paused', 'Synthetic demo paused');
  });

  $('replay-exit').addEventListener('click', () => {
    replay = null;
    clearMapEvents();
    satelliteMap.remove();
    replayPath.remove();
    simulationRoutes.addTo(map);
    $('map-area').disabled = !coverageReady;
    $('map-controls').hidden = false;
    $('map-heading').textContent = 'Road map';
    $('replay-controls').hidden = true;
    $('recording-feedback').textContent = '';
    fitArea();
    satelliteMap.addTo(map);
    setStatus('off', 'Connecting…');
    connect();
  });

  const recordingInput = $('recording-file');
  const demoButton = $('demo-play');

  async function loadReplay(file, demo = false) {
    const feedback = $('recording-feedback');
    const exit = $('replay-exit');
    recordingInput.disabled = demoButton.disabled = exit.disabled = true;
    feedback.classList.remove('error');
    feedback.textContent = demo ? 'Loading the synthetic demo…' : 'Reading recording…';
    try {
      if (demo) {
        const sample = await fetch('data/demo-bengaluru.csv');
        if (!sample.ok) throw new Error('Could not load the synthetic demo.');
        file = await sample.blob();
      }
      const response = await fetch('/recordings/replay', { method: 'POST', body: file });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || 'Could not read this recording.');
      const first = result.rejections[0];
      const skipped = first ? ` Skipped ${result.skipped}. Line ${first.line}: ${first.reason}.` : '';
      startReplay(result, demo);
      feedback.textContent = `Loaded ${result.accepted} readings.${skipped}`;
    } catch (error) {
      feedback.classList.add('error');
      feedback.textContent = error.message || 'Could not read this recording.';
    } finally {
      recordingInput.value = '';
      recordingInput.disabled = demoButton.disabled = exit.disabled = false;
    }
  }

  demoButton.addEventListener('click', () => loadReplay(null, true));
  recordingInput.addEventListener('change', () => {
    const [file] = recordingInput.files;
    if (file) loadReplay(file);
  });

  renderStats();
  showCoverage();
  connect();
})();
