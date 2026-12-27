"use strict";

// Add future pages (results, drivers, teams) here and in draw()
const TABS = [
  { name: "Schedule", href: "#/" },
  { name: "Retention", href: "#/retention" },
];

const TEAM_COLORS = {
  "Alfa Romeo": "#900000", AlphaTauri: "#2b4562", Alpine: "#0093cc", "Aston Martin": "#229971",
  Audi: "#f50537", Cadillac: "#8a8d91", Ferrari: "#e8002d", "Force India": "#f596c8",
  Haas: "#9c9fa2", "Kick Sauber": "#52e252", McLaren: "#ff8000", Mercedes: "#27f4d2",
  "Racing Bulls": "#6692ff", "Racing Point": "#f596c8", "Red Bull": "#3671c6",
  Renault: "#fff500", Sauber: "#9b0000", "Toro Rosso": "#469bff", Williams: "#64c4ff",
};
const STAGES = {
  pre_weekend: ["Before the weekend", "Based on earlier races only."],
  post_practice: ["After practice", "Adds the pace shown in practice."],
  post_qualifying: ["After qualifying", "The race prediction uses the qualifying result, so its order hints at the starting grid."],
};
const SESSIONS = {
  practice_1: "Practice 1",
  practice_2: "Practice 2",
  practice_3: "Practice 3",
  sprint_qualifying: "Sprint qualifying",
  sprint: "Sprint",
  qualifying: "Qualifying",
  race: "Race",
};
const CHANCES = { race: ["Win", "Podium", "Top 10"], qualifying: ["Pole", "Top 3", "Top 10"] };

const view = document.getElementById("view");
const spoilerSwitch = document.getElementById("spoilers");
const settings = document.getElementById("settings");
const cache = new Map();
const revealed = new Set(); // races whose result was opened on their own page
let info;
let tracks;

const spoilersOn = () => localStorage.getItem("showResults") === "yes";
const esc = (value) =>
  String(value ?? "").replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
const percent = (share) => {
  const value = share * 100;
  return value > 0 && value < 1 ? "<1%" : `${Math.round(value)}%`;
};
const teamStyle = (team) => `style="--team:${TEAM_COLORS[team] || "#777783"}"`;
const lapTime = (seconds) => {
  if (seconds == null) return "";
  const minutes = Math.floor(seconds / 60);
  return `${minutes}:${(seconds - minutes * 60).toFixed(3).padStart(6, "0")}`;
};
const localDate = (iso) => {
  const [year, month, day] = iso.split("-").map(Number);
  return new Date(year, month - 1, day);
};
const showDate = (iso, year = false) =>
  iso
    ? localDate(iso).toLocaleDateString("en-GB", {
        weekday: "short", day: "numeric", month: "long", ...(year && { year: "numeric" }),
      })
    : "Date to be confirmed";
const today = () => new Date(new Date().setHours(0, 0, 0, 0));
const place = (race) =>
  race.circuit ? [race.circuit, race.city].filter(Boolean).join(", ") : race.city || "Track to be confirmed";

async function load(path) {
  if (!cache.has(path)) {
    const response = await fetch(path);
    if (!response.ok) throw new Error(`${path}: ${response.status}`);
    cache.set(path, await response.json());
  }
  return cache.get(path);
}

function trackDrawing(circuit, moving = false) {
  const track = tracks[circuit];
  if (!track) return "";
  const still = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const car =
    moving && !still
      ? `<circle r="7"><animateMotion dur="14s" repeatCount="indefinite" path="${track.d}"/></circle>`
      : "";
  return `<svg class="track" viewBox="-9 -9 ${track.w + 18} ${track.h + 18}" aria-hidden="true">
    <path class="kerb" d="${track.d}"/><path class="road" d="${track.d}"/>${car}</svg>`;
}

function currentSeason() {
  const started = info.seasons.filter((year) => year <= today().getFullYear());
  return started.at(-1) ?? info.seasons[0];
}

