const user = requireRole(["nurse", "admin", "doctor"]);

let audioCtx = null;
let alertSoundEnabled = false;
let activeAlertIds = new Set();
let alarmTimer = null;
let alarmGeneration = 0;
const alarmOscillators = new Set();
let ws = null;
let currentWard = null;
let devices = new Map();     // uid -> device status (+ _seenAt, browser time of the last heartbeat)
let realtimeLive = false;    // Supabase Realtime channel subscribed

const NURSE_TABS = {
  alerts: {
    eyebrow: "Nurse Operations • Emergency Alerts",
    title: "Good shift, care team.",
    subtitle: "Monitor emergency alerts and ward safety status in real-time."
  },
  beds: {
    eyebrow: "Nurse Operations • Ward Beds",
    title: "Ward Bed Map",
    subtitle: "View bed availability, isolation status, and live patient assignments."
  },
  admissions: {
    eyebrow: "Nurse Operations • Patient Admissions",
    title: "Patient Admission",
    subtitle: "Admit a patient to an available ward bed and assign a doctor."
  },
  medications: {
    eyebrow: "Nurse Operations • Medications",
    title: "Medications & Prescriptions",
    subtitle: "Review low-stock medicines and dispense pending prescriptions."
  }
};

function switchTab(tabName, event) {
  if (event) event.preventDefault();

  const validTab = NURSE_TABS[tabName] ? tabName : "alerts";

  document.querySelectorAll(".nurse-view").forEach(view => {
    view.style.display = "none";
  });

  document.querySelectorAll(".clinical-sidebar a").forEach(link => {
    link.classList.remove("active");
    link.style.color = "#475569";
    link.style.background = "transparent";
    link.style.fontWeight = "400";
  });

  const activeView = document.getElementById("view-" + validTab);
  const activeLink = document.getElementById("nav-" + validTab);

  if (activeView) activeView.style.display = "block";
  if (activeLink) {
    activeLink.classList.add("active");
    activeLink.style.color = "#2563eb";
    activeLink.style.background = "#eff6ff";
    activeLink.style.fontWeight = "600";
  }

  const eyebrowEl = document.getElementById("page-eyebrow");
  const titleEl = document.getElementById("page-title");
  const subtitleEl = document.getElementById("page-subtitle");

  if (eyebrowEl) eyebrowEl.textContent = NURSE_TABS[validTab].eyebrow;
  if (titleEl) titleEl.textContent = NURSE_TABS[validTab].title;
  if (subtitleEl) subtitleEl.textContent = NURSE_TABS[validTab].subtitle;

  if (window.location.hash !== "#" + validTab) {
    history.replaceState(null, "", "#" + validTab);
  }
}

window.addEventListener("hashchange", () => {
  const hashTab = window.location.hash.replace("#", "") || "alerts";
  switchTab(hashTab);
});

// ==========================================
// 1. ALERT SOUND
// ==========================================
async function beep(generation = null) {
  if (!audioCtx || !alertSoundEnabled) return;

  await audioCtx.resume();
  if (audioCtx.state !== "running") {
    throw new Error("The browser could not enable alert audio. Click the sound button again.");
  }
  if (generation !== null && (generation !== alarmGeneration || activeAlertIds.size === 0)) return;

  const now = audioCtx.currentTime;
  [880, 660, 880, 660, 880, 660].forEach((frequency, index) => {
    const start = now + index * 0.4;
    const oscillator = audioCtx.createOscillator();
    const gain = audioCtx.createGain();

    oscillator.connect(gain);
    gain.connect(audioCtx.destination);
    oscillator.type = "square";
    oscillator.frequency.value = frequency;
    gain.gain.setValueAtTime(0.001, start);
    gain.gain.exponentialRampToValueAtTime(0.75, start + 0.02);
    gain.gain.exponentialRampToValueAtTime(0.001, start + 0.28);
    oscillator.onended = () => alarmOscillators.delete(oscillator);
    alarmOscillators.add(oscillator);

    oscillator.start(start);
    oscillator.stop(start + 0.3);
  });
}

function stopAlarm() {
  if (alarmTimer === null) return;

  clearInterval(alarmTimer);
  alarmTimer = null;
  alarmGeneration++;
  alarmOscillators.forEach(oscillator => oscillator.stop());
  alarmOscillators.clear();
}

function handleAlarmError(error) {
  stopAlarm();
  alertSoundEnabled = false;
  const button = document.getElementById("sound-btn");
  button.textContent = "Enable alert sound";
  button.setAttribute("aria-pressed", "false");
  handleError(error);
}

