import {lineChart, circuitChart, releaseCharts, colors, tyreColors} from "/charts.js";

const $ = id => document.getElementById(id);
const content = $("content");
const pages = {overview:"Race Overview", replay:"Race Replay", driver:"Driver Analytics",
  tyre:"Tyre Analytics", predict:"Race Predictions", strategy:"Strategy Lab"};
const coverageNames = {laps:"Rundenzeiten",stints:"Reifen",weather:"Wetter",race_control:"Race Control",
  position:"Positionen",intervals:"Abstände",location:"Streckenspur",car_data:"Telemetrie"};
const tracks = {green:"Grün",sc:"Safety Car",vsc:"Virtual Safety Car",unknown:"Status offen",suspended:"Unterbrochen"};
const state = {year:null, race:null, driver:null, cursor:null, meta:null};
let catalog, overview, generation=0, eventGeneration=0, stopPlayback=()=>{};
let blockCache = new Map(), pendingBlocks = new Map(), metaRequest;
const escape = value => String(value ?? "—").replace(/[&<>"']/g, match=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[match]));
const value = (n, decimals=2, unit="") => Number.isFinite(n) ? n.toFixed(decimals).replace(".",",")+unit : "—";
const clock = ms => [Math.floor(ms/3600000),Math.floor(ms/60000)%60,Math.floor(ms/1000)%60].map(n=>String(n).padStart(2,"0")).join(":");
const date = iso => new Intl.DateTimeFormat("de-DE",{dateStyle:"medium",timeZone:"UTC"}).format(new Date(iso));
const lapTime = s => Number.isFinite(s) ? `${Math.floor(s/60)}:${(s%60).toFixed(3).padStart(6,"0")}` : "—";
const labelFor = id => {
  const match=overview?.drivers.find(d=>d.driver_id===id);
  return match?.family_name || id;
};
const tyreClass = compound => tyreColors[compound] ? "tyre-"+compound.toLowerCase() : "";
const gap = input => input == null ? "—" : Number.isFinite(Number(input)) ? `+${Number(input).toFixed(3)}` : escape(input);

async function fetchJSON(path, params, body) {
  const search = params && new URLSearchParams(Object.entries(params).filter(([,v])=>v!==null&&v!==undefined));
  const reply=await fetch(path+(search?.size?"?"+search:""),body===undefined?undefined:{method:"POST",
    headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
  const data=await reply.json();
  if(!reply.ok)throw new Error(data.error||`HTTP ${reply.status}`);
  return data;
}
const current = (extra={}) => ({season:state.year,round:state.race,...extra});
const options = (values, chosen) => values.map(([key,name])=>`<option value="${escape(key)}" ${String(key)===String(chosen)?"selected":""}>${escape(name)}</option>`).join("");
const notice = (text,error=false) => `<p class="notice${error?" error":""}" role="status">${escape(text)}</p>`;
const metric = (label,number,detail,accent=false) => `<div class="metric${accent?" accent":""}"><span>${escape(label)}</span><strong>${escape(number)}</strong><small>${escape(detail)}</small></div>`;
const title = (name, subtitle, action="") => `<section class="hero"><div><p class="hero-kicker">SAISON ${overview.season} / GP ${overview.round}</p><h1>${escape(name)}</h1><p class="hero-desc">${escape(subtitle)}</p></div>${action}</section>`;
const panel = (name, payload, detail="", badge="") => `<section class="panel"><div class="panel-head"><div><h2>${escape(name)}</h2>${detail?`<p class="subtle">${escape(detail)}</p>`:""}</div>${badge}</div>${payload}</section>`;
const tag = (text, live=false) => `<span class="tag${live?" live":""}">${escape(text)}</span>`;
const lines = (rows) => `<dl>${rows.map(([key,val])=>`<dt>${escape(key)}</dt><dd>${escape(val)}</dd>`).join("")}</dl>`;
const canvas = (id, label, klass="") => `<div class="canvas-box"><canvas id="${id}" class="${klass}" role="img" aria-label="${escape(label)}"></canvas></div>`;
const legend = (rows) => `<div class="legend">${rows.map(({name,color})=>`<span><i data-color="${escape(color)}"></i>${escape(name)}</span>`).join("")}</div>`;
function chart(id, series, opts={}) {
  const target=$(id);
  if(!target)return;
  if(!lineChart(target,series,opts))target.parentElement.outerHTML=notice("Keine Messpunkte für diesen Vergleich vorhanden.");
  content.querySelectorAll("i[data-color]").forEach(node=>{node.style.backgroundColor=node.dataset.color;});
}
function insert(id, html) {
  const target=$(id);
  if(!target)return;
  releaseCharts(target);
  target.innerHTML=html;
}
function selectedEvent() {return catalog.events.find(e=>e.season===state.year&&e.round===state.race);}
function selection() {
  const years=[...new Set(catalog.events.map(e=>e.season))];
  $("season").innerHTML=options(years.map(year=>[year,year]),state.year);
  $("race").innerHTML=options(catalog.events.filter(event=>event.season===state.year).map(event=>[event.round,event.name]),state.race);
  $("driver").innerHTML=options(overview.drivers.map(d=>[d.driver_id,[d.given_name,d.family_name].filter(Boolean).join(" ")||d.driver_id]),state.driver);
}
async function setRace(year,race) {
  const revision=++eventGeneration;
  generation++;
  stopPlayback();
  releaseCharts(content);
  content.innerHTML=notice("Grand Prix wird geladen …");
  state.year=year;state.race=race;state.meta=null;state.cursor=null;metaRequest=null;
  blockCache=new Map();pendingBlocks=new Map();
  try {
    const data=await fetchJSON("/api/overview",current());
    if(revision!==eventGeneration)return;
    overview=data;
    state.driver=data.drivers.some(d=>d.driver_id===state.driver)?state.driver:data.results[0]?.driver_id||data.drivers[0]?.driver_id;
    selection();
    render();
  } catch(error) {
    if(revision===eventGeneration)content.innerHTML=notice(error.message,true);
  }
}
function selectDriver(driver) {
  state.driver=driver; $("driver").value=driver;
  if((location.hash||"#overview")!=="#replay")render();
}
function raceResult(rows, limit=rows.length) {
  return `<div class="table-wrap"><table class="race-table"><thead><tr><th>POS</th><th>FAHRER</th><th>TEAM</th><th>ZEIT</th></tr></thead><tbody>${
    rows.slice(0,limit).map(r=>`<tr class="table-driver ${r.driver_id===state.driver?"selected":""}"><td class="mono">${escape(r.position)}</td><td><button class="select-driver" type="button" data-driver="${escape(r.driver_id)}">${escape(r.family_name)}</button></td><td>${escape(r.team)}</td><td class="mono">${escape(r.time||r.status)}</td></tr>`).join("")
  }</tbody></table></div>`;
}
function getMeta() {
  if(state.meta)return Promise.resolve(state.meta);
  if(!overview.coverage.location)return Promise.reject(new Error("Für dieses Rennen liegt keine lokale Streckenspur vor."));
  if(metaRequest)return metaRequest;
  const event=eventGeneration;
  metaRequest=fetchJSON("/api/replay/meta",current()).then(meta=>{
    if(event!==eventGeneration)throw new Error("Rennauswahl geändert.");
    state.meta=meta;
    if(state.cursor===null)state.cursor=Math.floor(meta.duration_ms/5);
    return meta;
  }).catch(error=>{if(event===eventGeneration)metaRequest=null;throw error;});
  return metaRequest;
}
function getBlock(meta, cursor) {
  const index=Math.min(Math.floor(meta.duration_ms/meta.block_ms),Math.floor(cursor/meta.block_ms));
  if(blockCache.has(index))return Promise.resolve(blockCache.get(index));
  if(pendingBlocks.has(index))return pendingBlocks.get(index);
  const event=eventGeneration;
  const request=fetchJSON("/api/replay/positions",current({block:index})).then(block=>{
    if(event===eventGeneration) {
      blockCache.set(index,block);
      if(blockCache.size>20)blockCache.delete(blockCache.keys().next().value);
    }
    return block;
  }).finally(()=>{if(event===eventGeneration)pendingBlocks.delete(index);});
  pendingBlocks.set(index,request);
  return request;
}
function loadAction() {
  return '<button class="button" id="import-data" type="button">Rennmessdaten laden</button><div id="import-status"></div>';
}
async function importRace() {
  const button=$("import-data"), status=$("import-status");
  if(!button||!status)return;
  button.disabled=true;
  const event=eventGeneration;
  try {
    await fetchJSON("/api/import",null,current());
    const poll=async()=>{
      if(event!==eventGeneration)return;
      const job=await fetchJSON("/api/import");
      if(job.state==="running"){
        status.innerHTML=notice("Rennmessdaten werden geladen. Vorhandene Partitionen werden weiterverwendet.");
        setTimeout(()=>poll().catch(error=>{status.innerHTML=notice(error.message,true);button.disabled=false;}),1250);
      }else if(job.state==="complete"){
        catalog=await fetchJSON("/api/catalog");
        if(event===eventGeneration)await setRace(state.year,state.race);
      }else{
        status.innerHTML=notice(job.message||"Import konnte nicht abgeschlossen werden.",true);
        button.disabled=false;
      }
    };
    await poll();
  }catch(error){status.innerHTML=notice(error.message,true);button.disabled=false;}
}
async function overviewPage(id) {
  const leader=overview.results[0], fastest=overview.fastest;
  content.innerHTML=title(overview.name,`${overview.circuit} · ${date(overview.date)} · Reglement ${overview.regulation}`,
    overview.coverage.location?'<a class="button primary" href="#replay">Replay öffnen</a>':"")+
    '<div class="metrics">'+metric("Rennsieger",leader?.family_name||"—",leader?.team||"Kein Ergebnis",true)+
    metric("Schnellste erfasste Runde",lapTime(fastest?.seconds),fastest?`${labelFor(fastest.driver_id)} · Runde ${fastest.lap}`:"Keine Messreihe")+
    metric("Klassifizierte Fahrer",overview.results.length||"—", "Ergebniszeilen der Quelle")+
    metric("Gemeldete Boxenstopps",overview.pit_count??"—","Rennsession")+'</div>'+
    '<div class="grid">'+panel("Streckenkarte",overview.coverage.location?canvas("preview","Streckenspur und Fahrerpositionen","map")+
      '<div class="footer-line"><span id="preview-meta"></span><a class="button" href="#replay">Zur Wiedergabe</a></div>':
      notice(overview.season<2023?"Das öffentliche OpenF1-Positionsarchiv beginnt 2023. Für dieses Rennen können Rundenzeiten und Boxenstopps geladen werden.":"Kein Positionsarchiv für diesen Grand Prix.")+loadAction(),overview.circuit,tag("OpenF1"))+
    panel("Rennergebnis",overview.results.length?raceResult(overview.results,7):notice("Keine Klassifikation vorhanden."),
      "Auszug aus der Rennklassifikation",tag("Archiv",true))+'</div>'+
    panel("Datenabdeckung",`<div class="coverage">${Object.entries(coverageNames).map(([key,name])=>tag(name+(overview.coverage[key]?"":" fehlt"),overview.coverage[key])).join("")}</div>`);
  $("import-data")?.addEventListener("click",importRace);
  if(!overview.coverage.location)return;
  try{
    const meta=await getMeta(), block=await getBlock(meta,state.cursor);
    if(id!==generation)return;
    const target=$("preview");
    const draw=()=>circuitChart(target,meta,state.cursor,block,state.driver);
    draw();
    $("preview-meta").textContent=`${clock(state.cursor)} · ${meta.coverage.location} Fahrer mit Position · Rundenreferenz ${meta.track.lap_number}`;
    const resize=new ResizeObserver(draw);resize.observe(target);stopPlayback=()=>resize.disconnect();
  }catch(error){
    if(id===generation) $("preview")?.parentElement.insertAdjacentHTML("afterend",notice(error.message,true));
  }
}
function slider(meta,id) {
  return `<div class="cursor-row"><output id="${id}-time" class="mono">${clock(state.cursor)}</output><input id="${id}" aria-label="Wiedergabezeit" type="range" min="0" max="${meta.duration_ms}" step="1" value="${state.cursor}"><span class="mono">${clock(meta.duration_ms)}</span></div>`;
}
function onCursor(input, action) {
  $(input).addEventListener("input",()=>{
    state.cursor=Number($(input).value);$(input+"-time").textContent=clock(state.cursor);action();
  });
}
async function replayPage(id) {
  const meta=await getMeta();
  if(id!==generation)return;
  content.innerHTML=title("Race Replay",overview.name+" · "+overview.circuit)+
    '<div class="grid">'+panel("Streckenposition",canvas("track","Animierte Fahrerpositionen","large")+slider(meta,"seek")+
      '<div class="controls"><button id="play" class="button primary" type="button">Play</button><button id="previous" class="button" type="button">Vorherige Runde</button><button id="next" class="button" type="button">Nächste Runde</button><label>Tempo<select id="speed"><option>.5</option><option selected>1</option><option>2</option><option>4</option><option>8</option><option>16</option><option>32</option></select></label></div>',
      `${meta.coverage.location} Fahrer mit Positionsdaten`,tag("Replay"))+
      panel("Leaderboard",'<div id="replay-board"></div>',"Abstand zur Spitze und zum Vordermann")+'</div>'+
      '<div class="grid equal">'+panel("Telemetrie",'<div id="replay-telemetry"></div>')+
      panel("Rennbedingungen",'<div id="replay-weather"></div><ol class="event-list" id="replay-events"></ol>')+'</div>';
  let playing=false, previous=null, frame, last=null, lastCursor=-1, lastSelected, requestAt=-Infinity, inflight=false, seeking=0;
  let latest=null;
  function show(data) {
    const drivers=meta.drivers;
    insert("replay-board",`<div class="table-wrap"><table><thead><tr><th>POS</th><th>FAHRER</th><th>GAP</th><th>INTERVAL</th><th>REIFEN</th></tr></thead><tbody>${data.drivers.map(row=>{
      const driver=drivers.find(d=>d.number===row.driver);
      return `<tr class="${driver?.driver_id===state.driver?"selected":""}"><td class="mono">${escape(row.position)}</td><td><button class="select-driver" type="button" data-driver="${escape(driver?.driver_id)}">${escape(row.code)}</button></td><td class="mono">${row.position===1?"Leader":gap(row.gap?.gap_to_leader)}</td><td class="mono">${gap(row.gap?.interval)}</td><td class="${tyreClass(row.tyres?.compound)}">${escape(row.tyres?.compound?.[0])} · ${escape(row.tyres?.age)}</td></tr>`;
    }).join("")}</tbody></table></div>`);
    const driver=drivers.find(d=>d.driver_id===state.driver);
    const row=data.drivers.find(d=>d.driver===driver?.number);
    const t=row?.telemetry;
    insert("replay-telemetry",lines([["Fahrer",driver?.name],["Runde",row?.lap],["Geschwindigkeit",value(t?.speed,0," km/h")],
      ["Gang",t?.n_gear],["Drehzahl",value(t?.rpm,0," rpm")],["Gas",value(t?.throttle,0," %")],
      ["Bremse",t?.brake==null?null:t.brake?"Aktiv":"Aus"],["Letzter Boxenstopp",row?.last_pit?`Runde ${row.last_pit.lap_number} · ${value(row.last_pit.lane_duration??row.last_pit.pit_duration,2," s")}`:null]]));
    const w=data.weather;
    insert("replay-weather",lines([["Strecke",tracks[data.status?.status]||"Status offen"],["Luft",value(w?.air_temperature,1," °C")],
      ["Asphalt",value(w?.track_temperature,1," °C")],["Regen",w?.rainfall==null?null:w.rainfall?"Ja":"Nein"]]));
    insert("replay-events",data.events.slice(0,4).map(e=>`<li><time>${clock(e.at_ms)}</time>${escape(e.message)}</li>`).join(""));
  }
  async function poll(now) {
    if(inflight||now-requestAt<220)return;
    inflight=true;requestAt=now;
    const revision=seeking;
    try{
      const data=await fetchJSON("/api/replay/state",current({t_ms:state.cursor}));
      if(id===generation&&revision===seeking){latest=data;show(data);}
    }catch(error){
      if(id===generation&&revision===seeking)insert("replay-board",notice(error.message,true));
    }finally{inflight=false;if(id===generation&&revision!==seeking)poll(performance.now());}
  }
  function toggle() {
    playing=!playing;
    if(playing&&state.cursor===meta.duration_ms)state.cursor=0;
    previous=null;
    $("play").textContent=playing?"Pause":"Play";
  }
  function seekTo(n) {
    state.cursor=Math.max(0,Math.min(meta.duration_ms,n));
    $("seek").value=state.cursor;$("seek-time").textContent=clock(state.cursor);
    seeking++;requestAt=-Infinity;poll(performance.now());
  }
  function tick(now) {
    if(id!==generation)return;
    if(playing&&previous!==null){
      state.cursor=Math.min(meta.duration_ms,state.cursor+Math.round((now-previous)*Number($("speed").value)));
      $("seek").value=state.cursor;$("seek-time").textContent=clock(state.cursor);
      poll(now);if(state.cursor===meta.duration_ms)toggle();
    }
    previous=now;
    const index=Math.floor(state.cursor/meta.block_ms);
    const block=blockCache.get(index);
    if(!block&&!pendingBlocks.has(index))getBlock(meta,state.cursor).catch(()=>{});
    if(block&&(block!==last||state.cursor!==lastCursor||lastSelected!==state.driver)) {
      circuitChart($("track"),meta,state.cursor,block,state.driver);
      last=block;lastCursor=state.cursor;lastSelected=state.driver;if(latest&&!playing)show(latest);
    }
    frame=requestAnimationFrame(tick);
  }
  const resize=new ResizeObserver(()=>{last=null;});resize.observe($("track"));
  stopPlayback=()=>{cancelAnimationFrame(frame);resize.disconnect();};
  $("play").addEventListener("click",toggle);
  $("next").addEventListener("click",()=>seekTo(meta.lap_markers_ms.find(t=>t>state.cursor+300)??meta.duration_ms));
  $("previous").addEventListener("click",()=>seekTo(meta.lap_markers_ms.findLast(t=>t<state.cursor-300)??0));
  onCursor("seek",()=>seekTo(state.cursor));
  seekTo(state.cursor);frame=requestAnimationFrame(tick);
}
function lapSeries(data) {
  return data.drivers.map((d,i)=>({name:labelFor(d.driver_id),color:colors[i],
    points:d.laps.map(l=>[l.lap_number,l.lap_duration===0?null:l.lap_duration])}));
}
async function driverPage(id) {
  content.innerHTML=title("Driver Analytics",overview.name+" · "+labelFor(state.driver))+
    panel("Vergleich",`<div class="form-row"><label>Vergleichsfahrer<select id="comparison">${options([["","Ohne Vergleich"],...overview.drivers.filter(d=>d.driver_id!==state.driver).map(d=>[d.driver_id,d.family_name||d.driver_id])],overview.results.find(x=>x.driver_id!==state.driver)?.driver_id)}</select></label><label>Telemetrie-Runde<input id="telemetry-lap" type="number" min="1" placeholder="Schnellste" /></label><label>Kanal<select id="channel">${options([["speed","Geschwindigkeit"],["throttle","Gas"],["brake","Bremse"],["rpm","Drehzahl"],["n_gear","Gang"],["drs","DRS"]],"speed")}</select></label><button id="driver-update" type="button" class="button">Vergleich aktualisieren</button></div>`)+
    '<div class="grid equal results-gap" id="driver-panels"></div>';
  let seq=0, data;
  function telemetryPanel(){
    if(!data)return;
    const channel=$("channel").value;
    const names={speed:"Geschwindigkeit / km/h",throttle:"Gas / %",brake:"Bremse / Quellwert",rpm:"Drehzahl / rpm",n_gear:"Gang",drs:"DRS / Quellcode"};
    const series=data.telemetry.map((d,i)=>({name:`${labelFor(d.driver_id)} · R${d.lap}`,color:colors[i],
      points:d.samples.map(sample=>[sample.elapsed_s, typeof sample[channel]==="boolean"?Number(sample[channel]):sample[channel]])}));
    insert("driver-telemetry-chart",legend(series)+canvas("telemetry-chart",names[channel])+ `<p class="subtle">${escape(names[channel])}</p>`);
    chart("telemetry-chart",series,{xLabel:"Rundenzeit seit Überfahrt / s",precision:0});
  }
  const update=async()=>{
    const version=++seq;
    insert("driver-panels",notice("Lade Runden und Telemetrie …"));
    try{
      const loaded=await fetchJSON("/api/analytics",current({driver:state.driver,comparison:$("comparison").value,lap:$("telemetry-lap").value||null}));
      if(id!==generation||version!==seq)return;
      data=loaded;
      const series=lapSeries(data);
      const mine=data.drivers.find(d=>d.driver_id===state.driver);
      const timed=mine?.laps.filter(l=>l.lap_duration>0)||[];
      const best=timed.length?Math.min(...timed.map(l=>l.lap_duration)):null;
      insert("driver-panels",panel("Rundenzeiten",legend(series)+canvas("driver-laps","Gemessene Rundenzeiten in Sekunden"),
        `${timed.length} gemessene Runden · Bestzeit ${lapTime(best)}`)+
        panel("Fahrzeugtelemetrie",'<div id="driver-telemetry-chart"></div>',"Auf die Zeit seit Rundenbeginn ausgerichtet"));
      chart("driver-laps",series);
      telemetryPanel();
    }catch(error){if(id===generation)insert("driver-panels",notice(error.message,true));}
  };
  $("channel").addEventListener("change",telemetryPanel);
  $("driver-update").addEventListener("click",update);
  await update();
}
async function tyresPage(id) {
  const observed=await fetchJSON("/api/analytics",current({driver:state.driver}));
  if(id!==generation)return;
  const driver=observed.drivers[0];
  const grouped=new Map();
  for(const lap of driver?.laps||[]) {
    if(!lap.compound || !Number.isFinite(lap.tyre_age))continue;
    const k=`${lap.compound}/${lap.stint_number}`;
    if(!grouped.has(k))grouped.set(k,{name:lap.compound,color:tyreColors[lap.compound]||colors[0],points:[]});
    grouped.get(k).points.push([lap.tyre_age,lap.lap_duration]);
  }
  const series=[...grouped.values()];
  content.innerHTML=title("Tyre Analytics",overview.name+" · "+labelFor(state.driver))+
    '<div class="grid equal">'+panel("Gemessene Reifenentwicklung",
      legend([...new Map(series.map(s=>[s.name,s])).values()])+canvas("observed-tyres","Rundenzeit nach Reifenalter"),
      "Rundenzeit je Stint, einschließlich dokumentierter Rennereignisse")+
    panel("Prognostizierter Performanceverlust",'<div id="tyre-forecast"></div>',"Gelernte Alterungskurve in Sekunden")+'</div>'+
    panel("Beobachtete Stint-Runden",observed.stints.length?`<div class="table-wrap"><table><thead><tr><th>MISCHUNG</th><th>VON RUNDE</th><th>BIS RUNDE</th><th>ALTER ZUM START</th><th>ZEITEN</th></tr></thead><tbody>${observed.stints.map(stint=>`<tr><td class="${tyreClass(stint.compound)}">${escape(stint.compound)}</td><td>${stint.start}</td><td>${stint.end}</td><td>${escape(stint.age)}</td><td>${stint.samples}</td></tr>`).join("")}</tbody></table></div>`:notice("Keine archivierten Stints für diesen Fahrer."));
  chart("observed-tyres",series,{xLabel:"Reifenalter / Runden",dots:true});
  try {
    await getMeta();
    const modeled=await fetchJSON("/api/tyres",current({driver:state.driver,t_ms:state.cursor}));
    if(id!==generation)return;
    const forecasts=modeled.curves.map(c=>({name:c.compound,color:tyreColors[c.compound],points:c.points}));
    insert("tyre-forecast",legend(forecasts)+canvas("tyre-loss","Modellierter Zeitverlust nach Reifenalter")+
      `<p class="subtle">Kraftstoffproxy ${value(modeled.fuel_s_per_lap,3," s je Rennrunde")}. ${modeled.regulation_trained?"Reglement im Training vertreten.":"Übertragung auf ein Reglement ohne Trainingsdaten."}</p>`);
    chart("tyre-loss",forecasts,{xLabel:"Reifenalter / Runden"});
  }catch(error){if(id===generation)insert("tyre-forecast",notice(error.message));}
}
async function predictionsPage(id) {
  const meta=await getMeta();
  if(id!==generation)return;
  content.innerHTML=title("Race Predictions",overview.name+" · "+labelFor(state.driver))+
    panel("Prognosezeitpunkt",slider(meta,"predict-cursor")+
      `<div class="form-row"><label>Reifenszenario<select id="prediction-compound">${options([["","Ohne Reifenannahme"],["SOFT","Soft"],["MEDIUM","Medium"],["HARD","Hard"]],"")}</select></label><label>Reifenalter<input id="prediction-age" type="number" min="0" max="90" value="8" /></label><button type="button" id="predict-run" class="button primary">Nächste Runde prognostizieren</button></div>`,
      "Für Prognosen zählt der Zustand vor dem gewählten Replay-Zeitpunkt.")+'<div class="results-gap" id="prediction-result"></div>';
  let sequence=0;
  async function run(){
    const n=++sequence, compound=$("prediction-compound").value;
    insert("prediction-result",notice("Rundenzeit wird geschätzt …"));
    try{
      const p=await fetchJSON("/api/prediction",current({driver:state.driver,t_ms:state.cursor,
        compound:compound||null,age:compound?Number($("prediction-age").value):null}));
      if(id!==generation||n!==sequence)return;
      const f=p.forecast;
      insert("prediction-result",'<div class="metrics">'+metric("Erwartete Rundenzeit",value(f.expected_seconds,2," s"),`Prognose für Runde ${p.lap}`,true)+
        metric("Untergrenze",value(f.lower_seconds,2," s"),"Empirisches Prognoseintervall")+
        metric("Obergrenze",value(f.upper_seconds,2," s"),"Empirisches Prognoseintervall")+
        metric("Kalibrierungsrennen",f.calibration_races,"Rennen für dieses Intervall")+'</div>'+
        panel("Modellkontext",lines([["Modell",f.model],["Rennzustand",tracks[p.track]||p.track],["Verfügbare Vergleichsrunden",p.completed],
          ["Reifenannahme",p.hypothetical?compound+" · hypothetisch":"Keine"],["Artefakt",f.version]])+
        (f.warnings||[]).map(w=>notice(w)).join("")));
    }catch(error){if(id===generation&&n===sequence)insert("prediction-result",notice(error.message,true));}
  }
  $("predict-run").addEventListener("click",run);
  onCursor("predict-cursor",()=>{sequence++;insert("prediction-result",notice("Prognose für den neuen Zeitpunkt abrufen."));});
  await run();
}
function compoundOptions(defaultValue) {return options([["SOFT","Soft"],["MEDIUM","Medium"],["HARD","Hard"]],defaultValue);}
function strategyPlan(name, lap, compound) {
  return `<section class="plan"><div class="controls"><label>Strategie<input type="text" class="plan-name" maxlength="48" value="${escape(name)}" /></label><button type="button" class="button add-stop">Stopp hinzufügen</button><button type="button" class="button remove-plan">Plan entfernen</button></div><div class="plan-stops">${stopForm(lap,compound)}</div></section>`;
}
function stopForm(lap,compound) {
  return `<div class="stop-row"><label>Stopp nach Runde<input type="number" class="stop-lap" min="1" max="120" value="${lap}" /></label><label>Mischung<select class="stop-compound">${compoundOptions(compound)}</select></label><label>Alter<input type="number" class="stop-age" min="0" max="90" value="0" /></label><button type="button" class="button remove-stop">Stopp entfernen</button></div>`;
}
async function strategyPage(id) {
  const meta=await getMeta();
  let point;
  try {
    point=await fetchJSON("/api/prediction",current({driver:state.driver,t_ms:state.cursor}));
  } catch(error) {
    if(id!==generation)return;
    content.innerHTML=title("Strategy Lab",overview.name+" · "+labelFor(state.driver))+
      panel("Startzeitpunkt wählen",slider(meta,"strategy-retry")+
        notice(error.message,true)+'<button type="button" class="button" id="strategy-use-time">Zeitpunkt übernehmen</button>');
    onCursor("strategy-retry",()=>{});
    $("strategy-use-time").addEventListener("click",render);
    return;
  }
  if(id!==generation)return;
  content.innerHTML=title("Strategy Lab",overview.name+" · "+labelFor(state.driver))+
    panel("Szenarien konfigurieren",slider(meta,"strategy-cursor")+
      `<div class="form-row"><label>Startmischung<select id="strategy-compound">${compoundOptions("SOFT")}</select></label><label>Reifenalter beim Start<input id="strategy-age" type="number" min="0" max="90" value="8" /></label><label>Zielrunde<input id="strategy-finish" type="number" min="1" max="120" value="${point.lap+14}" /></label><label class="check"><input type="checkbox" id="strategy-green" checked>Grüne Phase annehmen</label></div>
      <div class="plans" id="plans">${strategyPlan("Plan A",point.lap+4,"HARD")}${strategyPlan("Plan B",point.lap+7,"MEDIUM")}</div>
      <div class="controls"><button id="add-plan" type="button" class="button">Plan hinzufügen</button>
      <button id="simulate" type="button" class="button primary">Strategien simulieren</button></div>`,
      `Beginn mit der nächsten vollen Runde des gewählten Zeigerstands. Reifensätze und Zielrunde sind Szenarioannahmen.`)+
      '<div id="strategy-result" class="results-gap"></div>';
  let seq=0;
  let planCount=2;
  const syncPlans=()=>{
    const plans=$("plans");
    $("add-plan").disabled=plans.children.length>=8;
    plans.querySelectorAll(".remove-plan").forEach(button=>{button.disabled=plans.children.length<=2;});
  };
  syncPlans();
  $("add-plan").addEventListener("click",()=>{
    if($("plans").children.length<8) {
      planCount++;
      $("plans").insertAdjacentHTML("beforeend",strategyPlan(`Plan ${planCount}`,point.lap+5,"HARD"));
      syncPlans();
    }
  });
  $("plans").addEventListener("click",event=>{
    const button=event.target.closest("button");
    if(!button)return;
    const plan=button.closest(".plan");
    if(button.classList.contains("remove-plan")){plan.remove();syncPlans();}
    if(button.classList.contains("remove-stop"))button.closest(".stop-row").remove();
    if(button.classList.contains("add-stop")){
      const stops=plan.querySelector(".plan-stops"), last=stops.querySelector(".stop-row:last-child input");
      if(stops.children.length<5)stops.insertAdjacentHTML("beforeend",stopForm(Number(last?.value||point.lap)+2,"HARD"));
    }
  });
  async function simulate(){
    const request=++seq;
    const plans=[...$("plans").querySelectorAll(".plan")].map(plan=>({name:plan.querySelector(".plan-name").value,
      stops:[...plan.querySelectorAll(".stop-row")].map(row=>({lap:Number(row.querySelector(".stop-lap").value),
        compound:row.querySelector(".stop-compound").value,age:Number(row.querySelector(".stop-age").value)}))}));
    insert("strategy-result",notice("Berechne Szenarien …"));
    try{
      const result=await fetchJSON("/api/strategies",null,current({driver:state.driver,t_ms:state.cursor,
        compound:$("strategy-compound").value,age:Number($("strategy-age").value),finish:Number($("strategy-finish").value),
        assume_green:$("strategy-green").checked,plans}));
      if(id!==generation||seq!==request)return;
      const best=result.results[0]?.total_s;
      const series=result.results.map((r,i)=>({name:r.name,color:colors[i%colors.length],points:r.laps.map(p=>[p[0],p[1]])}));
      const table=`<div class="table-wrap"><table><thead><tr><th>PLAN</th><th>SIMULIERTE ZEIT</th><th>BOXENVERLUST</th><th>DIFFERENZ</th></tr></thead><tbody>${result.results.map(r=>`<tr><td>${escape(r.name)}</td><td class="mono">${value(r.total_s,2," s")}</td><td class="mono">${value(r.pit_s,2," s")}</td><td class="mono">${value(r.total_s-best,2," s")}</td></tr>`).join("")}</tbody></table></div>`;
      insert("strategy-result",panel("Strategievergleich",table+result.rejected.map(r=>notice(`${r.name} · ${r.reason}`,true)).join("")+
        (series.length?legend(series)+canvas("strategy-chart","Simulierte Rundenzeiten"):"")+
        result.notes.map(note=>`<p class="subtle">${escape(note)}</p>`).join(""),
        `Runde ${result.first} bis ${result.finish} · Modellierte Zeiten unter denselben Annahmen`));
      if(series.length)chart("strategy-chart",series);
    }catch(error){if(id===generation&&seq===request)insert("strategy-result",notice(error.message,true));}
  }
  $("simulate").addEventListener("click",simulate);
  onCursor("strategy-cursor",()=>{seq++;insert("strategy-result",notice("Stopp- und Zielrunden prüfen, dann erneut simulieren."));});
  await simulate();
}

async function render() {
  if(!overview)return;
  stopPlayback();stopPlayback=()=>{};
  releaseCharts(content);
  const id=++generation;
  const hash=location.hash.slice(1);
  const page=Object.hasOwn(pages,hash)?hash:"overview";
  $("active-section").textContent=pages[page];
  document.querySelectorAll("nav a").forEach(a=>{
    if(a.dataset.page===page)a.setAttribute("aria-current","page");
    else a.removeAttribute("aria-current");
  });
  content.setAttribute("aria-busy","true");
  content.innerHTML=notice("Lade "+pages[page]+" …");
  const handler={overview:overviewPage,replay:replayPage,driver:driverPage,tyre:tyresPage,predict:predictionsPage,strategy:strategyPage}[page];
  try {await handler(id);}
  catch(error) {
    if(id!==generation)return;
    content.innerHTML=title(pages[page],overview.name)+notice(error.message,true)+(!overview.coverage.location?loadAction():"");
    $("import-data")?.addEventListener("click",importRace);
  } finally {if(id===generation)content.setAttribute("aria-busy","false");}
}
async function start(){
  catalog=await fetchJSON("/api/catalog");
  $("archive-count").textContent=`${catalog.events.length} Grand Prix im Kalender`;
  const events=[...catalog.events].sort((a,b)=>b.date.localeCompare(a.date));
  const initial=events.find(e=>e.replay)||events[0];
  if(!initial)throw new Error("Kein Grand Prix im Datenarchiv.");
  $("season").addEventListener("change",()=>{
    const year=Number($("season").value);
    const event=events.find(e=>e.season===year&&e.replay)||events.find(e=>e.season===year);
    setRace(year,event.round);
  });
  $("race").addEventListener("change",()=>setRace(state.year,Number($("race").value)));
  $("driver").addEventListener("change",()=>selectDriver($("driver").value));
  content.addEventListener("click",event=>{
    const button=event.target.closest("[data-driver]");
    if(button)selectDriver(button.dataset.driver);
  });
  window.addEventListener("hashchange",render);
  await setRace(initial.season,initial.round);
}
start().catch(error=>{content.setAttribute("aria-busy","false");content.innerHTML=notice(error.message,true);});
