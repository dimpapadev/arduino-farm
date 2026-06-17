import { useState, useEffect, useReducer, useRef, useCallback } from "react";

// ─── Pin / connection data ────────────────────────────────────────────────────

const PINS = [
  // Left side of Arduino (digital 0–7)
  { id:"d0",  label:"D0", side:"left", y:128, note:"RX (reserved — don't use)" },
  { id:"d1",  label:"D1", side:"left", y:148, note:"TX (reserved — don't use)" },
  { id:"d2",  label:"D2", side:"left", y:168, component:"DS18B20", role:"1-Wire data", color:"#f472b6", desc:"Temp sensor. 4.7kΩ pull-up to 3.3V mandatory." },
  { id:"d3",  label:"D3",  side:"left", y:188, component:"Relay",   role:"Pump signal", color:"#60a5fa", desc:"Relay IN pin. HIGH = pump ON. Use optocoupler module." },
  { id:"d4",  label:"D4",  side:"left", y:208, note:"Free" },
  { id:"d5",  label:"D5",  side:"left", y:228, note:"Free" },
  { id:"d6",  label:"D6",  side:"left", y:248, note:"Free" },
  { id:"d7",  label:"D7",  side:"left", y:268, note:"Free" },
  // Right side (digital 8–13)
  { id:"d8",  label:"D8",  side:"right", y:128, note:"Free" },
  { id:"d9",  label:"D9",  side:"right", y:148, component:"Pan Servo",  role:"PWM signal", color:"#facc15", desc:"Pan servo signal wire. Power servos from external 5V!" },
  { id:"d10", label:"D10", side:"right", y:168, component:"Tilt Servo", role:"PWM signal", color:"#facc15", desc:"Tilt servo signal wire. DO NOT power from Arduino 5V pin." },
  { id:"d11", label:"D11", side:"right", y:188, component:"Laser TTL",  role:"TTL via transistor", color:"#ef4444", desc:"GPIO → 1kΩ → 2N2222 base. Collector to laser TTL. Emitter to GND." },
  { id:"d12", label:"D12", side:"right", y:208, component:"E-STOP btn", role:"Kill switch", color:"#f97316", desc:"NC button between D12 and GND. INPUT_PULLUP — fires interrupt." },
  { id:"d13", label:"D13", side:"right", y:228, note:"Built-in LED / status" },
  // Analog
  { id:"a0",  label:"A0",  side:"left", y:308, component:"Moisture sensor", role:"Analog (0–3.3V)", color:"#22d3ee", desc:"Capacitive sensor output. Do NOT use resistive sensors outdoors." },
  { id:"a1",  label:"A1",  side:"left", y:328, note:"Free" },
  { id:"a2",  label:"A2",  side:"left", y:348, note:"Free" },
  { id:"a3",  label:"A3",  side:"left", y:368, note:"Free" },
  // Power
  { id:"3v3", label:"3.3V", side:"right", y:308, component:"DS18B20", role:"Pull-up power", color:"#f472b6", desc:"One end of 4.7kΩ pull-up resistor for DS18B20." },
  { id:"5v",  label:"5V",   side:"right", y:328, note:"DO NOT use for servos — use external 5V supply" },
  { id:"gnd", label:"GND",  side:"right", y:348, component:"All GND", role:"Common ground", color:"#71717a", desc:"All components share GND with Arduino." },
];

const COMPONENTS = [
  {
    id:"moisture", label:"Capacitive Soil\nMoisture Sensor", color:"#22d3ee",
    pins:[["SIG","A0","#22d3ee"],["VCC","3.3–5V","#ef4444"],["GND","GND","#52525b"]],
    note:"Calibrate MOISTURE_DRY and MOISTURE_WET in firmware with real soil readings.",
    emoji:"💧",
  },
  {
    id:"temp", label:"DS18B20\nWaterproof Temp", color:"#f472b6",
    pins:[["DATA","D2","#f472b6"],["VCC","3.3V","#ef4444"],["GND","GND","#52525b"]],
    note:"Wire a 4.7kΩ resistor between DATA and VCC. Without it the sensor won't respond.",
    emoji:"🌡",
  },
  {
    id:"relay", label:"Relay Module\n(Optocoupler)", color:"#60a5fa",
    pins:[["IN","D3","#60a5fa"],["VCC","5V","#ef4444"],["GND","GND","#52525b"],["NO","Pump+","#60a5fa"],["COM","PSU+","#ef4444"]],
    note:"Wire pump through NO (normally-open) and COM terminals. Pump GND → PSU GND.",
    emoji:"⚡",
  },
  {
    id:"pan", label:"Pan Servo\nSG90", color:"#facc15",
    pins:[["SIG (orange)","D9","#facc15"],["VCC (red)","Ext 5V","#ef4444"],["GND (brown)","GND","#52525b"]],
    note:"NEVER power from Arduino 5V pin. Use a separate 5V 2A supply for both servos.",
    emoji:"↔",
  },
  {
    id:"tilt", label:"Tilt Servo\nSG90", color:"#facc15",
    pins:[["SIG (orange)","D10","#facc15"],["VCC (red)","Ext 5V","#ef4444"],["GND (brown)","GND","#52525b"]],
    note:"Share GND with Arduino. Servo GND → common rail → Arduino GND.",
    emoji:"↕",
  },
  {
    id:"laser", label:"Laser Diode 5W\n+ Driver Board", color:"#ef4444",
    pins:[["TTL","2N2222 coll.","#ef4444"],["12V+","12V PSU","#ef4444"],["GND","GND","#52525b"],["D11","1kΩ → base","#ef4444"]],
    note:"D11 → 1kΩ resistor → 2N2222 base. Collector → laser TTL. Emitter → GND. Kill switch in series with 12V line.",
    emoji:"🔴",
  },
  {
    id:"estop", label:"E-STOP Button\n(Normally Closed)", color:"#f97316",
    pins:[["Pin 1","D12","#f97316"],["Pin 2","GND","#52525b"]],
    note:"NC (normally-closed) momentary. Pressing opens circuit → LOW → ISR fires immediately.",
    emoji:"🛑",
  },
];

// ─── Simulator constants (mirror Python config defaults) ──────────────────────