function startAlarm() {
  if (!alertSoundEnabled || activeAlertIds.size === 0 || alarmTimer !== null) return;

  const generation = ++alarmGeneration;
  const ring = () => beep(generation).catch(handleAlarmError);
  ring();
  alarmTimer = setInterval(ring, 3000);
}

function syncAlarm() {
  if (alertSoundEnabled && activeAlertIds.size > 0) {
    startAlarm();
  } else {
    stopAlarm();
  }
}

document.getElementById("sound-btn").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  try {
    const AudioContext = window.AudioContext || window.webkitAudioContext;
    if (!AudioContext) throw new Error("This browser does not support alert audio.");

    audioCtx = audioCtx || new AudioContext();
    await audioCtx.resume();
    alertSoundEnabled = true;
    button.textContent = "Alert sound enabled";
    button.setAttribute("aria-pressed", "true");
    if (activeAlertIds.size > 0) {
      startAlarm();
    } else {
      await beep();
    }
  } catch (error) {
    handleAlarmError(error);
  }
});

// ==========================================
// 2. CONNECTION STATUS
// ==========================================
function setConn(text, ok) {
  const el = document.getElementById("conn");
  el.textContent = text;
  el.style.background = ok ? "#2E8B57" : "#C0392B";
}

// ==========================================
// 3. LIVE WEBSOCKET CONNECTION
// ==========================================
function connectSocket() {
  const proto = location.protocol === "https:" ? "wss" : "ws";

  ws = new WebSocket(
    proto + "://" + location.host + "/api/alerts/ws?token=" + getToken()
  );

  ws.onopen = () => {
    setConn("live", true);
  };

  ws.onmessage = (msg) => {
    let data;
    try {
      data = JSON.parse(msg.data);
    } catch (error) {
      handleError(error);
      return;
    }
    handleLiveEvent(data.event, data);
  };

  ws.onclose = () => {
    setConn("disconnected - retrying", false);
    setTimeout(connectSocket, 3000);
  };
}

// One handler for both live channels (local WebSocket and Supabase Realtime).
// Supabase notices carry only alert id/status/bed and device status, never patient data:
// the details are always fetched from our API with the nurse's login.
function handleLiveEvent(event, data) {
  if (event === "device_status" && data.device) {
    devices.set(data.device.uid, { ...data.device, _seenAt: Date.now() });
    renderDevices();
    return;
  }

  if (data.alert && data.alert.id !== undefined && data.alert.id !== null) {
    const alertId = String(data.alert.id);
    if (event === "alert_created" || event === "alert_repeat") {
      if (data.alert.status === "active") activeAlertIds.add(alertId);
    } else if (event === "alert_updated") {
      if (data.alert.status === "active") {
        activeAlertIds.add(alertId);
      } else {
        activeAlertIds.delete(alertId);
      }
    }
    syncAlarm();
  }

  loadAlerts();
  loadBeds();
}

// Hosted site (Vercel): Supabase Realtime. Local server: the WebSocket.
async function connectLive() {
  let cfg = { enabled: false };
  try {
    cfg = await api("/realtime/config");
  } catch (e) {
    // Older server without the endpoint: use the WebSocket.
  }
  if (cfg.enabled && window.supabase) {
    connectSupabase(cfg);
  } else {
    connectSocket();
  }
}

function connectSupabase(cfg) {
  const client = window.supabase.createClient(cfg.url, cfg.anon_key, {
    auth: { persistSession: false, autoRefreshToken: false }
  });
  client
    .channel(cfg.channel)
    .on("broadcast", { event: "*" }, (msg) => handleLiveEvent(msg.event, msg.payload || {}))
    .subscribe((status) => {
      if (status === "SUBSCRIBED") {
        realtimeLive = true;
        setConn("live", true);
        // Catch up on anything sent while the channel was down.
        loadAlerts();
        loadBeds();
        loadDevices();
      } else if (status === "CHANNEL_ERROR" || status === "TIMED_OUT" || status === "CLOSED") {
        realtimeLive = false;
        setConn("reconnecting - polling", false);
      }
    });
}

// ==========================================
// 3b. BEDSIDE DEVICES (ESP32 heartbeat status)
// ==========================================
async function loadDevices() {
  try {
    const list = await api("/devices");
    const now = Date.now();
    devices = new Map(list.map(d => [
      d.uid,
      { ...d, _seenAt: d.seconds_since_seen === null ? null : now - d.seconds_since_seen * 1000 }
    ]));
    renderDevices();
  } catch (e) {
    handleError(e);
  }
}

