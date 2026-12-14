import React, { useEffect, useMemo, useState, useCallback } from "https://esm.sh/react@18.3.1";
import { createRoot } from "https://esm.sh/react-dom@18.3.1/client";
import htm from "https://esm.sh/htm@3.1.1";
import { marked } from "https://esm.sh/marked@12.0.2";
import DOMPurify from "https://esm.sh/dompurify@3.1.6";

const html = htm.bind(React.createElement);
const KEY_SLOT = "tackleops.nimKey"; // sessionStorage only: gone when the tab closes

// ---------------------------------------------------------------------------- api
async function api(path, body, { key } = {}) {
  const headers = { "Content-Type": "application/json" };
  if (key) headers["X-NIM-API-Key"] = key;
  const res = await fetch(path, body === undefined ? { headers } : { method: "POST", headers, body: JSON.stringify(body) });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail ? (typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail)) : `HTTP ${res.status}`);
  return data;
}

const fmt = (n) => (n === null || n === undefined ? "–" : Number(n).toLocaleString("en-US"));
const md = (text) => ({ __html: DOMPurify.sanitize(marked.parse(text || "")) });

// ---------------------------------------------------------------------------- top bar
function TopBar({ stage, maxStage, onStage, run, onKey, hasKey, serverKey }) {
  const steps = ["Founder Task & PII Shield", "Human Governance Gate", "1-Call Production Export"];
  const cal = run?.checkpoint?.telemetry || {};
  const prod = run?.production;
  const calls = (cal.api_calls || 0) + (prod?.telemetry?.api_calls || 0);
  const tokens = (cal.total_tokens || 0) + (prod?.telemetry?.total_tokens || 0);
  const saved = prod?.scorecard?.minutes_saved_estimate;
  const replay = run?.mode === "replay";
  return html`
    <header class="bar">
      <div class="wordmark">Tackle<span>Ops</span></div>
      <nav class="rail">
        ${steps.map((label, i) => html`
          ${i > 0 && html`<span class="sep">→</span>`}
          <button class=${`step ${stage === i ? "on" : i < maxStage ? "done" : ""}`}
            style=${{ cursor: i <= maxStage ? "pointer" : "default", background: "none" }}
            disabled=${i > maxStage} onClick=${() => onStage(i)}>
            <b>${i < maxStage && stage !== i ? "✓" : i + 1}</b>${label}
          </button>`)}
      </nav>
      <div class="pill" title=${replay ? "Replay: calibration numbers are a hand-authored fixture with estimated tokens; no API call was made in this session." : "Live counters for this run"}>
        <span><i>API</i> <strong>${replay ? 0 : calls}</strong>${replay ? html`<i> (fixture ${calls})</i>` : ""}</span>
        <span><i>Tokens</i> <strong>${tokens ? (replay ? "~" : "") + fmt(tokens) : "–"}</strong></span>
        <span><strong>€0.00</strong></span>
        <span><i>Saved</i> <strong>${saved !== undefined ? `~${saved} min` : "–"}</strong></span>
      </div>
      <button class="btn keybtn" onClick=${onKey} title="Bring your own NVIDIA NIM key">
        <span style=${{ width: 8, height: 8, borderRadius: 9, background: hasKey || serverKey ? "var(--ok)" : "var(--ink-3)" }}></span>
        NIM API Key (BYOK)
      </button>
    </header>`;
}

