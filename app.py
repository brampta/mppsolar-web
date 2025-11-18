import json
import subprocess
import threading
import time
from flask import Flask, jsonify, request, render_template_string
from collections import deque
import os

# === CONFIG ===
DEVICE = "/dev/hidraw7"
PROTOCOL = "PI30"  # If this ever stops working, try "PI18"

app = Flask(__name__)

# --- In-memory debug log (for the web UI) ---
LOG_LINES = deque(maxlen=200)


def _probe_device(dev: str) -> bool:
  """Return True if dev looks like a working MPP Solar USB device (QPIGS OK)."""
  # Use a direct subprocess here to avoid recursion through run_mppsolar
  cmd = [
      "mpp-solar",
      "-p", dev,
      "-P", PROTOCOL,
      "-o", "json",
      "-c", "QPIGS",
  ]
  try:
    log(f"AutoDetect: probing {dev}")
    result = subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=10,
    )
  except Exception as e:
    log(f"AutoDetect: exception probing {dev}: {e}")
    return False

  if result.returncode != 0:
    msg = result.stderr.strip() or result.stdout.strip()
    log(f"AutoDetect: {dev} failed (code {result.returncode}): {msg}")
    return False

  out = result.stdout.strip()
  try:
    data = json.loads(out)
  except json.JSONDecodeError:
    log(f"AutoDetect: {dev} returned non-JSON: {out!r}")
    return False

  # Basic sanity check: we expect a dict with "data" and battery_voltage
  payload = data.get("data", data)
  if isinstance(payload, dict) and "battery_voltage" in payload:
    log(f"AutoDetect: {dev} looks good (battery_voltage={payload['battery_voltage']})")
    return True

  log(f"AutoDetect: {dev} JSON but missing battery_voltage: {payload!r}")
  return False


def auto_find_device() -> str | None:
  """
  Try to find a working /dev/hidrawX automatically.
  Returns the device path if found, else None.
  """
  global DEVICE

  candidates: list[str] = []

  # 1) User override via env var
  env_dev = os.environ.get("MPP_SOLAR_DEVICE")
  if env_dev:
    candidates.append(env_dev)

  # 2) Current configured DEVICE
  if DEVICE:
    candidates.append(DEVICE)

  # 3) Scan hidraw0-15
  for i in range(0, 16):
    candidates.append(f"/dev/hidraw{i}")

  # Deduplicate while preserving order
  seen = set()
  uniq = []
  for dev in candidates:
    if dev not in seen:
      seen.add(dev)
      uniq.append(dev)

  for dev in uniq:
    if not os.path.exists(dev):
      continue
    # Optional: require read+write permission
    if not os.access(dev, os.R_OK | os.W_OK):
      log(f"AutoDetect: skipping {dev}, no RW access")
      continue
    if _probe_device(dev):
      DEVICE = dev
      log(f"AutoDetect: using device {dev}")
      return dev

  log("AutoDetect: no working device found")
  return None



def log(msg: str):
  """Append a timestamped line to our in-memory log and stdout."""
  ts = time.strftime("%Y-%m-%d %H:%M:%S")
  line = f"{ts} {msg}"
  print(line, flush=True)
  LOG_LINES.append(line)

# --- Auto AC control config/state ---
AUTO_AC_CONFIG = {
    "enabled": False,
    "v_ac_on": 50.0,           # At or below this → force Utility first
    "v_sbu_on": 51.0,          # At or above this → go back to SBU priority
    "poll_seconds": 10,        # How often to poll status (seconds)
    "min_change_interval": 60, # Minimum seconds between mode changes
}

AUTO_AC_STATE = {
    "current_mode_label": None,
    "last_change_ts": None,
    "last_change_from": None,
    "last_change_to": None,
    "last_error": None,
}

LAST_STATUS_JSON = None
LAST_SETTINGS_JSON = None
LAST_STATUS_TS = None
LAST_SETTINGS_TS = None