function deviceAge(d) {
  return d._seenAt === null ? null : Math.max(0, Math.round((Date.now() - d._seenAt) / 1000));
}

function formatAge(seconds) {
  if (seconds === null) return "Never";
  if (seconds < 60) return seconds + " s ago";
  if (seconds < 3600) return Math.floor(seconds / 60) + " min ago";
  if (seconds < 86400) return Math.floor(seconds / 3600) + " h ago";
  return Math.floor(seconds / 86400) + " d ago";
}

function formatUptime(seconds) {
  if (seconds === null || seconds === undefined) return "-";
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  return h ? h + " h " + m + " min" : m + " min";
}

function signalLabel(rssi) {
  if (rssi === null || rssi === undefined) return { text: "-", weak: false };
  if (rssi >= -60) return { text: "Strong (" + rssi + " dBm)", weak: false };
  if (rssi >= -70) return { text: "Good (" + rssi + " dBm)", weak: false };
  if (rssi >= -80) return { text: "Fair (" + rssi + " dBm)", weak: false };
  return { text: "Weak (" + rssi + " dBm)", weak: true };
}

const DEVICE_KINDS = { bed_button: "Bed button", wearable: "Wearable", gateway: "Gateway" };

function renderDevices() {
  const box = document.getElementById("devices");
  const summary = document.getElementById("device-summary");
  if (!box) return;
  const list = [...devices.values()];

  if (!list.length) {
    box.innerHTML = `<div class="empty-state">No devices registered.</div>`;
    if (summary) { summary.className = "tag"; summary.textContent = "No devices"; }
    return;
  }

  let onlineCount = 0;
  const rows = list.map(d => {
    const age = deviceAge(d);
    const online = age !== null && age <= d.offline_after_s;
    if (online) onlineCount++;
    const signal = signalLabel(d.rssi);
    const battery = d.battery_pct === null || d.battery_pct === undefined ? "-" : d.battery_pct + " %";
    return `
      <tr>
        <td>
          <strong>${esc(d.name)}</strong><br>
          <span class="muted">${esc(DEVICE_KINDS[d.kind] || d.kind)} · ${esc(d.uid)}</span>
        </td>
        <td>${d.bed_number ? "Bed " + esc(d.bed_number) : "-"}</td>
        <td><span class="tag ${online ? "green" : "orange"}">${online ? "Online" : "Offline"}</span></td>
        <td style="font-variant-numeric: tabular-nums;">${esc(formatAge(age))}</td>
        <td style="font-variant-numeric: tabular-nums;">${signal.weak ? `<span class="tag orange">${esc(signal.text)}</span>` : esc(signal.text)}</td>
        <td style="font-variant-numeric: tabular-nums;">${esc(battery)}</td>
        <td style="font-variant-numeric: tabular-nums;">${esc(formatUptime(d.uptime_s))}</td>
        <td><span class="muted">${esc(d.fw_version || "-")}</span></td>
      </tr>
    `;
  }).join("");

  box.innerHTML = `
    <div class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>Device</th><th>Bed</th><th>Status</th><th>Last seen</th>
            <th>Wi-Fi signal</th><th>Battery</th><th>Uptime</th><th>Firmware</th>
          </tr>
        </thead>
        <tbody>${rows}</tbody>
      </table>
    </div>
  `;
  if (summary) {
    const allOnline = onlineCount === list.length;
    summary.className = "tag " + (allOnline ? "green" : "orange");
    summary.textContent = onlineCount + " of " + list.length + " online";
  }
}