function KeyModal({ onClose, value, onSave, serverKey }) {
  const [v, setV] = useState(value || "");
  return html`
    <div class="modal-bg" onClick=${onClose}>
      <div class="card modal" onClick=${(e) => e.stopPropagation()}>
        <h2>NVIDIA NIM API key</h2>
        <p class="muted" style=${{ margin: "6px 0 0" }}>
          Needed only for live calibration and live production runs. Free keys at
          <a href="https://build.nvidia.com" target="_blank" rel="noreferrer">build.nvidia.com</a>.
        </p>
        <input type="password" autocomplete="off" placeholder="nvapi-…" value=${v} onInput=${(e) => setV(e.target.value)} />
        <p class="faint" style=${{ fontSize: 12, margin: "0 0 14px" }}>
          Stored in this tab's sessionStorage only and sent as the <code>X-NIM-API-Key</code> header.
          The server uses it for that request and never stores or logs it.
          ${serverKey ? " The server also has its own key configured." : ""}
        </p>
        <div class="row spread">
          <button class="btn ghost" onClick=${() => { onSave(""); onClose(); }}>Forget key</button>
          <div class="row">
            <button class="btn" onClick=${onClose}>Cancel</button>
            <button class="btn primary" disabled=${!v.trim()} onClick=${() => { onSave(v.trim()); onClose(); }}>Save for this tab</button>
          </div>
        </div>
      </div>
    </div>`;
}

// ---------------------------------------------------------------------------- stage 1
function Masked({ lines }) {
  const parts = (line) => line.split(/(\[REDACTED_[A-Z]+\])/g).map((p, i) => (p.startsWith("[REDACTED_") ? html`<mark key=${i}>${p}</mark>` : p));
  return html`<pre class="preview mono">${lines.map((l, i) => html`<div key=${i}>${parts(l)}</div>`)}</pre>`;
}

function TaskStudio({ data, sel, setSel, custom, setCustom, onReplay, onLive, busy, canLive }) {
  const packs = data?.packs || [];
  const pack = packs.find((p) => p.task_id === sel);
  const preview = sel === "custom" ? custom.preview : pack?.pii_preview;
  const total = preview?.pii_redaction_count ?? 0;

  const onFile = async (file) => {
    if (!file) return;
    setCustom({ ...custom, csv: await file.text(), filename: file.name });
  };

  return html`
    <section>
      <div class="eyebrow">Stage 1</div>
      <h1>Founder Task & PII Shield</h1>
      <p class="lede">Pick a pack or paste your own CSV. Personal data is masked on this server before anything is sent to a model. The replay costs nothing; live calibration runs a free model against your task, critiques it with a larger one, and proposes harness rules for you to judge.</p>

      <div class="grid g4">
        ${packs.map((p) => html`
          <button key=${p.task_id} class=${`card pack ${sel === p.task_id ? "sel" : ""}`} onClick=${() => setSel(p.task_id)}>
            <span class="id">${p.task_id.split("/")[1]}</span>
            <span class="t">${p.title}</span>
            <span class="muted" style=${{ fontSize: 12.5 }}>${p.inputs.join(", ")} → <code>${p.output_name}</code></span>
            <span class="tags">
              <span class=${`tag ${p.grader === "check.py" ? "ok" : ""}`}>${p.grader || "no grader"}</span>
              ${p.replay_available ? html`<span class="tag ok">replay ready</span>` : html`<span class="tag">live only</span>`}
              <span class="tag">${p.pii_preview.pii_redaction_count} PII</span>
            </span>
          </button>`)}
        <div class=${`card pack custom ${sel === "custom" ? "sel" : ""}`} onClick=${() => setSel("custom")}>
          <span class="id">custom</span>
          <span class="t">Your own CSV</span>
          <textarea placeholder="Paste CSV here…" value=${custom.csv} onInput=${(e) => setCustom({ ...custom, csv: e.target.value, filename: custom.filename || "data.csv" })} onClick=${(e) => e.stopPropagation()}></textarea>
          <label class="tags" style=${{ cursor: "pointer" }} onClick=${(e) => e.stopPropagation()}>
            <span class="tag">upload .csv</span>
            <input type="file" accept=".csv,.tsv,.txt,.md" hidden onChange=${(e) => { setSel("custom"); onFile(e.target.files[0]); }} />
            ${custom.filename && custom.csv ? html`<span class="tag">${custom.filename}</span>` : ""}
            <span class="tag">live only</span>
          </label>
        </div>
      </div>

      <div class="card section shield">
        <div class="stat">
          <div class="eyebrow">GDPR PII shield</div>
          <div class="big">${total}</div>
          <div class="muted">${total === 1 ? "field" : "fields"} masked before model call</div>
          ${preview?.files?.[0]?.by_kind && html`
            <div class="tags" style=${{ marginTop: 10 }}>
              ${Object.entries(preview.files.reduce((a, f) => { Object.entries(f.by_kind).forEach(([k, v]) => (a[k] = (a[k] || 0) + v)); return a; }, {}))
                .map(([k, v]) => html`<span key=${k} class=${`tag ${v ? "warn" : ""}`}>${k} ${v}</span>`)}
            </div>`}
        </div>
        <div>
          ${preview?.files?.length
            ? preview.files.map((f) => html`<div key=${f.file}>
                <div class="faint mono" style=${{ padding: "10px 18px 0" }}>${f.file} · what leaves this machine</div>
                <${Masked} lines=${f.masked_preview} />
              </div>`)
            : html`<div class="preview faint">Select a pack or paste a CSV to preview the masked input.</div>`}
        </div>
      </div>

      <div class="row section">
        <button class="btn green" disabled=${busy || !pack?.replay_available || sel === "custom"} onClick=${onReplay}>
          ${busy === "replay" && html`<span class="spin"></span>`} Run Instant Demo Replay <small>0 credits</small>
        </button>
        <button class="btn primary" disabled=${busy || (!pack && !(sel === "custom" && custom.csv.trim()))} onClick=${onLive}
          title=${canLive ? "" : "Add a NIM API key first"}>
          ${busy === "live" && html`<span class="spin"></span>`} Calibrate Live with NVIDIA NIM <small>3 calls · free tier</small>
        </button>
        ${!canLive && html`<span class="faint" style=${{ fontSize: 12.5 }}>Live mode needs a NIM key (top right).</span>`}
        ${busy === "live" && html`<span class="faint">Baseline → critique → candidate on NVIDIA NIM; this can take a minute or two.</span>`}
      </div>
    </section>`;
}