DASHBOARD_HTML = """
<!doctype html>
<html>
<head>
  <meta charset="utf-8">
  <title>MPP Solar Dashboard</title>
  <style>
    body { font-family: sans-serif; background: #111; color: #eee; margin: 0; padding: 1.5rem; }
    h1 { margin-bottom: 0; }
    h2 { margin-top: 2rem; }
    .grid { display: grid; grid-template-columns: repeat(auto-fit,minmax(240px,1fr)); gap: 1rem; margin-top: 1rem; }
    .card { background: #222; padding: 1rem; border-radius: 8px; box-shadow: 0 0 8px #000; }
    .label { color: #aaa; font-size: 0.8rem; text-transform: uppercase; }
    .value { font-size: 1.4rem; margin-top: 0.25rem; }
    .unit  { color: #888; font-size: 0.8rem; margin-left: 0.25rem; }
    #status { margin-top: 0.5rem; font-size: 0.8rem; color: #888; }
    input, select, button, textarea {
      background: #111;
      border: 1px solid #444;
      color: #eee;
      border-radius: 4px;
      padding: 0.25rem 0.4rem;
      margin-top: 0.2rem;
      font-size: 0.9rem;
    }
    button { cursor: pointer; }
    button:hover { background: #333; }
    .row { margin-top: 1.5rem; }
    pre.logger {
      background: #111;
      border-radius: 4px;
      padding: 0.5rem;
      max-height: 300px;
      overflow: auto;
      font-size: 0.8rem;
    }
  </style>
</head>
<body>
  <h1>MPP Solar LV6048 Dashboard</h1>
  <div id="status">Connecting…</div>

  <div class="row">
    <h2>Live Status</h2>
    <div class="grid">
      <div class="card">
        <div class="label">Battery Voltage</div>
        <div class="value"><span id="bat_v">–</span><span class="unit">V</span></div>
        <div class="label">Battery Charge Current</div>
        <div class="value"><span id="bat_i">–</span><span class="unit">A</span></div>
        <div class="label">Battery SoC</div>
        <div class="value"><span id="bat_soc">–</span><span class="unit">%</span></div>
      </div>

      <div class="card">
        <div class="label">PV Input</div>
        <div class="value"><span id="pv_v">–</span><span class="unit">V</span></div>
        <div class="label">PV Power</div>
        <div class="value"><span id="pv_p">–</span><span class="unit">W</span></div>
        <div class="label">PV Charge Current</div>
        <div class="value"><span id="pv_i">–</span><span class="unit">A</span></div>
      </div>

      <div class="card">
        <div class="label">AC Input</div>
        <div class="value"><span id="ac_in_v">–</span><span class="unit">V</span></div>
        <div class="label">AC Output</div>
        <div class="value"><span id="ac_out_v">–</span><span class="unit">V</span></div>
        <div class="label">Load</div>
        <div class="value"><span id="load_pct">–</span><span class="unit">%</span></div>
      </div>

      <div class="card">
        <div class="label">Temperatures</div>
        <div class="value">
          Heatsink: <span id="temp_inv">–</span><span class="unit">°C</span><br>
          SCC PWM: <span id="temp_scc">–</span><span class="unit">°C</span><br>
          Battery: <span id="temp_bat">–</span><span class="unit">°C</span>
        </div>
        <div class="label" style="margin-top:0.5rem;">Charging State</div>
        <div class="value" style="font-size:0.9rem;">
          SCC charging: <span id="scc_on">–</span><br>
          Inverter state: <span id="inv_state">–</span>
        </div>
      </div>
    </div>
  </div>

  <div class="row">
    <h2>Settings</h2>
    <p style="font-size:0.9rem;color:#aaa;">
      These map directly to the inverter’s internal settings (same as front-panel menu).
      <br><strong>Warning:</strong> Every save writes to EEPROM. Change only what you understand.
    </p>
    <div class="grid">
      <div class="card">
        <div class="label">Charge Voltages (48V bank)</div>
        <div class="label">Bulk / CV Voltage</div>
        <input type="number" step="0.1" id="set_bulk_v" placeholder="e.g. 52.4">
        <div class="label" style="margin-top:0.5rem;">Float Voltage</div>
        <input type="number" step="0.1" id="set_float_v" placeholder="e.g. 51.0">
        <div class="label" style="margin-top:0.5rem;">Recharge Voltage</div>
        <input type="number" step="0.1" id="set_recharge_v" placeholder="e.g. 50.0">
        <div class="label" style="margin-top:0.5rem;">Re-discharge Voltage</div>
        <input type="number" step="0.1" id="set_redischarge_v" placeholder="e.g. 52.0">
        <div class="label" style="margin-top:0.5rem;">Under-voltage Cutoff</div>
        <input type="number" step="0.1" id="set_undervolt_v" placeholder="e.g. 47.0">
      </div>

      <div class="card">
        <div class="label">Source Priorities</div>
        <div class="label">Output Source Priority</div>
        <select id="set_output_src">
          <option value="">(leave unchanged)</option>
          <option value="Utility first">Utility first</option>
          <option value="Solar first">Solar first</option>
          <option value="SBU priority">SBU priority</option>
        </select>

        <div class="label" style="margin-top:0.5rem;">Charger Source Priority</div>
        <select id="set_chg_src">
          <option value="">(leave unchanged)</option>
          <option value="Utility first">Utility first</option>
          <option value="Solar first">Solar first</option>
          <option value="Solar and Utility">Solar and Utility</option>
          <option value="Only solar charging">Only solar charging</option>
        </select>

        <div style="margin-top:0.75rem;">
          <small>
            Output source priority controls who feeds the load (Utility / Solar+Battery).<br>
            Charger source priority controls who charges the battery (Utility / Solar / both).
          </small>
        </div>
      </div>

      <div class="card">
        <div class="label">Auto AC Control (SBU ↔ Utility)</div>
        <p style="font-size:0.8rem;color:#aaa;">
          Automatically switch between <strong>SBU priority</strong> and
          <strong>Utility first</strong> based on battery voltage, similar to WatchPower.
        </p>

        <div style="margin-top:0.5rem;">
          <label>
            <input type="checkbox" id="auto_ac_enabled">
            Enable auto AC control
          </label>
        </div>

        <div class="label" style="margin-top:0.5rem;">AC kicks in at ≤</div>
        <input type="number" step="0.1" id="auto_ac_v_ac_on" placeholder="e.g. 50.0">
        <small>At or below this voltage, switch to <strong>Utility first</strong>.</small>

        <div class="label" style="margin-top:0.5rem;">Back to SBU at ≥</div>
        <input type="number" step="0.1" id="auto_ac_v_sbu_on" placeholder="e.g. 51.0">
        <small>At or above this voltage, switch back to <strong>SBU priority</strong>.</small>

        <div class="label" style="margin-top:0.5rem;">Min time between changes (s)</div>
        <input type="number" step="1" id="auto_ac_min_interval" placeholder="e.g. 60">

        <div class="label" style="margin-top:0.5rem;">Status</div>
        <div class="value" style="font-size:0.9rem;">
          Mode: <span id="auto_ac_mode">–</span><br>
          Last change: <span id="auto_ac_last_change">–</span><br>
          <span id="auto_ac_error" style="color:#f88;"></span>
        </div>
      </div>
    </div>
    <div style="margin-top:0.75rem;">
      <button id="btn-save-settings">Save Settings</button>
      <button id="btn-save-auto-ac">Save Auto AC</button>
      <span id="settings-status" style="margin-left:0.5rem;font-size:0.85rem;color:#aaa;"></span>
    </div>
  </div>

  <div class="row">
    <h2>Send Raw Command</h2>
    <p style="font-size:0.9rem;color:#aaa;">
      Examples: <code>QPIGS</code> (instant status), <code>QPIRI</code> (settings),
      <code>QPIWS</code> (warnings). For advanced tweaks you can send any supported command.
    </p>
    <input type="text" id="cmd" placeholder="Enter mppsolar command, e.g. QPIGS" style="width: 100%; max-width: 480px;">
    <button id="btn-send-cmd">Send</button>
    <div id="cmd-status" style="font-size: 0.8rem; color: #888; margin-top: 0.25rem;"></div>
    <pre id="cmd-output"></pre>
  </div>

  <div class="row">
    <h2>Debug Log</h2>
    <p style="font-size:0.8rem;color:#aaa;">
      This shows recent internal events: mpp-solar commands, auto AC decisions, and HTTP requests.
    </p>
    <pre id="debug-log" class="logger"></pre>
  </div>

  <div class="row">
    <h2>Last Status JSON (from pollStatus / QPIGS)</h2>
    <div id="last-status-ts" style="color:#aaa;font-size:0.8rem;margin-bottom:0.5rem;"></div>
    <pre id="last-status-json"></pre>
  </div>

  <div class="row">
    <h2>Last Settings JSON (from loadSettings / QPIRI)</h2>
    <div id="last-settings-ts" style="color:#aaa;font-size:0.8rem;margin-bottom:0.5rem;"></div>
    <pre id="last-settings-json"></pre>
  </div>

<script>

let polling = true;

function updateDashboard(data) {
  const m = data || {};
  const g = (k, def='–') => {
    if (!(k in m)) return def;
    const v = m[k];
    if (v && typeof v === 'object' && 'value' in v) return v.value;
    return v;
  };

  document.getElementById('bat_v').textContent   = g('battery_voltage');
  document.getElementById('bat_i').textContent   = g('battery_charging_current');
  document.getElementById('bat_soc').textContent = g('battery_capacity');

  document.getElementById('pv_v').textContent = g('pv_input_voltage');
  document.getElementById('pv_i').textContent = g('pv_input_current_for_battery');
  document.getElementById('pv_p').textContent = g('pv_input_power');

  document.getElementById('ac_in_v').textContent = g('ac_input_voltage');
  document.getElementById('ac_out_v').textContent = g('ac_output_voltage');
  document.getElementById('load_pct').textContent = g('ac_output_load');

  document.getElementById('temp_inv').textContent = g('inverter_heat_sink_temperature');
  document.getElementById('temp_scc').textContent = g('scc_pwm_temperature');
  document.getElementById('temp_bat').textContent = g('battery_temperature');

  const scc_on = g('is_scc_charging_on');
  document.getElementById('scc_on').textContent = (scc_on === 1 || scc_on === '1') ? 'Yes' : 'No';

  const is_on = g('is_switched_on');
  const is_load = g('is_load_on');
  document.getElementById('inv_state').textContent =
    (is_on === 1 || is_on === '1')
      ? ((is_load === 1 || is_load === '1') ? 'Inverting w/ load' : 'Inverter ON, no load')
      : 'Inverter OFF';
}

async function pollStatus() {
  if (!polling) return;
  try {
    const res = await fetch('/api/status');
    if (!res.ok) throw new Error('HTTP ' + res.status);
    const json = await res.json();
    updateDashboard(json.data || {});
    document.getElementById('status').textContent = 'Last update: ' + new Date().toLocaleTimeString();
  } catch (e) {
    document.getElementById('status').textContent = 'Error: ' + e;
  } finally {
    setTimeout(pollStatus, 3000);
  }
}

function numOrNull(id) {
  const el = document.getElementById(id);
  if (!el) return null;
  const v = el.value.trim();
  if (v === '') return null;
  const n = Number(v);
  return isNaN(n) ? null : n;
}

async function loadSettings() {
  try {
    const res = await fetch('/api/settings');
    if (!res.ok) throw new Error('HTTP ' + res.status);
    const json = await res.json();
    const s = json.data || {};

    // Helper that unwraps {value: X} if needed
    const gv = (k) => {
      if (!(k in s)) return null;
      const v = s[k];
      if (v && typeof v === 'object' && 'value' in v) return v.value;
      return v;
    };

    const bulk = gv('battery_bulk_charge_voltage');
    const flt  = gv('battery_float_charge_voltage');
    const rch  = gv('battery_recharge_voltage');
    const rdis = gv('battery_redischarge_voltage');
    const uv   = gv('battery_under_voltage');

    if (bulk != null) document.getElementById('set_bulk_v').value = bulk;
    if (flt  != null) document.getElementById('set_float_v').value = flt;
    if (rch  != null) document.getElementById('set_recharge_v').value = rch;
    if (rdis != null) document.getElementById('set_redischarge_v').value = rdis;
    if (uv   != null) document.getElementById('set_undervolt_v').value = uv;

    const osp = gv('output_source_priority');
    const csp = gv('charger_source_priority');

    // Normalize output_source_priority to one of our option values
    if (osp) {
      const sel = document.getElementById('set_output_src');
      let normalized = osp;

      if (typeof osp === 'string') {
        const low = osp.toLowerCase();
        if (low.includes('utility'))      normalized = 'Utility first';
        else if (low.includes('solar'))   normalized = 'Solar first';
        else if (low.includes('sbu'))     normalized = 'SBU priority';
      }

      sel.value = normalized;
    }

    // Charger source priority is usually exact, but normalize a bit anyway
    if (csp) {
      const sel = document.getElementById('set_chg_src');
      let normalized = csp;

      if (typeof csp === 'string') {
        const low = csp.toLowerCase();
        if (low.includes('utility'))                normalized = 'Utility first';
        else if (low.includes('solar and utility')) normalized = 'Solar and Utility';
        else if (low.includes('solar first') || low === 'solar') normalized = 'Solar first';
        else if (low.includes('only solar'))        normalized = 'Only solar charging';
      }

      sel.value = normalized;
    }

    document.getElementById('settings-status').textContent = 'Settings loaded from inverter';
  } catch (e) {
    document.getElementById('settings-status').textContent = 'Error loading settings: ' + e;
  }
}

async function saveSettings() {
  const payload = {
    battery_bulk_charge_voltage:   numOrNull('set_bulk_v'),
    battery_float_charge_voltage:  numOrNull('set_float_v'),
    battery_recharge_voltage:      numOrNull('set_recharge_v'),
    battery_redischarge_voltage:   numOrNull('set_redischarge_v'),
    battery_under_voltage:         numOrNull('set_undervolt_v'),
    output_source_priority:        document.getElementById('set_output_src').value || null,
    charger_source_priority:       document.getElementById('set_chg_src').value || null,
  };

  document.getElementById('settings-status').textContent = 'Saving…';

  try {
    const res = await fetch('/api/settings', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(payload),
    });
    const json = await res.json();
    if (!res.ok || !json.ok) {
      document.getElementById('settings-status').textContent =
        'Error: ' + (json.error || 'Unknown error');
      return;
    }
    document.getElementById('settings-status').textContent = 'Saved OK';
    // Refresh settings from inverter to display any rounding/actual values
    setTimeout(loadSettings, 1000);
  } catch (e) {
    document.getElementById('settings-status').textContent = 'Error: ' + e;
  }
}

async function sendCommand() {
  const cmd = document.getElementById('cmd').value.trim();
  if (!cmd) return;
  document.getElementById('cmd-status').textContent = 'Sending…';
  document.getElementById('cmd-output').textContent = '';
  try {
    const res = await fetch('/api/command', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({command: cmd}),
    });
    const json = await res.json();
    if (!res.ok || !json.ok) {
      document.getElementById('cmd-status').textContent = 'Error';
      document.getElementById('cmd-output').textContent = json.error || 'Unknown error';
      return;
    }
    document.getElementById('cmd-status').textContent = 'OK';
    document.getElementById('cmd-output').textContent = JSON.stringify(json, null, 2);
  } catch (e) {
    document.getElementById('cmd-status').textContent = 'Error';
    document.getElementById('cmd-output').textContent = String(e);
  }
}

document.getElementById('btn-send-cmd').addEventListener('click', sendCommand);

async function loadAutoAC() {
  try {
    const res = await fetch('/api/auto_ac');
    if (!res.ok) throw new Error('HTTP ' + res.status);
    const json = await res.json();
    if (!json.ok) throw new Error(json.error || 'Bad response');

    const cfg = json.config || {};
    const st  = json.state || {};

    document.getElementById('auto_ac_enabled').checked = !!cfg.enabled;

    if (cfg.v_ac_on != null) {
      document.getElementById('auto_ac_v_ac_on').value = cfg.v_ac_on;
    }
    if (cfg.v_sbu_on != null) {
      document.getElementById('auto_ac_v_sbu_on').value = cfg.v_sbu_on;
    }
    if (cfg.min_change_interval != null) {
      document.getElementById('auto_ac_min_interval').value = cfg.min_change_interval;
    }

    document.getElementById('auto_ac_mode').textContent =
      st.current_mode_label || '(unknown)';

    if (st.last_change_ts) {
      const d = new Date(st.last_change_ts * 1000);
      document.getElementById('auto_ac_last_change').textContent = d.toLocaleString();
    } else {
      document.getElementById('auto_ac_last_change').textContent = 'n/a';
    }

    document.getElementById('auto_ac_error').textContent = st.last_error || '';
  } catch (e) {
    const el = document.getElementById('auto_ac_error');
    if (el) el.textContent = 'Error: ' + e;
  }
}

async function saveAutoAC() {
  const payload = {
    enabled: document.getElementById('auto_ac_enabled').checked,
    v_ac_on: numOrNull('auto_ac_v_ac_on'),
    v_sbu_on: numOrNull('auto_ac_v_sbu_on'),
    min_change_interval: numOrNull('auto_ac_min_interval'),
  };

  document.getElementById('settings-status').textContent = 'Saving auto AC…';

  try {
    const res = await fetch('/api/auto_ac', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(payload),
    });
    const json = await res.json();
    if (!res.ok || !json.ok) {
      document.getElementById('settings-status').textContent =
        'Error saving auto AC: ' + (json.error || 'Unknown error');
      return;
    }
    document.getElementById('settings-status').textContent = 'Auto AC saved';
    setTimeout(loadAutoAC, 1000);
  } catch (e) {
    document.getElementById('settings-status').textContent = 'Error saving auto AC: ' + e;
  }
}

async function pollLogs() {
  try {
    const res = await fetch('/api/logs');
    if (!res.ok) throw new Error('HTTP ' + res.status);
    const json = await res.json();
    if (!json.ok) throw new Error(json.error || 'Bad response');
    const lines = json.lines || [];
    const el = document.getElementById('debug-log');
    if (el) {
      el.textContent = lines.join('\\n');
      // Scroll to bottom so you see newest entries
      el.scrollTop = el.scrollHeight;
    }
  } catch (e) {
    // Optional: show a small error somewhere, or silently ignore
  } finally {
    setTimeout(pollLogs, 3000);
  }
}

async function pollLastJson() {
  try {
    const res = await fetch('/api/last_json');
    if (!res.ok) throw new Error('HTTP ' + res.status);
    const json = await res.json();
    if (!json.ok) throw new Error(json.error || 'Bad response');

    const el1 = document.getElementById('last-status-json');
    const el2 = document.getElementById('last-settings-json');

    if (el1) el1.textContent =
      JSON.stringify(json.last_status, null, 2);

    if (el2) el2.textContent =
      JSON.stringify(json.last_settings, null, 2);

    // timestamps
    const ts1 = document.getElementById('last-status-ts');
    const ts2 = document.getElementById('last-settings-ts');

    if (ts1) {
      ts1.textContent =
        json.last_status_ts
          ? "Timestamp: " + new Date(json.last_status_ts * 1000).toLocaleString()
          : "Timestamp: n/a";
    }

    if (ts2) {
      ts2.textContent =
        json.last_settings_ts
          ? "Timestamp: " + new Date(json.last_settings_ts * 1000).toLocaleString()
          : "Timestamp: n/a";
    }

  } catch (e) {
    // You can optionally display an error here
  } finally {
    setTimeout(pollLastJson, 3000);
  }
}



document.getElementById('btn-save-settings').addEventListener('click', saveSettings);
document.getElementById('btn-save-auto-ac').addEventListener('click', saveAutoAC);

pollStatus();
loadSettings();
loadAutoAC();
pollLogs();
pollLastJson();
</script>


</body>
</html>
"""