const SIM = {
  DRY_PCT:          35,     // WateringCfg.dry_pct
  WET_PCT:          65,     // WateringCfg.wet_pct
  COOLDOWN_S:       3,      // LaserCfg.cooldown_s
  FIRE_MS:          200,    // LaserCfg.fire_duration_ms
  SETTLE_MS:        150,    // TurretCfg.settle_ms
  CENTER_PAN:       90,     // TurretCfg.center_pan
  CENTER_TILT:      90,     // TurretCfg.center_tilt
  DRAIN_PER_S:      0.15,   // moisture drain rate %/s
  FILL_PER_S:       2.5,    // moisture fill rate %/s
  DETECT_MEAN_S:    20,     // mean seconds between pest detections
  MAX_DAILY_SHOTS:  500,
  TICK_MS:          100,    // sim tick rate
  PESTS:            ["aphid", "whitefly", "spider_mite", "thrip", "fungus_gnat"],
};

// ─── Simulator state machine ──────────────────────────────────────────────────

const SIM_INIT = {
  moisture:       50,
  temp:           22.5,
  pumpOn:         false,
  laserOn:        false,
  laserOffAt:     0,          // ms timestamp
  pan:            SIM.CENTER_PAN,
  tilt:           SIM.CENTER_TILT,
  estop:          false,
  uptime:         0,          // seconds
  shotsToday:     0,
  pumpRuntimeS:   0,
  lastFireAt:     0,          // ms timestamp
  nextPestAt:     0,          // ms timestamp (0 = not scheduled yet)
  pendingPest:    null,       // { cls, conf, cx, cy } or null
  targeting:      false,      // mid-sequence (aim→settle→fire)
  events:         [],         // [{ t, msg, type }]
  paused:         false,
};

function addEvent(events, msg, type = "info") {
  const t = new Date().toLocaleTimeString("en-GB", { hour12: false });
  const next = [{ t, msg, type }, ...events].slice(0, 80);
  return next;
}

function simReducer(state, action) {
  switch (action.type) {

    case "TICK": {
      if (state.paused || state.estop) return state;
      const dt     = SIM.TICK_MS / 1000;
      const nowMs  = action.nowMs;
      let s = { ...state };

      // Moisture physics
      if (s.pumpOn) {
        s.moisture = Math.min(100, s.moisture + SIM.FILL_PER_S * dt);
        s.pumpRuntimeS = s.pumpRuntimeS + dt;
      } else {
        s.moisture = Math.max(0, s.moisture - SIM.DRAIN_PER_S * dt);
      }

      // Temperature random walk
      s.temp = Math.max(5, Math.min(55, s.temp + (Math.random() - 0.5) * 0.04));
      s.uptime = s.uptime + dt;

      // Laser auto-off
      if (s.laserOn && nowMs >= s.laserOffAt) {
        s.laserOn = false;
        s.events  = addEvent(s.events, "Laser auto-off (firmware cap)", "laser");
      }

      // Watering control (mirrors WateringController state machine)
      if (!s.pumpOn && s.moisture < SIM.DRY_PCT) {
        s.pumpOn = true;
        s.events = addEvent(s.events, `Pump ON — moisture ${s.moisture.toFixed(1)}% below ${SIM.DRY_PCT}%`, "pump");
      }
      if (s.pumpOn && s.moisture >= SIM.WET_PCT) {
        s.pumpOn = false;
        s.events = addEvent(s.events, `Pump OFF — moisture ${s.moisture.toFixed(1)}% reached ${SIM.WET_PCT}%`, "pump");
      }

      // Schedule first pest detection
      if (s.nextPestAt === 0) {
        const jitter = (Math.random() * 10 - 5);
        s.nextPestAt = nowMs + (SIM.DETECT_MEAN_S + jitter) * 1000;
      }

      // Inject pest detection
      if (!s.pendingPest && !s.targeting && nowMs >= s.nextPestAt && s.nextPestAt > 0) {
        const cls  = SIM.PESTS[Math.floor(Math.random() * SIM.PESTS.length)];
        const conf = (0.81 + Math.random() * 0.18).toFixed(2);
        const cx   = (0.15 + Math.random() * 0.7).toFixed(3);
        const cy   = (0.15 + Math.random() * 0.7).toFixed(3);
        s.pendingPest = { cls, conf: parseFloat(conf), cx: parseFloat(cx), cy: parseFloat(cy) };
        s.events = addEvent(s.events, `Pest detected: ${cls} ${(conf*100).toFixed(0)}% @ (${cx}, ${cy})`, "detect");
        const jitter = (Math.random() * 10 - 5);
        s.nextPestAt = nowMs + (SIM.DETECT_MEAN_S + jitter) * 1000;
      }

      // Pest control pipeline (mirrors PestController._execute)
      if (s.pendingPest && !s.targeting && !s.estop && s.shotsToday < SIM.MAX_DAILY_SHOTS) {
        const cooldownOk = nowMs - s.lastFireAt >= SIM.COOLDOWN_S * 1000;
        if (cooldownOk) {
          // Aim servos
          const panDeg  = parseFloat((SIM.CENTER_PAN  + (s.pendingPest.cx - 0.5) * 62.2).toFixed(1));
          const tiltDeg = parseFloat((SIM.CENTER_TILT + (s.pendingPest.cy - 0.5) * 48.8).toFixed(1));
          s.pan  = Math.max(40, Math.min(140, panDeg));
          s.tilt = Math.max(55, Math.min(125, tiltDeg));
          s.targeting = true;
          s.events = addEvent(s.events, `Targeting ${s.pendingPest.cls} → pan=${s.pan}° tilt=${s.tilt}°`, "servo");
          // Fire after settle time — handled on next ticks via laserOffAt marker trick:
          // We encode "fire at nowMs + settle_ms" by setting laserOffAt = -(nowMs + settle_ms)
          // On the tick where that fires, we'll set laserOn
          s.laserOffAt = -(nowMs + SIM.SETTLE_MS);
        }
      }

      // Pending fire (settle time elapsed)
      if (s.targeting && s.laserOffAt < 0 && nowMs >= -s.laserOffAt) {
        s.laserOn    = true;
        s.laserOffAt = nowMs + SIM.FIRE_MS;
        s.lastFireAt = nowMs;
        s.shotsToday = s.shotsToday + 1;
        s.events = addEvent(s.events, `Laser FIRE → ${SIM.FIRE_MS}ms (shot #${s.shotsToday})`, "laser");
      }

      // Return home after laser fires and completes
      if (s.targeting && s.laserOffAt > 0 && !s.laserOn && nowMs > s.laserOffAt + 80) {
        s.pan       = SIM.CENTER_PAN;
        s.tilt      = SIM.CENTER_TILT;
        s.targeting = false;
        s.pendingPest = null;
        s.events = addEvent(s.events, "Turret returned home", "servo");
      }

      return s;
    }

    case "INJECT_PEST": {
      if (state.estop || state.paused) return state;
      const cls  = SIM.PESTS[Math.floor(Math.random() * SIM.PESTS.length)];
      const cx   = parseFloat((0.2 + Math.random() * 0.6).toFixed(3));
      const cy   = parseFloat((0.2 + Math.random() * 0.6).toFixed(3));
      const conf = parseFloat((0.83 + Math.random() * 0.15).toFixed(2));
      return {
        ...state,
        pendingPest: { cls, conf, cx, cy },
        events: addEvent(state.events, `[MANUAL] Pest injected: ${cls} ${(conf*100).toFixed(0)}% @ (${cx.toFixed(3)}, ${cy.toFixed(3)})`, "detect"),
      };
    }

    case "TRIGGER_ESTOP": {
      return {
        ...state,
        estop:   true,
        pumpOn:  false,
        laserOn: false,
        targeting: false,
        pendingPest: null,
        events: addEvent(state.events, "⚠ E-STOP TRIGGERED — all outputs cut", "estop"),
      };
    }

    case "RESET_ESTOP": {
      return {
        ...state,
        estop: false,
        events: addEvent(state.events, "E-STOP cleared — system ready", "info"),
      };
    }

    case "SET_MOISTURE": {
      return { ...state, moisture: action.value };
    }

    case "TOGGLE_PAUSE": {
      return {
        ...state,
        paused: !state.paused,
        events: addEvent(state.events, state.paused ? "Simulation resumed" : "Simulation paused", "info"),
      };
    }

    case "RESET": {
      return {
        ...SIM_INIT,
        events: addEvent([], "Simulation reset", "info"),
        nextPestAt: 0,
      };
    }

    case "CLEAR_LOG":
      return { ...state, events: [] };

    default:
      return state;
  }
}