// ---------------------------------------------------------------------------- stage 2
function Draft({ title, sub, text, checks, tone }) {
  const avail = checks?.available;
  const fails = (checks?.criteria || []).filter((c) => !c.pass);
  const passes = (checks?.criteria || []).filter((c) => c.pass);
  return html`
    <div class="card draft">
      <div class="draft-head">
        <div><h3>${title}</h3><div class="faint" style=${{ fontSize: 12 }}>${sub}</div></div>
        ${avail ? html`<span class=${`score ${fails.length ? "bad" : "ok"}`}>check.py ${checks.n_passed}/${checks.n_criteria}</span>` : html`<span class="tag">rubric task: no check.py</span>`}
      </div>
      ${avail && html`<div class="badges">
        ${fails.map((c) => html`<span key=${c.criterion} class="tag bad">✕ ${c.criterion}</span>`)}
        ${tone === "ok" || !fails.length ? passes.map((c) => html`<span key=${c.criterion} class="tag ok">✓ ${c.criterion}</span>`) : html`<span class="tag">${passes.length} passing</span>`}
      </div>`}
      <div class="md" dangerouslySetInnerHTML=${md(text)}></div>
    </div>`;
}

function UDiff({ text }) {
  const lines = (text || "").split("\n").filter((l, i, a) => i < a.length - 1 || l);
  return html`<pre class="udiff mono">${lines.map((l, i) => html`<div key=${i} class=${l.startsWith("+++") || l.startsWith("---") || l.startsWith("@@") ? "h" : l.startsWith("+") ? "a" : l.startsWith("-") ? "d" : ""}>${l || " "}</div>`)}</pre>`;
}