def run_mppsolar(extra_args):
  """
  Run mpp-solar with the given argument list and return (success, parsed_json-or-text).
  Automatically tries to rediscover the USB device if it disappears.
  """
  global DEVICE

  def _run_once(dev: str):
    base_cmd = [
        "mpp-solar",
        "-p", dev,
        "-P", PROTOCOL,
        "-o", "json",
    ]
    cmd = base_cmd + extra_args
    try:
      log(f"Running mpp-solar on {dev} {extra_args!r}")
      result = subprocess.run(
          cmd,
          stdout=subprocess.PIPE,
          stderr=subprocess.PIPE,
          text=True,
          timeout=20,
      )
    except Exception as e:
      log(f"mpp-solar exception on {dev}: {e}")
      return False, f"Error running mpp-solar: {e}"

    if result.returncode != 0:
      msg = result.stderr.strip() or result.stdout.strip()
      log(f"mpp-solar error on {dev} (code {result.returncode}): {msg}")
      return False, f"mpp-solar error (code {result.returncode}): {msg}"

    out = result.stdout.strip()
    try:
      data = json.loads(out)
      return True, data
    except json.JSONDecodeError:
      log(f"Failed to parse JSON from mpp-solar on {dev}: {out!r}")
      return False, f"Failed to parse JSON: {out}"

  # 1) If current DEVICE doesn't exist, try to auto-find
  if not DEVICE or not os.path.exists(DEVICE):
    log(f"Device {DEVICE!r} missing, starting auto-detection")
    found = auto_find_device()
    if not found:
      return False, "No working inverter device found"
    DEVICE = found

  # 2) Try once with current DEVICE
  ok, data = _run_once(DEVICE)
  if ok:
    return True, data

  # 3) If failure suggests missing device, try auto-discover again & retry once
  err_msg = str(data)
  if ("Device not found" in err_msg or
      "No such file or directory" in err_msg or
      "Input/output error" in err_msg):
    log(f"Detected device-related error: {err_msg} — running auto-detection")
    found = auto_find_device()
    if not found:
      return False, data
    DEVICE = found
    # Retry with new device
    return _run_once(DEVICE)

  # For other errors, just return as is
  return False, data