// ==========================================
// 4. LOAD EMERGENCY ALERTS (WITH RED ALERT STYLING)
// ==========================================
async function loadAlerts() {
  try {
    const alerts = await api("/alerts?status=open");
    const box = document.getElementById("alerts");
    const alertCount = document.getElementById("stat-alerts");
    const alertPanel = box.closest(".alert-panel");
    const activeAlerts = alerts.filter(alert => alert.status === "active");
    activeAlertIds = new Set(activeAlerts.map(alert => String(alert.id)));
    syncAlarm();

    if (alertCount) {
      alertCount.textContent = alerts.length;
    }

    if (!alerts.length) {
      box.innerHTML = `
        <div class="empty-state">
          <strong>No active emergency alerts</strong>
          <p class="muted">Continue routine patient safety checks.</p>
        </div>
      `;
      if (alertPanel) {
        alertPanel.classList.add("empty");
        alertPanel.style.cssText = "margin-bottom: 24px; background: #ffffff !important; border: 1px solid #e2e8f0 !important;";
      }
      return;
    }

    if (alertPanel) {
      alertPanel.classList.remove("empty");
      alertPanel.style.cssText = "margin-bottom: 24px; background: #fee2e2 !important; border: 1px solid #ef4444 !important; border-top: 4px solid #ef4444 !important;";
    }

    box.innerHTML = alerts.map(a => `
      <div class="alert-card ${a.status === "active" ? "flash" : "acknowledged"}" style="background: #ffffff !important; border: 1px solid #f87171 !important; border-radius: 8px; padding: 20px; box-sizing: border-box; margin-top: 12px;">
        <div class="alert-main" style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 16px;">
          <div class="alert-location" style="font-weight: 700; color: #991b1b;">
            📍 ${esc(a.building_name)} / ${esc(a.ward_name)} / <strong>Bed ${esc(a.bed_number)}</strong>
          </div>
          <div class="alert-tags" style="display: flex; gap: 8px;">
            <span class="tag ${a.status === "active" ? "red" : "orange"}" style="background: #ef4444; color: white; padding: 2px 8px; border-radius: 4px; font-size: 11px; font-weight: 600;">${esc(a.status)}</span>
            <span class="tag blue" style="background: #dbeafe; color: #1e40af; padding: 2px 8px; border-radius: 4px; font-size: 11px; font-weight: 600;">${esc(a.source)}</span>
            ${a.isolation_status ? '<span class="tag red" style="background: #fee2e2; color: #dc2626; padding: 2px 8px; border-radius: 4px; font-size: 11px; font-weight: 600;">ISOLATION</span>' : ""}
          </div>
        </div>

        <div class="alert-details-grid" style="display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 12px; margin-bottom: 16px;">
          <div class="alert-detail" style="background: #f8fafc; padding: 10px; border-radius: 6px; border: 1px solid #e2e8f0;">
            <small style="display: block; font-size: 10px; text-transform: uppercase; color: #64748b; font-weight: 600; margin-bottom: 2px;">Patient Name</small>
            <strong style="color: #1e293b; font-size: 13px;">${esc(a.patient_name || "Unknown")}</strong>
          </div>
          <div class="alert-detail" style="background: #f8fafc; padding: 10px; border-radius: 6px; border: 1px solid #e2e8f0;">
            <small style="display: block; font-size: 10px; text-transform: uppercase; color: #64748b; font-weight: 600; margin-bottom: 2px;">Medical Condition</small>
            <strong style="color: #1e293b; font-size: 13px;">${esc(a.medical_condition || "Not specified")}</strong>
          </div>
          <div class="alert-detail" style="background: #f8fafc; padding: 10px; border-radius: 6px; border: 1px solid #e2e8f0;">
            <small style="display: block; font-size: 10px; text-transform: uppercase; color: #64748b; font-weight: 600; margin-bottom: 2px;">Allergies</small>
            <strong style="color: #1e293b; font-size: 13px;">${esc(a.allergies || "None recorded")}</strong>
          </div>
          <div class="alert-detail" style="background: #f8fafc; padding: 10px; border-radius: 6px; border: 1px solid #e2e8f0;">
            <small style="display: block; font-size: 10px; text-transform: uppercase; color: #64748b; font-weight: 600; margin-bottom: 2px;">Special Needs</small>
            <strong style="color: #1e293b; font-size: 13px;">${esc(a.special_needs || "None recorded")}</strong>
          </div>
        </div>

        <div class="alert-footer-row" style="display: flex; justify-content: space-between; align-items: center; border-top: 1px solid #e2e8f0; padding-top: 12px;">
          <span class="alert-time" style="font-size: 12px; color: #64748b;">Alert raised: ${fmt(a.created_at)}</span>
          <div class="alert-actions" style="display: flex; gap: 8px;">
            ${a.status === "active" ? `<button class="orange small" onclick="ack(${a.id})" style="background: #f97316; color: white; border: none; padding: 6px 14px; border-radius: 6px; font-weight: 600; cursor: pointer;">Acknowledge</button>` : ""}
            <button class="green small" onclick="resolveAlert(${a.id})" style="background: #16a34a; color: white; border: none; padding: 6px 14px; border-radius: 6px; font-weight: 600; cursor: pointer;">Resolve alert</button>
          </div>
        </div>
      </div>
    `).join("");

  } catch (e) {
    handleError(e);
  }
}