function DiffCard({ d, decision, setDecision, locked }) {
  const verdict = decision?.decision;
  const choose = (v) => setDecision(v === "edited" ? { decision: "edited", new_content: decision?.new_content ?? d.new_content ?? "" } : { decision: v });
  const final = locked ? d.decision : verdict;
  return html`
    <div class="card diff">
      <div class="diff-head">
        <div class="row">
          <span class="path">${d.file_path}</span>
          <span class=${`tag ${d.change_type === "added" ? "ok" : d.change_type === "removed" ? "bad" : "warn"}`}>${d.change_type}</span>
          <span class="faint mono">${d.id}</span>
        </div>
        <div class="seg" role="radiogroup" aria-label=${`Decision for ${d.file_path}`}>
          ${[["approved", "Approve"], ["edited", "Edit Rule"], ["rejected", "Reject"]].map(([v, label]) => html`
            <button key=${v} role="radio" aria-checked=${final === v} class=${`${v} ${final === v ? "on" : ""}`} disabled=${locked} onClick=${() => choose(v)}>${label}</button>`)}
        </div>
      </div>
      ${d.rationale && html`<div class="why"><b>Why the proposer wants this:</b> ${d.rationale}</div>`}
      <${UDiff} text=${d.unified_diff} />
      ${verdict === "edited" && !locked && html`
        <textarea class="edit" spellcheck="false" value=${decision.new_content} onInput=${(e) => setDecision({ decision: "edited", new_content: e.target.value })}></textarea>`}
    </div>`;
}

function Gate({ run, decisions, setDecisions, onCommit, busy }) {
  const cp = run.checkpoint;
  const locked = cp.status === "resolved";
  const remaining = cp.proposed_diffs.filter((d) => !decisions[d.id]).length;
  const counts = Object.values(decisions).reduce((a, d) => ((a[d.decision] = (a[d.decision] || 0) + 1), a), {});
  const tel = cp.telemetry || {};
  return html`
    <section>
      <div class="eyebrow">Stage 2 · ${run.task_id}</div>
      <h1>Human Governance Gate</h1>
      <p class="lede">The free model's draft and the calibrated draft, each graded by the task's own <code>check.py</code> on this server. Nothing reaches your harness until you rule on every proposed change.</p>
      ${run.mode === "replay" && html`<div class="note info" style=${{ marginBottom: 14 }}>Demo replay: both drafts and the proposed rules are a hand-authored fixture (no API call). The pass/fail badges were just computed by running <code>check.py</code>; token counts are estimates.</div>`}

      <div class="grid g2">
        <${Draft} title="Base Free Model Draft" sub=${`${(tel.models_used || [])[0] || "executor"} · stock harness`} text=${cp.baseline_output} checks=${cp.baseline_checks} tone="bad" />
        <${Draft} title="Calibrated Candidate Draft" sub="same model · proposed harness" text=${cp.candidate_output} checks=${cp.candidate_checks} tone="ok" />
      </div>

      <div class="section row spread">
        <div><h2>Harness Diff Inspector</h2><div class="muted">${cp.proposed_diffs.length} proposed changes · ${tel.api_calls ?? "–"} calibration calls · ${tel.models_used?.join(" + ") || ""}</div></div>
        ${!locked && html`<div class="row">
          <button class="btn ghost" onClick=${() => setDecisions(Object.fromEntries(cp.proposed_diffs.map((d) => [d.id, { decision: "approved" }])))}>Approve all</button>
          <button class="btn ghost" onClick=${() => setDecisions({})}>Clear</button>
        </div>`}
      </div>
      <div class="grid" style=${{ marginTop: 12 }}>
        ${cp.proposed_diffs.map((d) => html`<${DiffCard} key=${d.id} d=${d} decision=${decisions[d.id]} locked=${locked}
          setDecision=${(v) => setDecisions({ ...decisions, [d.id]: v })} />`)}
      </div>

      <div class="card gatebar">
        <div>
          ${locked
            ? html`<span class="lock open mono">✓ Resolved by ${cp.reviewer || "founder"} · ${cp.resolved_at}</span>`
            : html`<span class=${`lock ${remaining ? "" : "open"}`}>${remaining ? `🔒 Resolve ${remaining} remaining rule${remaining > 1 ? "s" : ""} to unlock` : "✓ Every rule has a human decision"}</span>`}
          <div class="faint" style=${{ fontSize: 12 }}>${["approved", "edited", "rejected"].map((k) => `${counts[k] || 0} ${k}`).join(" · ")}</div>
        </div>
        <button class="btn green" disabled=${locked || remaining > 0 || busy} onClick=${onCommit}>
          ${busy === "commit" && html`<span class="spin"></span>`} Commit & Export Production Harness
        </button>
      </div>
    </section>`;
}