const POWER_NOTES = [
  { label:"Arduino",      supply:"USB or 9V barrel jack → onboard 5V reg" },
  { label:"Moisture/Temp","supply":"3.3–5V from Arduino (< 50mA total — safe)"},
  { label:"Relay coil",   supply:"5V from Arduino (< 80mA — safe)" },
  { label:"Pump",         supply:"Separate 5V 2A PSU → through relay contacts" },
  { label:"Servos (×2)",  supply:"Separate 5V 2A PSU → shared rail, GND to Arduino" },
  { label:"Laser",        supply:"Separate 12V 3A PSU → laser driver board" },
];

// ─── Simulator component ──────────────────────────────────────────────────────

function SimulatorTab() {
  const [sim, dispatch] = useReducer(simReducer, {
    ...SIM_INIT,
    events: [{ t: new Date().toLocaleTimeString("en-GB", { hour12: false }), msg: "Simulation started", type: "info" }],
  });
  const timerRef = useRef(null);

  useEffect(() => {
    timerRef.current = setInterval(() => {
      dispatch({ type: "TICK", nowMs: Date.now() });
    }, SIM.TICK_MS);
    return () => clearInterval(timerRef.current);
  }, []);

  const col = {
    laser:  "#ef4444",
    pump:   "#60a5fa",
    detect: "#a78bfa",
    servo:  "#facc15",
    estop:  "#f97316",
    info:   "#4ade80",
  };

  const cooldownPct = sim.lastFireAt > 0
    ? Math.min(100, ((Date.now() - sim.lastFireAt) / (SIM.COOLDOWN_S * 1000)) * 100)
    : 100;

  return (
    <div style={{ padding:"12px", display:"flex", flexDirection:"column", gap:"12px" }}>

      {/* ── Header bar ── */}
      <div style={{ display:"flex", alignItems:"center", gap:"10px", flexWrap:"wrap" }}>
        <div style={{ color:"#4ade80", fontSize:"12px", fontWeight:"bold", flexGrow:1 }}>
          LASER FARM — Live Simulation
          {sim.paused && <span style={{ color:"#f97316", marginLeft:"10px" }}>[ PAUSED ]</span>}
          {sim.estop  && <span style={{ color:"#ef4444", marginLeft:"10px" }}>[ E-STOP ]</span>}
        </div>
        <span style={{ color:"#3a5a3a", fontSize:"10px" }}>Uptime: {Math.floor(sim.uptime)}s</span>
        <span style={{ color:"#3a5a3a", fontSize:"10px" }}>Shots: {sim.shotsToday}</span>
        <span style={{ color:"#3a5a3a", fontSize:"10px" }}>Pump: {sim.pumpRuntimeS.toFixed(0)}s</span>
      </div>

      {/* ── Top telemetry cards ── */}
      <div style={{ display:"grid", gridTemplateColumns:"repeat(auto-fill,minmax(130px,1fr))", gap:"8px" }}>
        {/* Moisture */}
        <div style={{ background:"#080e08", border:"1px solid #22d3ee40", borderRadius:"8px", padding:"10px" }}>
          <div style={{ color:"#22d3ee", fontSize:"9px", textTransform:"uppercase", marginBottom:"4px" }}>Moisture</div>
          <div style={{ fontSize:"22px", fontWeight:"bold", color: sim.moisture < SIM.DRY_PCT ? "#ef4444" : sim.moisture > SIM.WET_PCT ? "#4ade80" : "#d4e4d4" }}>
            {sim.moisture.toFixed(1)}%
          </div>
          <div style={{ marginTop:"6px", height:"4px", background:"#0e1c0e", borderRadius:"2px" }}>
            <div style={{ height:"100%", width:`${sim.moisture}%`, background:"#22d3ee", borderRadius:"2px", transition:"width 0.2s" }}/>
          </div>
          <div style={{ color:"#3a5a3a", fontSize:"8px", marginTop:"3px" }}>
            dry &lt;{SIM.DRY_PCT}% · wet &gt;{SIM.WET_PCT}%
          </div>
        </div>

        {/* Temperature */}
        <div style={{ background:"#080e08", border:"1px solid #f472b640", borderRadius:"8px", padding:"10px" }}>
          <div style={{ color:"#f472b6", fontSize:"9px", textTransform:"uppercase", marginBottom:"4px" }}>Temperature</div>
          <div style={{ fontSize:"22px", fontWeight:"bold", color:"#d4e4d4" }}>{sim.temp.toFixed(1)}°C</div>
          <div style={{ color:"#3a5a3a", fontSize:"8px", marginTop:"6px" }}>DS18B20 · 1-Wire D2</div>
        </div>

        {/* Pump */}
        <div style={{ background:"#080e08", border:`1px solid ${sim.pumpOn ? "#60a5fa" : "#1a2a1a"}`, borderRadius:"8px", padding:"10px", transition:"border-color 0.3s" }}>
          <div style={{ color:"#60a5fa", fontSize:"9px", textTransform:"uppercase", marginBottom:"4px" }}>Pump</div>
          <div style={{ fontSize:"18px", fontWeight:"bold", color: sim.pumpOn ? "#60a5fa" : "#3a5a3a" }}>
            {sim.pumpOn ? "◉ ON" : "○ off"}
          </div>
          <div style={{ color:"#3a5a3a", fontSize:"8px", marginTop:"6px" }}>Relay D3 · optocoupler</div>
        </div>

        {/* Laser */}
        <div style={{ background:"#080e08", border:`1px solid ${sim.laserOn ? "#ef4444" : "#1a2a1a"}`, borderRadius:"8px", padding:"10px", transition:"border-color 0.1s",
            boxShadow: sim.laserOn ? "0 0 16px #ef444440" : "none" }}>
          <div style={{ color:"#ef4444", fontSize:"9px", textTransform:"uppercase", marginBottom:"4px" }}>Laser</div>
          <div style={{ fontSize:"18px", fontWeight:"bold", color: sim.laserOn ? "#ef4444" : "#3a5a3a" }}>
            {sim.laserOn ? "◉ FIRE" : "○ off"}
          </div>
          <div style={{ color:"#3a5a3a", fontSize:"8px", marginTop:"3px" }}>D11 · 2N2222 · 300ms cap</div>
          <div style={{ marginTop:"5px", height:"3px", background:"#0e1c0e", borderRadius:"2px" }}>
            <div style={{ height:"100%", width:`${cooldownPct}%`, background:"#ef444440", borderRadius:"2px", transition:"width 0.1s" }}/>
          </div>
          <div style={{ color:"#3a5a3a", fontSize:"7px", marginTop:"2px" }}>cooldown {SIM.COOLDOWN_S}s</div>
        </div>

        {/* Servos */}
        <div style={{ background:"#080e08", border:`1px solid ${sim.targeting ? "#facc15" : "#1a2a1a"}`, borderRadius:"8px", padding:"10px", transition:"border-color 0.3s" }}>
          <div style={{ color:"#facc15", fontSize:"9px", textTransform:"uppercase", marginBottom:"4px" }}>Turret</div>
          <div style={{ fontSize:"12px", color:"#d4e4d4" }}>Pan:  {sim.pan.toFixed(1)}°</div>
          <div style={{ fontSize:"12px", color:"#d4e4d4" }}>Tilt: {sim.tilt.toFixed(1)}°</div>
          <div style={{ color:"#3a5a3a", fontSize:"8px", marginTop:"4px" }}>D9/D10 · ext 5V PSU</div>
        </div>

        {/* E-STOP */}
        <div style={{ background:"#080e08", border:`1px solid ${sim.estop ? "#f97316" : "#1a2a1a"}`, borderRadius:"8px", padding:"10px",
            boxShadow: sim.estop ? "0 0 20px #f9731640" : "none", transition:"all 0.2s" }}>
          <div style={{ color:"#f97316", fontSize:"9px", textTransform:"uppercase", marginBottom:"4px" }}>E-STOP</div>
          <div style={{ fontSize:"18px", fontWeight:"bold", color: sim.estop ? "#f97316" : "#3a5a3a" }}>
            {sim.estop ? "⚠ ACTIVE" : "✓ clear"}
          </div>
          <div style={{ color:"#3a5a3a", fontSize:"8px", marginTop:"6px" }}>D12 · NC button · ISR</div>
        </div>
      </div>

      {/* ── Visual board ── */}
      <div style={{ background:"#080e08", border:"1px solid #182418", borderRadius:"8px", padding:"14px" }}>
        <div style={{ color:"#4ade80", fontSize:"9px", textTransform:"uppercase", letterSpacing:"0.12em", marginBottom:"12px" }}>
          // Arduino Uno — live state
        </div>
        <svg viewBox="0 0 700 200" style={{ width:"100%", fontFamily:"monospace" }}>
          {/* Board outline */}
          <rect x="220" y="20" width="260" height="160" rx="8" fill="#0d2010" stroke="#1a3a1a" strokeWidth="2"/>
          <text x="350" y="45" textAnchor="middle" fill="#4ade80" fontSize="11" fontWeight="bold">Arduino Uno</text>
          <text x="350" y="58" textAnchor="middle" fill="#2a4a2a" fontSize="8">ATmega328P · 115200 baud</text>

          {/* USB connector */}
          <rect x="220" y="70" width="18" height="30" rx="3" fill="#1a3a1a" stroke="#4ade80" strokeWidth="1"/>
          <text x="229" y="89" textAnchor="middle" fill="#4ade80" fontSize="7">USB</text>

          {/* Pin headers left */}
          {["D0","D1","D2","D3","D4","D5","D6","D7"].map((p, i) => (
            <g key={p}>
              <rect x="218" y={76 + i*10} width="6" height="7" rx="1" fill={
                p==="D2" ? "#f472b620" : p==="D3" ? "#60a5fa20" : "#1a2a1a"
              } stroke={p==="D2" ? "#f472b6" : p==="D3" ? "#60a5fa" : "#2a3a2a"} strokeWidth="0.8"/>
              <text x="214" y={82 + i*10} textAnchor="end" fill="#2a4a2a" fontSize="7">{p}</text>
            </g>
          ))}

          {/* Pin headers right */}
          {[
            {p:"D8",  col:"#2a3a2a"},
            {p:"D9",  col: sim.pan !== SIM.CENTER_PAN ? "#facc15" : "#facc1540"},
            {p:"D10", col: sim.tilt !== SIM.CENTER_TILT ? "#facc15" : "#facc1540"},
            {p:"D11", col: sim.laserOn ? "#ef4444" : "#ef444430"},
            {p:"D12", col: sim.estop ? "#f97316" : "#f9731630"},
            {p:"D13", col:"#4ade8040"},
          ].map(({ p, col: c }, i) => (
            <g key={p}>
              <rect x="476" y={76 + i*10} width="6" height="7" rx="1" fill={c + "20"} stroke={c} strokeWidth="0.8"/>
              <text x="485" y={82 + i*10} fill="#2a4a2a" fontSize="7">{p}</text>
            </g>
          ))}

          {/* A0 */}
          <rect x="218" y="158" width="6" height="7" rx="1" fill="#22d3ee20" stroke="#22d3ee" strokeWidth="0.8"/>
          <text x="214" y="164" textAnchor="end" fill="#2a4a2a" fontSize="7">A0</text>

          {/* ── Components (left side) ── */}
          {/* Moisture sensor */}
          <rect x="20" y="140" width="90" height="40" rx="5" fill={`rgba(34,211,238,${sim.pumpOn ? 0.15 : 0.07})`} stroke="#22d3ee" strokeWidth="1"/>
          <text x="65" y="157" textAnchor="middle" fill="#22d3ee" fontSize="9" fontWeight="bold">Moisture</text>
          <text x="65" y="169" textAnchor="middle" fill="#3a5a3a" fontSize="8">{sim.moisture.toFixed(1)}% · A0</text>
          <line x1="110" y1="160" x2="218" y2="162" stroke="#22d3ee50" strokeWidth="1.2"/>

          {/* DS18B20 */}
          <rect x="20" y="90" width="90" height="40" rx="5" fill="rgba(244,114,182,0.07)" stroke="#f472b6" strokeWidth="1"/>
          <text x="65" y="107" textAnchor="middle" fill="#f472b6" fontSize="9" fontWeight="bold">DS18B20</text>
          <text x="65" y="119" textAnchor="middle" fill="#3a5a3a" fontSize="8">{sim.temp.toFixed(1)}°C · D2</text>
          <line x1="110" y1="110" x2="218" y2="113" stroke="#f472b650" strokeWidth="1.2"/>

          {/* E-STOP */}
          <rect x="20" y="40" width="90" height="40" rx="5" fill={`rgba(249,115,22,${sim.estop ? 0.2 : 0.07})`} stroke="#f97316" strokeWidth={sim.estop ? 2 : 1}/>
          <text x="65" y="57" textAnchor="middle" fill="#f97316" fontSize="9" fontWeight="bold">E-STOP</text>
          <text x="65" y="69" textAnchor="middle" fill="#3a5a3a" fontSize="8">{sim.estop ? "⚠ ACTIVE" : "clear"} · D12</text>
          <line x1="110" y1="60" x2="218" y2="113" stroke="#f9731650" strokeWidth="1.2"/>

          {/* ── Components (right side) ── */}
          {/* Pump+Relay */}
          <rect x="590" y="20" width="100" height="45" rx="5" fill={`rgba(96,165,250,${sim.pumpOn ? 0.2 : 0.07})`} stroke="#60a5fa" strokeWidth={sim.pumpOn ? 2 : 1}/>
          <text x="640" y="38" textAnchor="middle" fill="#60a5fa" fontSize="9" fontWeight="bold">Relay+Pump</text>
          <text x="640" y="50" textAnchor="middle" fill="#3a5a3a" fontSize="8">{sim.pumpOn ? "◉ RUNNING" : "○ idle"}</text>
          <text x="640" y="60" textAnchor="middle" fill="#3a5a3a" fontSize="7">D3 · optocoupler</text>
          <line x1="590" y1="40" x2="482" y2="113" stroke="#60a5fa50" strokeWidth="1.2"/>

          {/* Servos */}
          <rect x="590" y="80" width="100" height="50" rx="5" fill={`rgba(250,204,21,${sim.targeting ? 0.15 : 0.07})`} stroke="#facc15" strokeWidth={sim.targeting ? 2 : 1}/>
          <text x="640" y="97" textAnchor="middle" fill="#facc15" fontSize="9" fontWeight="bold">Pan/Tilt</text>
          <text x="640" y="108" textAnchor="middle" fill="#3a5a3a" fontSize="8">pan {sim.pan.toFixed(0)}°</text>
          <text x="640" y="120" textAnchor="middle" fill="#3a5a3a" fontSize="8">tilt {sim.tilt.toFixed(0)}°</text>
          <line x1="590" y1="95" x2="482" y2="123" stroke="#facc1550" strokeWidth="1.2"/>
          <line x1="590" y1="110" x2="482" y2="133" stroke="#facc1550" strokeWidth="1.2"/>

          {/* Laser */}
          <rect x="590" y="145" width="100" height="45" rx="5"
            fill={`rgba(239,68,68,${sim.laserOn ? 0.3 : 0.07})`}
            stroke="#ef4444" strokeWidth={sim.laserOn ? 2.5 : 1}
            style={{ filter: sim.laserOn ? "drop-shadow(0 0 8px #ef4444)" : "none" }}/>
          <text x="640" y="162" textAnchor="middle" fill="#ef4444" fontSize="9" fontWeight="bold">Laser 5W</text>
          <text x="640" y="174" textAnchor="middle" fill="#3a5a3a" fontSize="8">{sim.laserOn ? "◉ FIRING" : "○ off"}</text>
          <text x="640" y="184" textAnchor="middle" fill="#3a5a3a" fontSize="7">D11 · 2N2222 · 12V</text>
          <line x1="590" y1="162" x2="482" y2="143" stroke={sim.laserOn ? "#ef4444" : "#ef444430"} strokeWidth={sim.laserOn ? 2 : 1.2}/>
        </svg>
      </div>

      {/* ── Controls ── */}
      <div style={{ display:"flex", gap:"8px", flexWrap:"wrap" }}>
        {[
          { label:"Inject Pest",    action:"INJECT_PEST",  color:"#a78bfa", disabled: sim.estop },
          { label: sim.estop ? "Reset E-STOP" : "Trigger E-STOP",
            action: sim.estop ? "RESET_ESTOP" : "TRIGGER_ESTOP",
            color: sim.estop ? "#4ade80" : "#f97316", disabled: false },
          { label: sim.paused ? "Resume" : "Pause", action:"TOGGLE_PAUSE", color:"#facc15", disabled: false },
          { label:"Reset Sim",   action:"RESET",       color:"#3a5a3a", disabled: false },
          { label:"Clear Log",   action:"CLEAR_LOG",   color:"#3a5a3a", disabled: false },
        ].map(({ label, action, color, disabled }) => (
          <button key={label}
            disabled={disabled}
            onClick={() => dispatch({ type: action })}
            style={{ background:"none", border:`1px solid ${disabled ? "#1a2a1a" : color}`,
              borderRadius:"4px", color: disabled ? "#1a2a1a" : color, padding:"6px 12px",
              fontSize:"10px", fontFamily:"monospace", cursor: disabled ? "not-allowed" : "pointer",
              letterSpacing:"0.05em" }}>
            {label}
          </button>
        ))}

        {/* Moisture slider */}
        <div style={{ display:"flex", alignItems:"center", gap:"8px", marginLeft:"auto" }}>
          <span style={{ color:"#22d3ee", fontSize:"10px" }}>Moisture:</span>
          <input type="range" min="0" max="100" value={sim.moisture.toFixed(0)}
            onChange={e => dispatch({ type:"SET_MOISTURE", value: parseInt(e.target.value) })}
            style={{ accentColor:"#22d3ee", width:"100px" }}/>
          <span style={{ color:"#22d3ee", fontSize:"10px", minWidth:"30px" }}>{sim.moisture.toFixed(0)}%</span>
        </div>
      </div>

      {/* ── Event log ── */}
      <div style={{ background:"#050d05", border:"1px solid #0e1c0e", borderRadius:"8px", padding:"12px" }}>
        <div style={{ color:"#4ade80", fontSize:"9px", textTransform:"uppercase", letterSpacing:"0.12em", marginBottom:"8px" }}>
          // Event log
        </div>
        <div style={{ maxHeight:"160px", overflowY:"auto", display:"flex", flexDirection:"column", gap:"2px" }}>
          {sim.events.length === 0
            ? <div style={{ color:"#1a2a1a", fontSize:"10px" }}>No events yet.</div>
            : sim.events.map((e, i) => (
              <div key={i} style={{ display:"flex", gap:"10px", fontSize:"10px", lineHeight:"1.5" }}>
                <span style={{ color:"#2a4a2a", flexShrink:0 }}>{e.t}</span>
                <span style={{ color: col[e.type] || "#7a9a7a" }}>{e.msg}</span>
              </div>
            ))
          }
        </div>
      </div>
    </div>
  );
}