// The front page never names a finisher, whatever the setting
function hero(season, races, nextOpener) {
  const latest = races.filter((race) => race.podium.length).at(-1);
  const next = races.find((race) => !race.podium.length);
  const main = latest || next;
  const nextLine =
    latest && next
      ? `<p>Next: ${esc(next.name)}, ${showDate(next.date)}.</p>`
      : latest
        ? `<p>That was the last round of ${season}.${nextOpener ? ` Next: ${esc(nextOpener.name)}, ${showDate(nextOpener.date, true)}.` : ""}</p>`
        : "";
  return `<section class="hero band">
    <h1>${season}<span>Formula 1 season</span></h1>
    ${trackDrawing(main.circuit, true)}
    <div class="news">
      <h2>${latest ? "The latest results are in" : "The season starts soon"}</h2>
      <p>${esc(main.name)}, ${showDate(main.date)}. ${latest ? "No spoilers here: open the race to see what was predicted." : ""}</p>
      <div class="buttons">
        <a class="button main" href="#/${season}/${main.round}">See the prediction</a>
        <button class="button" id="to-schedule">All races</button>
      </div>
      ${nextLine}
    </div>
  </section>`;
}

function raceCard(season, race, isNext) {
  const finished = race.podium.length > 0;
  const past = race.date && localDate(race.date) < today();
  const state = finished ? "Finished" : past ? "Awaiting results" : isNext ? "Next race" : "Upcoming";
  const podium = race.podium.map((driver) =>
    spoilersOn()
      ? `<li><b>${driver.position}</b><i ${teamStyle(driver.team)}></i><span>${esc(driver.first)} <strong>${esc(driver.last)}</strong></span></li>`
      : `<li aria-hidden="true"><b>${driver.position}</b><i></i><em style="width:${70 - driver.position * 10}%"></em></li>`,
  );
  // Not an <a>: browsers show a link's address in the corner on hover
  return `<li><div class="race${isNext ? " next" : ""}" role="link" tabindex="0" data-go="#/${season}/${race.round}">
    <span class="row"><span class="caps">Round ${race.round}</span><span class="${finished ? "pill" : "state"}">${state}</span></span>
    <h3>${esc(race.name)}</h3>
    <p class="where caps">${esc(place(race))}</p>
    <p class="date">${showDate(race.date)}</p>
    ${trackDrawing(race.circuit)}
    ${finished ? `<ol class="podium">${podium.join("")}</ol>` : ""}
  </div></li>`;
}

const seasonPicker = (seasons, year, path) =>
  `<label for="year">Season
    <select id="year" data-path="${path}">${[...seasons]
      .reverse()
      .map((y) => `<option${y === year ? " selected" : ""}>${y}</option>`)
      .join("")}</select>
  </label>`;

async function showSchedule(year) {
  const front = currentSeason();
  const [frontRaces, races, following] = await Promise.all([
    load(`data/${front}.json`),
    load(`data/${year}.json`),
    info.seasons.includes(front + 1) ? load(`data/${front + 1}.json`) : [],
  ]);
  const next = races.find((race) => !race.podium.length);
  document.title = `Gridcast ${year}`;
  return `${hero(front, frontRaces, following[0])}
    <section class="schedule band" id="schedule">
      <div class="head">
        <h2>${year} schedule</h2>
        ${seasonPicker(info.seasons, year, "#/")}
      </div>
      <ol class="races">${races.map((race) => raceCard(year, race, race === next)).join("")}</ol>
    </section>`;
}

const outcome = (row) =>
  row.position ?? { NC: "DNF", RT: "DNF", DQ: "DSQ", DNS: "DNS" }[row.status] ?? row.status ?? "";

function predictionTable(session, rows, actual) {
  const finish = new Map(actual.map((row) => [`${row.first} ${row.last}`, row]));
  const top = Math.max(...rows.map((row) => row.win), 0.01);
  const [first, second, third] = CHANCES[session];
  const body = rows.map((row) => {
    const result = finish.get(`${row.first} ${row.last}`);
    const hit = result && result.position === row.position;
    return `<tr>
      <td class="pos">${row.position}</td>
      <td class="driver" ${teamStyle(row.team)}>${esc(row.first)} <strong>${esc(row.last)}</strong><small>${esc(row.team)}</small></td>
      <td class="chance"><div><i style="width:${(70 * row.win) / top}%"></i>${percent(row.win)}</div></td>
      <td class="num">${percent(row.podium)}</td>
      <td class="num">${percent(row.top10)}</td>
      ${actual.length ? `<td class="num${hit ? " hit" : ""}">${result ? esc(outcome(result)) : "DNS"}</td>` : ""}
    </tr>`;
  });
  return `<table><thead><tr><th><span aria-label="Predicted position">Pos</span></th><th>Driver</th><th>${first}</th>
    <th class="num">${second}</th><th class="num">${third}</th>${actual.length ? '<th class="num">Actual</th>' : ""}</tr></thead>
    <tbody>${body.join("")}</tbody></table>`;
}