// ---------------------------------------------------------------------------- stage 3
function Production({ run, onRun, busy, canLive }) {
  const p = run.production;
  const sc = p?.scorecard;
  const row = (label, c) => html`<tr><td>${label}</td><td class="n">${c?.available ? `${c.n_passed}/${c.n_criteria}` : "–"}</td>
    <td>${c?.available ? html`<span class=${`tag ${c.n_passed === c.n_criteria ? "ok" : "bad"}`}>${c.n_passed === c.n_criteria ? "all checks pass" : `${c.n_criteria - c.n_passed} failing`}</span>` : html`<span class="tag">rubric</span>`}</td></tr>`;
  const dl = (kind, label) => html`<a class="btn" href=${`/api/export/${run.run_id}?kind=${kind}`} download>${label}</a>`;
  const live = run.mode === "live";
  return html`
    <section>
      <div class="eyebrow">Stage 3 · ${run.task_id}</div>
      <h1>1-Call Production Export</h1>
      <p class="lede">The approved harness is frozen. Each future input costs one NVIDIA NIM call, then the same deterministic checks run locally.</p>
      <div class="row">
        <button class="btn primary" disabled=${busy || (live && !canLive)} onClick=${onRun}>
          ${busy === "prod" && html`<span class="spin"></span>`} Run Frozen Harness <small>${live ? "1 API call" : "replay · 0 calls"}</small>
        </button>
        ${dl("report", "↓ Markdown Report")} ${dl("harness", "↓ Exported Harness (.zip)")} ${dl("audit", "↓ Governance Audit Log (.json)")}
      </div>
      ${p && html`
        ${p.note && html`<div class=${`note ${live ? "info" : ""} section`}>${p.note}</div>`}
        <div class="grid g4 section">
          <div class="card metric"><div class="eyebrow">Production calls</div><div class="v">${sc.production_api_calls}</div><div class="s">vs ${sc.calibration_api_calls ?? "–"} to calibrate</div></div>
          <div class="card metric"><div class="eyebrow">Tokens per input</div><div class="v">${live ? "" : "~"}${fmt(sc.production_tokens)}</div><div class="s">${sc.token_counts}</div></div>
          <div class="card metric"><div class="eyebrow">Cost</div><div class="v">€0.00</div><div class="s">NVIDIA NIM free endpoints</div></div>
          <div class="card metric"><div class="eyebrow">Time saved</div><div class="v">~${sc.minutes_saved_estimate} min</div><div class="s">assumes ${sc.manual_minutes_assumed} min by hand · ${sc.machine_seconds}s machine</div></div>
        </div>
        <div class="grid g2 section">
          <div class="card">
            <table class="sc"><thead><tr><th>Draft</th><th>check.py</th><th>Verdict</th></tr></thead>
              <tbody>${row("Base free model", sc.baseline)}${row("Calibrated candidate", sc.candidate)}${row("Production (frozen harness)", sc.production)}</tbody></table>
          </div>
          <div class="card draft">
            <div class="draft-head"><h3>${p.output_name}</h3>${p.checks?.available && html`<span class=${`score ${p.checks.n_passed === p.checks.n_criteria ? "ok" : "bad"}`}>check.py ${p.checks.n_passed}/${p.checks.n_criteria}</span>`}</div>
            <div class="md" dangerouslySetInnerHTML=${md(p.output)}></div>
          </div>
        </div>`}
    </section>`;
}