def get_status_data():
  """
  Convenience wrapper around mpp-solar --getstatus that returns (ok, data_dict_or_other).
  """
  ok, data = run_mppsolar(["--getstatus"])
  if not ok:
    return False, data
  if isinstance(data, dict) and "data" in data:
    return True, data["data"]
  return True, data


def set_output_source_priority_label(label):
  """
  Set output_source_priority using the same POPxx codes as /api/settings.
  label: "Utility first", "Solar first", or "SBU priority".
  Returns (ok, response).
  """
  osp_map = {
    "Utility first": "00",
    "Solar first": "01",
    "SBU priority": "02",
  }
  code = osp_map.get(label)
  if code is None:
    return False, f"Unknown output_source_priority label: {label}"
  return run_mppsolar(["-c", "POP" + code])


def auto_ac_loop():
  """
  Background loop that enforces:
    - If battery_voltage <= v_ac_on  → Utility first
    - If battery_voltage >= v_sbu_on → SBU priority
  with hysteresis and minimum time between changes.
  """
  global AUTO_AC_CONFIG, AUTO_AC_STATE

  while True:
    cfg = AUTO_AC_CONFIG.copy()
    if not cfg["enabled"]:
      time.sleep(5)
      continue

    ok, status = get_status_data()
    if not ok:
      AUTO_AC_STATE["last_error"] = f"Status error: {status}"
      time.sleep(cfg["poll_seconds"])
      continue

    # Make sure we got a dict
    if not isinstance(status, dict):
      AUTO_AC_STATE["last_error"] = f"Status not in expected format: {status!r}"
      time.sleep(cfg["poll_seconds"])
      continue

    vbat = status.get("battery_voltage")
    ac_in_v = status.get("ac_input_voltage", 0)

    if vbat is None:
      AUTO_AC_STATE["last_error"] = "battery_voltage missing in status"
      time.sleep(cfg["poll_seconds"])
      continue
    else:
      # Clear "battery_voltage missing" error on a good read
      last_err = AUTO_AC_STATE.get("last_error") or ""
      if isinstance(last_err, str) and "battery_voltage missing in status" in last_err:
        AUTO_AC_STATE["last_error"] = None

    current_label = AUTO_AC_STATE["current_mode_label"] or "SBU priority"
    desired_label = current_label

    if vbat <= cfg["v_ac_on"]:
      desired_label = "Utility first"
    elif vbat >= cfg["v_sbu_on"]:
      desired_label = "SBU priority"
    # else: remain in current mode

    try:
      ac_in_v_f = float(ac_in_v or 0)
    except (TypeError, ValueError):
      ac_in_v_f = 0.0

    if desired_label == "Utility first" and ac_in_v_f < 90.0:
      AUTO_AC_STATE["last_error"] = (
        f"Wanted Utility first but AC input low/absent ({ac_in_v_f} V); staying in {current_label}"
      )
      desired_label = current_label

    now = time.time()
    last_change = AUTO_AC_STATE["last_change_ts"] or 0
    since_change = now - last_change

    if desired_label != current_label:
      if since_change < cfg["min_change_interval"]:
        AUTO_AC_STATE["last_error"] = (
          f"Not switching yet (last change {int(since_change)}s ago)"
        )
      else:
        log(f"AutoAC: requesting mode change {current_label} → {desired_label} "
            f"(Vbat={vbat}, AC_in={ac_in_v})")
        ok, resp = set_output_source_priority_label(desired_label)
        if ok:
          AUTO_AC_STATE["last_error"] = None
          AUTO_AC_STATE["last_change_ts"] = now
          AUTO_AC_STATE["last_change_from"] = current_label
          AUTO_AC_STATE["last_change_to"] = desired_label
          current_label = desired_label
          log(f"AutoAC: mode now {current_label}")
        else:
          AUTO_AC_STATE["last_error"] = f"Mode change failed: {resp}"
          log(f"AutoAC: mode change failed: {resp}")
    else:
      # Clear transient "Not switching yet" errors safely
      last_err = AUTO_AC_STATE.get("last_error") or ""
      if isinstance(last_err, str) and last_err.startswith("Not switching yet"):
        AUTO_AC_STATE["last_error"] = None

    # Always publish the current mode label so the UI can see *something*
    AUTO_AC_STATE["current_mode_label"] = current_label

    time.sleep(cfg["poll_seconds"])