function resultTable(session, rows) {
  // [heading, cell text] of the columns after the driver
  let columns;
  if (session.startsWith("practice"))
    columns = [["Best lap", (r) => lapTime(r.best)], ["Laps", (r) => r.laps]];
  else if (session.endsWith("qualifying"))
    columns = ["q1", "q2", "q3"].map((part) => [part.toUpperCase(), (r) => lapTime(r[part])]);
  else
    columns = [
      ["Grid", (r) => r.grid],
      ["Laps", (r) => r.laps],
      ["Fastest lap", (r) => lapTime(r.fastest)],
      ["Points", (r) => r.points],
    ];
  const body = rows.map(
    (row) => `<tr><td class="pos">${esc(outcome(row))}</td>
      <td class="driver" ${teamStyle(row.team)}>${esc(row.first)} <strong>${esc(row.last)}</strong><small>${esc(row.team)}</small></td>
      ${columns.map(([, cell]) => `<td class="num">${esc(cell(row))}</td>`).join("")}</tr>`,
  );
  return `<div class="wide"><table><thead><tr><th>Pos</th><th>Driver</th>${columns
    .map(([heading]) => `<th class="num">${heading}</th>`)
    .join("")}</tr></thead><tbody>${body.join("")}</tbody></table></div>`;
}

const choice = {}; // what is picked on the open race page

function resultsTab(race, shown) {
  const sessions = Object.keys(SESSIONS).filter((name) => race.results[name]?.length);
  if (!sessions.length)
    return `<div class="hidden-note"><h2>No results yet</h2><p>They appear here once the sessions have been run.</p></div>`;
  if (!shown)
    return `<div class="hidden-note"><h2>Results are hidden</h2>
      <p>Turn on Show results in Settings to see them everywhere, or open just this race.</p>
      <button class="button" id="reveal">Show results for this race</button></div>`;
  const session = sessions.includes(choice.result) ? choice.result : sessions.at(-1);
  const options = sessions.map(
    (name) => `<option value="${name}"${name === session ? " selected" : ""}>${SESSIONS[name]}</option>`,
  );
  return `<div class="pick"><label for="session">Session</label><select id="session">${options.join("")}</select>
      ${spoilersOn() ? "" : '<button class="button" id="hide">Hide results</button>'}</div>
    ${resultTable(session, race.results[session])}`;
}

function predictionsTab(race, shown) {
  const { qualifying = {}, race: racing = {} } = race.predictions;
  const available = Object.keys(STAGES).filter((name) => racing[name] || qualifying[name]);
  if (!available.length)
    return `<div class="hidden-note"><h2>No predictions</h2><p>None were made for this race.</p></div>`;
  // The after-qualifying prediction gives the grid away: start one step earlier
  const safe = available.filter((name) => shown || name !== "post_qualifying");
  const stage = available.includes(choice.stage) ? choice.stage : safe.at(-1) || available.at(-1);
  const stages = Object.keys(STAGES).map(
    (name) =>
      `<button data-stage="${name}" aria-pressed="${name === stage}"${available.includes(name) ? "" : " disabled"}>${STAGES[name][0]}</button>`,
  );
  // Qualifying has no prediction after it has been run: keep showing the last one
  const lastQualifying = Object.keys(STAGES).filter((name) => qualifying[name]).at(-1);
  const qualifyingStage = qualifying[stage] ? stage : lastQualifying;
  const show = choice.session || "race";
  const panel = (session, name, note) => `<section class="${session === "race" ? "race-panel" : session}">
      <h2>${SESSIONS[session]}</h2><p class="note">${note}</p>
      ${name ? predictionTable(session, race.predictions[session][name], shown ? race.results[session] || [] : []) : '<p class="note">No prediction.</p>'}
    </section>`;
  const made = race.is_backtest
    ? " Worked out after the season, from data available before each session."
    : "";
  return `<div class="choices" role="group" aria-label="Predicted">${stages.join("")}</div>
    <p class="note">${STAGES[stage][1]}${made}</p>
    <div class="choices which" role="group" aria-label="Session">${["qualifying", "race"]
      .map((name) => `<button data-session="${name}" aria-pressed="${name === show}">${SESSIONS[name]}</button>`)
      .join("")}</div>
    <div class="pair" data-show="${show}">
      ${panel("qualifying", qualifyingStage, qualifyingStage && qualifyingStage !== stage ? `Last predicted ${STAGES[qualifyingStage][0].toLowerCase()}.` : "")}
      ${panel("race", racing[stage] ? stage : null, "")}
    </div>`;
}