// ---------------------------------------------------------------------------- app
function App() {
  const [data, setData] = useState(null);
  const [sel, setSel] = useState("reports/03-competitor-pricing");
  const [custom, setCustom] = useState({ csv: "", filename: "", preview: null });
  const [run, setRun] = useState(null);
  const [decisions, setDecisions] = useState({});
  const [stage, setStage] = useState(0);
  const [busy, setBusy] = useState("");
  const [err, setErr] = useState("");
  const [key, setKey] = useState(() => sessionStorage.getItem(KEY_SLOT) || "");
  const [modal, setModal] = useState(false);

  useEffect(() => { api("/api/packs").then(setData).catch((e) => setErr(e.message)); }, []);
  useEffect(() => {
    if (!custom.csv.trim()) return setCustom((c) => (c.preview ? { ...c, preview: null } : c));
    const t = setTimeout(() => api("/api/pii/preview", { text: custom.csv, filename: custom.filename || "data.csv" })
      .then((preview) => setCustom((c) => ({ ...c, preview }))).catch((e) => setErr(e.message)), 300);
    return () => clearTimeout(t);
  }, [custom.csv, custom.filename]);

  const saveKey = (v) => { v ? sessionStorage.setItem(KEY_SLOT, v) : sessionStorage.removeItem(KEY_SLOT); setKey(v); };
  const canLive = Boolean(key || data?.server_key_configured);
  const maxStage = !run ? 0 : run.checkpoint.status !== "resolved" ? 1 : 2;

  const guard = useCallback(async (tag, fn) => {
    setBusy(tag); setErr("");
    try { await fn(); } catch (e) { setErr(e.message); } finally { setBusy(""); }
  }, []);

  const calibrate = (replay) => guard(replay ? "replay" : "live", async () => {
    if (!replay && !canLive) { setModal(true); throw new Error("Add an NVIDIA NIM key to calibrate live."); }
    const body = sel === "custom"
      ? { replay: false, custom_csv: custom.csv, custom_filename: custom.filename || "data.csv" }
      : { task_id: sel, replay };
    const r = await api("/api/calibrate", body, { key });
    setRun(r); setDecisions({}); setStage(1); window.scrollTo(0, 0);
  });
  const commit = () => guard("commit", async () => {
    const r = await api("/api/governance/resolve", { run_id: run.run_id, decisions });
    setRun(r); setStage(2); window.scrollTo(0, 0);
  });
  const produce = () => guard("prod", async () => {
    setRun(await api("/api/production/run", { run_id: run.run_id }, { key }));
  });

  return html`
    <${TopBar} stage=${stage} maxStage=${maxStage} onStage=${setStage} run=${run} onKey=${() => setModal(true)} hasKey=${!!key} serverKey=${data?.server_key_configured} />
    <main>
      ${!data && !err && html`<p class="faint">Loading packs…</p>`}
      ${data && stage === 0 && html`<${TaskStudio} data=${data} sel=${sel} setSel=${setSel} custom=${custom} setCustom=${setCustom}
        onReplay=${() => calibrate(true)} onLive=${() => calibrate(false)} busy=${busy} canLive=${canLive} />`}
      ${run && stage === 1 && html`<${Gate} run=${run} decisions=${decisions} setDecisions=${setDecisions} onCommit=${commit} busy=${busy} />`}
      ${run && stage === 2 && html`<${Production} run=${run} onRun=${produce} busy=${busy} canLive=${canLive} />`}
    </main>
    ${modal && html`<${KeyModal} value=${key} onSave=${saveKey} onClose=${() => setModal(false)} serverKey=${data?.server_key_configured} />`}
    ${err && html`<div class="err" role="alert"><button onClick=${() => setErr("")} aria-label="Dismiss">✕</button>${err}</div>`}`;
}

createRoot(document.getElementById("root")).render(html`<${App} />`);