// ─── Main component ───────────────────────────────────────────────────────────

export default function App() {
  const [selected, setSelected] = useState(null);
  const [tab, setTab] = useState("wiring");

  const sel = selected ? PINS.find(p => p.id === selected) : null;

  const TABS = [
    { id:"wiring",    label:"[ WIRING DIAGRAM ]" },
    { id:"pins",      label:"[ PIN TABLE ]" },
    { id:"power",     label:"[ POWER RAILS ]" },
    { id:"simulator", label:"[ LIVE SIMULATOR ]" },
  ];

  return (
    <div style={{ background:"#020804", minHeight:"100vh", fontFamily:"monospace", color:"#d4e4d4" }}>
      {/* Header */}
      <div style={{ background:"#050e05", borderBottom:"1px solid #0e1c0e", padding:"12px 16px" }}>
        <div style={{ color:"#4ade80", fontSize:"14px", fontWeight:"bold" }}>🌱 LASER FARM — Wiring Reference</div>
        <div style={{ color:"#2a4a2a", fontSize:"10px", marginTop:"2px" }}>Arduino Uno · All components · Connection map</div>
      </div>

      {/* Tabs */}
      <div style={{ display:"flex", borderBottom:"1px solid #0e1c0e", background:"#030a03" }}>
        {TABS.map(t => (
          <button key={t.id} onClick={() => setTab(t.id)}
            style={{ padding:"9px 14px", fontSize:"10px", fontFamily:"monospace", background:"none", border:"none",
              cursor:"pointer", color: tab===t.id ? "#4ade80" : "#3a5a3a",
              borderBottom: tab===t.id ? "2px solid #4ade80" : "2px solid transparent",
              letterSpacing:"0.05em", transition:"all 0.15s" }}>
            {t.label}
          </button>
        ))}
      </div>

      {/* Wiring diagram tab */}
      {tab === "wiring" && (
        <div style={{ padding:"16px", display:"flex", flexDirection:"column", gap:"16px" }}>
          <div style={{ color:"#3a5a3a", fontSize:"10px" }}>
            Click any component card to see connection details and wiring notes.
          </div>

          {/* Components grid */}
          <div style={{ display:"grid", gridTemplateColumns:"repeat(auto-fill,minmax(200px,1fr))", gap:"10px" }}>
            {COMPONENTS.map(c => (
              <div key={c.id}
                style={{ background:"#080e08", border:`1px solid ${c.color}30`,
                  borderRadius:"8px", padding:"12px", cursor:"pointer",
                  transition:"all 0.15s", borderColor: c.color + "50" }}
                onMouseEnter={e => e.currentTarget.style.borderColor = c.color}
                onMouseLeave={e => e.currentTarget.style.borderColor = c.color + "50"}>
                <div style={{ display:"flex", alignItems:"center", gap:"8px", marginBottom:"8px" }}>
                  <span style={{ fontSize:"18px" }}>{c.emoji}</span>
                  <div>
                    <div style={{ color:c.color, fontSize:"11px", fontWeight:"bold", whiteSpace:"pre-line" }}>{c.label}</div>
                  </div>
                </div>
                {/* Pin list */}
                {c.pins.map(([role, target, col], i) => (
                  <div key={i} style={{ display:"flex", justifyContent:"space-between", alignItems:"center",
                    fontSize:"10px", marginBottom:"3px" }}>
                    <span style={{ color:"#4a6a4a" }}>{role}</span>
                    <span style={{ background:col+"18", color:col, padding:"1px 6px",
                      borderRadius:"3px", border:`1px solid ${col}40` }}>{target}</span>
                  </div>
                ))}
                {/* Note */}
                <div style={{ marginTop:"8px", fontSize:"9px", color:"#3a5a3a",
                  borderTop:"1px solid #1a2a1a", paddingTop:"6px", lineHeight:"1.5" }}>
                  {c.note}
                </div>
              </div>
            ))}
          </div>

          {/* Block diagram */}
          <div style={{ background:"#080e08", border:"1px solid #182418", borderRadius:"8px", padding:"14px" }}>
            <div style={{ color:"#4ade80", fontSize:"9px", textTransform:"uppercase", letterSpacing:"0.12em", marginBottom:"12px" }}>
              // block diagram — signal flow
            </div>
            <svg viewBox="0 0 720 300" style={{ width:"100%" }}>
              {/* Arduino */}
              <rect x="290" y="110" width="140" height="80" rx="6" fill="rgba(74,222,128,0.07)" stroke="#4ade80" strokeWidth="1.5"/>
              <text x="360" y="143" textAnchor="middle" fill="#4ade80" fontSize="11" fontWeight="bold" fontFamily="monospace">Arduino Uno</text>
              <text x="360" y="158" textAnchor="middle" fill="#3a5a3a" fontSize="8" fontFamily="monospace">115200 baud Serial</text>
              <text x="360" y="172" textAnchor="middle" fill="#3a5a3a" fontSize="8" fontFamily="monospace">↕ JSON protocol ↕</text>
              <text x="360" y="186" textAnchor="middle" fill="#3a5a3a" fontSize="8" fontFamily="monospace">Raspberry Pi</text>

              {/* Moisture sensor */}
              <rect x="20" y="20" width="110" height="50" rx="5" fill="rgba(34,211,238,0.07)" stroke="#22d3ee" strokeWidth="1"/>
              <text x="75" y="40" textAnchor="middle" fill="#22d3ee" fontSize="9" fontWeight="bold" fontFamily="monospace">Moisture</text>
              <text x="75" y="53" textAnchor="middle" fill="#3a5a3a" fontSize="8" fontFamily="monospace">A0 · analog</text>
              <text x="75" y="64" textAnchor="middle" fill="#3a5a3a" fontSize="8" fontFamily="monospace">0–3.3V out</text>
              <line x1="130" y1="45" x2="290" y2="135" stroke="#22d3ee40" strokeWidth="1.5"/>

              {/* DS18B20 */}
              <rect x="20" y="90" width="110" height="50" rx="5" fill="rgba(244,114,182,0.07)" stroke="#f472b6" strokeWidth="1"/>
              <text x="75" y="110" textAnchor="middle" fill="#f472b6" fontSize="9" fontWeight="bold" fontFamily="monospace">DS18B20</text>
              <text x="75" y="123" textAnchor="middle" fill="#3a5a3a" fontSize="8" fontFamily="monospace">D2 · 1-Wire</text>
              <text x="75" y="134" textAnchor="middle" fill="#3a5a3a" fontSize="8" fontFamily="monospace">4.7kΩ pull-up!</text>
              <line x1="130" y1="115" x2="290" y2="145" stroke="#f472b640" strokeWidth="1.5"/>

              {/* E-STOP */}
              <rect x="20" y="160" width="110" height="50" rx="5" fill="rgba(249,115,22,0.07)" stroke="#f97316" strokeWidth="1.5"/>
              <text x="75" y="180" textAnchor="middle" fill="#f97316" fontSize="9" fontWeight="bold" fontFamily="monospace">E-STOP</text>
              <text x="75" y="193" textAnchor="middle" fill="#3a5a3a" fontSize="8" fontFamily="monospace">D12 · NC button</text>
              <text x="75" y="204" textAnchor="middle" fill="#3a5a3a" fontSize="8" fontFamily="monospace">ISR interrupt</text>
              <line x1="130" y1="185" x2="290" y2="160" stroke="#f9731640" strokeWidth="1.5"/>

              {/* Relay + Pump */}
              <rect x="590" y="20" width="110" height="50" rx="5" fill="rgba(96,165,250,0.07)" stroke="#60a5fa" strokeWidth="1"/>
              <text x="645" y="40" textAnchor="middle" fill="#60a5fa" fontSize="9" fontWeight="bold" fontFamily="monospace">Relay + Pump</text>
              <text x="645" y="53" textAnchor="middle" fill="#3a5a3a" fontSize="8" fontFamily="monospace">D3 · digital</text>
              <text x="645" y="64" textAnchor="middle" fill="#3a5a3a" fontSize="8" fontFamily="monospace">optocoupler ✓</text>
              <line x1="430" y1="135" x2="590" y2="45" stroke="#60a5fa40" strokeWidth="1.5"/>

              {/* Servos */}
              <rect x="590" y="90" width="110" height="55" rx="5" fill="rgba(250,204,21,0.07)" stroke="#facc15" strokeWidth="1"/>
              <text x="645" y="110" textAnchor="middle" fill="#facc15" fontSize="9" fontWeight="bold" fontFamily="monospace">Pan/Tilt Servos</text>
              <text x="645" y="123" textAnchor="middle" fill="#3a5a3a" fontSize="8" fontFamily="monospace">D9, D10 · PWM</text>
              <text x="645" y="136" textAnchor="middle" fill="#ef4444" fontSize="8" fontFamily="monospace">Ext 5V PSU!</text>
              <line x1="430" y1="148" x2="590" y2="112" stroke="#facc1540" strokeWidth="1.5"/>

              {/* Laser */}
              <rect x="590" y="165" width="110" height="55" rx="5" fill="rgba(239,68,68,0.09)" stroke="#ef4444" strokeWidth="1.5"/>
              <text x="645" y="185" textAnchor="middle" fill="#ef4444" fontSize="9" fontWeight="bold" fontFamily="monospace">Laser 5W</text>
              <text x="645" y="198" textAnchor="middle" fill="#3a5a3a" fontSize="8" fontFamily="monospace">D11 → 2N2222</text>
              <text x="645" y="211" textAnchor="middle" fill="#3a5a3a" fontSize="8" fontFamily="monospace">12V PSU · HW kill</text>
              <line x1="430" y1="168" x2="590" y2="192" stroke="#ef444440" strokeWidth="1.5"/>

              {/* Serial to RPi */}
              <rect x="290" y="228" width="140" height="50" rx="5" fill="rgba(52,211,153,0.07)" stroke="#34d399" strokeWidth="1"/>
              <text x="360" y="248" textAnchor="middle" fill="#34d399" fontSize="9" fontWeight="bold" fontFamily="monospace">Raspberry Pi 4</text>
              <text x="360" y="261" textAnchor="middle" fill="#3a5a3a" fontSize="8" fontFamily="monospace">YOLOv8n · decisions</text>
              <text x="360" y="272" textAnchor="middle" fill="#3a5a3a" fontSize="8" fontFamily="monospace">USB Serial cable</text>
              <line x1="360" y1="228" x2="360" y2="190" stroke="#34d39940" strokeWidth="1.5" strokeDasharray="4,3"/>
            </svg>
          </div>
        </div>
      )}

      {/* Pin table tab */}
      {tab === "pins" && (
        <div style={{ padding:"16px" }}>
          <div style={{ background:"#080e08", border:"1px solid #182418", borderRadius:"8px", overflow:"hidden" }}>
            <div style={{ color:"#4ade80", fontSize:"9px", textTransform:"uppercase", letterSpacing:"0.12em", padding:"10px 14px", borderBottom:"1px solid #182418" }}>
              // Arduino Uno pin assignments
            </div>
            <table style={{ width:"100%", borderCollapse:"collapse", fontSize:"11px", fontFamily:"monospace" }}>
              <thead>
                <tr style={{ borderBottom:"1px solid #182418" }}>
                  {["Pin","Component","Role","Notes"].map(h => (
                    <th key={h} style={{ padding:"8px 12px", textAlign:"left", color:"#3a5a3a", fontWeight:"normal", fontSize:"9px", textTransform:"uppercase" }}>{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {PINS.filter(p => p.component).map((p, i) => (
                  <tr key={p.id} style={{ borderBottom:"1px solid #0e1c0e", background: i%2===0 ? "transparent" : "rgba(255,255,255,0.01)" }}>
                    <td style={{ padding:"8px 12px" }}>
                      <span style={{ background:p.color+"20", color:p.color, padding:"2px 7px", borderRadius:"3px", border:`1px solid ${p.color}40` }}>
                        {p.label}
                      </span>
                    </td>
                    <td style={{ padding:"8px 12px", color:"#b4c4b4" }}>{p.component}</td>
                    <td style={{ padding:"8px 12px", color:"#6a8a6a" }}>{p.role}</td>
                    <td style={{ padding:"8px 12px", color:"#3a5a3a", fontSize:"10px", maxWidth:"280px" }}>{p.desc}</td>
                  </tr>
                ))}
                <tr style={{ borderBottom:"1px solid #0e1c0e", borderTop:"1px solid #182418" }}>
                  <td style={{ padding:"8px 12px" }}>
                    <span style={{ background:"#71717a20", color:"#71717a", padding:"2px 7px", borderRadius:"3px", border:"1px solid #71717a40" }}>GND</span>
                  </td>
                  <td style={{ padding:"8px 12px", color:"#b4c4b4" }}>All components</td>
                  <td style={{ padding:"8px 12px", color:"#6a8a6a" }}>Common ground</td>
                  <td style={{ padding:"8px 12px", color:"#3a5a3a", fontSize:"10px" }}>All GND rails must connect to Arduino GND. Servo PSU GND → Arduino GND.</td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* Power tab */}
      {tab === "power" && (
        <div style={{ padding:"16px", display:"flex", flexDirection:"column", gap:"12px" }}>
          <div style={{ background:"#080e08", border:"1px solid #182418", borderRadius:"8px", padding:"14px" }}>
            <div style={{ color:"#4ade80", fontSize:"9px", textTransform:"uppercase", letterSpacing:"0.12em", marginBottom:"12px" }}>
              // power supplies required
            </div>
            {[
              { psu:"USB (5V 500mA)", powers:"Arduino Uno, Moisture sensor, Temp sensor, Relay coil", warn:null, color:"#4ade80" },
              { psu:"5V 2A external", powers:"Pan servo + Tilt servo (share this rail)", warn:"NEVER from Arduino 5V pin — crashes the board", color:"#facc15" },
              { psu:"5V 1–2A external", powers:"Water pump (through relay NO contact)", warn:"Check pump datasheet for exact current draw", color:"#60a5fa" },
              { psu:"12V 3A external", powers:"Laser diode driver board", warn:"Kill switch in series with 12V line — non-negotiable", color:"#ef4444" },
            ].map((r, i) => (
              <div key={i} style={{ background:"#0a120a", border:`1px solid ${r.color}30`, borderRadius:"6px", padding:"12px", marginBottom:"8px" }}>
                <div style={{ display:"flex", alignItems:"center", gap:"10px", marginBottom:"6px" }}>
                  <span style={{ background:r.color+"20", color:r.color, padding:"3px 10px", borderRadius:"4px", fontSize:"10px", fontWeight:"bold", border:`1px solid ${r.color}40`, whiteSpace:"nowrap" }}>{r.psu}</span>
                  <span style={{ color:"#b4c4b4", fontSize:"12px" }}>{r.powers}</span>
                </div>
                {r.warn && (
                  <div style={{ color:"#ef4444", fontSize:"10px", borderTop:"1px solid #1a2a1a", paddingTop:"6px", marginTop:"4px" }}>
                    ⚠ {r.warn}
                  </div>
                )}
              </div>
            ))}
          </div>

          <div style={{ background:"#080e08", border:"1px solid #182418", borderRadius:"8px", padding:"14px" }}>
            <div style={{ color:"#4ade80", fontSize:"9px", textTransform:"uppercase", letterSpacing:"0.12em", marginBottom:"12px" }}>
              // ground rules (literally)
            </div>
            {[
              "All power supply GND rails must connect to a common rail → Arduino GND",
              "Servo PSU GND → Arduino GND pin (share ground, NOT power)",
              "Laser PSU GND → common rail → Arduino GND",
              "DO NOT connect laser 12V+ to anything on the Arduino side",
              "The 2N2222 transistor emitter goes to common GND — not laser GND",
            ].map((r, i) => (
              <div key={i} style={{ display:"flex", gap:"8px", marginBottom:"6px", fontSize:"11px" }}>
                <span style={{ color:"#4ade80", flexShrink:0 }}>→</span>
                <span style={{ color:"#7a9a7a" }}>{r}</span>
              </div>
            ))}
          </div>

          <div style={{ background:"rgba(239,68,68,0.06)", border:"1px solid rgba(239,68,68,0.3)", borderRadius:"8px", padding:"14px" }}>
            <div style={{ color:"#ef4444", fontSize:"9px", textTransform:"uppercase", letterSpacing:"0.12em", marginBottom:"8px" }}>🔴 laser safety checklist</div>
            {[
              "Wavelength-matched, OD-rated safety goggles ON before powering laser PSU",
              "Hardware kill switch wired in series with 12V laser power line — tested",
              "Physical enclosure or marked exclusion zone established",
              "Firmware MAX_LASER_MS constant reviewed and set conservatively",
              "Software cooldown (CFG.laser.cooldown_s) set to ≥ 2.0 seconds",
              "Never aim at reflective surfaces — mirrors, glass, water, metal",
            ].map((item, i) => (
              <div key={i} style={{ display:"flex", gap:"8px", marginBottom:"5px", fontSize:"11px" }}>
                <span style={{ color:"#ef4444", flexShrink:0 }}>□</span>
                <span style={{ color:"#fca5a5" }}>{item}</span>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Simulator tab */}
      {tab === "simulator" && <SimulatorTab />}
    </div>
  );
}
