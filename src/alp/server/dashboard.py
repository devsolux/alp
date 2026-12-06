"""Dashboard route — serves the usage dashboard HTML page (tokens, energy, FLOPs)."""

from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

dashboard_router = APIRouter()

DASHBOARD_HTML = """\
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ALP — Usage Dashboard</title>
<style>
  *, *::before, *::after { box-sizing: border-box; margin: 0; padding: 0; }
  :root {
    --bg: #0a0e17; --surface: #131926; --border: #1e2a3d;
    --text: #e2e8f0; --muted: #8892a4; --accent: #38bdf8;
    --green: #22c55e; --green-dim: #166534; --orange: #f59e0b;
    --red: #ef4444; --purple: #a78bfa;
  }
  body {
    font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', system-ui, sans-serif;
    background: var(--bg); color: var(--text);
    min-height: 100vh; padding: 0;
  }
  .header {
    background: linear-gradient(135deg, #0f172a 0%, #1e293b 100%);
    border-bottom: 1px solid var(--border);
    padding: 24px 32px; display: flex; align-items: center; gap: 16px;
  }
  .header h1 { font-size: 22px; font-weight: 600; }
  .header h1 span { color: var(--accent); }
  .header .status {
    margin-left: auto; display: flex; align-items: center; gap: 8px;
    font-size: 13px; color: var(--muted);
  }
  .header .dot {
    width: 8px; height: 8px; border-radius: 50%;
    background: var(--green); animation: pulse 2s infinite;
  }
  @keyframes pulse {
    0%, 100% { opacity: 1; } 50% { opacity: 0.4; }
  }
  .container { max-width: 1280px; margin: 0 auto; padding: 32px; }

  /* Top stats row */
  .stats-row {
    display: grid; grid-template-columns: repeat(4, 1fr); gap: 16px;
    margin-bottom: 32px;
  }
  .stat-card {
    background: var(--surface); border: 1px solid var(--border);
    border-radius: 12px; padding: 20px 24px;
  }
  .stat-card .label {
    font-size: 12px; text-transform: uppercase; letter-spacing: 0.05em;
    color: var(--muted); margin-bottom: 8px;
  }
  .stat-card .value {
    font-size: 28px; font-weight: 700;
    font-variant-numeric: tabular-nums;
  }
  .stat-card .sub { font-size: 12px; color: var(--muted); margin-top: 4px; }
  .green { color: var(--green); }
  .accent { color: var(--accent); }
  .orange { color: var(--orange); }
  .purple { color: var(--purple); }

  /* Provider cards */
  .providers-heading {
    font-size: 16px; font-weight: 600; margin-bottom: 16px;
    color: var(--muted); text-transform: uppercase; letter-spacing: 0.05em;
  }
  .providers {
    display: grid; grid-template-columns: repeat(3, 1fr); gap: 20px;
    margin-bottom: 32px;
  }
  .provider-card {
    background: var(--surface); border: 1px solid var(--border);
    border-radius: 12px; padding: 24px; border-top: 3px solid var(--accent);
  }
  .provider-card .pname {
    font-size: 14px; font-weight: 600; margin-bottom: 16px;
  }
  .provider-card .breakdown {
    display: grid; grid-template-columns: 1fr 1fr; gap: 12px;
  }
  .breakdown .blabel {
    font-size: 11px; color: var(--muted); text-transform: uppercase;
    letter-spacing: 0.04em;
  }
  .breakdown .bvalue {
    font-size: 16px; font-weight: 600; margin-top: 2px;
    font-variant-numeric: tabular-nums;
  }

  /* Bottom: energy and flops */
  .metrics-row {
    display: grid; grid-template-columns: repeat(3, 1fr); gap: 20px;
  }
  .metric-card {
    background: var(--surface); border: 1px solid var(--border);
    border-radius: 12px; padding: 24px;
  }
  .metric-card .mheading {
    font-size: 13px; color: var(--muted); text-transform: uppercase;
    letter-spacing: 0.05em; margin-bottom: 12px;
  }
  .metric-card .mvalue {
    font-size: 28px; font-weight: 700; font-variant-numeric: tabular-nums;
  }
  .metric-card .munit { font-size: 14px; color: var(--muted); font-weight: 400; }
  .metric-card .msub { font-size: 12px; color: var(--muted); margin-top: 6px; }

  /* Responsive */
  @media (max-width: 900px) {
    .stats-row { grid-template-columns: repeat(2, 1fr); }
    .providers { grid-template-columns: 1fr; }
    .metrics-row { grid-template-columns: 1fr; }
  }
  @media (max-width: 500px) {
    .stats-row { grid-template-columns: 1fr; }
    .container { padding: 16px; }
  }
</style>
</head>
<body>

<div class="header">
  <h1><span>ALP</span> Usage Dashboard</h1>
  <div class="status">
    <div class="dot"></div>
    <span id="status-text">Live — refreshing every 5s</span>
  </div>
</div>

<div class="container">

  <!-- Top stats -->
  <div class="stats-row">
    <div class="stat-card">
      <div class="label">Total Requests</div>
      <div class="value accent" id="total-calls">0</div>
      <div class="sub">inference calls served locally</div>
    </div>
    <div class="stat-card">
      <div class="label">Prompt Tokens</div>
      <div class="value" id="prompt-tokens">0</div>
      <div class="sub">input tokens processed</div>
    </div>
    <div class="stat-card">
      <div class="label">Completion Tokens</div>
      <div class="value" id="completion-tokens">0</div>
      <div class="sub">output tokens generated</div>
    </div>
    <div class="stat-card">
      <div class="label">Total Tokens</div>
      <div class="value" id="total-tokens">0</div>
      <div class="sub">tokens kept on-device</div>
    </div>
  </div>

  <!-- Cloud reference models: energy and compute for the same tokens -->
  <div class="providers-heading">The Same Tokens on Cloud Models</div>
  <div class="providers" id="providers"></div>

  <!-- Energy and FLOPs -->
  <div class="providers-heading">Energy &amp; Compute Avoided</div>
  <div class="metrics-row">
    <div class="metric-card">
      <div class="mheading" id="energy-heading">Energy Avoided</div>
      <div class="mvalue green" id="energy-joules">0 <span class="munit">J</span></div>
      <div class="msub" id="energy-kwh">0 kWh of cloud datacenter energy avoided</div>
    </div>
    <div class="metric-card">
      <div class="mheading" id="flops-heading">FLOPs Avoided</div>
      <div class="mvalue purple" id="flops-val">0 <span class="munit">FLOP</span></div>
      <div class="msub" id="flops-sub">cloud compute operations not needed</div>
    </div>
    <div class="metric-card">
      <div class="mheading">CO&#8322; Equivalent Saved</div>
      <div class="mvalue orange" id="co2-val">0 <span class="munit">g</span></div>
      <div class="msub" id="co2-sub">based on US grid avg 0.39 kg CO&#8322;/kWh</div>
    </div>
  </div>

</div>

<script>
function fmt(n) {
  if (n >= 1e15) return (n / 1e15).toFixed(2) + ' PetaFLOP';
  if (n >= 1e12) return (n / 1e12).toFixed(2) + ' TeraFLOP';
  if (n >= 1e9) return (n / 1e9).toFixed(2) + ' GigaFLOP';
  if (n >= 1e6) return (n / 1e6).toFixed(2) + ' MegaFLOP';
  if (n >= 1e3) return (n / 1e3).toFixed(1) + ' KiloFLOP';
  return n.toFixed(0) + ' FLOP';
}

const tokenFormat = new Intl.NumberFormat(undefined, {
  notation: 'compact', maximumFractionDigits: 1,
});
const countFormat = new Intl.NumberFormat();

// A token count in short form (1.2K, 4.5M); the exact count is the tooltip.
function setTokens(id, n) {
  const el = document.getElementById(id);
  el.textContent = tokenFormat.format(n || 0);
  el.title = countFormat.format(n || 0) + ' tokens';
}

function fmtEnergy(joules) {
  if (joules >= 3600000) return (joules / 3600000).toFixed(2) + ' kWh';
  if (joules >= 3600) return (joules / 3600).toFixed(2) + ' Wh';
  if (joules >= 1000) return (joules / 1000).toFixed(1) + ' kJ';
  return joules.toFixed(1) + ' J';
}

function fmtCO2(grams) {
  if (grams >= 1000) return (grams / 1000).toFixed(2) + ' kg';
  return grams.toFixed(1) + ' g';
}

async function refresh() {
  try {
    const resp = await fetch('/v1/usage');
    if (!resp.ok) return;
    const d = await resp.json();

    document.getElementById('total-calls')
      .textContent = countFormat.format(d.total_calls || 0);
    setTokens('prompt-tokens', d.total_prompt_tokens);
    setTokens('completion-tokens', d.total_completion_tokens);
    setTokens('total-tokens', d.total_tokens);

    const providers = d.per_provider || [];
    const grid = document.getElementById('providers');
    grid.replaceChildren(...providers.map(p => {
      const card = document.createElement('div');
      card.className = 'provider-card';
      const name = document.createElement('div');
      name.className = 'pname';
      name.textContent = p.label;
      const breakdown = document.createElement('div');
      breakdown.className = 'breakdown';
      for (const [label, value] of [
        ['Energy', fmtEnergy(p.energy_joules || 0)],
        ['Compute', fmt(p.flops || 0)],
      ]) {
        const item = document.createElement('div');
        const l = document.createElement('div');
        l.className = 'blabel';
        l.textContent = label;
        const v = document.createElement('div');
        v.className = 'bvalue';
        v.textContent = value;
        item.append(l, v);
        breakdown.append(item);
      }
      card.append(name, breakdown);
      return card;
    }));

    // Energy / FLOPs headline: the first reference model.
    const ref = providers[0] || {};
    const ej = ref.energy_joules || 0;
    const eWh = ref.energy_wh || 0;
    const fl = ref.flops || 0;
    if (ref.label) {
      document.getElementById('energy-heading')
        .textContent = 'Energy Avoided (vs ' + ref.label + ')';
      document.getElementById('flops-heading')
        .textContent = 'FLOPs Avoided (vs ' + ref.label + ')';
    }
    const co2 = (eWh / 1000) * 390; // grams CO2 (US grid avg 0.39 kg/kWh)

    document.getElementById('energy-joules').textContent = fmtEnergy(ej);
    document.getElementById('energy-kwh')
      .textContent = (eWh / 1000).toFixed(4) +
      ' kWh of cloud datacenter energy avoided';
    document.getElementById('flops-val').textContent = fmt(fl);
    document.getElementById('flops-sub')
      .textContent =
      'cloud compute operations not needed';
    document.getElementById('co2-val').textContent = fmtCO2(co2);

  } catch (e) {
    document.getElementById('status-text')
      .textContent = 'Connection error — retrying...';
  }
}

refresh();
setInterval(refresh, 5000);
</script>
</body>
</html>
"""


@dashboard_router.get("/dashboard", response_class=HTMLResponse)
async def dashboard():
    """Serve the usage dashboard page."""
    return HTMLResponse(content=DASHBOARD_HTML)


__all__ = ["dashboard_router"]