async function showRace(year, round) {
  const race = await load(`data/${year}/${round}.json`);
  const key = `${year}/${round}`;
  if (choice.key !== key)
    Object.assign(choice, { key, tab: null, session: null, stage: null, result: null });
  const shown = spoilersOn() || revealed.has(key);
  const predicted = Object.keys(race.predictions).length > 0;
  const tab = choice.tab || (predicted ? "predictions" : "results");
  document.title = `Gridcast ${year}`;
  const tabs = ["results", "predictions"].map(
    (name) =>
      `<button data-tab="${name}" aria-pressed="${name === tab}">${name === "results" ? "Results" : "Predictions"}</button>`,
  );
  return `<section class="race-head band">
      <button class="back" data-go="#/${year}"><svg viewBox="0 0 9 14" aria-hidden="true"><path d="M7.5 1.5 2 7l5.5 5.5"/></svg>Schedule</button>
      <div class="race-title"><div>
        <b class="caps">Round ${race.round}</b>
        <h1>${esc(race.name)}</h1>
        <p class="caps">${esc(place(race))}</p><p>${showDate(race.date, true)}</p></div>
      ${trackDrawing(race.circuit)}</div>
      <div class="race-tabs" role="group" aria-label="Race">${tabs.join("")}</div>
    </section>
    <section class="race-body band">${tab === "results" ? resultsTab(race, shown) : predictionsTab(race, shown)}</section>`;
}

function retentionTable(drivers) {
  const predicted = drivers[0].chance != null;
  const known = drivers[0].outcome != null;
  const next = (row) =>
    ({ stayed: "Stayed", switched: `To ${row.next_team}`, left: "No seat" })[row.outcome];
  const body = drivers.map((row) => {
    const right = predicted && known && row.chance > 0.5 === (row.outcome === "stayed");
    return `<tr>
      ${spoilersOn() ? `<td class="pos">${row.season_rank}</td>` : ""}
      <td class="driver" ${teamStyle(row.team)}>${esc(row.first)} <strong>${esc(row.last)}</strong><small>${esc(row.team)}</small></td>
      ${predicted ? `<td class="chance"><div><i style="width:${70 * row.chance}%"></i>${percent(row.chance)}</div></td>` : ""}
      ${known ? `<td class="num${right ? " hit" : ""}">${esc(next(row))}</td>` : ""}
    </tr>`;
  });
  return `<table><thead><tr>${spoilersOn() ? '<th><span aria-label="Championship position">Pos</span></th>' : ""}<th>Driver</th>
    ${predicted ? "<th>Chance of staying</th>" : ""}${known ? '<th class="num">Next season</th>' : ""}</tr></thead>
    <tbody>${body.join("")}</tbody></table>`;
}

const stayRates = (group) => `<section><h3>${esc(group.title)}</h3>
  <table class="rates">${group.rows
    .map(
      (row) => `<tr><th scope="row">${esc(row.name)}</th>
      <td class="chance"><div><i style="width:${(80 * row.stayed) / row.drivers}%"></i>${percent(row.stayed / row.drivers)}</div></td>
      <td class="num">${row.stayed} of ${row.drivers}</td></tr>`,
    )
    .join("")}</table></section>`;