@app.route("/")
def index():
  return render_template_string(DASHBOARD_HTML)

@app.route("/api/auto_ac", methods=["GET", "POST"])
def api_auto_ac():
  """
  Get or update Auto AC control configuration/state.
  """
  global AUTO_AC_CONFIG, AUTO_AC_STATE

  if request.method == "GET":
    return jsonify({
      "ok": True,
      "config": AUTO_AC_CONFIG,
      "state": {
        "current_mode_label": AUTO_AC_STATE["current_mode_label"],
        "last_change_ts": AUTO_AC_STATE["last_change_ts"],
        "last_change_from": AUTO_AC_STATE["last_change_from"],
        "last_change_to": AUTO_AC_STATE["last_change_to"],
        "last_error": AUTO_AC_STATE["last_error"],
      },
    })

  body = request.get_json(force=True, silent=True) or {}

  enabled = body.get("enabled", None)
  if isinstance(enabled, bool):
    AUTO_AC_CONFIG["enabled"] = enabled

  def upd_float(key):
    if key in body and body[key] is not None:
      try:
        AUTO_AC_CONFIG[key] = float(body[key])
      except (TypeError, ValueError):
        pass

  upd_float("v_ac_on")
  upd_float("v_sbu_on")
  upd_float("poll_seconds")
  upd_float("min_change_interval")

  return jsonify({"ok": True, "config": AUTO_AC_CONFIG})


