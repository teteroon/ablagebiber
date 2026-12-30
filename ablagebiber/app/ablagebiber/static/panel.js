const tabs = ["Übersicht","Prüfen","Gelernt","Verlauf","Statistik","Absender","Werkzeuge","Fehler"];
const ids = ["uebersicht","pruefen","gelernt","verlauf","statistik","adressaten","werkzeuge","fehler"];
const tabIcons = ["home","check","learn","history","chart","bank","tool","alert"];
let cur = "uebersicht", st = {}, inst = [];
const $ = s => document.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const fmt = ts => ts ? new Date(ts*1000).toLocaleString("de-DE",{dateStyle:"short",timeStyle:"short"}) : "–";
const pth = v => esc(v).replace(/([\/_])/g, "$1<wbr>");  // Umbruch bevorzugt an / und _
const ic = n => `<svg class="i"><use href="#i-${n}"/></svg>`;
const empty = (cols, t="Noch keine Einträge") => `<tr><td colspan="${cols}" class="empty">${t}</td></tr>`;
const OUT = {sorted:["einsortiert","ok"], kept:["belassen","ok"], reclassified:["neu eingeordnet","ok"], proposed:["Vorschlag","warn"], duplicate:["Duplikat",""], unprocessable:["nicht lesbar","err"], error:["Fehler","err"]};
const REASONS = {sonstiges:"Typ „Sonstiges“", typ_uneinig:"Typ uneinig", kein_absender:"kein Absender", kein_datum:"kein Datum", datum_unsicher:"Datum unsicher", absender_unbekannt:"Absender neu", absender_aus_bild:"Absender aus dem Bild gelesen", datum_aus_bild:"Datum aus dem Bild gelesen", person_aus_bild:"Person aus dem Bild gelesen", person_aus_anrede:"Person aus der Anrede", typ_gegen_schluesselwoerter:"Typ passt nicht zum Text", behoerde_unbelegt:"Behörde nicht belegt", kein_dokument:"kein Dokument erkannt", duplikat:"mögliches Duplikat"};
const why = x => REASONS[x] || String(x).replace(/_/g, " ");
const STATUS = {bestaetigt:["geprüft","ok"], korrigiert:["korrigiert","ok"], zurueckgenommen:["zurückgenommen",""]};
const statusTag = s => STATUS[s] ? ` <span class="tag ${STATUS[s][1]}">${STATUS[s][0]}</span>` : "";
const editBtn = (id, s) => id && s !== "zurueckgenommen" ? `<button class="btn sec sm" data-act="openEdit" data-arg="${id}">${ic("edit")}Ändern</button>` : "";
function reviewTag(c){ if(!c?.needs_review) return ""; const r = (c.review_reasons || []).map(why); return ` <span class="tag rev" title="${esc(r.join(", "))}">prüfen${r.length ? ": " + esc(r.join(", ")) : ""}</span>`; }
function outcomeTag(o){ const v = String(o ?? ""); if(!v) return ""; const [t, c] = OUT[v] || [v, /fehl|error|fail/i.test(v) ? "err" : ""]; return `<span class="tag ${c}" title="${esc(v)}">${esc(t)}</span>`; }
let toastT;
function toast(msg, err){ const t = $("#toast"); t.textContent = msg; t.className = "show" + (err ? " err" : ""); clearTimeout(toastT); toastT = setTimeout(()=>t.className = err ? "err" : "", err ? 6000 : 2500); }
async function api(p, body){ const r = await fetch(p, body ? {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(body)} : {}); if(!r.ok){ let t = await r.text(); try { const j = JSON.parse(t); t = j.error || j.message || t; } catch(_){} throw new Error((t || r.statusText || ("HTTP "+r.status)).slice(0, 200)); } return r.json(); }
async function act(fn, ok){ try { await fn(); if(ok) toast(ok); } catch(e){ toast("Fehler: " + e.message, true); } }
function nav(){ $("#nav").innerHTML = tabs.map((t,i)=>`<button class="${ids[i]===cur?"active":""}" data-act="show" data-arg="${ids[i]}">${ic(tabIcons[i])}${t}${ids[i]==="pruefen" && st.review ? `<span class="badge">${st.review}</span>` : ""}</button>`).join(""); }
function show(id){ cur=id; ids.forEach(i=>$("#t-"+i).classList.toggle("hidden", i!==id)); nav(); load(); }
function pill(el, text, cls){ el.textContent=text; el.className="pill "+(cls||""); }
function kpi(icon, label, value, color){ const big = typeof value === "number" || /^[\d.,]+ ?(s|%)?$/.test(String(value)); return `<div class="card kpi" style="${color?`--c:${color}`:""}"><div class="ic">${ic(icon)}</div><div><div class="lb">${label}</div><div class="v ${big?"big":""}">${big?value:esc(value)}</div></div></div>`; }
function bars(el, rows, k, v){ const max = Math.max(1,...rows.map(r=>r[v])); el.innerHTML = rows.map(r=>`<div class="brow"><span title="${esc(r[k])}">${esc(r[k])}</span><div class="bar"><div style="width:${100*r[v]/max}%"></div></div><span class="n">${r[v]}</span></div>`).join("") || '<div class="empty">Noch keine Daten</div>'; }
const STORAGE = {local:"Ordner", google_drive:"Google Drive", onedrive:"OneDrive", mac_bridge:"Mac-Bridge", windows_bridge:"Windows-Bridge"};
const OK = "#7AD8B6", WARN = "#E8C27A", ERR = "#F08A80";
async function loadStatus(){
  st = await api("api/status");
  nav(); renderSetup();
  pill($("#mode"), st.mode==="live"?"Live":"Schattenmodus", st.mode==="live"?"ok":"warn");
  pill($("#state"), st.state, st.storage_ok && st.llm_ok ? "ok" : "err");
  $("#pausebtn").innerHTML = st.paused ? ic("play")+"Fortsetzen" : ic("pause")+"Pause";
  $("#cards").innerHTML = [
    kpi("check", "Heute verarbeitet", st.processed_today),
    kpi("queue", "Warteschlange", st.queue, st.queue > 0 ? WARN : null),
    kpi("check", "Bitte prüfen", st.review ?? 0, st.review > 0 ? WARN : null),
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
  if(cur==="uebersicht"){ const r = await api("api/recent"); $("#recent").innerHTML = "<tr><th>Zeit</th><th>Datei</th><th>Ergebnis</th><th>Ziel / Hinweis</th><th></th></tr>" + (r.map(x=>`<tr><td>${fmt(x.ts)}</td><td><span class="cl" title="${esc(x.file)}">${pth(x.file)}</span></td><td>${outcomeTag(x.outcome)}${x.classification?` <span class="muted">${Math.round(100*x.classification.confidence)}%</span>`:""}${x.status ? statusTag(x.status) : ""}${x.review === false ? "" : reviewTag(x.classification)}</td><td><span class="cl" title="${esc(x.target||"")}">${pth(x.target||"")} <span class="muted">${esc(x.detail||"")}</span></span></td><td class="ra">${editBtn(x.doc_id, x.status)}</td></tr>`).join("") || empty(5)); }
  if(cur==="pruefen") await loadReview();
  if(cur==="gelernt"){ const r = await api("api/rules"); $("#rules").innerHTML = "<tr><th>Seit</th><th>Wenn</th><th>Dann</th><th>Benutzt</th><th></th></tr>" + (r.map(x=>`<tr><td>${fmt(x.created_at)}</td><td>${esc(x.wenn)}</td><td>${esc(x.dann)}</td><td>${x.hits ? x.hits + "-mal" : "noch nie"}</td><td class="ra"><button class="btn sec sm" data-act="forgetRule" data-arg="${x.id}">Löschen</button></td></tr>`).join("") || empty(5, "Noch nichts gelernt")); }
  if(cur==="verlauf"){ const r = await api("api/runs"); $("#runs").innerHTML = "<tr><th>Zeit</th><th>Datei</th><th>Ziel</th><th>Typ</th><th>Konf.</th><th>Dauer</th><th>Ergebnis</th><th></th></tr>" + (r.map(x=>`<tr><td>${fmt(x.ts)}</td><td><span class="cl" title="${esc(x.file)}">${pth(x.file)}</span></td><td><span class="cl" title="${esc(x.target)}">${pth(x.target)}</span></td><td>${esc(x.doc_type)}</td><td>${x.confidence!=null?Math.round(100*x.confidence)+"%":""}${x.escalated?` <span title="eskaliert" style="color:var(--warn)">↑</span>`:""}</td><td>${x.total_s?Math.round(x.total_s)+" s":""}</td><td>${outcomeTag(x.outcome)} <span class="muted">${esc({shadow:"Schatten", live:"Live"}[x.mode] ?? x.mode)}</span>${statusTag(x.status)}</td><td class="ra">${editBtn(x.doc_id, x.status)}</td></tr>`).join("") || empty(8)); }
  if(cur==="statistik"){ const s = await api("api/stats"); $("#statcards").innerHTML = [kpi("db","Gesamt",s.runs_total), kpi("check","Heute",s.runs_today), kpi("clock","Ø Dauer",Math.round(s.avg_total_s)+" s"), kpi("up","Eskalationsquote",Math.round(100*s.escalation_rate)+" %")].join(""); bars($("#byfolder"), s.by_folder, "folder","c"); bars($("#bymonth"), s.by_month.slice().reverse(), "m","c"); bars($("#topinst"), s.top_institutions, "name","doc_count"); }
  if(cur==="adressaten"){ inst = await api("api/institutions"); if(!document.activeElement?.closest?.("#inst")) renderInst(); }
  if(cur==="werkzeuge"){ for(const [box, state, kind] of [["#gdrive","#gdstate","google_drive"], ["#onedrive","#odstate","onedrive"]]){
    $(box).classList.toggle("hidden", st.storage !== kind);
    $(state).textContent = st.storage_connected ? "verbunden" : "noch nicht verbunden"; } }
  if(cur==="fehler"){ const r = await api("api/errors"); $("#errors").innerHTML = "<tr><th>Zeit</th><th>Datei</th><th>Art</th><th>Meldung</th></tr>" + (r.map(x=>`<tr><td>${fmt(x.ts)}</td><td><span class="cl" title="${esc(x.file)}">${pth(x.file)}</span></td><td><span class="tag err">${esc(x.error_class)}</span></td><td><span class="cl" title="${esc(x.message)}">${esc(x.message)}</span></td></tr>`).join("") || empty(4, "Keine Fehler")); }
}
const edits = {};  // ungespeicherte Änderungen je Adressat, überleben Refresh und Suche
document.addEventListener("input", e => { const tr = e.target.closest?.("#inst tr[data-id]"); if(tr){ const id = +tr.dataset.id; edits[id] = ["n","a","r"].map(k => $("#"+k+id).value); tr.classList.add("dirty"); } });
function renderInst(){ const q = ($("#instq").value||"").toLowerCase(); const rows = inst.filter(i=>!q || i.name.toLowerCase().includes(q) || i.aliases.join(" ").toLowerCase().includes(q));
  $("#instcount").textContent = `${rows.length} von ${inst.length}`;
  $("#inst").innerHTML = "<tr><th>ID</th><th>Name</th><th>Aliases</th><th>Rollen</th><th>Dok.</th><th></th></tr>" + (rows.map(i=>`<tr data-id="${i.id}" class="${edits[i.id]?"dirty":""}"><td>${i.id}</td><td data-l="Name"><input value="${esc(i.name)}" id="n${i.id}"></td><td data-l="Aliases"><input value="${esc(i.aliases.join("; "))}" id="a${i.id}"></td><td data-l="Rollen"><input value="${esc(i.roles.join("; "))}" id="r${i.id}"></td><td>${i.doc_count}</td><td><button class="btn sec sm" data-act="saveInst" data-arg="${i.id}">Speichern</button></td></tr>`).join("") || empty(6, "Keine Treffer"));
  Object.entries(edits).forEach(([id, v]) => { if($("#n"+id)) ["n","a","r"].forEach((k, j) => $("#"+k+id).value = v[j]); }); }
document.addEventListener("click", e => { if(e.target.closest("button, a, input, dialog")) return; const tr = e.target.closest("tr"); if(tr?.querySelector(".cl")) tr.classList.toggle("open"); });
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
// OneDrive: Code anzeigen und im Hintergrund nachfragen, bis die Anmeldung bei Microsoft bestätigt ist.
let odRun = 0;
async function odStart(){ const run = ++odRun; $("#odbox").classList.add("hidden");
  await act(async()=>{ const r = await api("api/onedrive/start", {});
    $("#odcode").textContent = r.code; $("#odlink").href = r.url; $("#odbox").classList.remove("hidden");
    try { while(run === odRun){ await new Promise(ok => setTimeout(ok, r.interval * 1000)); if(run !== odRun) return;
      if((await api("api/onedrive/finish", {})).connected){ toast("OneDrive verbunden"); break; } } }
    finally { if(run === odRun) $("#odbox").classList.add("hidden"); } });
  setTimeout(load, 800); }
async function retryFailed(){ await ctl("retry_failed"); }
// -- Prüfen und ändern ------------------------------------------------------
let lastReview = "";
async function loadReview(){
  const raw = await api("api/review"), key = JSON.stringify(raw);
  if(key === lastReview) return; lastReview = key;  // nur bei Änderungen neu zeichnen, sonst flackern die Bilder
  $("#revcount").textContent = raw.count > raw.items.length ? `${raw.items.length} von ${raw.count}` : "";
  $("#reviews").innerHTML = raw.items.map(d => { const cut = d.target.lastIndexOf("/");
    return `<div class="card revc"><button class="thumb" data-act="openEdit" data-arg="${d.id}" aria-label="Vorschau und Ändern"><img loading="lazy" alt="Erste Seite" src="api/documents/${d.id}/image"></button>
      <div><div class="nm">${pth(d.target.slice(cut + 1))}</div><div class="fo">${pth(d.target.slice(0, cut))}</div><div class="why">${d.reasons.map(r => `<span class="tag rev">${esc(why(r))}</span>`).join("")}</div>
      <div class="row"><button class="btn sm" data-act="confirmDoc" data-arg="${d.id}">${ic("check")}Stimmt</button><button class="btn sec sm" data-act="openEdit" data-arg="${d.id}">${ic("edit")}Ändern</button></div></div></div>`; }).join("")
    || '<div class="card empty">Nichts zu prüfen</div>';
}
// Fehlt die Vorschau (Office-Datei, Datei verschoben), steht dort ein Text statt eines kaputten Bilds.
document.addEventListener("error", e => { if(e.target.tagName === "IMG" && e.target.closest(".thumb, .prev")){ const s = document.createElement("span"); s.textContent = "Keine Vorschau"; e.target.replaceWith(s); } }, true);
async function confirmDoc(id){ await act(()=>api(`api/documents/${id}/confirm`, {}), "Bestätigt"); load(); }
async function forgetRule(id){ if(!confirm("Diese Regel löschen?")) return; await act(()=>api("api/rules/delete", {id}), "Regel gelöscht"); load(); }

let opts = null, doc = null, planT, planNo = 0;
const field = id => $("#f-" + id);
async function openEdit(id){ await act(async()=>{
  [doc, opts] = await Promise.all([api("api/documents/" + id), api("api/options")]);
  const f = doc.fields;
  field("type").innerHTML = opts.groups.map(g => `<optgroup label="${esc(g.folder)}">${g.types.map(t => `<option value="${esc(t.id)}">${esc(t.name)}</option>`).join("")}</optgroup>`).join("");
  field("type").value = f.doc_type; field("inst").value = f.institution || ""; field("date").value = f.doc_date || "";
  field("per").value = f.periode || ""; field("name").value = f.kurzname || ""; field("tax").checked = f.steuer; field("learn").checked = true;
  $("#senders").innerHTML = opts.senders.map(s => `<option value="${esc(s)}"></option>`).join("");
  $("#f-people").innerHTML = opts.persons.length ? `<label class="f">Personen</label><div class="chips">${opts.persons.map(p => `<label class="ck"><input type="checkbox" data-field data-person="${esc(p)}" ${f.personen.includes(p) ? "checked" : ""}>${esc(p)}</label>`).join("")}</div>` : "";
  $("#f-taxbox").classList.toggle("hidden", !opts.tax_tag);
  $("#dfile").textContent = "Aus " + doc.file; $("#dwhere").textContent = doc.filed ? "Liegt danach hier" : "Vorschlag";
  $("#dprev").innerHTML = `<img alt="Erste Seite des Dokuments" src="api/documents/${doc.id}/image">`;
  $("#dundo").classList.toggle("hidden", !doc.can_undo);
  $("#dtarget").textContent = doc.target; $("#dlearn").classList.add("hidden");
  $("#dlg").showModal(); plan();
}); }
function readFields(){ return {doc_type:field("type").value, institution:field("inst").value, doc_date:field("date").value, periode:field("per").value, kurzname:field("name").value, steuer:field("tax").checked, personen:[...document.querySelectorAll("[data-person]:checked")].map(x => x.dataset.person)}; }
async function plan(){ const no = ++planNo;
  try { const p = await api(`api/documents/${doc.id}/plan`, {fields:readFields()}); if(no !== planNo) return;
    $("#dtarget").innerHTML = pth(p.target); $("#dlearn").classList.toggle("hidden", !p.rule);
    if(p.rule) $("#drule").textContent = `${p.rule.wenn}: ${p.rule.dann}`;
  } catch(e){ if(no === planNo) $("#dtarget").textContent = e.message; } }
document.addEventListener("input", e => { if(!e.target.matches("[data-field]")) return;
  // Die alte Bezeichnung nennt meist noch den falschen Typ.
  if(e.target.id === "f-type" && field("name").value === (doc.fields.kurzname || "")) field("name").value = "";
  clearTimeout(planT); planT = setTimeout(plan, 250); });
function closeEdit(){ $("#dlg").close(); }
async function busyBtn(sel, fn){ const b = $(sel); b.disabled = true; try { await fn(); } finally { b.disabled = false; } }
async function saveEdit(){ await busyBtn("#dsave", () => act(async()=>{ const r = await api(`api/documents/${doc.id}/correct`, {fields:readFields(), learn:field("learn").checked}); closeEdit(); toast(r.rule ? "Übernommen und gemerkt" : "Übernommen"); })); load(); }
async function undoEdit(){ if(!confirm("Dokument aus der Ablage zurück in den Eingang legen? Es wartet dort unter „Zurückgehalten“, bis du es erneut verarbeiten lässt.")) return;
  await busyBtn("#dundo", () => act(async()=>{ await api(`api/documents/${doc.id}/undo`, {}); closeEdit(); }, "Liegt wieder im Eingang")); load(); }

// -- Hochladen und Einrichtung ------------------------------------------------
function pickFiles(){ $("#files").click(); }
async function uploadFiles(){ const list = [...$("#files").files]; $("#files").value = ""; let ok = 0; const bad = [];
  for(const f of list){ toast(`Lade hoch: ${f.name}`);
    try { const r = await fetch("api/upload?name=" + encodeURIComponent(f.name), {method:"POST", headers:{"Content-Type":"application/octet-stream"}, body:f}); if(!r.ok) throw new Error((await r.text()).slice(0, 200) || "HTTP " + r.status); ok++; }
    catch(e){ bad.push(`${f.name}: ${e.message}`); } }
  if(bad.length) toast(`${ok ? ok + " hochgeladen. " : ""}Nicht hochgeladen: ${bad.join("; ")}`, true); else if(ok) toast(`${ok === 1 ? "Hochgeladen" : ok + " Dateien hochgeladen"}. Verarbeitung beginnt in etwa einer Minute.`);
  setTimeout(load, 800); }
const step = (ok, text, sub, bad) => `<li class="${ok ? "ok" : bad ? "bad" : ""}">${ic(ok ? "check" : bad ? "alert" : "clock")}<div>${esc(text)}${sub ? `<small>${esc(sub)}</small>` : ""}</div></li>`;
async function runCheck(){ await busyBtn("#checkbtn", () => act(async()=>{ $("#checks").innerHTML = step(false, "Test läuft …"); try { const r = await api("api/check", {}); $("#checks").innerHTML = r.map(x => step(x.ok, `${x.name}: ${x.text}`, x.hint, true)).join(""); } catch(e){ $("#checks").innerHTML = ""; throw e; } })); }
function renderSetup(){ const el = $("#setup"), on = !st.runs_total; el.classList.toggle("hidden", !on); if(!on) return;
  const html = `<h3>${ic("tool")}Erste Schritte</h3><ul class="steps">`
    + step(st.storage_ok, "Ablage verbinden", st.storage_ok ? "" : "In der Konfiguration unter storage, danach unter „Werkzeuge“ testen")
    + step(st.llm_ok, "Sprachmodell verbinden", st.llm_ok ? "" : "Anbieter, Modell und Schlüssel in der Konfiguration eintragen")
    + step(st.persons > 0, "Personen eintragen", st.persons ? "" : "In der Konfiguration unter household, sonst gibt es keine Personen-Tags")
    + step(false, "Erstes Dokument hochladen", st.mode === "live" ? "Es wird gleich richtig abgelegt" : "Im Schattenmodus siehst du nur den Vorschlag, nichts wird verschoben") + "</ul>";
  if(el.dataset.h !== html){ el.dataset.h = html; el.innerHTML = html; } }
nav(); load();
// Im Hintergrund nicht abfragen (schont HA und Akku), beim Zurückkommen sofort aktualisieren.
setInterval(() => { if(!document.hidden) load(); }, 5000);
document.addEventListener("visibilitychange", () => { if(!document.hidden) load(); });

// Keine Inline-Handler (CSP script-src 'self'); Aktionen per Ereignis-Delegation.
const ACTS = {confirmDoc, forgetRule, openEdit, closeEdit, saveEdit, undoEdit, pickFiles, runCheck, ctl, togglePause, merge, show, releaseHeld, saveInst, gdAuth, gdConnect, odStart, retryFailed};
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
document.addEventListener("change", e => { if(e.target.dataset?.change === "uploadFiles") uploadFiles(); });