async function ack(id) {
  try {
    await api("/alerts/" + id + "/acknowledge", "POST");
    toast("Alert acknowledged");
    await loadAlerts();
    await loadBeds();
  } catch (error) {
    handleError(error);
  }
}

async function resolveAlert(id) {
  try {
    await api("/alerts/" + id + "/resolve", "POST", {});
    toast("Alert resolved");
    await loadAlerts();
    await loadBeds();
  } catch (error) {
    handleError(error);
  }
}

// ==========================================
// 5. LOAD WARDS & BEDS (EXACT COLOR STYLING)
// ==========================================
async function loadWards() {
  try {
    const wards = await api("/wards");
    const select = document.getElementById("ward-select");

    if (!wards.length) {
      currentWard = null;
      select.innerHTML = option("", "-- No wards available --");
      select.disabled = true;
      document.getElementById("beds").innerHTML = `<div class="empty-state">No wards available.</div>`;
      return;
    }

    select.disabled = false;
    const previousWard = currentWard;

    select.innerHTML = wards.map(w =>
      option(w.id, w.building_name + " - " + w.name)
    ).join("");

    currentWard = wards.some(w => String(w.id) === String(previousWard)) ? previousWard : wards[0].id;
    select.value = String(currentWard);

    select.onchange = () => {
      currentWard = select.value;
      loadBeds();
    };

    await loadBeds();
  } catch (e) {
    handleError(e);
  }
}

async function loadBeds() {
  if (!currentWard) return;

  try {
    const beds = await api("/wards/" + currentWard + "/beds");

    const occupied = beds.filter(b => b.status === "occupied").length;
    const available = beds.filter(b => b.status === "available").length;
    const patients = beds.filter(b => b.patient_name).length;

    document.getElementById("stat-occupied").textContent = occupied;
    document.getElementById("stat-available").textContent = available;
    document.getElementById("stat-patients").textContent = patients;

    const bedContainer = document.getElementById("beds");

    if (!beds.length) {
      bedContainer.innerHTML = `<div class="empty-state">No beds found in this ward.</div>`;
    } else {
      bedContainer.style.cssText = "display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: 16px; margin-top: 16px;";

      bedContainer.innerHTML = beds.map(b => {
        let label = b.status;
        let bgColor = "#f0fdf4";
        let borderColor = "#22c55e";
        let textColor = "#166534";
        let badgeColor = "#166534";

        if (b.alert_status === "active") {
          label = "Emergency";
          bgColor = "#fee2e2";
          borderColor = "#ef4444";
          textColor = "#991b1b";
          badgeColor = "#991b1b";
        } else if (b.alert_status === "acknowledged") {
          label = "Acknowledged";
          bgColor = "#ffedd5";
          borderColor = "#f97316";
          textColor = "#9a3412";
          badgeColor = "#9a3412";
        } else if (b.status === "occupied") {
          label = "Occupied";
          bgColor = "#eff6ff";
          borderColor = "#3b82f6";
          textColor = "#1e40af";
          badgeColor = "#1e40af";
        } else if (b.status === "available") {
          label = "Available";
          bgColor = "#f0fdf4";
          borderColor = "#22c55e";
          textColor = "#166534";
          badgeColor = "#166534";
        }

        return `
          <div style="background: ${bgColor} !important; border: 1px solid ${borderColor} !important; border-radius: 8px; padding: 16px; box-sizing: border-box; display: flex; flex-direction: column; justify-content: space-between; min-height: 140px; box-shadow: 0 1px 3px rgba(0,0,0,0.05);">
            <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px;">
              <span style="font-weight: 700; color: #1e293b; font-size: 14px;">Bed ${esc(b.bed_number)}</span>
              <span style="font-size: 12px; font-weight: 600; color: ${badgeColor};">${esc(label)}</span>
            </div>
            <div style="margin-bottom: 12px;">
              <span style="font-size: 10px; text-transform: uppercase; color: #64748b; font-weight: 600; display: block; margin-bottom: 2px;">PATIENT</span>
              <strong style="color: ${textColor}; font-size: 13px; font-weight: ${b.patient_name ? '600' : '400'};">${esc(b.patient_name || "No patient assigned")}</strong>
            </div>
            ${b.isolation_status ? `<span style="font-size: 11px; color: #dc2626; font-weight: 600; margin-bottom: 8px; display: block;">Isolation precautions</span>` : ""}
            ${b.admission_id ? `<button onclick="discharge(${b.admission_id})" style="background: #ffffff; color: #1e293b; border: 1px solid #cbd5e1; padding: 6px 12px; border-radius: 6px; font-weight: 600; font-size: 12px; cursor: pointer; width: 100%; box-shadow: 0 1px 2px rgba(0,0,0,0.05);">Discharge</button>` : ""}
          </div>
        `;
      }).join("");
    }

    const free = beds.filter(b => b.status === "available");
    const bedSelect = document.getElementById("admit-bed");

    bedSelect.innerHTML = free.length
      ? free.map(b => option(b.id, "Bed " + b.bed_number)).join("")
      : option("", "-- No available beds --");

  } catch (e) {
    handleError(e);
  }
}

