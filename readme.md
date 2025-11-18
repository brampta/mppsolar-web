# MPP Solar LV6048 Web Dashboard

A lightweight, self-contained **Python + Flask** web dashboard for monitoring and controlling  
**MPP Solar / Voltronic / MPP Hybrid inverters** (PI30 protocol), including the **LV6048** and related models.

The dashboard runs locally on Linux and communicates with the inverter over **USB HID**  
(`/dev/hidrawX`) using `mpp-solar`. No cloud. No daemons. No dependencies beyond Python.

---

## ✨ Features

### 🔌 Real-time inverter monitoring
- Battery voltage, charge/discharge current  
- AC input voltage & frequency  
- PV voltage, current & power  
- SCC (solar charge controller) status  
- Load %, output voltage  
- Temperatures  
- Inverter running state  
- Live update timestamps

### 🛠 Full settings view & safe editor
Reflects the same configuration items as the front panel:
- Bulk / Absorb voltage  
- Float voltage  
- Recharge / Re-discharge thresholds  
- Under-voltage cutoff  
- Output source priority (Utility / Solar First / SBU)  
- Charger source priority (Utility / Solar / Both)

EEPROM writes are done through trusted mpp-solar commands.

### ⚡ Auto AC Control (SBU ↔ Utility First)
A smarter, flexible alternative to WatchPower.

- Set **AC kicks in at:** voltage (e.g. 50.0 V)  
- Set **Return to SBU at:** voltage (e.g. 51.0 V)  
- Define a **minimum time between mode changes**  
- Automatically switches inverter output priority based on real-time battery voltage  
- Built-in hysteresis prevents flapping  
- Fully logged and visible in the UI  

Ideal for LiFePO₄ systems like **Pylontech US3000C**.

### 🔍 Debugging & visibility
- Full **debug log** right in the web UI  
- Shows:
  - Executed mpp-solar commands  
  - Auto AC decisions  
  - HTTP requests  
  - Device auto-detection events  
- **Last Status JSON** (QPIGS)  
- **Last Settings JSON** (QPI??/QFLAG/QPIRI depending on inverter)  
- Each with **timestamps**

### 🔌 Automatic USB Device Detection
The inverter may appear as `/dev/hidraw6`, then `/dev/hidraw7`, `/dev/hidraw8`, etc.

This tool:
- Detects when the device disappears  
- Scans `/dev/hidraw0`–`/dev/hidraw15`  
- Sends probing QPIGS commands  
- Automatically chooses the correct device  
- Continues running without user intervention  

No more editing `DEVICE = "/dev/hidrawX"`.

### 🧰 Raw Command Console
Send any direct inverter command from the browser:
- `QPIGS`
- `QPIRI`
- `QPIWS`
- `POP00`, `POP02`, `PCP00`, etc.

All responses displayed instantly.

---

## 🖼 Screenshot (Coming Soon)

_(Insert dashboard screenshot here.)_

---

## 📦 Requirements

- Linux system (Ubuntu/Debian recommended)  
- Python 3.10+  
- `mpp-solar` command installed (pip or system package)  
- USB cable connected to inverter  

---

## 🚀 Installation

```bash
git clone https://github.com/yourname/yourrepo.git
cd yourrepo
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
python app.py