@app.route("/api/status")
def api_status():
    global LAST_STATUS_JSON, LAST_STATUS_TS
    ok, data = run_mppsolar(["--getstatus"])
    if not ok:
        return jsonify({
            "ok": False,
            "error": data,
        }), 500

    formatted = data.get("data", data)
    LAST_STATUS_JSON = formatted  # <-- store for UI
    LAST_STATUS_TS = time.time()
    return jsonify({"ok": True, "data": formatted})


@app.route("/api/command", methods=["POST"])
def api_command():
  body = request.get_json(force=True, silent=True) or {}
  cmd = body.get("command", "").strip()
  if not cmd:
    return jsonify({"ok": False, "error": "Missing 'command'"}), 400
  log(f"Raw command from UI: {cmd}")
  ok, data = run_mppsolar(["-c", cmd])
  if not ok:
    return jsonify({"ok": False, "error": data}), 500
  return jsonify({"ok": True, "response": data})

@app.route("/api/settings", methods=["GET", "POST"])
def api_settings():
  if request.method == "GET":
    global LAST_SETTINGS_JSON, LAST_SETTINGS_TS
    ok, data = run_mppsolar(["--getsettings"])
    if not ok:
        return jsonify({"ok": False, "error": data}), 500

    formatted = data.get("data", data)
    LAST_SETTINGS_JSON = formatted  # <-- store for UI
    LAST_SETTINGS_TS = time.time()
    return jsonify({"ok": True, "data": formatted})

  # POST: apply changes
  body = request.get_json(force=True, silent=True) or {}
  commands = []

  # Helper to format a voltage as a 3-digit string (e.g. 52.4 -> "524")
  def fmt_v(key):
    v = body.get(key)
    if v is None:
      return None
    try:
      fv = float(v)
    except (TypeError, ValueError):
      return None
    return f"{int(round(fv * 10)):03d}"

  bulk_v = fmt_v("battery_bulk_charge_voltage")
  if bulk_v:
    commands.append(("PCVV" + bulk_v, "battery_bulk_charge_voltage"))

  float_v = fmt_v("battery_float_charge_voltage")
  if float_v:
    commands.append(("PBFT" + float_v, "battery_float_charge_voltage"))

  recharge_v = fmt_v("battery_recharge_voltage")
  if recharge_v:
    commands.append(("PBCV" + recharge_v, "battery_recharge_voltage"))

  redis_v = fmt_v("battery_redischarge_voltage")
  if redis_v:
    commands.append(("PBDV" + redis_v, "battery_redischarge_voltage"))

  underv_v = fmt_v("battery_under_voltage")
  if underv_v:
    commands.append(("PSDV" + underv_v, "battery_under_voltage"))

  # Output source priority
  osp = body.get("output_source_priority")
  if osp:
    osp_map = {
      "Utility first": "00",
      "Solar first": "01",
      "SBU priority": "02",
    }
    code = osp_map.get(osp)
    if code is None:
      return jsonify({"ok": False, "error": f"Unknown output_source_priority '{osp}'"}), 400
    commands.append(("POP" + code, "output_source_priority"))

  # Charger source priority
  csp = body.get("charger_source_priority")
  if csp:
    csp_map = {
      "Utility first": "00",
      "Solar first": "01",
      "Solar and Utility": "02",
      "Only solar charging": "03",
    }
    code = csp_map.get(csp)
    if code is None:
      return jsonify({"ok": False, "error": f"Unknown charger_source_priority '{csp}'"}), 400
    commands.append(("PCP" + code, "charger_source_priority"))

  # Now run all commands
  results = []
  for cmd, label in commands:
    ok, data = run_mppsolar(["-c", cmd])
    results.append({
      "command": cmd,
      "setting": label,
      "ok": ok,
      "response": data,
    })
    if not ok:
      return jsonify({"ok": False, "error": f"Failed on {label}", "results": results}), 500

  return jsonify({"ok": True, "results": results})
@app.after_request
def after_request(response):
  try:
    log(f"HTTP {request.remote_addr} {request.method} {request.path} {response.status_code}")
  except Exception:
    pass
  return response
@app.route("/api/logs")
def api_logs():
  return jsonify({"ok": True, "lines": list(LOG_LINES)})
@app.route("/api/last_json")
def api_last_json():
    return jsonify({
        "ok": True,
        "last_status": LAST_STATUS_JSON,
        "last_status_ts": LAST_STATUS_TS,
        "last_settings": LAST_SETTINGS_JSON,
        "last_settings_ts": LAST_SETTINGS_TS,
    })


if __name__ == "__main__":
  # Start auto AC controller in a background thread
  t = threading.Thread(target=auto_ac_loop, daemon=True)
  t.start()

  # Bind to localhost only for safety; disable reloader so our thread isn't lost
  app.run(host="127.0.0.1", port=5000, debug=False, use_reloader=False)