async function discharge(admissionId) {
  if (!confirm("Discharge this patient?")) return;
  try {
    await api("/admissions/" + admissionId + "/discharge", "POST");
    toast("Discharged successfully");
    loadBeds();
  } catch (e) {
    handleError(e);
  }
}

document.getElementById("admit-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const d = formData(e.target);
  const body = {
    patient_id: +d.patient_id,
    bed_id: +d.bed_id,
    doctor_id: d.doctor_id ? +d.doctor_id : null,
    diagnosis: d.diagnosis
  };

  try {
    await api("/admissions", "POST", body);
    toast("Patient admitted successfully");
    loadBeds();
    e.target.reset();
  } catch (err) {
    handleError(err);
  }
});

async function loadLists() {
  try {
    const patients = await api("/patients");
    document.getElementById("admit-patient").innerHTML = patients.length
      ? patients.map(p => option(p.id, p.full_name + " (" + p.patient_no + ")")).join("")
      : option("", "-- No patients available --");

    const doctors = await api("/doctors");
    document.getElementById("admit-doctor").innerHTML =
      option("", "-- Select doctor --") +
      doctors.map(d => option(d.id, d.full_name)).join("");

    const low = await api("/inventory/low-stock");
    document.getElementById("low-stock").innerHTML = low.length
      ? `
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Medicine</th>
                <th>Remaining stock</th>
              </tr>
            </thead>
            <tbody>
              ${low.map(i => `
                <tr>
                  <td>${esc(i.name)}</td>
                  <td><span class="tag red">${esc(i.quantity)} left</span></td>
                </tr>
              `).join("")}
            </tbody>
          </table>
        </div>
      `
      : `<div class="empty-state">No low-stock medicines.</div>`;

    await loadPrescriptions();
  } catch (e) {
    handleError(e);
  }
}

async function loadPrescriptions() {
  try {
    const rx = await api("/prescriptions?status=issued");
    document.getElementById("rx-list").innerHTML = rx.length
      ? `
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Patient & Medication</th>
                <th>Action</th>
              </tr>
            </thead>
            <tbody>
              ${rx.map(r => `
                <tr>
                  <td>
                    <strong>${esc(r.patient_name)}</strong><br>
                    <span class="muted">${esc(r.medicine_name)} (${esc(r.dosage || "")})</span>
                  </td>
                  <td>
                    <button class="small green" onclick="dispense(${r.id})">Dispense</button>
                  </td>
                </tr>
              `).join("")}
            </tbody>
          </table>
        </div>
      `
      : `<div class="empty-state">No pending prescriptions.</div>`;
  } catch (e) {
    handleError(e);
  }
}

async function dispense(id) {
  try {
    await api("/prescriptions/" + id + "/dispense", "POST", { quantity: 1 });
    toast("Prescription dispensed");
    loadLists();
  } catch (e) {
    handleError(e);
  }
}

if (user) {
  const initialTab = window.location.hash.replace("#", "") || "alerts";
  switchTab(initialTab);
  loadAlerts();
  loadWards();
  loadLists();
  loadDevices();
  connectLive();

  // Fallback polling: every 10 s, or every 30 s while Supabase Realtime is live.
  const pollTick = () => {
    loadAlerts();
    loadBeds();
    loadDevices();
    setTimeout(pollTick, realtimeLive ? 30000 : 10000);
  };
  setTimeout(pollTick, 10000);

  // Ages ("12 s ago") and online/offline change with time even without new events.
  setInterval(renderDevices, 5000);
}