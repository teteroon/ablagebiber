const tabs = ["Übersicht","Verlauf","Statistik","Absender","Werkzeuge","Fehler"];
const ids = ["uebersicht","verlauf","statistik","adressaten","werkzeuge","fehler"];
const tabIcons = ["home","history","chart","bank","tool","alert"];
let cur = "uebersicht", st = {}, inst = [];
const $ = s => document.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const fmt = ts => ts ? new Date(ts*1000).toLocaleString("de-DE",{dateStyle:"short",timeStyle:"short"}) : "–";
const pth = v => esc(v).replace(/([\/_])/g, "$1<wbr>");  // Umbruch bevorzugt an / und _
const ic = n => `<svg class="i"><use href="#i-${n}"/></svg>`;
const empty = (cols, t="Noch keine Einträge") => `<tr><td colspan="${cols}" class="empty">${t}</td></tr>`;
const OUT = {sorted:["einsortiert","ok"], kept:["belassen","ok"], reclassified:["neu eingeordnet","ok"], proposed:["Vorschlag","warn"], duplicate:["Duplikat",""], unprocessable:["nicht lesbar","err"], error:["Fehler","err"]};
const REASONS = {sonstiges:"Typ „Sonstiges“", typ_uneinig:"Typ uneinig", kein_absender:"kein Absender", kein_datum:"kein Datum", datum_unsicher:"Datum unsicher", absender_unbekannt:"Absender unbekannt"};
function reviewTag(c){ if(!c?.needs_review) return ""; const r = (c.review_reasons || []).map(x => REASONS[x] || String(x).replace(/_/g, " ")); return ` <span class="tag rev" title="${esc(r.join(", "))}">prüfen${r.length ? ": " + esc(r.join(", ")) : ""}</span>`; }
function outcomeTag(o){ const v = String(o ?? ""); if(!v) return ""; const [t, c] = OUT[v] || [v, /fehl|error|fail/i.test(v) ? "err" : ""]; return `<span class="tag ${c}" title="${esc(v)}">${esc(t)}</span>`; }
let toastT;
function toast(msg, err){ const t = $("#toast"); t.textContent = msg; t.className = "show" + (err ? " err" : ""); clearTimeout(toastT); toastT = setTimeout(()=>t.className = err ? "err" : "", err ? 6000 : 2500); }
async function api(p, body){ const r = await fetch(p, body ? {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(body)} : {}); if(!r.ok){ let t = await r.text(); try { const j = JSON.parse(t); t = j.error || j.message || t; } catch(_){} throw new Error((t || r.statusText || ("HTTP "+r.status)).slice(0, 200)); } return r.json(); }
async function act(fn, ok){ try { await fn(); if(ok) toast(ok); } catch(e){ toast("Fehler: " + e.message, true); } }
function nav(){ $("#nav").innerHTML = tabs.map((t,i)=>`<button class="${ids[i]===cur?"active":""}" data-act="show" data-arg="${ids[i]}">${ic(tabIcons[i])}${t}</button>`).join(""); }
function show(id){ cur=id; ids.forEach(i=>$("#t-"+i).classList.toggle("hidden", i!==id)); nav(); load(); }
function pill(el, text, cls){ el.textContent=text; el.className="pill "+(cls||""); }
function kpi(icon, label, value, color){ const big = typeof value === "number" || /^[\d.,]+ ?(s|%)?$/.test(String(value)); return `<div class="card kpi" style="${color?`--c:${color}`:""}"><div class="ic">${ic(icon)}</div><div><div class="lb">${label}</div><div class="v ${big?"big":""}">${big?value:esc(value)}</div></div></div>`; }
function bars(el, rows, k, v){ const max = Math.max(1,...rows.map(r=>r[v])); el.innerHTML = rows.map(r=>`<div class="brow"><span title="${esc(r[k])}">${esc(r[k])}</span><div class="bar"><div style="width:${100*r[v]/max}%"></div></div><span class="n">${r[v]}</span></div>`).join("") || '<div class="empty">Noch keine Daten</div>'; }
const STORAGE = {local:"Ordner", google_drive:"Google Drive", mac_bridge:"iCloud (Mac)"};
const OK = "#7AD8B6", WARN = "#E8C27A", ERR = "#F08A80";
async function loadStatus(){
  st = await api("api/status");
  pill($("#mode"), st.mode==="live"?"Live":"Schattenmodus", st.mode==="live"?"ok":"warn");
  pill($("#state"), st.state, st.storage_ok && st.llm_ok ? "ok" : "err");
  $("#pausebtn").innerHTML = st.paused ? ic("play")+"Fortsetzen" : ic("pause")+"Pause";
  $("#cards").innerHTML = [
    kpi("check", "Heute verarbeitet", st.processed_today),
    kpi("queue", "Warteschlange", st.queue, st.queue > 0 ? WARN : null),
    kpi("alert", "Fehler heute", st.errors_today, st.errors_today > 0 ? ERR : null),
    kpi("doc", "Unterlagen im Index", st.index_files),
    kpi("hand", "Zurückgehalten", st.held ?? 0, st.held > 0 ? WARN : null),
    kpi("cloud", "Noch nicht geladen", st.placeholders ?? 0, st.placeholders > 0 ? WARN : null),
    kpi("link", "Ablage", (STORAGE[st.storage] || st.storage) + " · " + (st.storage_ok ? "verbunden" : "offline"), st.storage_ok ? OK : ERR),
    kpi("chip", "LLM", (st.llm_ok?"bereit":"nicht bereit")+" · "+(st.llm_model ?? ""), st.llm_ok ? OK : ERR),
    kpi("db", "Tokens diesen Monat", (st.tokens_month ?? 0).toLocaleString("de-DE") + (st.token_limit ? " / " + st.token_limit.toLocaleString("de-DE") : "")),
    kpi("worker", "Personen", st.persons ?? 0, st.persons ? null : WARN),
    kpi("tag", "Version", st.version+" · Prompt "+st.prompt_version),
  ].join("");
  $("#lasterror").textContent = st.last_error || "";
  $("#lasterror").classList.toggle("hidden", !st.last_error);
  const held = heldItems = (st.held_items || []).slice().reverse();
  $("#heldbox").classList.toggle("hidden", !(st.held > 0));
  $("#heldcount").textContent = st.held > held.length ? `${held.length} von ${st.held}` : "";
  $("#held").innerHTML = "<tr><th>Seit</th><th>Datei</th><th>Grund</th><th></th></tr>" + held.map((h,i)=>`<tr><td>${fmt(h.ts)}</td><td><span class="cl" title="${esc(h.path)}">${pth(h.path)}</span></td><td><span class="muted">${esc(h.reason)}</span></td><td class="ra"><button class="btn sec sm" data-act="releaseHeld" data-arg="${i}">${ic("refresh")}Erneut verarbeiten</button></td></tr>`).join("");
}
let busy = false, again = false;
async function load(){
  if(busy){ again = true; return; } busy = true;
  const rk = tr => tr.closest("table").id + "|" + tr.cells[0]?.textContent + "|" + tr.cells[1]?.textContent;
  const open = new Set([...document.querySelectorAll("tr.open")].map(rk));
  try { await loadTab(); } catch(e){ console.warn("Ablagebiber", e); } finally {
    if(open.size) document.querySelectorAll("tr").forEach(tr => { if(tr.cells.length > 1 && open.has(rk(tr))) tr.classList.add("open"); });
    busy = false; if(again){ again = false; load(); } }
}
async function loadTab(){
  try { await loadStatus(); } catch(e){ pill($("#state"), "nicht erreichbar", "err"); }
  if(cur==="uebersicht"){ const r = await api("api/recent"); $("#recent").innerHTML = "<tr><th>Zeit</th><th>Datei</th><th>Ergebnis</th><th>Ziel / Hinweis</th></tr>" + (r.map(x=>`<tr><td>${fmt(x.ts)}</td><td><span class="cl" title="${esc(x.file)}">${pth(x.file)}</span></td><td>${outcomeTag(x.outcome)}${x.classification?` <span class="muted">${Math.round(100*x.classification.confidence)}%</span>`:""}${reviewTag(x.classification)}</td><td><span class="cl" title="${esc(x.target||"")}">${pth(x.target||"")} <span class="muted">${esc(x.detail||"")}</span></span></td></tr>`).join("") || empty(4)); }
  if(cur==="verlauf"){ const r = await api("api/runs"); $("#runs").innerHTML = "<tr><th>Zeit</th><th>Datei</th><th>Ziel</th><th>Typ</th><th>Konf.</th><th>Dauer</th><th>Ergebnis</th></tr>" + (r.map(x=>`<tr><td>${fmt(x.ts)}</td><td><span class="cl" title="${esc(x.file)}">${pth(x.file)}</span></td><td><span class="cl" title="${esc(x.target)}">${pth(x.target)}</span></td><td>${esc(x.doc_type)}</td><td>${x.confidence!=null?Math.round(100*x.confidence)+"%":""}${x.escalated?` <span title="eskaliert" style="color:var(--warn)">↑</span>`:""}</td><td>${x.total_s?Math.round(x.total_s)+" s":""}</td><td>${outcomeTag(x.outcome)} <span class="muted">${esc({shadow:"Schatten", live:"Live"}[x.mode] ?? x.mode)}</span></td></tr>`).join("") || empty(7)); }
  if(cur==="statistik"){ const s = await api("api/stats"); $("#statcards").innerHTML = [kpi("db","Gesamt",s.runs_total), kpi("check","Heute",s.runs_today), kpi("clock","Ø Dauer",Math.round(s.avg_total_s)+" s"), kpi("up","Eskalationsquote",Math.round(100*s.escalation_rate)+" %")].join(""); bars($("#byfolder"), s.by_folder, "folder","c"); bars($("#bymonth"), s.by_month.slice().reverse(), "m","c"); bars($("#topinst"), s.top_institutions, "name","doc_count"); }
  if(cur==="adressaten"){ inst = await api("api/institutions"); if(!document.activeElement?.closest?.("#inst")) renderInst(); }
  if(cur==="werkzeuge"){ const g = st.storage === "google_drive";
    $("#gdrive").classList.toggle("hidden", !g);
    $("#gdstate").textContent = st.gdrive_connected ? "verbunden" : "noch nicht verbunden"; }
  if(cur==="fehler"){ const r = await api("api/errors"); $("#errors").innerHTML = "<tr><th>Zeit</th><th>Datei</th><th>Art</th><th>Meldung</th></tr>" + (r.map(x=>`<tr><td>${fmt(x.ts)}</td><td><span class="cl" title="${esc(x.file)}">${pth(x.file)}</span></td><td><span class="tag err">${esc(x.error_class)}</span></td><td><span class="cl" title="${esc(x.message)}">${esc(x.message)}</span></td></tr>`).join("") || empty(4, "Keine Fehler")); }
}
const edits = {};  // ungespeicherte Änderungen je Adressat, überleben Refresh und Suche
document.addEventListener("input", e => { const tr = e.target.closest?.("#inst tr[data-id]"); if(tr){ const id = +tr.dataset.id; edits[id] = ["n","a","r"].map(k => $("#"+k+id).value); tr.classList.add("dirty"); } });
function renderInst(){ const q = ($("#instq").value||"").toLowerCase(); const rows = inst.filter(i=>!q || i.name.toLowerCase().includes(q) || i.aliases.join(" ").toLowerCase().includes(q));
  $("#instcount").textContent = `${rows.length} von ${inst.length}`;
  $("#inst").innerHTML = "<tr><th>ID</th><th>Name</th><th>Aliases</th><th>Rollen</th><th>Dok.</th><th></th></tr>" + (rows.map(i=>`<tr data-id="${i.id}" class="${edits[i.id]?"dirty":""}"><td>${i.id}</td><td data-l="Name"><input value="${esc(i.name)}" id="n${i.id}"></td><td data-l="Aliases"><input value="${esc(i.aliases.join("; "))}" id="a${i.id}"></td><td data-l="Rollen"><input value="${esc(i.roles.join("; "))}" id="r${i.id}"></td><td>${i.doc_count}</td><td><button class="btn sec sm" data-act="saveInst" data-arg="${i.id}">Speichern</button></td></tr>`).join("") || empty(6, "Keine Treffer"));
  Object.entries(edits).forEach(([id, v]) => { if($("#n"+id)) ["n","a","r"].forEach((k, j) => $("#"+k+id).value = v[j]); }); }
