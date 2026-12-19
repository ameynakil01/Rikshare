(() => {
  'use strict';

  const TOKEN_KEY = 'rikshare_session_token';
  const POLL_INTERVAL_MS = 3000;

  const PRESET_LANDMARKS = [
    { id: 'fc_gate', label: 'FC Road Main Gate', lat: 18.5229, lng: 73.8414 },
    { id: 'fergusson_2', label: 'Fergusson College Gate 2 (350m away)', lat: 18.5205, lng: 73.8392 },
    { id: 'shivajinagar', label: 'Shivajinagar Metro Station', lat: 18.5314, lng: 73.8505 },
    { id: 'deccan', label: 'Deccan Gymkhana Bus Stand', lat: 18.5158, lng: 73.8419 },
    { id: 'pune_stn', label: 'Pune Railway Station', lat: 18.5289, lng: 73.8744 },
    { id: 'kothrud', label: 'Kothrud Depot Stand', lat: 18.5074, lng: 73.8077 },
    { id: 'viman_nagar', label: 'Viman Nagar Phoenix Mall', lat: 18.5621, lng: 73.9167 },
  ];

  const state = {
    token: localStorage.getItem(TOKEN_KEY) || null,
    user: null,
    authRole: 'passenger',
    map: null,
    tapMode: 'pickup',
    pickup: null,
    drop: null,
    pickupMarker: null,
    dropMarker: null,
    routeCasingLine: null,
    routeLine: null,
    peerPickupMarker: null,
    peerDropMarker: null,
    peerRouteLine: null,
    previewedPeerId: null,
    routeDistanceKm: null,
    seatsRequested: 1,
    pendingMatch: null,
    declinedRideIds: [],
    ignoredRequestIds: new Set(),
    previewedRideId: null,
    currentRide: null,
    pollTimer: null,
    pollingRideId: null,
    plannerPollTimer: null,
    lastPassengerMsgCount: 0,
    lastDriverMsgCount: 0,
    lastPendingSplitCount: 0,
  };

  const $ = (id) => document.getElementById(id);

  function showToast(message, variant = 'info') {
    const region = $('toast-region');
    const toast = document.createElement('div');
    toast.className = `toast ${variant === 'success' ? 'toast-success' : variant === 'error' ? 'toast-error' : ''}`;
    toast.textContent = message;
    region.appendChild(toast);
    setTimeout(() => toast.remove(), 3600);
  }

  async function apiFetch(path, options = {}) {
    const headers = new Headers(options.headers || {});
    if (options.body && !headers.has('Content-Type')) {
      headers.set('Content-Type', 'application/json');
    }
    if (state.token) {
      headers.set('Authorization', `Bearer ${state.token}`);
    }

    const res = await fetch(path, { ...options, headers });
    let data = null;
    try {
      data = await res.json();
    } catch {
      data = null;
    }
    if (!res.ok) {
      const detail = (data && data.detail) || `Request failed (${res.status})`;
      const err = new Error(detail);
      err.status = res.status;
      throw err;
    }
    return data;
  }

  function copyText(text, okMsg = 'Copied to clipboard!') {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(
        () => showToast(okMsg, 'success'),
        () => showToast('Copy not permitted by browser.', 'error')
      );
    } else {
      showToast('Clipboard unavailable in this browser.', 'error');
    }
  }

  // -------------------------------------------------------------------------
  // Geo & Fare Utilities
  // -------------------------------------------------------------------------
  function haversineKm(lat1, lng1, lat2, lng2) {
    const R = 6371.0;
    const toRad = (d) => (d * Math.PI) / 180;
    const dLat = toRad(lat2 - lat1);
    const dLng = toRad(lng2 - lng1);
    const a =
      Math.sin(dLat / 2) ** 2 +
      Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) * Math.sin(dLng / 2) ** 2;
    return R * (2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a)));
  }

  function calculateAutoFare(distanceKm) {
    const safeDist = Math.max(0.2, distanceKm);
    if (safeDist <= 1.5) return 25;
    return Math.round(25 + (safeDist - 1.5) * 15);
  }

  // -------------------------------------------------------------------------
  // Auth Gate, Role Switcher & Session Bootstrap
  // -------------------------------------------------------------------------
  function setAuthRole(role) {
    state.authRole = role;
    const isDriver = role === 'driver';
    $('role-passenger-btn').classList.toggle('is-active', !isDriver);
    $('role-driver-btn').classList.toggle('is-active', isDriver);

    $('passenger-signup-fields').classList.toggle('is-hidden', isDriver);
    $('driver-signup-fields').classList.toggle('is-hidden', !isDriver);
    $('reg-name-label').textContent = isDriver ? 'Driver Full Name' : 'Full Name';
    $('reg-vehicle-number').required = isDriver;
    $('reg-license-number').required = isDriver;
    $('auth-error').classList.add('is-hidden');
  }

  function setAuthMode(mode) {
    const isLogin = mode === 'login';
    $('tab-login').classList.toggle('is-active', isLogin);
    $('tab-login').setAttribute('aria-selected', String(isLogin));
    $('tab-register').classList.toggle('is-active', !isLogin);
    $('tab-register').setAttribute('aria-selected', String(!isLogin));

    $('login-form').classList.toggle('is-hidden', !isLogin);
    $('register-form').classList.toggle('is-hidden', isLogin);
    $('auth-error').classList.add('is-hidden');
  }

  function showAuthError(msg) {
    const el = $('auth-error');
    el.textContent = msg;
    el.classList.remove('is-hidden');
  }

  function updateUserNavbar(user) {
    state.user = user;
    if (!user) return;
    $('nav-user-name').textContent = user.full_name;
    if (user.role === 'driver') {
      $('nav-user-badge').textContent = user.vehicle_number || 'Captain';
      $('nav-history-label').textContent = 'Trips & Earnings';
      $('nav-metric-pill').textContent = `₹${user.total_earnings}`;
    } else {
      $('nav-user-badge').textContent = user.commuter_badge;
      $('nav-history-label').textContent = 'My Rides & Savings';
      $('nav-metric-pill').textContent = `₹${user.total_saved}`;
    }
  }

  async function enterAppSession(token, user) {
    state.token = token;
    localStorage.setItem(TOKEN_KEY, token);
    updateUserNavbar(user);

    $('auth-screen').classList.add('is-hidden');
    $('app-shell').classList.remove('is-hidden');

    initMapIfNeeded();
    setTimeout(() => {
      if (state.map) state.map.invalidateSize();
    }, 80);

    const isDriver = user.role === 'driver';
    $('passenger-workspace').classList.toggle('is-hidden', isDriver);
    $('driver-workspace').classList.toggle('is-hidden', !isDriver);
    $('passenger-map-controls').classList.toggle('is-hidden', isDriver);

    if (isDriver) {
      $('route-source-badge').textContent = 'Captain Route Preview';
      renderCaptainHeader(user);
      await pollDriverDashboard();
      startDriverPolling();
    } else {
      $('route-source-badge').textContent = 'Tap map or pick preset';
      try {
        const current = await apiFetch('/api/rides/current');
        if (current && current.ride) {
          applyPassengerRideState(current.ride);
        } else {
          showPassengerView('planner');
          renderOutgoingRequestsBanner(current ? current.outgoing_requests || [] : []);
          startPlannerOverlapPolling();
        }
      } catch {
        showPassengerView('planner');
        startPlannerOverlapPolling();
      }
    }
  }

  function exitToAuth() {
    stopPolling();
    stopPlannerOverlapPolling();
    clearMapAll();
    state.token = null;
    state.user = null;
    state.currentRide = null;
    state.pendingMatch = null;
    state.previewedRideId = null;
    state.previewedPeerId = null;
    state.lastPendingSplitCount = 0;
    state.ignoredRequestIds.clear();
    localStorage.removeItem(TOKEN_KEY);

    $('app-shell').classList.add('is-hidden');
    $('auth-screen').classList.remove('is-hidden');
    $('auth-error').classList.add('is-hidden');
  }

  async function bootstrapAuth() {
    if (!state.token) return;
    try {
      const data = await apiFetch('/api/auth/me');
      await enterAppSession(state.token, data.user);
    } catch {
      exitToAuth();
    }
  }

  async function handleLogin(identifier, password) {
    $('auth-error').classList.add('is-hidden');
    try {
      const data = await apiFetch('/api/auth/login', {
        method: 'POST',
        body: JSON.stringify({ identifier, password }),
      });
      await enterAppSession(data.token, data.user);
      showToast(`Welcome, ${data.user.full_name}!`, 'success');
    } catch (err) {
      showAuthError(err.message);
    }
  }

  async function handleRegister(e) {
    e.preventDefault();
    $('auth-error').classList.add('is-hidden');
    const payload = {
      role: state.authRole,
      full_name: $('reg-name').value.trim(),
      identifier: $('reg-identifier').value.trim(),
      password: $('reg-password').value,
      commuter_badge: $('reg-badge').value,
      vehicle_number: $('reg-vehicle-number').value.trim().toUpperCase(),
      vehicle_model: $('reg-vehicle-model').value,
      license_number: $('reg-license-number').value.trim().toUpperCase(),
      seat_capacity: Number($('reg-seat-capacity').value) || 3,
      upi_id: $('reg-upi-id').value.trim(),
    };

    try {
      const data = await apiFetch('/api/auth/register', {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      await enterAppSession(data.token, data.user);
      showToast('Account created successfully!', 'success');
    } catch (err) {
      showAuthError(err.message);
    }
  }

  async function handleLogout() {
    try {
      if (state.token) {
        await apiFetch('/api/auth/logout', { method: 'POST' });
      }
    } catch {
      // Clear local session regardless.
    }
    exitToAuth();
    showToast('Logged out.');
  }

  // -------------------------------------------------------------------------
  // Shared Leaflet Map, Presets, Nominatim & OSRM Routing
  // -------------------------------------------------------------------------
  function createPinIcon(kind) {
    const letter = kind === 'pickup' ? 'P' : kind === 'drop' ? 'D' : 'C';
    const cls =
      kind === 'pickup'
        ? 'rik-marker-pickup'
        : kind === 'drop'
          ? 'rik-marker-drop'
          : 'rik-marker-peer';
    return L.divIcon({
      className: 'rik-pin-wrapper',
      html: `<div class="rik-marker ${cls}"><span>${letter}</span></div>`,
      iconSize: [28, 28],
      iconAnchor: [14, 28],
    });
  }

  function initMapIfNeeded() {
    if (state.map) return;

    state.map = L.map('map', { zoomControl: false }).setView([18.5229, 73.8505], 13);
    L.control.zoom({ position: 'bottomright' }).addTo(state.map);

    L.tileLayer(
      'https://{s}.basemaps.cartocdn.com/rastertiles/voyager/{z}/{x}/{y}' +
        (L.Browser.retina ? '@2x.png' : '.png') +
        '?key=cb1_5rk0_1_dd5a9e69a1345d7b4a6ab93f',
      {
        attribution: '&copy; OpenStreetMap contributors &copy; CARTO',
        subdomains: 'abcd',
        maxZoom: 20,
        minZoom: 0,
      }
    ).addTo(state.map);

    state.map.on('click', (evt) => {
      if (!state.user || state.user.role !== 'passenger') return;
      if (state.currentRide && state.currentRide.status !== 'completed') return;

      const { lat, lng } = evt.latlng;
      const label = `Pinned (${lat.toFixed(4)}, ${lng.toFixed(4)})`;
      setPoint(state.tapMode, { label, lat, lng });

      if (state.tapMode === 'pickup' && !state.drop) {
        setTapMode('drop');
      }
    });

    populatePresetDropdowns();
  }

  function populatePresetDropdowns() {
    const pickupSel = $('pickup-preset');
    const dropSel = $('drop-preset');
    if (pickupSel.options.length > 1) return;

    PRESET_LANDMARKS.forEach((loc) => {
      const opt1 = document.createElement('option');
      opt1.value = loc.id;
      opt1.textContent = loc.label;
      pickupSel.appendChild(opt1);

      const opt2 = document.createElement('option');
      opt2.value = loc.id;
      opt2.textContent = loc.label;
      dropSel.appendChild(opt2);
    });
  }

  function setTapMode(mode) {
    state.tapMode = mode;
    $('mode-pickup-btn').classList.toggle('is-active', mode === 'pickup');
    $('mode-drop-btn').classList.toggle('is-active', mode === 'drop');
  }

  function clearRouteLines() {
    if (state.routeCasingLine && state.map) {
      state.map.removeLayer(state.routeCasingLine);
      state.routeCasingLine = null;
    }
    if (state.routeLine && state.map) {
      state.map.removeLayer(state.routeLine);
      state.routeLine = null;
    }
  }

  function clearPeerOverlay() {
    if (state.peerRouteLine && state.map) {
      state.map.removeLayer(state.peerRouteLine);
      state.peerRouteLine = null;
    }
    if (state.peerPickupMarker && state.map) {
      state.map.removeLayer(state.peerPickupMarker);
      state.peerPickupMarker = null;
    }
    if (state.peerDropMarker && state.map) {
      state.map.removeLayer(state.peerDropMarker);
      state.peerDropMarker = null;
    }
    state.previewedPeerId = null;
  }

  function clearMapAll() {
    clearRouteLines();
    clearPeerOverlay();
    if (state.pickupMarker && state.map) {
      state.map.removeLayer(state.pickupMarker);
      state.pickupMarker = null;
    }
    if (state.dropMarker && state.map) {
      state.map.removeLayer(state.dropMarker);
      state.dropMarker = null;
    }
    state.pickup = null;
    state.drop = null;
    state.routeDistanceKm = null;
  }

  function showPeerPathOnMap(peer) {
    if (!state.map || !peer) return;
    clearPeerOverlay();
    state.previewedPeerId = peer.ride_id || peer.id;

    const p = [peer.pickup_lat, peer.pickup_lng];
    const d = [peer.drop_lat, peer.drop_lng];
    state.peerPickupMarker = L.marker(p, { icon: createPinIcon('peer') })
      .bindPopup(`Co-rider Pickup: ${peer.pickup_label}`)
      .addTo(state.map);
    state.peerDropMarker = L.marker(d, { icon: createPinIcon('peer') })
      .bindPopup(`Co-rider Drop: ${peer.drop_label}`)
      .addTo(state.map);
    state.peerRouteLine = L.polyline([p, d], {
      color: '#16A34A',
      weight: 4,
      opacity: 0.9,
      dashArray: '6 8',
    }).addTo(state.map);

    const bounds = L.latLngBounds([p, d]);
    if (state.pickup) bounds.extend([state.pickup.lat, state.pickup.lng]);
    if (state.drop) bounds.extend([state.drop.lat, state.drop.lng]);
    state.map.fitBounds(bounds, { padding: [40, 40] });
  }

  function drawRoutePolyline(latLngs, dashed = false) {
    clearRouteLines();
    if (!state.map || !latLngs.length) return;

    state.routeCasingLine = L.polyline(latLngs, {
      color: '#111111',
      weight: 8,
      opacity: 0.75,
      dashArray: dashed ? '8 8' : null,
    }).addTo(state.map);

    state.routeLine = L.polyline(latLngs, {
      color: '#FFCA20',
      weight: 4.5,
      opacity: 1,
      dashArray: dashed ? '8 8' : null,
    }).addTo(state.map);

    state.map.fitBounds(state.routeLine.getBounds(), { padding: [36, 36] });
  }

  async function drawOsrmOrHaversineRoute(p, d, onResult) {
    const straightKm = haversineKm(p.lat, p.lng, d.lat, d.lng);
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 3500);
    try {
      const url =
        `https://router.project-osrm.org/route/v1/driving/` +
        `${p.lng},${p.lat};${d.lng},${d.lat}?overview=full&geometries=geojson`;
      const res = await fetch(url, { signal: controller.signal });
      clearTimeout(timer);
      if (!res.ok) throw new Error('OSRM error');
      const json = await res.json();
      const route = json.routes && json.routes[0];
      if (!route || !route.geometry || !route.geometry.coordinates) {
        throw new Error('No route');
      }
      const latLngs = route.geometry.coordinates.map(([lng, lat]) => [lat, lng]);
      drawRoutePolyline(latLngs, false);
      onResult(route.distance / 1000, 'OSRM Road Route');
    } catch {
      clearTimeout(timer);
      drawRoutePolyline(
        [
          [p.lat, p.lng],
          [d.lat, d.lng],
        ],
        true
      );
      onResult(straightKm, 'Haversine Fallback');
    }
  }

  function setPoint(kind, point, panMap = false) {
    const cleanPoint = {
      label: point.label,
      lat: Number(point.lat),
      lng: Number(point.lng),
    };

    if (kind === 'pickup') {
      state.pickup = cleanPoint;
      $('pickup-input').value = cleanPoint.label;
      $('pickup-coords-text').textContent = `${cleanPoint.lat.toFixed(5)}, ${cleanPoint.lng.toFixed(5)}`;
      $('custom-pickup-lat').value = cleanPoint.lat.toFixed(5);
      $('custom-pickup-lng').value = cleanPoint.lng.toFixed(5);

      if (state.pickupMarker) {
        state.pickupMarker.setLatLng([cleanPoint.lat, cleanPoint.lng]);
      } else {
        state.pickupMarker = L.marker([cleanPoint.lat, cleanPoint.lng], {
          icon: createPinIcon('pickup'),
          draggable: state.user && state.user.role === 'passenger',
        }).addTo(state.map);
        state.pickupMarker.on('dragend', (e) => {
          const pos = e.target.getLatLng();
          setPoint('pickup', {
            label: `Pinned (${pos.lat.toFixed(4)}, ${pos.lng.toFixed(4)})`,
            lat: pos.lat,
            lng: pos.lng,
          });
        });
      }
    } else {
      state.drop = cleanPoint;
      $('drop-input').value = cleanPoint.label;
      $('drop-coords-text').textContent = `${cleanPoint.lat.toFixed(5)}, ${cleanPoint.lng.toFixed(5)}`;
      $('custom-drop-lat').value = cleanPoint.lat.toFixed(5);
      $('custom-drop-lng').value = cleanPoint.lng.toFixed(5);

      if (state.dropMarker) {
        state.dropMarker.setLatLng([cleanPoint.lat, cleanPoint.lng]);
      } else {
        state.dropMarker = L.marker([cleanPoint.lat, cleanPoint.lng], {
          icon: createPinIcon('drop'),
          draggable: state.user && state.user.role === 'passenger',
        }).addTo(state.map);
        state.dropMarker.on('dragend', (e) => {
          const pos = e.target.getLatLng();
          setPoint('drop', {
            label: `Pinned (${pos.lat.toFixed(4)}, ${pos.lng.toFixed(4)})`,
            lat: pos.lat,
            lng: pos.lng,
          });
        });
      }
    }

    if (panMap && state.map) {
      state.map.setView([cleanPoint.lat, cleanPoint.lng], 14);
    }

    updatePassengerRouteAndEstimate();
  }

  function updatePassengerRouteAndEstimate() {
    if (!state.user || state.user.role !== 'passenger') return;
    if (!state.pickup || !state.drop) {
      clearRouteLines();
      clearPeerOverlay();
      state.routeDistanceKm = null;
      $('est-distance-val').textContent = '-- km';
      $('est-solo-fare').textContent = '₹--';
      $('est-split-fare').textContent = '₹--';
      $('est-savings-pill').classList.add('is-hidden');
      $('planner-overlap-section').classList.add('is-hidden');
      return;
    }

    // Immediately set Haversine preview so overlapping rides load without waiting on OSRM.
    const straightKm = haversineKm(
      state.pickup.lat,
      state.pickup.lng,
      state.drop.lat,
      state.drop.lng
    );
    state.routeDistanceKm = Number(straightKm.toFixed(2));
    refreshPlannerOverlaps();

    drawOsrmOrHaversineRoute(state.pickup, state.drop, (distanceKm, sourceLabel) => {
      state.routeDistanceKm = Number(distanceKm.toFixed(2));
      const soloFare = calculateAutoFare(state.routeDistanceKm);
      const estSplit = Math.round(soloFare / 2);
      const estSave = Math.max(0, soloFare - estSplit);

      $('est-distance-val').textContent = `${state.routeDistanceKm.toFixed(1)} km`;
      $('est-solo-fare').textContent = `₹${soloFare}`;
      $('est-split-fare').textContent = `₹${estSplit}`;
      $('est-savings-pill').textContent = `Save ₹${estSave}`;
      $('est-savings-pill').classList.toggle('is-hidden', estSave <= 0);
      $('route-source-badge').textContent = sourceLabel;
      refreshPlannerOverlaps();
    });
  }

  function previewRideOnMap(ride) {
    if (!state.map || !ride) return;
    state.previewedRideId = ride.id;
    const p = { lat: ride.pickup_lat, lng: ride.pickup_lng };
    const d = { lat: ride.drop_lat, lng: ride.drop_lng };

    if (state.pickupMarker) state.pickupMarker.setLatLng([p.lat, p.lng]);
    else {
      state.pickupMarker = L.marker([p.lat, p.lng], {
        icon: createPinIcon('pickup'),
      }).addTo(state.map);
    }
    if (state.dropMarker) state.dropMarker.setLatLng([d.lat, d.lng]);
    else {
      state.dropMarker = L.marker([d.lat, d.lng], {
        icon: createPinIcon('drop'),
      }).addTo(state.map);
    }
    drawOsrmOrHaversineRoute(p, d, (km, sourceLabel) => {
      $('route-source-badge').textContent = `${km.toFixed(1)} km · ${sourceLabel}`;
    });
  }

  async function geocodeNominatim(kind, query, btn = null) {
    const clean = query.trim();
    if (!clean) {
      showToast('Enter a place name to search.', 'error');
      return false;
    }
    const prevText = btn ? btn.textContent : '';
    if (btn) {
      btn.disabled = true;
      btn.textContent = '...';
    }
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 5000);
    try {
      const url = `https://nominatim.openstreetmap.org/search?format=json&limit=1&q=${encodeURIComponent(clean)}`;
      const res = await fetch(url, {
        headers: { Accept: 'application/json' },
        signal: controller.signal,
      });
      clearTimeout(timer);
      if (!res.ok) throw new Error('Search unavailable');
      const results = await res.json();
      if (!results.length) {
        showToast('No matching place found. Try tapping the map or using a preset.', 'error');
        return false;
      }
      const hit = results[0];
      const shortName = hit.display_name.split(',').slice(0, 2).join(', ');
      setPoint(kind, { label: shortName, lat: Number(hit.lat), lng: Number(hit.lon) }, true);
      showToast(`Pinned ${shortName}`, 'success');
      return true;
    } catch {
      clearTimeout(timer);
      showToast('Place search timed out or unavailable. Tap the map or pick a preset.', 'error');
      return false;
    } finally {
      if (btn) {
        btn.disabled = false;
        btn.textContent = prevText;
      }
    }
  }

  // -------------------------------------------------------------------------
  // Polling Control
  // -------------------------------------------------------------------------
  function stopPolling() {
    if (state.pollTimer) {
      clearInterval(state.pollTimer);
      state.pollTimer = null;
    }
    state.pollingRideId = null;
  }

  function stopPlannerOverlapPolling() {
    if (state.plannerPollTimer) {
      clearInterval(state.plannerPollTimer);
      state.plannerPollTimer = null;
    }
  }

  function startPlannerOverlapPolling() {
    stopPlannerOverlapPolling();
    state.plannerPollTimer = setInterval(async () => {
      if (!state.user || state.user.role !== 'passenger' || state.currentRide) return;
      try {
        const cur = await apiFetch('/api/rides/current');
        if (cur && cur.ride) {
          stopPlannerOverlapPolling();
          applyPassengerRideState(cur.ride);
          showToast('Split request accepted! Joined the shared auto.', 'success');
          return;
        }
        renderOutgoingRequestsBanner(cur ? cur.outgoing_requests || [] : []);
        if (state.pickup && state.drop) {
          await refreshPlannerOverlaps();
        }
      } catch (err) {
        if (err.status === 401) exitToAuth();
      }
    }, POLL_INTERVAL_MS);
  }

  function startPassengerPolling(rideId) {
    if (state.pollTimer && state.pollingRideId === rideId) return;
    stopPolling();
    stopPlannerOverlapPolling();
    state.pollingRideId = rideId;

    state.pollTimer = setInterval(async () => {
      try {
        const data = await apiFetch(`/api/rides/${rideId}/status`);
        if (!data || !data.ride) return;

        // If our temporary searching_pool ride was cancelled because another host accepted our split request:
        if (data.ride.status === 'cancelled') {
          const cur = await apiFetch('/api/rides/current');
          if (cur && cur.ride && cur.ride.id !== rideId) {
            applyPassengerRideState(cur.ride);
            showToast('Split request accepted! Joined the shared auto.', 'success');
            return;
          }
        }

        const prevStatus = state.currentRide ? state.currentRide.status : null;
        const prevCount = state.currentRide ? state.currentRide.riders.length : 0;
        const prevDriver = state.currentRide ? state.currentRide.driver_id : null;
        const prevReqCount = state.currentRide
          ? (state.currentRide.pending_split_requests || []).length
          : 0;

        applyPassengerRideState(data.ride, true);
        renderOutgoingRequestsBanner(
          data.outgoing_requests || [],
          $('room-outgoing-banner'),
          $('room-outgoing-list')
        );

        const nextReqCount = (data.ride.pending_split_requests || []).length;
        if (nextReqCount > prevReqCount) {
          showToast('New fare-split request received!', 'success');
        }
        if (data.ride.riders.length > prevCount && prevCount > 0) {
          showToast('Co-rider joined! Dynamic fare split updated.', 'success');
        }
        if (!prevDriver && data.ride.driver_id) {
          showToast(
            `Captain ${data.ride.driver.driver_name} (${data.ride.driver.vehicle_number}) assigned!`,
            'success'
          );
        }
        if (prevStatus !== 'in_progress' && data.ride.status === 'in_progress') {
          showToast('Your auto trip has started!', 'success');
        }
        if (data.ride.status === 'completed') {
          const me = data.ride.riders.find((r) => state.user && r.user_id === state.user.id);
          const saved = me ? me.saved_amount : 0;
          const meData = await apiFetch('/api/auth/me');
          updateUserNavbar(meData.user);
          showToast(
            saved > 0
              ? `Trip completed! You saved ₹${saved} on this shared auto.`
              : 'Trip completed & logged!',
            'success'
          );
        }

        if (data.ride.status === 'searching_pool' && !data.ride.is_solo && data.ride.riders.length === 1) {
          await refreshRoomOverlaps(data.ride);
        }
      } catch (err) {
        if (err.status === 401) exitToAuth();
      }
    }, POLL_INTERVAL_MS);
  }

  function startDriverPolling() {
    stopPolling();
    state.pollTimer = setInterval(pollDriverDashboard, POLL_INTERVAL_MS);
  }

  // -------------------------------------------------------------------------
  // Passenger Workflow
  // -------------------------------------------------------------------------
  function showPassengerView(viewName) {
    $('planner-view').classList.toggle('is-hidden', viewName !== 'planner');
    $('passenger-ride-view').classList.toggle('is-hidden', viewName !== 'ride');
  }

  function renderOutgoingRequestsBanner(
    requests,
    banner = $('outgoing-split-banner'),
    list = $('outgoing-split-list')
  ) {
    if (!banner || !list) return;
    list.innerHTML = '';
    if (!requests || !requests.length) {
      banner.classList.add('is-hidden');
      return;
    }
    banner.classList.remove('is-hidden');

    requests.forEach((req) => {
      const card = document.createElement('div');
      card.className = 'overlap-card';

      const top = document.createElement('div');
      top.className = 'overlap-top';

      const left = document.createElement('div');
      const title = document.createElement('div');
      title.className = 'overlap-route';
      title.textContent = `Request to ${req.host_name} (${req.host_badge})`;
      const sub = document.createElement('div');
      sub.className = 'overlap-sub';
      sub.textContent = `Host route: ${req.host_pickup_label} → ${req.host_drop_label}`;
      left.appendChild(title);
      left.appendChild(sub);

      const cancelBtn = document.createElement('button');
      cancelBtn.type = 'button';
      cancelBtn.className = 'btn btn-danger-outline btn-xs';
      cancelBtn.textContent = 'Cancel Request';
      cancelBtn.addEventListener('click', async () => {
        try {
          const res = await apiFetch(`/api/rides/split-requests/${req.id}/cancel`, {
            method: 'POST',
          });
          renderOutgoingRequestsBanner(res.outgoing_requests || [], banner, list);
          if (state.currentRide) {
            await refreshRoomOverlaps(state.currentRide);
          } else {
            await refreshPlannerOverlaps();
          }
          showToast('Split request cancelled.');
        } catch (err) {
          showToast(err.message, 'error');
        }
      });

      top.appendChild(left);
      top.appendChild(cancelBtn);
      card.appendChild(top);
      list.appendChild(card);
    });
  }

  function renderOverlappingList(sectionEl, listEl, matches, ridePayload, nearbyOpen = []) {
    listEl.innerHTML = '';
    const combined = [
      ...(matches || []),
      ...(nearbyOpen || []),
    ];

    if (!combined.length) {
      sectionEl.classList.remove('is-hidden');
      const empty = document.createElement('p');
      empty.className = 'muted-text';
      empty.textContent = 'No open auto pools nearby right now. Click "Find Share" to open your route for co-riders!';
      listEl.appendChild(empty);
      return;
    }

    sectionEl.classList.remove('is-hidden');
    combined.forEach((m) => {
      const card = document.createElement('article');
      card.className = `overlap-card ${state.previewedPeerId === m.ride_id ? 'is-previewed' : ''}`;

      const top = document.createElement('div');
      top.className = 'overlap-top';

      const left = document.createElement('div');
      const ridersDesc = m.riders
        .map((r) => `${r.full_name} (${r.commuter_badge}): ${r.pickup_label} → ${r.drop_label}`)
        .join(' | ');
      const route = document.createElement('div');
      route.className = 'overlap-route';
      route.textContent = `${m.host_name}: ${m.pickup_label} → ${m.drop_label}`;
      const sub = document.createElement('div');
      sub.className = 'overlap-sub';
      sub.textContent =
        `${m.seats_occupied}/${m.max_seats} Seats · Pickup ${m.pickup_distance_m}m away · ${m.match_reason}`;
      const detailSub = document.createElement('div');
      detailSub.className = 'overlap-sub';
      detailSub.textContent = ridersDesc;
      left.appendChild(route);
      left.appendChild(sub);
      left.appendChild(detailSub);

      const badge = document.createElement('span');
      badge.className = m.is_exact_overlap ? 'savings-pill' : 'poll-pill';
      badge.textContent = m.is_exact_overlap ? `${m.overlap_pct}% Overlap` : 'Nearby Open Pool';

      top.appendChild(left);
      top.appendChild(badge);

      const fareLine = document.createElement('div');
      fareLine.className = 'overlap-fare-line';
      const fareText = document.createElement('span');
      fareText.className = 'overlap-sub';
      fareText.textContent = `Your Solo ₹${m.solo_fare} → Split ₹${m.estimated_split_fare}`;
      const savePill = document.createElement('span');
      savePill.className = 'savings-pill';
      savePill.textContent = `Save ₹${m.estimated_savings}`;
      fareLine.appendChild(fareText);
      fareLine.appendChild(savePill);

      const actions = document.createElement('div');
      actions.className = 'overlap-actions';

      const seeBtn = document.createElement('button');
      seeBtn.type = 'button';
      seeBtn.className = 'btn btn-ghost-sm';
      seeBtn.textContent = 'See Path on Map';
      seeBtn.addEventListener('click', () => {
        showPeerPathOnMap(m);
        renderOverlappingList(sectionEl, listEl, matches, ridePayload, nearbyOpen);
      });

      const reqBtn = document.createElement('button');
      reqBtn.type = 'button';
      reqBtn.className = m.already_requested ? 'btn btn-ghost-sm' : 'btn btn-primary';
      reqBtn.disabled = m.already_requested;
      reqBtn.textContent = m.already_requested ? 'Split Request Sent' : 'Send Split Request';
      reqBtn.addEventListener('click', async () => {
        await sendSplitRequestToRide(m.ride_id, ridePayload, reqBtn);
      });

      actions.appendChild(seeBtn);
      actions.appendChild(reqBtn);

      card.appendChild(top);
      card.appendChild(fareLine);
      card.appendChild(actions);
      listEl.appendChild(card);
    });
  }

  async function sendSplitRequestToRide(rideId, ridePayload, btn = null) {
    if (btn) btn.disabled = true;
    try {
      const res = await apiFetch(`/api/rides/${rideId}/split-requests`, {
        method: 'POST',
        body: JSON.stringify({
          pickup: ridePayload.pickup,
          drop: ridePayload.drop,
          seats_requested: ridePayload.seats_requested,
          route_distance_km: ridePayload.route_distance_km,
        }),
      });
      renderOutgoingRequestsBanner(res.outgoing_requests || []);
      if (state.currentRide) {
        renderOutgoingRequestsBanner(
          res.outgoing_requests || [],
          $('room-outgoing-banner'),
          $('room-outgoing-list')
        );
      }
      showToast('Split request sent! Waiting for co-rider approval.', 'success');
      if (state.pickup && state.drop && !state.currentRide) {
        await refreshPlannerOverlaps();
      }
      if (state.currentRide && state.currentRide.status === 'searching_pool') {
        await refreshRoomOverlaps(state.currentRide);
      }
    } catch (err) {
      showToast(err.message, 'error');
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function refreshPlannerOverlaps() {
    if (!state.user || state.user.role !== 'passenger' || state.currentRide) return;
    if (!state.pickup || !state.drop || !state.routeDistanceKm) return;
    try {
      const payload = buildSearchPayload();
      const data = await apiFetch('/api/rides/overlapping', {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      renderOverlappingList(
        $('planner-overlap-section'),
        $('planner-overlap-list'),
        data.matches || [],
        payload,
        data.nearby_open || []
      );
      renderOutgoingRequestsBanner(data.outgoing_requests || []);
    } catch {
      // Ignore transient overlap polling errors.
    }
  }

  async function refreshRoomOverlaps(ride) {
    if (!ride || ride.is_solo || ride.status !== 'searching_pool' || ride.riders.length > 1) {
      $('room-overlap-section').classList.add('is-hidden');
      return;
    }
    const me = ride.riders[0];
    if (!me) return;
    const payload = {
      pickup: { label: me.pickup_label, lat: me.pickup_lat, lng: me.pickup_lng },
      drop: { label: me.drop_label, lat: me.drop_lat, lng: me.drop_lng },
      seats_requested: me.seats_requested,
      route_distance_km: me.distance_km,
      exclude_ride_ids: [],
    };
    try {
      const data = await apiFetch('/api/rides/overlapping', {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      const matches = data.matches || [];
      const nearby = data.nearby_open || [];
      if (!matches.length && !nearby.length) {
        $('room-overlap-section').classList.add('is-hidden');
      } else {
        renderOverlappingList(
          $('room-overlap-section'),
          $('room-overlap-list'),
          matches,
          payload,
          nearby
        );
      }
    } catch {
      // Ignore transient error.
    }
  }

  function renderIncomingSplitRequests(ride) {
    const section = $('incoming-split-section');
    const list = $('incoming-split-list');
    const pending = ride.pending_split_requests || [];
    list.innerHTML = '';

    if (!pending.length || ride.is_solo) {
      section.classList.add('is-hidden');
      return;
    }

    section.classList.remove('is-hidden');
    $('incoming-split-count').textContent =
      `${pending.length} Request${pending.length > 1 ? 's' : ''}`;

    pending.forEach((req) => {
      const card = document.createElement('div');
      card.className = 'overlap-card';

      const top = document.createElement('div');
      top.className = 'overlap-top';

      const left = document.createElement('div');
      const nameLine = document.createElement('div');
      nameLine.className = 'overlap-route';
      nameLine.textContent = `${req.requester_name} (${req.requester_badge})`;
      const routeLine = document.createElement('div');
      routeLine.className = 'overlap-sub';
      routeLine.textContent = `Route: ${req.pickup_label} → ${req.drop_label} (${req.distance_km.toFixed(1)} km)`;
      const impactLine = document.createElement('div');
      impactLine.className = 'overlap-sub';
      impactLine.textContent =
        `Your fare drops to ₹${req.projected_host_fare} · Their share ₹${req.projected_requester_fare} (Total ₹${req.projected_total_fare})`;

      left.appendChild(nameLine);
      left.appendChild(routeLine);
      left.appendChild(impactLine);
      top.appendChild(left);

      const actions = document.createElement('div');
      actions.className = 'overlap-actions';

      const pathBtn = document.createElement('button');
      pathBtn.type = 'button';
      pathBtn.className = 'btn btn-ghost-sm';
      pathBtn.textContent = 'See Path';
      pathBtn.addEventListener('click', () => showPeerPathOnMap(req));

      const acceptBtn = document.createElement('button');
      acceptBtn.type = 'button';
      acceptBtn.className = 'btn btn-success';
      acceptBtn.textContent = 'Accept Split';
      acceptBtn.addEventListener('click', () =>
        respondSplitRequest(ride.id, req.id, 'accept', acceptBtn)
      );

      const declineBtn = document.createElement('button');
      declineBtn.type = 'button';
      declineBtn.className = 'btn btn-danger-outline';
      declineBtn.textContent = 'Decline';
      declineBtn.addEventListener('click', () =>
        respondSplitRequest(ride.id, req.id, 'decline', declineBtn)
      );

      actions.appendChild(pathBtn);
      actions.appendChild(acceptBtn);
      actions.appendChild(declineBtn);

      card.appendChild(top);
      card.appendChild(actions);
      list.appendChild(card);
    });
  }

  async function respondSplitRequest(rideId, reqId, action, btn) {
    if (btn) btn.disabled = true;
    try {
      const res = await apiFetch(`/api/rides/${rideId}/split-requests/${reqId}/respond`, {
        method: 'POST',
        body: JSON.stringify({ action }),
      });
      clearPeerOverlay();
      applyPassengerRideState(res.ride);
      showToast(
        action === 'accept' ? 'Split accepted! Fare updated.' : 'Split request declined.',
        action === 'accept' ? 'success' : 'info'
      );
    } catch (err) {
      showToast(err.message, 'error');
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  function buildSearchPayload() {
    return {
      pickup: {
        label: $('pickup-input').value.trim() || state.pickup.label,
        lat: state.pickup.lat,
        lng: state.pickup.lng,
      },
      drop: {
        label: $('drop-input').value.trim() || state.drop.label,
        lat: state.drop.lat,
        lng: state.drop.lng,
      },
      seats_requested: state.seatsRequested,
      route_distance_km: state.routeDistanceKm,
      exclude_ride_ids: state.declinedRideIds,
    };
  }

  async function ensurePointsResolved() {
    if (!state.pickup && $('pickup-input').value.trim()) {
      await geocodeNominatim('pickup', $('pickup-input').value, $('pickup-search-btn'));
    }
    if (!state.drop && $('drop-input').value.trim()) {
      await geocodeNominatim('drop', $('drop-input').value, $('drop-search-btn'));
    }
    if (!state.pickup || !state.drop) {
      showToast('Please select both Pickup and Drop points (tap map, preset, or search).', 'error');
      return false;
    }
    return true;
  }

  async function handleFindAutoShare() {
    if (!(await ensurePointsResolved())) return;

    const btn = $('find-share-btn');
    btn.disabled = true;
    btn.textContent = 'Scanning Nearby Autos...';

    try {
      const res = await apiFetch('/api/rides/search', {
        method: 'POST',
        body: JSON.stringify(buildSearchPayload()),
      });

      if (res.outcome === 'match_found') {
        openMatchDialog(res.candidate);
      } else if (res.ride) {
        applyPassengerRideState(res.ride);
      }
    } catch (err) {
      showToast(err.message, 'error');
    } finally {
      btn.disabled = false;
      btn.textContent = 'Find Share';
    }
  }

  async function handleRequestSoloDirect() {
    if (!(await ensurePointsResolved())) return;

    const btn = $('request-solo-btn');
    const prevText = btn.textContent;
    btn.disabled = true;
    btn.textContent = 'Requesting Solo...';

    try {
      const payload = buildSearchPayload();
      const res = await apiFetch('/api/rides/create', {
        method: 'POST',
        body: JSON.stringify({ ...payload, mode: 'waiting_driver', is_solo: true }),
      });
      clearPeerOverlay();
      applyPassengerRideState(res.ride);
      showToast('Solo ride requested (no bill splitting).');
    } catch (err) {
      showToast(err.message, 'error');
    } finally {
      btn.disabled = false;
      btn.textContent = prevText;
    }
  }

  function openMatchDialog(candidate) {
    state.pendingMatch = candidate;
    $('match-host-avatar').textContent = candidate.host_name.charAt(0).toUpperCase();
    $('match-host-name').textContent = candidate.host_name;
    $('match-host-badge').textContent = candidate.host_badge;
    $('match-overlap-badge').textContent = `${candidate.overlap_pct}% Route Overlap`;
    $('match-seats-info').textContent = `${candidate.seats_occupied}/${candidate.max_seats} Occupied`;
    $('match-host-route').textContent = `${candidate.pickup_label} → ${candidate.drop_label}`;
    $('match-reason-text').textContent =
      `Pickup ${candidate.pickup_distance_m}m away · ${candidate.match_reason}`;
    $('match-solo-fare').textContent = `₹${candidate.solo_fare}`;
    $('match-split-fare').textContent = `₹${candidate.estimated_split_fare}`;
    $('match-save-pill').textContent = `Save ₹${candidate.estimated_savings}`;

    const dialog = $('match-dialog');
    if (typeof dialog.showModal === 'function') dialog.showModal();
    else dialog.setAttribute('open', '');
  }

  function closeMatchDialog() {
    const dialog = $('match-dialog');
    if (dialog.open) dialog.close();
  }

  async function handleAcceptMatch() {
    if (!state.pendingMatch) return;
    const rideId = state.pendingMatch.ride_id;
    const btn = $('accept-match-btn');
    btn.disabled = true;

    try {
      const payload = buildSearchPayload();
      await sendSplitRequestToRide(rideId, payload, btn);
      closeMatchDialog();
      state.pendingMatch = null;
    } catch (err) {
      closeMatchDialog();
      showToast(err.message, 'error');
    } finally {
      btn.disabled = false;
    }
  }

  async function handleDeclineMatch() {
    if (state.pendingMatch) {
      state.declinedRideIds.push(state.pendingMatch.ride_id);
    }
    closeMatchDialog();
    state.pendingMatch = null;
    await handleRequestSoloDirect();
  }

  function formatPaymentBadge(rider) {
    const methodLabel = rider.payment_method ? ` (${rider.payment_method.toUpperCase()})` : '';
    if (rider.payment_status === 'paid') {
      return { text: `Paid ✓${methodLabel}`, cls: 'pay-badge pay-paid' };
    }
    if (rider.payment_status === 'pending_confirm') {
      return { text: `Confirming${methodLabel}`, cls: 'pay-badge pay-pending' };
    }
    return { text: 'Unpaid', cls: 'pay-badge pay-unpaid' };
  }

  function buildUpiDeepLink(upiId, driverName, amount, rideId) {
    const params = new URLSearchParams({
      pa: upiId,
      pn: driverName || 'RikShare Captain',
      am: String(amount),
      cu: 'INR',
      tn: `RikShare Ride #${rideId}`,
    });
    return `upi://pay?${params.toString()}`;
  }

  function renderUpiQrCode(upiUri) {
    const box = $('p-upi-qr-box');
    if (!box) return;
    box.innerHTML = '';
    if (typeof window.qrcode !== 'function') {
      box.textContent = 'QR renderer offline — use Pay via UPI App or Copy UPI.';
      return;
    }
    const qr = window.qrcode(0, 'M');
    qr.addData(upiUri);
    qr.make();
    box.innerHTML = qr.createSvgTag({ cellSize: 4, margin: 2 });
  }

  function renderPassengerPaymentCard(ride) {
    const card = $('p-payment-card');
    if (!card) return;
    if (!ride.driver) {
      card.classList.add('is-hidden');
      $('p-upi-qr-wrap').classList.add('is-hidden');
      return;
    }

    const me = ride.riders.find((r) => state.user && r.user_id === state.user.id);
    if (!me) {
      card.classList.add('is-hidden');
      return;
    }

    card.classList.remove('is-hidden');
    $('p-pay-amount').textContent = `₹${me.split_fare}`;

    const badgeInfo = formatPaymentBadge(me);
    const pill = $('p-pay-status-pill');
    pill.textContent = badgeInfo.text;
    pill.className = badgeInfo.cls;

    const upiId = (ride.driver.driver_upi || '').trim();
    const hasUpi = Boolean(upiId);
    const upiLink = $('p-upi-pay-link');
    const toggleQrBtn = $('p-toggle-qr-btn');
    const copyUpiBtn = $('p-copy-upi-btn');
    const cashBtn = $('p-pay-cash-btn');
    const isPaid = me.payment_status === 'paid';

    if (hasUpi) {
      const uri = buildUpiDeepLink(upiId, ride.driver.driver_name, me.split_fare, ride.id);
      $('p-pay-upi-text').textContent = `Captain UPI: ${upiId}`;
      upiLink.href = uri;
      upiLink.textContent = `Pay ₹${me.split_fare} via UPI`;
      upiLink.classList.toggle('is-hidden', isPaid);
      toggleQrBtn.classList.toggle('is-hidden', isPaid);
      copyUpiBtn.classList.remove('is-hidden');
      if (!$('p-upi-qr-wrap').classList.contains('is-hidden')) {
        renderUpiQrCode(uri);
      }
    } else {
      $('p-pay-upi-text').textContent = 'Captain accepts Cash (UPI ID not set by captain)';
      upiLink.classList.add('is-hidden');
      toggleQrBtn.classList.add('is-hidden');
      copyUpiBtn.classList.add('is-hidden');
      $('p-upi-qr-wrap').classList.add('is-hidden');
    }

    cashBtn.classList.toggle('is-hidden', isPaid);
  }

  async function submitPassengerPaymentIntent(method) {
    if (!state.currentRide) return;
    try {
      const res = await apiFetch(`/api/rides/${state.currentRide.id}/payment-intent`, {
        method: 'POST',
        body: JSON.stringify({ method }),
      });
      applyPassengerRideState(res.ride, true);
      showToast(
        method === 'upi'
          ? 'UPI payment opened — waiting for Captain confirmation.'
          : 'Marked Paying Cash — hand fare to Captain.',
        'info'
      );
    } catch (err) {
      showToast(err.message, 'error');
    }
  }

  async function handleDriverMarkPaid(rideId, riderUserId, paid, method) {
    try {
      const res = await apiFetch(
        `/api/driver/rides/${rideId}/riders/${riderUserId}/mark-paid`,
        {
          method: 'POST',
          body: JSON.stringify({ paid, method }),
        }
      );
      state.currentRide = res.ride;
      renderDriverActiveTrip(res.ride);
      showToast(paid ? `Payment confirmed (${method.toUpperCase()}).` : 'Marked unpaid.', 'success');
    } catch (err) {
      showToast(err.message, 'error');
    }
  }

  function renderRidersList(containerEl, ride, isDriverView = false) {
    containerEl.innerHTML = '';
    ride.riders.forEach((rider) => {
      const isMe = state.user && rider.user_id === state.user.id;
      const row = document.createElement('div');
      row.className = `rider-row ${isMe ? 'is-me' : ''}`;

      const meta = document.createElement('div');
      meta.className = 'rider-meta';

      const nameLine = document.createElement('div');
      nameLine.className = 'rider-name-line';
      const nameSpan = document.createElement('span');
      nameSpan.textContent = isMe ? `${rider.full_name} (You)` : rider.full_name;
      const badgeSpan = document.createElement('span');
      badgeSpan.className = 'commuter-tag';
      badgeSpan.textContent = rider.commuter_badge;
      nameLine.appendChild(nameSpan);
      nameLine.appendChild(badgeSpan);

      if (ride.driver) {
        const payBadgeInfo = formatPaymentBadge(rider);
        const payPill = document.createElement('span');
        payPill.className = payBadgeInfo.cls;
        payPill.textContent = payBadgeInfo.text;
        nameLine.appendChild(payPill);
      }

      const sub = document.createElement('div');
      sub.className = 'rider-sub';
      sub.textContent =
        `${rider.pickup_label} → ${rider.drop_label} · ` +
        `${rider.distance_km.toFixed(1)} km (${rider.distance_share_pct}%) · ` +
        `${rider.seats_requested} seat${rider.seats_requested > 1 ? 's' : ''}`;

      meta.appendChild(nameLine);
      meta.appendChild(sub);

      const fareCol = document.createElement('div');
      fareCol.className = 'rider-fare-col';
      const splitEl = document.createElement('strong');
      splitEl.className = 'rider-split-price';
      splitEl.textContent = `₹${rider.split_fare}`;
      fareCol.appendChild(splitEl);

      if (rider.saved_amount > 0) {
        const savePill = document.createElement('span');
        savePill.className = 'savings-pill';
        savePill.textContent = `Save ₹${rider.saved_amount} (vs ₹${rider.solo_fare})`;
        fareCol.appendChild(savePill);
      } else {
        const soloNote = document.createElement('span');
        soloNote.className = 'rider-sub';
        soloNote.textContent = `Solo ₹${rider.solo_fare}`;
        fareCol.appendChild(soloNote);
      }

      if (isDriverView) {
        const payActions = document.createElement('div');
        payActions.className = 'driver-pay-actions';
        if (rider.payment_status === 'paid') {
          const undoBtn = document.createElement('button');
          undoBtn.type = 'button';
          undoBtn.className = 'btn btn-ghost-sm';
          undoBtn.textContent = 'Undo Paid';
          undoBtn.addEventListener('click', () =>
            handleDriverMarkPaid(ride.id, rider.user_id, false, rider.payment_method || 'upi')
          );
          payActions.appendChild(undoBtn);
        } else {
          const upiBtn = document.createElement('button');
          upiBtn.type = 'button';
          upiBtn.className = 'btn btn-primary btn-xs';
          upiBtn.textContent = 'Paid (UPI)';
          upiBtn.addEventListener('click', () =>
            handleDriverMarkPaid(ride.id, rider.user_id, true, 'upi')
          );

          const cashBtn = document.createElement('button');
          cashBtn.type = 'button';
          cashBtn.className = 'btn btn-dark-xs';
          cashBtn.textContent = 'Paid (Cash)';
          cashBtn.addEventListener('click', () =>
            handleDriverMarkPaid(ride.id, rider.user_id, true, 'cash')
          );

          payActions.appendChild(upiBtn);
          payActions.appendChild(cashBtn);
        }
        fareCol.appendChild(payActions);
      }

      row.appendChild(meta);
      row.appendChild(fareCol);
      containerEl.appendChild(row);
    });
  }

  function renderChatBox(chatBoxEl, messages, prevCountKey) {
    const shouldScroll = messages.length !== state[prevCountKey];
    state[prevCountKey] = messages.length;
    chatBoxEl.innerHTML = '';

    messages.forEach((msg) => {
      const item = document.createElement('div');
      const isSystem = msg.sender_badge === 'System';
      item.className = `chat-msg ${isSystem ? 'is-system' : ''}`;

      if (isSystem) {
        item.textContent = msg.content;
      } else {
        const sender = document.createElement('span');
        sender.className = 'chat-sender';
        const tag = msg.sender_badge === 'Captain' ? ' [Captain]' : '';
        sender.textContent = `${msg.sender_name}${tag}:`;
        const body = document.createElement('span');
        body.textContent = msg.content;
        item.appendChild(sender);
        item.appendChild(body);
      }
      chatBoxEl.appendChild(item);
    });

    if (shouldScroll) {
      chatBoxEl.scrollTop = chatBoxEl.scrollHeight;
    }
  }

  function applyPassengerRideState(ride, fromPoll = false) {
    state.currentRide = ride;
    if (!ride || ride.status === 'cancelled' || ride.status === 'completed') {
      stopPolling();
      clearPeerOverlay();
      state.currentRide = null;
      state.lastPassengerMsgCount = 0;
      state.declinedRideIds = [];
      showPassengerView('planner');
      startPlannerOverlapPolling();
      if (state.pickup && state.drop) {
        refreshPlannerOverlaps();
      }
      return;
    }

    stopPlannerOverlapPolling();
    showPassengerView('ride');

    // Status header
    const badge = $('p-trip-status-badge');
    const title = $('p-room-title');
    if (ride.status === 'in_progress') {
      badge.textContent = 'Trip Started';
      badge.className = 'status-badge status-active';
      title.textContent = ride.is_solo ? 'Solo Auto Trip In Progress' : 'Auto Trip In Progress';
    } else if (ride.status === 'driver_assigned') {
      badge.textContent = 'Driver Arriving';
      badge.className = 'status-badge status-active';
      title.textContent = 'Captain Assigned to Your Auto';
    } else if (ride.status === 'waiting_driver') {
      badge.textContent = ride.is_solo ? 'Solo Ride (No Split)' : 'Pooled · Waiting Captain';
      badge.className = 'status-badge status-searching';
      title.textContent = ride.is_solo
        ? 'Solo Auto Requested'
        : ride.riders.length > 1
          ? 'Shared Pool Ready'
          : 'Waiting for Captain';
    } else {
      badge.textContent = 'Searching Pool';
      badge.className = 'status-badge status-searching';
      title.textContent = 'Finding Co-Riders & Captain';
    }

    // Capacity dots
    const iconsBox = $('p-capacity-icons');
    iconsBox.innerHTML = '';
    for (let i = 0; i < ride.max_seats; i += 1) {
      const dot = document.createElement('span');
      dot.className = `seat-dot ${i < ride.seats_occupied ? 'is-filled' : ''}`;
      iconsBox.appendChild(dot);
    }
    const isFull = ride.seats_occupied >= ride.max_seats;
    $('p-capacity-text').textContent = isFull
      ? `${ride.seats_occupied}/${ride.max_seats} Seats Full`
      : `${ride.seats_occupied}/${ride.max_seats} Seats Filled`;

    // Yellow-and-Black Auto Verification Card vs Dispatching Card
    const hasDriver = Boolean(ride.driver);
    $('p-dispatching-card').classList.toggle('is-hidden', hasDriver);
    $('auto-verification-card').classList.toggle('is-hidden', !hasDriver);

    if (!hasDriver) {
      $('p-dispatch-headline').textContent = ride.is_solo
        ? 'Dispatching solo auto (no fare splitting) to nearby captains...'
        : 'Searching co-riders (800m) & notifying nearby captains...';
      $('p-dispatch-route').textContent = `${ride.pickup_label} → ${ride.drop_label}`;
    } else {
      const d = ride.driver;
      $('v-trip-stage').textContent =
        ride.status === 'in_progress' ? 'Trip Started' : 'Driver Arriving';
      $('v-plate-number').textContent = d.vehicle_number;
      $('v-driver-name').textContent = d.driver_name;
      $('v-license-badge').textContent = `Verified · ${d.license_number}`;
      $('v-vehicle-model').textContent = `${d.vehicle_model} • ${d.seat_capacity} Seater`;
      $('v-driver-phone').textContent = `Captain Phone: ${d.driver_phone}`;
      $('v-call-link').href = `tel:${d.driver_phone.replace(/\s+/g, '')}`;
    }

    // Incoming split requests & nearby overlapping pools
    renderIncomingSplitRequests(ride);
    if (ride.status !== 'searching_pool' || ride.is_solo || ride.riders.length > 1) {
      $('room-overlap-section').classList.add('is-hidden');
    } else if (!fromPoll) {
      refreshRoomOverlaps(ride);
    }

    // Fare & riders (clear distinction for Solo No-Split vs Shared)
    $('p-fare-label').textContent = ride.is_solo
      ? 'Solo Auto Fare (No Split)'
      : 'Total Auto Fare';
    $('p-fare-formula-chip').textContent = ride.is_solo
      ? 'Full Fare · No Bill Splitting'
      : 'Share = Total × (Your km ÷ Sum km)';
    $('p-total-fare').textContent = `₹${ride.total_fare}`;
    renderRidersList($('p-riders-list'), ride, false);
    renderPassengerPaymentCard(ride);
    renderChatBox($('p-chat-box'), ride.messages, 'lastPassengerMsgCount');

    // Disable cancel when in_progress, hide fallback settle when driver is assigned
    $('p-cancel-btn').disabled = ride.status === 'in_progress';
    $('p-settle-btn').classList.toggle('is-hidden', hasDriver);

    startPassengerPolling(ride.id);
  }

  async function handlePassengerSettleFallback() {
    if (!state.currentRide) return;
    try {
      const res = await apiFetch(`/api/rides/${state.currentRide.id}/complete`, {
        method: 'POST',
      });
      updateUserNavbar(res.user);
      const me = res.ride.riders.find((r) => state.user && r.user_id === state.user.id);
      const saved = me ? me.saved_amount : 0;
      stopPolling();
      clearPeerOverlay();
      state.currentRide = null;
      showPassengerView('planner');
      startPlannerOverlapPolling();
      showToast(
        saved > 0 ? `Ride settled! Saved ₹${saved}.` : 'Ride settled!',
        'success'
      );
    } catch (err) {
      showToast(err.message, 'error');
    }
  }

  async function handlePassengerCancel() {
    if (!state.currentRide) return;
    try {
      await apiFetch(`/api/rides/${state.currentRide.id}/cancel`, { method: 'POST' });
      stopPolling();
      clearPeerOverlay();
      state.currentRide = null;
      showPassengerView('planner');
      startPlannerOverlapPolling();
      showToast('Ride cancelled.');
    } catch (err) {
      showToast(err.message, 'error');
    }
  }

  function handleShareAutoInfo() {
    const ride = state.currentRide;
    if (!ride) return;
    const me = ride.riders.find((r) => state.user && r.user_id === state.user.id);
    const d = ride.driver;
    const lines = [
      `RikShare Verified Auto (#${ride.id})`,
      d ? `Auto Plate: ${d.vehicle_number} (${d.vehicle_model})` : '',
      d ? `Captain: ${d.driver_name} | ${d.driver_phone} | License: ${d.license_number}` : '',
      `Route: ${ride.pickup_label} -> ${ride.drop_label}`,
      `Occupancy: ${ride.seats_occupied}/${ride.max_seats} Seats`,
      `Total Auto Fare: Rs.${ride.total_fare}`,
      me ? `My Split Share: Rs.${me.split_fare} (Saved Rs.${me.saved_amount})` : '',
    ].filter(Boolean);
    copyText(lines.join('\n'), 'Verified auto & trip details copied!');
  }

  // -------------------------------------------------------------------------
  // Auto Driver (Captain) Dashboard Workflow
  // -------------------------------------------------------------------------
  function renderCaptainHeader(user) {
    $('d-captain-name').textContent = user.full_name;
    $('d-vehicle-model').textContent = `${user.vehicle_model} • ${user.seat_capacity} Seater`;
    $('d-license-badge').textContent = `License ${user.license_number}`;
    $('d-plate-number').textContent = user.vehicle_number;
    $('d-total-earnings').textContent = `₹${user.total_earnings}`;
    $('d-trips-count').textContent = String(user.trips_completed);

    const dutyBtn = $('driver-duty-btn');
    dutyBtn.classList.toggle('is-online', user.is_online);
    dutyBtn.classList.toggle('is-offline', !user.is_online);
    $('driver-duty-label').textContent = user.is_online ? 'ON DUTY · ONLINE' : 'OFFLINE · GO ONLINE';
    $('driver-poll-badge').textContent = user.is_online ? 'Live Feed · 3s' : 'Paused (Offline)';

    const upiInput = $('d-upi-input');
    if (upiInput && document.activeElement !== upiInput) {
      upiInput.value = user.upi_id || '';
    }
  }

  async function handleSaveDriverUpi() {
    const upi = $('d-upi-input').value.trim();
    if (!upi || !upi.includes('@')) {
      showToast('Enter a valid UPI ID (e.g., ramesh@okicici).', 'error');
      return;
    }
    try {
      const res = await apiFetch('/api/driver/upi', {
        method: 'POST',
        body: JSON.stringify({ upi_id: upi }),
      });
      updateUserNavbar(res.user);
      renderCaptainHeader(res.user);
      showToast('Captain UPI ID saved!', 'success');
    } catch (err) {
      showToast(err.message, 'error');
    }
  }

  async function handleToggleDriverDuty() {
    if (!state.user) return;
    try {
      const res = await apiFetch('/api/driver/duty', {
        method: 'POST',
        body: JSON.stringify({ is_online: !state.user.is_online }),
      });
      updateUserNavbar(res.user);
      renderCaptainHeader(res.user);
      showToast(
        res.user.is_online ? 'You are now Online & receiving ride requests.' : 'You are now Offline.',
        res.user.is_online ? 'success' : 'info'
      );
      await pollDriverDashboard();
    } catch (err) {
      showToast(err.message, 'error');
    }
  }

  async function pollDriverDashboard() {
    if (!state.user || state.user.role !== 'driver') return;
    try {
      const data = await apiFetch('/api/driver/requests');
      updateUserNavbar(data.user);
      renderCaptainHeader(data.user);

      if (data.active_ride) {
        state.currentRide = data.active_ride;
        renderDriverActiveTrip(data.active_ride);
      } else {
        state.currentRide = null;
        state.lastDriverMsgCount = 0;
        renderDriverRequestsFeed(data.is_online, data.requests);
      }
    } catch (err) {
      if (err.status === 401) exitToAuth();
    }
  }

  function renderDriverRequestsFeed(isOnline, requests) {
    $('driver-feed-view').classList.remove('is-hidden');
    $('driver-active-view').classList.add('is-hidden');

    const container = $('driver-requests-list');
    container.innerHTML = '';

    if (!isOnline) {
      const box = document.createElement('div');
      box.className = 'empty-feed-box';
      box.textContent = 'You are currently Offline. Tap "OFFLINE · GO ONLINE" above to receive live auto requests.';
      container.appendChild(box);
      return;
    }

    const visible = requests.filter((req) => !state.ignoredRequestIds.has(req.id));
    if (!visible.length) {
      const box = document.createElement('div');
      box.className = 'empty-feed-box';
      box.textContent = 'Online & scanning... Waiting for passenger auto requests nearby.';
      container.appendChild(box);
      return;
    }

    visible.forEach((req) => {
      const card = document.createElement('article');
      card.className = `request-card ${state.previewedRideId === req.id ? 'is-previewed' : ''}`;

      const top = document.createElement('div');
      top.className = 'req-top';

      const left = document.createElement('div');
      const occ = document.createElement('span');
      occ.className = 'req-occupancy';
      const kindLabel = req.is_solo
        ? 'Solo Ride'
        : req.riders.length > 1
          ? 'Pooled Ride'
          : 'Open Pool';
      occ.textContent = `${req.seats_occupied}/${req.max_seats} Seats (${kindLabel})`;

      const route = document.createElement('div');
      route.className = 'req-route';
      route.textContent = `${req.pickup_label} → ${req.drop_label}`;

      left.appendChild(occ);
      left.appendChild(route);

      const right = document.createElement('div');
      right.className = 'req-payout-box';
      const payout = document.createElement('strong');
      payout.className = 'req-payout';
      payout.textContent = `₹${req.total_fare}`;
      const dist = document.createElement('span');
      dist.className = 'req-dist';
      dist.textContent = `${req.primary_distance_km.toFixed(1)} km Total`;
      right.appendChild(payout);
      right.appendChild(dist);

      top.appendChild(left);
      top.appendChild(right);

      const ridersLine = document.createElement('div');
      ridersLine.className = 'req-passengers';
      ridersLine.textContent =
        'Passengers: ' +
        req.riders.map((r) => `${r.full_name} (${r.commuter_badge})`).join(' + ');

      const actions = document.createElement('div');
      actions.className = 'req-actions';

      const previewBtn = document.createElement('button');
      previewBtn.type = 'button';
      previewBtn.className = 'btn btn-ghost-sm';
      previewBtn.textContent = 'Preview Map';
      previewBtn.addEventListener('click', () => {
        previewRideOnMap(req);
        renderDriverRequestsFeed(isOnline, requests);
      });

      const acceptBtn = document.createElement('button');
      acceptBtn.type = 'button';
      acceptBtn.className = 'btn btn-primary';
      acceptBtn.textContent = 'Accept Ride';
      acceptBtn.addEventListener('click', () => handleDriverAccept(req.id, acceptBtn));

      const ignoreBtn = document.createElement('button');
      ignoreBtn.type = 'button';
      ignoreBtn.className = 'btn btn-danger-outline';
      ignoreBtn.textContent = 'Ignore';
      ignoreBtn.addEventListener('click', () => {
        state.ignoredRequestIds.add(req.id);
        renderDriverRequestsFeed(isOnline, requests);
      });

      actions.appendChild(previewBtn);
      actions.appendChild(acceptBtn);
      actions.appendChild(ignoreBtn);

      card.appendChild(top);
      card.appendChild(ridersLine);
      card.appendChild(actions);
      container.appendChild(card);
    });

    if (!state.previewedRideId && visible.length) {
      previewRideOnMap(visible[0]);
    }
  }

  async function handleDriverAccept(rideId, btn) {
    btn.disabled = true;
    try {
      const res = await apiFetch(`/api/driver/rides/${rideId}/accept`, { method: 'POST' });
      state.currentRide = res.ride;
      previewRideOnMap(res.ride);
      renderDriverActiveTrip(res.ride);
      showToast('Ride accepted! Head to pickup point.', 'success');
    } catch (err) {
      showToast(err.message, 'error');
      await pollDriverDashboard();
    } finally {
      btn.disabled = false;
    }
  }

  function renderDriverActiveTrip(ride) {
    $('driver-feed-view').classList.add('is-hidden');
    $('driver-active-view').classList.remove('is-hidden');

    if (state.previewedRideId !== ride.id) {
      previewRideOnMap(ride);
    }

    const isInProgress = ride.status === 'in_progress';
    $('d-trip-status-badge').textContent = isInProgress ? 'Trip Started' : 'Arriving to Pickup';
    $('d-occupancy-text').textContent = `${ride.seats_occupied}/${ride.max_seats} Seats`;
    $('d-total-fare').textContent = `₹${ride.total_fare}`;
    $('d-route-summary').textContent = `${ride.pickup_label} → ${ride.drop_label}`;

    renderRidersList($('d-riders-list'), ride, true);
    renderChatBox($('d-chat-box'), ride.messages, 'lastDriverMsgCount');

    $('d-start-trip-btn').classList.toggle('is-hidden', isInProgress);
    $('d-complete-trip-btn').classList.toggle('is-hidden', !isInProgress);
  }

  async function handleDriverStartTrip() {
    if (!state.currentRide) return;
    try {
      const res = await apiFetch(`/api/driver/rides/${state.currentRide.id}/start`, {
        method: 'POST',
      });
      state.currentRide = res.ride;
      renderDriverActiveTrip(res.ride);
      showToast('Trip started!', 'success');
    } catch (err) {
      showToast(err.message, 'error');
    }
  }

  async function handleDriverCompleteTrip() {
    if (!state.currentRide) return;
    try {
      const res = await apiFetch(`/api/driver/rides/${state.currentRide.id}/complete`, {
        method: 'POST',
      });
      updateUserNavbar(res.user);
      renderCaptainHeader(res.user);
      state.currentRide = null;
      state.previewedRideId = null;
      clearMapAll();
      showToast(`Trip completed! ₹${res.ride.total_fare} added to your earnings.`, 'success');
      await pollDriverDashboard();
    } catch (err) {
      showToast(err.message, 'error');
    }
  }

  async function sendRideMessage(content, role) {
    if (!state.currentRide || !content.trim()) return;
    try {
      const res = await apiFetch(`/api/rides/${state.currentRide.id}/messages`, {
        method: 'POST',
        body: JSON.stringify({ content: content.trim() }),
      });
      if (role === 'driver') {
        state.currentRide = res.ride;
        renderDriverActiveTrip(res.ride);
      } else {
        applyPassengerRideState(res.ride);
      }
    } catch (err) {
      showToast(err.message, 'error');
    }
  }

  // -------------------------------------------------------------------------
  // History Modal (Passenger Savings vs Driver Earnings)
  // -------------------------------------------------------------------------
  async function openHistoryModal() {
    try {
      const data = await apiFetch('/api/rides/history');
      updateUserNavbar(data.user);
      const isDriver = data.user.role === 'driver';

      $('history-dialog-title').textContent = isDriver ? 'Captain Trips & Earnings' : 'My Rides & Savings';
      $('history-user-subtitle').textContent = isDriver
        ? `${data.user.full_name} · ${data.user.vehicle_number} (${data.user.vehicle_model})`
        : `${data.user.full_name} · ${data.user.commuter_badge}`;

      $('history-stat1-label').textContent = isDriver ? 'Completed Trips' : 'Rides Shared';
      $('history-stat1-val').textContent = String(
        isDriver ? data.user.trips_completed : data.user.rides_shared
      );
      $('history-stat2-label').textContent = isDriver ? 'Total Earnings' : 'Total Money Saved';
      $('history-stat2-val').textContent = `₹${isDriver ? data.user.total_earnings : data.user.total_saved}`;

      const list = $('history-list');
      list.innerHTML = '';

      if (!data.history.length) {
        const empty = document.createElement('p');
        empty.className = 'muted-text';
        empty.textContent = isDriver
          ? 'No completed trips yet. Accept a ride request to earn!'
          : 'No completed trips yet. Book or share an auto to track your savings!';
        list.appendChild(empty);
      } else {
        data.history.forEach((item) => {
          const card = document.createElement('div');
          card.className = 'history-item';

          const left = document.createElement('div');
          const route = document.createElement('div');
          route.className = 'history-route';
          route.textContent = `${item.pickup_label} → ${item.drop_label}`;

          const meta = document.createElement('div');
          meta.className = 'history-meta';
          const dateLabel = item.completed_at
            ? new Date(item.completed_at).toLocaleDateString(undefined, {
                month: 'short',
                day: 'numeric',
              })
            : 'Completed';
          const plate = item.vehicle_number ? ` · ${item.vehicle_number}` : '';
          meta.textContent =
            `${dateLabel} · ${Number(item.distance_km).toFixed(1)} km · ` +
            `${item.co_rider_count} rider${item.co_rider_count > 1 ? 's' : ''}${plate}`;

          left.appendChild(route);
          left.appendChild(meta);

          const right = document.createElement('div');
          right.className = 'rider-fare-col';
          const amount = document.createElement('strong');
          amount.textContent = isDriver ? `+₹${item.total_fare}` : `₹${item.split_fare}`;
          right.appendChild(amount);

          if (!isDriver && item.saved_amount > 0) {
            const pill = document.createElement('span');
            pill.className = 'savings-pill';
            pill.textContent = `Saved ₹${item.saved_amount}`;
            right.appendChild(pill);
          }

          card.appendChild(left);
          card.appendChild(right);
          list.appendChild(card);
        });
      }

      const dialog = $('history-dialog');
      if (typeof dialog.showModal === 'function') dialog.showModal();
      else dialog.setAttribute('open', '');
    } catch (err) {
      showToast(err.message, 'error');
    }
  }

  // -------------------------------------------------------------------------
  // Event Wiring
  // -------------------------------------------------------------------------
  function on(id, event, handler) {
    const el = $(id);
    if (el) el.addEventListener(event, handler);
  }

  function bindEvents() {
    on('role-passenger-btn', 'click', () => setAuthRole('passenger'));
    on('role-driver-btn', 'click', () => setAuthRole('driver'));

    on('tab-login', 'click', () => setAuthMode('login'));
    on('tab-register', 'click', () => setAuthMode('register'));

    on('login-form', 'submit', (e) => {
      e.preventDefault();
      handleLogin($('login-identifier').value, $('login-password').value);
    });
    on('register-form', 'submit', handleRegister);

    on('logout-btn', 'click', handleLogout);

    // Passenger map & booking
    on('mode-pickup-btn', 'click', () => setTapMode('pickup'));
    on('mode-drop-btn', 'click', () => setTapMode('drop'));

    on('pickup-preset', 'change', (e) => {
      const hit = PRESET_LANDMARKS.find((p) => p.id === e.target.value);
      if (hit) setPoint('pickup', hit, true);
    });
    on('drop-preset', 'change', (e) => {
      const hit = PRESET_LANDMARKS.find((p) => p.id === e.target.value);
      if (hit) setPoint('drop', hit, true);
    });

    on('pickup-search-btn', 'click', () =>
      geocodeNominatim('pickup', $('pickup-input').value, $('pickup-search-btn'))
    );
    on('drop-search-btn', 'click', () =>
      geocodeNominatim('drop', $('drop-input').value, $('drop-search-btn'))
    );

    on('pickup-input', 'keydown', (e) => {
      if (e.key === 'Enter') {
        e.preventDefault();
        geocodeNominatim('pickup', $('pickup-input').value, $('pickup-search-btn'));
      }
    });
    on('drop-input', 'keydown', (e) => {
      if (e.key === 'Enter') {
        e.preventDefault();
        geocodeNominatim('drop', $('drop-input').value, $('drop-search-btn'));
      }
    });

    on('swap-points-btn', 'click', () => {
      if (!state.pickup || !state.drop) {
        showToast('Select both Pickup and Drop points to swap.', 'error');
        return;
      }
      const oldPickup = { ...state.pickup };
      const oldDrop = { ...state.drop };
      state.pickup = oldDrop;
      state.drop = oldPickup;
      $('pickup-input').value = oldDrop.label;
      $('drop-input').value = oldPickup.label;
      $('pickup-coords-text').textContent = `${oldDrop.lat.toFixed(5)}, ${oldDrop.lng.toFixed(5)}`;
      $('drop-coords-text').textContent = `${oldPickup.lat.toFixed(5)}, ${oldPickup.lng.toFixed(5)}`;
      if (state.pickupMarker) state.pickupMarker.setLatLng([oldDrop.lat, oldDrop.lng]);
      if (state.dropMarker) state.dropMarker.setLatLng([oldPickup.lat, oldPickup.lng]);
      $('pickup-preset').value = '';
      $('drop-preset').value = '';
      updatePassengerRouteAndEstimate();
      showToast('Swapped Pickup & Drop points.');
    });

    on('apply-custom-coords-btn', 'click', () => {
      const pLat = parseFloat($('custom-pickup-lat').value);
      const pLng = parseFloat($('custom-pickup-lng').value);
      const dLat = parseFloat($('custom-drop-lat').value);
      const dLng = parseFloat($('custom-drop-lng').value);
      let applied = false;

      if ([pLat, pLng].every(Number.isFinite)) {
        setPoint('pickup', {
          label: $('pickup-input').value.trim() || `Custom (${pLat.toFixed(4)}, ${pLng.toFixed(4)})`,
          lat: pLat,
          lng: pLng,
        }, true);
        applied = true;
      }
      if ([dLat, dLng].every(Number.isFinite)) {
        setPoint('drop', {
          label: $('drop-input').value.trim() || `Custom (${dLat.toFixed(4)}, ${dLng.toFixed(4)})`,
          lat: dLat,
          lng: dLng,
        }, true);
        applied = true;
      }
      if (!applied) {
        showToast('Enter valid latitude and longitude values.', 'error');
      } else {
        showToast('Coordinates applied.', 'success');
      }
    });

    document.querySelectorAll('.seat-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        const seats = Number(btn.dataset.seats) || 1;
        state.seatsRequested = seats;
        document.querySelectorAll('.seat-btn').forEach((b) => {
          const active = b === btn;
          b.classList.toggle('is-active', active);
          b.setAttribute('aria-pressed', String(active));
        });
        const noteEl = $('seats-selected-note');
        if (noteEl) {
          noteEl.textContent = `${seats} Seat${seats > 1 ? 's' : ''} Selected`;
        }
        if (state.pickup && state.drop) {
          refreshPlannerOverlaps();
        }
      });
    });

    on('find-share-btn', 'click', handleFindAutoShare);
    on('request-solo-btn', 'click', handleRequestSoloDirect);

    on('accept-match-btn', 'click', handleAcceptMatch);
    on('decline-match-btn', 'click', handleDeclineMatch);
    on('close-match-btn', 'click', closeMatchDialog);
    on('match-dialog', 'click', (e) => {
      if (e.target === $('match-dialog')) closeMatchDialog();
    });

    on('v-copy-phone-btn', 'click', () => {
      if (state.currentRide && state.currentRide.driver) {
        copyText(state.currentRide.driver.driver_phone, 'Captain phone number copied!');
      }
    });
    on('share-trip-btn', 'click', handleShareAutoInfo);

    document.querySelectorAll('.p-quick-chip').forEach((chip) => {
      chip.addEventListener('click', () => sendRideMessage(chip.dataset.msg, 'passenger'));
    });
    on('p-chat-form', 'submit', (e) => {
      e.preventDefault();
      const input = $('p-chat-input');
      const val = input.value;
      input.value = '';
      sendRideMessage(val, 'passenger');
    });

    on('p-settle-btn', 'click', handlePassengerSettleFallback);
    on('p-cancel-btn', 'click', handlePassengerCancel);

    // Direct-to-Captain UPI & Cash actions
    on('p-upi-pay-link', 'click', () => submitPassengerPaymentIntent('upi'));
    on('p-pay-cash-btn', 'click', () => submitPassengerPaymentIntent('cash'));
    on('p-copy-upi-btn', 'click', () => {
      if (state.currentRide && state.currentRide.driver && state.currentRide.driver.driver_upi) {
        copyText(state.currentRide.driver.driver_upi, 'Captain UPI ID copied!');
      }
    });
    on('p-toggle-qr-btn', 'click', () => {
      const wrap = $('p-upi-qr-wrap');
      if (!wrap) return;
      const willShow = wrap.classList.contains('is-hidden');
      wrap.classList.toggle('is-hidden', !willShow);
      $('p-toggle-qr-btn').textContent = willShow ? 'Hide UPI QR' : 'Show UPI QR';
      if (willShow && state.currentRide && state.currentRide.driver) {
        const me = state.currentRide.riders.find((r) => state.user && r.user_id === state.user.id);
        const uri = buildUpiDeepLink(
          state.currentRide.driver.driver_upi,
          state.currentRide.driver.driver_name,
          me ? me.split_fare : state.currentRide.total_fare,
          state.currentRide.id
        );
        renderUpiQrCode(uri);
      }
    });

    // Driver Captain dashboard
    on('driver-duty-btn', 'click', handleToggleDriverDuty);
    on('d-save-upi-btn', 'click', handleSaveDriverUpi);
    document.querySelectorAll('.d-quick-chip').forEach((chip) => {
      chip.addEventListener('click', () => sendRideMessage(chip.dataset.msg, 'driver'));
    });
    on('d-chat-form', 'submit', (e) => {
      e.preventDefault();
      const input = $('d-chat-input');
      const val = input.value;
      input.value = '';
      sendRideMessage(val, 'driver');
    });
    on('d-start-trip-btn', 'click', handleDriverStartTrip);
    on('d-complete-trip-btn', 'click', handleDriverCompleteTrip);

    // History modal
    on('open-history-btn', 'click', openHistoryModal);
    on('close-history-btn', 'click', () => {
      const dialog = $('history-dialog');
      if (dialog && dialog.open) dialog.close();
    });
    on('history-dialog', 'click', (e) => {
      if (e.target === $('history-dialog')) $('history-dialog').close();
    });
  }

  document.addEventListener('DOMContentLoaded', () => {
    bindEvents();
    bootstrapAuth();
  });
})();