async function showRetention(wanted) {
  const { seasons, groups, record } = await load("data/retention.json");
  const years = Object.keys(seasons).map(Number);
  const year = years.includes(wanted) ? wanted : years.at(-1);
  const drivers = seasons[year];
  const known = drivers[0].outcome != null;
  const note = known
    ? drivers[0].chance != null
      ? "Worked out from earlier seasons only. Green means the prediction leaned the right way."
      : "The first seasons in the data have no prediction: the model learns from them."
    : "Based on results only. The model doesn't know about contracts, retirements or announced moves.";
  document.title = "Gridcast Retention";
  return `<section class="race-head band"><div class="page-title">
      <h1>${known ? `Who kept their seat for ${year + 1}?` : `Who keeps their seat for ${year + 1}?`}</h1>
      <p>The chance that each ${year} driver starts ${year + 1} with the same team.</p>
    </div></section>
    <section class="race-body band retention">
      <div>
        <div class="head"><p class="note">${note}</p>${seasonPicker(years, year, "#/retention/")}</div>
        ${retentionTable(drivers)}
      </div>
      <aside>
        <h2>Who tends to stay</h2>
        <p class="note">Share of drivers who kept their seat, ${years[0]} to ${years.at(-1) - 1}.</p>
        ${groups.map(stayRates).join("")}
        <h2>How good are the predictions?</h2>
        <p class="note">Since ${record.since} they were right for ${record.correct} of ${record.drivers} drivers. Always guessing that a driver stays gets ${record.stayed}, so read them as a ranking of who is most at risk.</p>
        <p class="note">A renamed team counts as the same team. Drivers with fewer than five races in a season are left out.</p>
      </aside>
    </section>`;
}

let drawing = 0;
async function draw() {
  const turn = ++drawing;
  const parts = location.hash.replace(/^#\/?/, "").split("/");
  const retention = parts[0] === "retention";
  const [year, round] = parts.map(Number);
  let html;
  try {
    tracks ??= await load("tracks.json");
    info ??= await load("data/index.json");
    const season = info.seasons.includes(year) ? year : currentSeason();
    if (retention) html = await showRetention(round);
    else html = round ? await showRace(season, round) : await showSchedule(season);
  } catch (error) {
    console.error(error);
    html = `<p class="wait">This page could not be loaded. <a href="#/">Back to the schedule</a></p>`;
  }
  if (turn !== drawing) return; // a newer page was opened meanwhile
  view.innerHTML = html;
  spoilerSwitch.checked = spoilersOn();
  document.getElementById("tabs").innerHTML = TABS.map(
    (tab) => `<a href="${tab.href}"${(tab.name === "Retention") === retention ? ' aria-current="page"' : ""}>${tab.name}</a>`,
  ).join("");
  if (info)
    document.getElementById("updated").textContent =
      `Data updated ${new Date(info.generated).toLocaleDateString("en-GB", { dateStyle: "long" })}.`;
}

const toSchedule = () => document.getElementById("schedule")?.scrollIntoView();

// A redraw replaces the control that was used, so hand keyboard focus to its successor
async function redraw(focus) {
  await draw();
  view.querySelector(focus)?.focus({ preventScroll: true });
}

function follow(event) {
  const target = event.target.closest("[data-go]");
  if (!target) return false;
  if (event.ctrlKey || event.metaKey || event.button === 1) open(target.dataset.go);
  else location.hash = target.dataset.go;
  return true;
}
view.addEventListener("auxclick", (event) => event.button === 1 && follow(event));
view.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && event.target.matches(".race")) follow(event);
});
view.addEventListener("click", (event) => {
  if (follow(event)) return;
  const button = event.target.closest("button");
  if (!button) return;
  if (button.id === "to-schedule") return toSchedule();
  if (button.id === "reveal") revealed.add(choice.key);
  if (button.id === "hide") revealed.delete(choice.key);
  for (const name of ["tab", "session", "stage"])
    if (button.dataset[name]) {
      choice[name] = button.dataset[name];
      return redraw(`[data-${name}=${button.dataset[name]}]`);
    }
  redraw(button.id === "reveal" ? "#session" : "#reveal");
});
view.addEventListener("change", (event) => {
  if (event.target.id === "year") location.hash = event.target.dataset.path + event.target.value;
  if (event.target.id === "session") {
    choice.result = event.target.value;
    redraw("#session");
  }
});
spoilerSwitch.addEventListener("change", () => {
  localStorage.setItem("showResults", spoilerSwitch.checked ? "yes" : "no");
  revealed.clear();
  draw();
});
document.addEventListener("click", (event) => {
  if (!settings.contains(event.target)) settings.open = false;
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") settings.open = false;
});
window.addEventListener("hashchange", async (event) => {
  await draw();
  // "#/2025" is the schedule: go back to the race just left, else to the top of the list
  if (!/^#\/\d{4}$/.test(location.hash)) return scrollTo({ top: 0, behavior: "instant" });
  const left = view.querySelector(`[data-go="${new URL(event.oldURL).hash}"]`);
  if (!left) return toSchedule();
  left.scrollIntoView({ block: "center", behavior: "instant" });
  left.focus({ preventScroll: true });
});
draw();