document.addEventListener("click", e => { if(e.target.closest("button, a, input")) return; const tr = e.target.closest("tr"); if(tr?.querySelector(".cl")) tr.classList.toggle("open"); });
let heldItems = [];
async function releaseHeld(i){ const h = heldItems[i]; if(!h) return;
  if(!confirm(`„${h.path}“ erneut verarbeiten? Das schon abgelegte PDF bekommt dabei gegebenenfalls das Tag „Duplikat?“.`)) return;
  await act(async()=>{ const r = await api("api/held/release", {path:h.path}); if(!r.released) throw new Error("Eintrag nicht mehr vorhanden"); }, "Freigegeben, wird neu verarbeitet"); setTimeout(load, 800); }
async function saveInst(id){ const sp = v => v.split(";").map(s=>s.trim()).filter(Boolean); await act(async()=>{ await api("api/institutions", {id, name:$("#n"+id).value.trim(), aliases:sp($("#a"+id).value), roles:sp($("#r"+id).value)}); document.activeElement?.blur?.(); delete edits[id]; }, "Gespeichert"); load(); }
async function merge(){ const keep = +$("#mkeep").value, drop = +$("#mdrop").value;
  if(!keep || !drop || keep === drop) return toast("Bitte zwei verschiedene IDs angeben", true);
  const k = inst.find(i=>i.id===keep), d = inst.find(i=>i.id===drop);
  if(!confirm(`„${d?.name ?? "ID "+drop}“ in „${k?.name ?? "ID "+keep}“ aufgehen lassen? Das lässt sich nicht rückgängig machen.`)) return;
  await act(async()=>{ await api("api/institutions/merge", {keep, drop}); $("#mkeep").value = $("#mdrop").value = ""; }, "Zusammengeführt"); load(); }
async function ctl(action){ await act(()=>api("api/control", {action}), {tick:"Prüfung angestoßen", reindex:"Neu einlesen gestartet", retry_failed:"Wird erneut versucht", pause:"Pausiert", resume:"Läuft wieder"}[action]); setTimeout(load, 800); }
async function togglePause(){ await ctl(st.paused ? "resume" : "pause"); }
async function gdAuth(){ await act(async()=>{ const r = await api("api/gdrive/auth", {}); const a = $("#gdlink"); a.href = r.url; a.classList.remove("hidden"); }); }
async function gdConnect(){ await act(async()=>{ await api("api/gdrive/connect", {url:$("#gdurl").value}); $("#gdurl").value = ""; $("#gdlink").classList.add("hidden"); }, "Google Drive verbunden"); setTimeout(load, 800); }
async function retryFailed(){ await ctl("retry_failed"); }
nav(); load();
// Im Hintergrund nicht abfragen (schont HA und Akku), beim Zurückkommen sofort aktualisieren.
setInterval(() => { if(!document.hidden) load(); }, 5000);
document.addEventListener("visibilitychange", () => { if(!document.hidden) load(); });

// Keine Inline-Handler (CSP script-src 'self'); Aktionen per Ereignis-Delegation.
const ACTS = {ctl, togglePause, merge, show, releaseHeld, saveInst, gdAuth, gdConnect, retryFailed};
const num = v => (v !== undefined && /^-?\d+$/.test(v)) ? Number(v) : v;
document.addEventListener("click", e => {
  const el = e.target.closest("[data-act]");
  if (!el || !ACTS[el.dataset.act]) return;
  if (el.tagName === "A") e.preventDefault();
  ACTS[el.dataset.act](num(el.dataset.arg));
});
document.addEventListener("input", e => {
  const el = e.target.closest("[data-input]");
  if (el && el.dataset.input === "renderInst") renderInst();
});
