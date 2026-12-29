"use strict";

// Add future pages (results, drivers, teams) here and in draw()
const TABS = [
  { name: "Schedule", href: "#/" },
  { name: "Accuracy", href: "#/accuracy" },
  { name: "Retention", href: "#/retention" },
  { name: "Pipeline", href: "#/pipeline" },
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
const MONTHS = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"];
// First practice to race: "6 \u2013 8 MAR" or "27 FEB \u2013 1 MAR"
const weekend = ({ start, date }, withYear = false) => {
  if (!date) return `<span class="pill">Date to be confirmed</span>`;
  const [first, last] = [start, date].map(localDate);
  const [from, to] = [first, last].map((day) => MONTHS[day.getMonth()]);
  const days =
    from === to
      ? `${first.getDate()} \u2013 ${last.getDate()} ${to}`
      : `${first.getDate()} ${from} \u2013 ${last.getDate()} ${to}`;
  return `<span class="pill">${days}${withYear ? ` ${last.getFullYear()}` : ""}</span>`;
};
const stillPage = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
const today = () => new Date(new Date().setHours(0, 0, 0, 0));
const place = (race) =>
  race.circuit ? [race.circuit, race.city].filter(Boolean).join(", ") : race.city || "Track to be confirmed";

async function load(path) {
  if (!cache.has(path)) {
    const response = await fetch(path, { cache: "no-cache" }); // asks the server whether it changed
    if (!response.ok) throw new Error(`${path}: ${response.status}`);
    cache.set(path, await response.json());
  }
  return cache.get(path);
}

// `lap` makes a dot go round, taking that many seconds
function trackDrawing(circuit, lap) {
  const track = tracks[circuit];
  if (!track) return "";
  // Moved by drive()
  const dot = lap && !stillPage() ? `<circle r="7" data-lap="${lap}" style="offset-path:path('${track.d}')"/>` : "";
  return `<svg class="track" viewBox="-9 -9 ${track.w + 18} ${track.h + 18}" aria-hidden="true">
    <path class="kerb" d="${track.d}"/><path class="road" d="${track.d}"/>${dot}</svg>`;
}

// When a car would reach each part of the track, as animation steps. Speeds are shares of
// the top speed and distances shares of the lap: corners limit the speed by how far they
// turn, then braking takes about 3% of a lap and getting back to top speed about 8%.
function lapSteps(path) {
  const count = 300;
  const length = path.getTotalLength();
  const points = Array.from({ length: count }, (_, i) => path.getPointAtLength((length * i) / count));
  // How far the road turns at each point, in degrees
  const turns = points.map((point, i) => {
    const [before, after] = [points[(i + count - 1) % count], points[(i + 1) % count]];
    const [ax, ay, bx, by] = [point.x - before.x, point.y - before.y, after.x - point.x, after.y - point.y];
    return (Math.abs(Math.atan2(ax * by - ay * bx, ax * bx + ay * by)) * 180) / Math.PI;
  });
  // A corner is what turns within 3% of a lap: a slight bend (30 degrees) is taken at 75%
  // of the top speed, a right angle at 35% and a hairpin at 18%
  const speeds = turns.map((_, i) => {
    let corner = 0;
    for (let near = -4; near <= 4; near++) corner += turns[(i + near + count) % count];
    return 0.15 + 0.85 * Math.exp(-Math.max(0, corner - 12) / 54);
  });
  // Twice round, because the end of a lap leads into the next one
  const [speedUp, brake] = [1 / 0.08 / count, 1 / 0.03 / count];
  for (let i = 1; i < 2 * count; i++)
    speeds[i % count] = Math.min(speeds[i % count], Math.sqrt(speeds[(i - 1) % count] ** 2 + speedUp));
  for (let i = 2 * count - 1; i > 0; i--)
    speeds[(i - 1) % count] = Math.min(speeds[(i - 1) % count], Math.sqrt(speeds[i % count] ** 2 + brake));
  const times = [0];
  for (let i = 0; i < count; i++) times.push(times[i] + 2 / (speeds[i] + speeds[(i + 1) % count]));
  return times.map((time, i) => ({ offset: Math.min(1, time / times[count]), offsetDistance: `${(100 * i) / count}%` }));
}

// An <animateMotion> would stand still until the fonts have loaded as well
function drive() {
  const dot = view.querySelector("figure circle");
  if (!dot || dot.getAnimations().length) return;
  dot.animate(lapSteps(dot.parentNode.querySelector("path")), { duration: dot.dataset.lap * 1000, iterations: Infinity });
}

function currentSeason() {
  const started = info.seasons.filter((year) => year <= today().getFullYear());
  return started.at(-1) ?? info.seasons[0];
}

// A round "i" whose explanation opens on hover, tap or Enter. It is placed under the
// nearest .titled or .stages element, so it always fits the page
const hint = (about, text) =>
  `<button class="info" aria-label="About ${about}" aria-expanded="false"></button><p class="bubble" role="note">${text}</p>`;
const titled = (heading, text) => `<div class="titled"><h2>${heading}</h2>${hint(heading.toLowerCase(), text)}</div>`;
function closeBubbles(except) {
  for (const button of document.querySelectorAll(".info[aria-expanded=true]"))
    if (button !== except) button.setAttribute("aria-expanded", "false");
}

const resultsSwitch = (on) =>
  `<label class="switch"><span>Show results</span><input type="checkbox" role="switch" data-spoilers${on ? " checked" : ""}></label>`;

const podiumList = (podium) =>
  `<ol class="podium">${podium
    .map((driver) =>
      spoilersOn()
        ? `<li><b>${driver.position}</b><i ${teamStyle(driver.team)}></i><span>${esc(driver.first)} <strong>${esc(driver.last)}</strong></span></li>`
        : `<li aria-hidden="true"><b>${driver.position}</b><i></i><em style="width:${70 - driver.position * 10}%"></em></li>`,
    )
    .join("")}</ol>`;

// The red side of the front page, made of slanted checks like the logo's. They are small
// at its edge, grow, and turn into plain red further in.
// `depth(x, y)` is how far a point lies inside the edge; `size` is the height of a check
function checks(name, width, height, size, depth) {
  const wide = size * 1.45;
  const slope = 0.29;
  const paths = { base: "", check: "" };
  const check = (x, top, bottom, half) => {
    const rise = half * slope;
    return `M${[x - half, top + rise, x + half, top - rise].map((n) => n.toFixed(2)).join(" ")}V${(bottom - rise).toFixed(2)}L${(x - half).toFixed(2)} ${(bottom + rise).toFixed(2)}z`;
  };
  const sized = (x, y, scale) => check(x, y - (size / 2) * scale, y + (size / 2) * scale, (wide / 2) * scale);
  for (let column = 0; column * wide < width; column++) {
    const x = (column + 0.5) * wide;
    const solid = [];
    for (let row = 0; ; row++) {
      const y = (row + 0.5) * size - x * slope;
      if (y > height + size) break;
      const inside = depth(x, y) / size;
      const even = (row + column) % 2 === 0;
      // Full size next to the plain red, so that it joins up, else clearly smaller
      const joined = () =>
        [[wide, -wide * slope], [-wide, wide * slope], [0, size], [0, -size]].some(([dx, dy]) => depth(x + dx, y + dy) >= size);
      if (inside >= 1) solid.push(y);
      else if (even && inside > -2) paths.base += sized(x, y, joined() ? 1 : Math.min(0.72, 0.8 + inside * 0.28));
      if (!even && inside >= 1 && inside < 5) paths.check += sized(x, y, 1.02 - inside * 0.13);
    }
    if (solid.length) paths.base += check(x, solid[0] - size / 2, solid.at(-1) + size / 2, wide / 2);
  }
  return `<svg class="checks ${name}" viewBox="0 0 ${width} ${height}" preserveAspectRatio="xMinYMin slice" aria-hidden="true">
    <path d="${paths.base}"/><path class="check" d="${paths.check}"/></svg>`;
}
// Beside the text the front page is 100 high, and the red hangs below it into the schedule.
// On upright screens the page is 100 wide, with one drawing for the top edge and one for the bottom
const CHECKS =
  checks("side", 300, 125, 3.4, (x, y) => Math.min((x - 50 + 0.45 * y) * 0.91, (Math.min(116, 92 + 0.32 * x) - y) * 0.95)) +
  checks("below", 100, 150, 3.6, (x, y) => (y - 28.5 + 0.19 * x) * 0.97) +
  checks("under", 100, 48, 3.6, (x, y) => (24 + 0.17 * x - y) * 0.98);

function hero(season, races, nextOpener) {
  const latest = races.filter((race) => race.podium.length).at(-1);
  const upcoming = races.find((race) => !race.podium.length);
  const main = latest || upcoming;
  const next = latest && (upcoming || nextOpener);
  const seeResults = spoilersOn()
    ? `<button class="button results" data-go="#/${season}/${main.round}/results">See results</button>`
    : '<button class="button" disabled title="Turn on Show results first">See results</button>';
  return `<section class="hero band">
    ${CHECKS}
    <div class="news">
      <p class="caps label">Round ${main.round} ${weekend(main, true)}</p>
      <h1>${esc(main.name)}</h1>
      <div class="line">
        <h2>${latest ? "Results Available" : "Season opener"}</h2>
        ${latest ? resultsSwitch(spoilersOn()) : ""}
      </div>
      <div class="buttons">
        ${latest ? seeResults : ""}
        <button class="button main" data-go="#/${season}/${main.round}/predictions">See prediction</button>
        <button class="button" id="to-schedule">All races</button>
      </div>
      ${next ? `<p class="next-line"><span>Next up: <b>${esc(next.name)}</b></span> ${weekend(next, !upcoming)}</p>` : ""}
    </div>
    <figure>${trackDrawing(main.circuit, main.lap || 90)}<figcaption class="caps">${esc(place(main))}</figcaption></figure>
  </section>`;
}

function raceCard(season, race, isNext) {
  const finished = race.podium.length > 0;
  const past = race.date && localDate(race.date) < today();
  const state = past ? "Awaiting results" : isNext ? "Next race" : "Upcoming";
  return `<li><div class="race${isNext ? " next" : ""}${finished ? " finished" : ""}" role="link" tabindex="0" data-go="#/${season}/${race.round}">
    <span class="row"><span class="caps label">Round ${race.round}</span>${finished ? '<span class="pill done">Finished</span>' : `<span class="pill">${state}</span>`}</span>
    <h3>${esc(race.name)}</h3>
    <p class="where caps">${esc(place(race))}</p>
    <p class="date">${weekend(race)}</p>
    ${trackDrawing(race.circuit)}
    ${finished ? podiumList(race.podium) : ""}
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
    <section class="schedule band">
      <div class="head" id="schedule">
        <h2>${year} Schedule</h2>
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
      <p>Show them for this race, or for every race in Settings.</p>
      <button class="button" id="reveal">Show results for this race</button></div>`;
  const session = sessions.includes(choice.result) ? choice.result : sessions.at(-1);
  const options = sessions.map(
    (name) => `<option value="${name}"${name === session ? " selected" : ""}>${SESSIONS[name]}</option>`,
  );
  return `<div class="pick"><label for="session">Session</label><select id="session">${options.join("")}</select>
      ${spoilersOn() ? "" : '<button class="button" id="hide">Hide results</button>'}</div>
    ${resultTable(session, race.results[session])}`;
}

// Which predictions to show, and the buttons to pick others
function stagePicker(available, shown) {
  // The after-qualifying prediction gives the grid away: start one step earlier
  const safe = available.filter((name) => shown || name !== "post_qualifying");
  const stage = available.includes(choice.stage) ? choice.stage : safe.at(-1) || available.at(-1);
  if (stage) choice.stage = stage; // so that turning results on or off doesn't switch it
  const buttons = Object.keys(STAGES).map(
    (name) =>
      `<button data-stage="${name}" aria-pressed="${name === stage}"${available.includes(name) ? "" : " disabled"}>${STAGES[name][0]}</button>`,
  );
  return { stage, buttons: `<div class="choices" role="group" aria-label="Predicted">${buttons.join("")}</div>` };
}

const canExpect = (race) => Boolean(race.expected || race.predictions.race);

// Flags, safety cars and retirements
function expectTab(race, shown) {
  const { sessions = [], race: chances } = race.expected ?? {};
  const racing = race.predictions.race ?? {};
  const { stage, buttons } = stagePicker(Object.keys(STAGES).filter((name) => racing[name]), shown);
  const risks = (racing[stage] ?? []).filter((row) => row.dnf != null).sort((a, b) => b.dnf - a.dnf);
  const total = risks.reduce((sum, row) => sum + row.dnf, 0);
  const top = risks[0]?.dnf;
  return `<section class="expect">${titled("What to expect", "Yellow flags are based on earlier sessions at this track and on recent races elsewhere. The other chances are averages of recent races: past results at a track don't improve them.")}
    <div class="expect-parts">
      ${chances ? `<div>
        <h3>Flags</h3>
        <table><thead><tr><th>Session</th><th class="num">Yellow flags</th><th class="num">Red flag chance</th></tr></thead><tbody>${sessions
      .map(({ session, yellow, red }) => `<tr><td>${SESSIONS[session] ?? esc(session)}</td><td class="num">about ${Math.round(yellow)}</td><td class="num">${percent(red)}</td></tr>`)
      .join("")}</tbody></table>
        <h3>In a typical race</h3>
        <table class="rates"><tbody>${[
        ["Safety car", chances.safety_car],
        ["Virtual safety car", chances.virtual_safety_car],
        ["A car out on the first lap", chances.first_lap],
      ]
        .map(([name, chance]) => `<tr><th scope="row">${name}</th><td class="num">${percent(chance)}</td></tr>`)
        .join("")}</tbody></table>
      </div>` : ""}
      ${risks.length ? `<div>
        <h3>Risk of retiring</h3>
        <p class="note">About ${total.toFixed(1)} retirements expected. The order is only a rough guide: retirements are hard to predict.</p>
        <div class="stages">${buttons}</div>
        <table><tbody>${risks
      .map((row) => `<tr><td class="driver" ${teamStyle(row.team)}>${esc(row.first)} <strong>${esc(row.last)}</strong></td><td class="chance"><div><i style="width:${(70 * row.dnf) / top}%"></i>${percent(row.dnf)}</div></td></tr>`)
      .join("")}</tbody></table>
      </div>` : ""}
    </div>
  </section>`;
}

function predictionsTab(race, shown) {
  const { qualifying = {}, race: racing = {} } = race.predictions;
  const available = Object.keys(STAGES).filter((name) => racing[name] || qualifying[name]);
  if (!available.length)
    return `<div class="hidden-note"><h2>No predictions</h2><p>None were made for this race.</p></div>`;
  const { stage, buttons } = stagePicker(available, shown);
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
  const hasResults = ["qualifying", "race"].some((name) => race.results[name]?.length);
  return `<div class="stages">${buttons}${hint("this prediction", STAGES[stage][1] + made)}
      ${hasResults ? resultsSwitch(shown) : ""}</div>
    <div class="choices which" role="group" aria-label="Session">${["qualifying", "race"]
      .map((name) => `<button data-session="${name}" aria-pressed="${name === show}">${SESSIONS[name]}</button>`)
      .join("")}</div>
    <div class="pair" data-show="${show}">
      ${panel("qualifying", qualifyingStage, qualifyingStage && qualifyingStage !== stage ? `Last predicted ${STAGES[qualifyingStage][0].toLowerCase()}.` : "")}
      ${panel("race", racing[stage] ? stage : null, "")}
    </div>`;
}

// The sessions still to come, until the weekend is over
function forecastStrip(race) {
  const coming = (race.forecast ?? []).filter(({ start }) => new Date(start) > Date.now());
  if (!coming.length) return "";
  const wet = coming.some(({ session, rain }) => ["qualifying", "race"].includes(session) && rain >= 50);
  return `<section class="forecast" aria-label="Weather forecast"><h2>Weather forecast</h2>
    ${wet ? '<p class="wet">Rain is likely. Predictions have been less accurate in wet sessions.</p>' : ""}
    <dl>${coming
      .map(
        ({ session, start, rain, temp, wind }) => `<div${rain >= 50 ? ' class="rainy"' : ""}><dt>${SESSIONS[session] ?? esc(session)}</dt>
        <dd><b>${rain == null ? "Rain not known" : `${rain}% rain`}</b><span>${Math.round(temp)} °C, wind ${Math.round(wind)} km/h</span><span>${moment(start)}</span></dd></div>`,
      )
      .join("")}</dl>
    <p class="note">Highest chance of rain during each session, in your local time. Forecast by <span class="link" role="link" tabindex="0" data-go="https://open-meteo.com/">Open-Meteo</span>.</p>
  </section>`;
}

const RACE_TABS = {
  results: ["Results", resultsTab],
  predictions: ["Predictions", predictionsTab],
  expect: ["What to expect", expectTab],
};

async function showRace(year, round, wantedTab) {
  const race = await load(`data/${year}/${round}.json`);
  const key = `${year}/${round}`;
  if (choice.key !== key)
    Object.assign(choice, { key, tab: null, session: null, stage: null, result: null });
  const shown = spoilersOn() || revealed.has(key);
  const predicted = Object.keys(race.predictions).length > 0;
  const names = Object.keys(RACE_TABS).filter((name) => name !== "expect" || canExpect(race));
  const tab = [choice.tab, wantedTab].find((name) => names.includes(name)) || (predicted ? "predictions" : "results");
  document.title = `Gridcast ${year}`;
  const tabs = names.map(
    (name) => `<button data-tab="${name}" aria-pressed="${name === tab}">${RACE_TABS[name][0]}</button>`,
  );
  return `<section class="race-head band">
      <button class="back" data-go="#/${year}"><svg viewBox="0 0 9 14" aria-hidden="true"><path d="M7.5 1.5 2 7l5.5 5.5"/></svg>Schedule</button>
      <div class="race-title"><div>
        <b class="caps label">Round ${race.round}</b>
        <h1>${esc(race.name)}</h1>
        <p class="caps">${esc(place(race))}</p><p class="when">${weekend(race, true)}</p></div>
      ${trackDrawing(race.circuit)}</div>
      <div class="race-tabs" role="group" aria-label="Race">${tabs.join("")}</div>
    </section>
    <section class="race-body band">${forecastStrip(race)}${RACE_TABS[tab][1](race, shown)}</section>`;
}

function retentionTable(year, drivers) {
  const predicted = drivers[0].chance != null;
  const known = drivers[0].outcome != null;
  const contracts = drivers.some((row) => row.contract_until);
  const until = (row) =>
    row.contract_until ? `${row.contract_until}<small>${esc(row.contract_note || (row.contract_confirmed ? "" : "Estimate"))}</small>` : "Not known";
  const announced = !known && drivers.some((row) => row.signed);
  const seat = (row) =>
    ({ stayed: "Confirmed", switched: `To ${row.signed_team}`, left: "Lost seat" })[row.signed] ?? "Not known";
  const next = (row) =>
    ({ stayed: "Stayed", switched: `To ${row.next_team}`, left: "No seat" })[row.outcome];
  const body = drivers.map((row) => {
    const right = predicted && known && row.chance > 0.5 === (row.outcome === "stayed");
    return `<tr>
      ${spoilersOn() ? `<td class="pos">${row.season_rank}</td>` : ""}
      <td class="driver" ${teamStyle(row.team)}>${esc(row.first)} <strong>${esc(row.last)}</strong><small>${esc(row.team)}</small></td>
      ${predicted ? `<td class="chance"><div><i style="width:${70 * row.chance}%"></i>${percent(row.chance)}</div></td>` : ""}
      ${contracts ? `<td class="num until">${until(row)}</td>` : ""}
      ${announced ? `<td class="num seat${row.signed ? ` ${row.signed}` : ""}">${esc(seat(row))}</td>` : ""}
      ${known ? `<td class="num${right ? " hit" : ""}">${esc(next(row))}</td>` : ""}
    </tr>`;
  });
  return `<table><thead><tr>${spoilersOn() ? '<th><span aria-label="Championship position">Pos</span></th>' : ""}<th>Driver</th>
    ${predicted ? "<th>Chance of staying</th>" : ""}${contracts ? '<th class="num">Contract until</th>' : ""}${announced ? `<th class="num">${year + 1} seat</th>` : ""}${known ? '<th class="num">Next season</th>' : ""}</tr></thead>
    <tbody>${body.join("")}</tbody></table>`;
}

// `rows` are [name, count, total]
const rateTable = (title, rows) => `<section><h3>${esc(title)}</h3>
  <table class="rates">${rows
    .map(
      ([name, count, total]) => `<tr><th scope="row">${esc(name)}</th>
      <td class="chance"><div><i style="width:${(80 * count) / total}%"></i>${percent(count / total)}</div></td>
      <td class="num">${count} of ${total}</td></tr>`,
    )
    .join("")}</table></section>`;
const stayRates = ({ title, rows }) => rateTable(title, rows.map((row) => [row.name, row.stayed, row.drivers]));

const newDrivers = (year, drivers) =>
  drivers.length
    ? `<p class="note sources">Also on the ${year} grid: ${drivers.map(({ name, team }) => `<b>${esc(name)}</b> (${esc(team)})`).join(", ")}.</p>`
    : "";

// The articles the contract dates come from
function contractSources(drivers) {
  const links = [...new Set(drivers.map((row) => row.contract_source).filter(Boolean))].map(
    (url) => `<span class="link" role="link" tabindex="0" data-go="${esc(url)}">${esc(new URL(url).hostname.replace("www.", ""))}</span>`,
  );
  return links.length ? `<p class="note sources">Contract dates from ${links.join(" and ")}.</p>` : "";
}

async function showRetention(wanted) {
  const { seasons, groups, record, newcomers = [] } = await load("data/retention.json");
  const years = Object.keys(seasons).map(Number);
  const year = years.includes(wanted) ? wanted : years.at(-1);
  const drivers = seasons[year];
  const known = drivers[0].outcome != null;
  const note = known
    ? drivers[0].chance != null
      ? "Worked out from earlier seasons only. Green means the prediction leaned the right way."
      : "The first seasons in the data have no prediction: the model learns from them."
    : "Based on results only. The model doesn't know about contracts, retirements or announced moves. Announced seats come from Wikipedia's entry list, which is checked every few hours. Contract dates come from news reports of late 2026: an estimate means the team has not made the end date public. Drivers can still leave early or stay longer.";
  document.title = "Gridcast Retention";
  return `<section class="race-head band"><div class="page-title">
      <h1>${known ? `Who kept their seat for ${year + 1}?` : `Who keeps their seat for ${year + 1}?`}</h1>
      <p>The chance that each ${year} driver starts ${year + 1} with the same team.</p>
    </div></section>
    <section class="race-body band retention">
      <div>
        <div class="head">${titled("Drivers", note)}${seasonPicker(years, year, "#/retention/")}</div>
        ${retentionTable(year, drivers)}
        ${known ? "" : newDrivers(year + 1, newcomers)}
        ${contractSources(drivers)}
      </div>
      <aside>
        ${titled("Who tends to stay", `Share of drivers who kept their seat, ${years[0]} to ${years.at(-1) - 1}. A renamed team counts as the same team. Drivers with fewer than five races in a season are left out.`)}
        ${groups.map(stayRates).join("")}
        ${titled("Prediction record", `Always guessing that a driver stays would get ${record.stayed} right, so read the chances as a ranking of who is most at risk.`)}
        <p>Right for <b>${record.correct} of ${record.drivers}</b> drivers since ${record.since}.</p>
      </aside>
    </section>`;
}

function accuracyTable(year, races) {
  const body = races.map(
    ({ round, name, favourite, winner, right, podium }) => `<tr>
      <td><span class="link" role="link" tabindex="0" data-go="#/${year}/${round}">${esc(name.replace(" Grand Prix", ""))}</span></td>
      <td class="driver" ${teamStyle(favourite.team)}><strong>${esc(favourite.last)}</strong><small>${percent(favourite.win)} to win</small></td>
      <td class="${right ? "hit" : ""}">${esc(winner.last)}</td>
      <td class="num">${podium} of 3</td>
    </tr>`,
  );
  return `<table><thead><tr><th>Race</th><th>Favourite</th><th>Winner</th><th class="num">Podium</th></tr></thead>
    <tbody>${body.join("")}</tbody></table>`;
}

async function showAccuracy(wanted) {
  const { seasons, groups, replayed } = await load("data/accuracy.json");
  const years = Object.keys(seasons).map(Number);
  document.title = "Gridcast Accuracy";
  const heading = `<section class="race-head band"><div class="page-title">
      <h1>How good are the predictions?</h1>
      <p>Each finished race, next to what was predicted before it started.</p>
    </div></section>`;
  if (!years.length)
    return `${heading}<section class="race-body band"><div class="hidden-note"><h2>Nothing to compare yet</h2><p>The first race with a prediction will appear here.</p></div></section>`;
  const year = years.includes(wanted) ? wanted : years.at(-1);
  const span = replayed.length > 1 ? `${replayed[0]} to ${replayed.at(-1)}` : replayed[0];
  const made = replayed.length
    ? ` The ${span} predictions were worked out later, from data available before each session.`
    : "";
  return `${heading}
    <section class="race-body band retention">
      <div>
        <div class="head">${titled("Races", `The last prediction before each race. Green means the favourite won, and Podium counts how many of the three predicted drivers finished in the top three.${made}`)}${seasonPicker(years, year, "#/accuracy/")}</div>
        ${spoilersOn()
      ? accuracyTable(year, seasons[year])
      : `<div class="hidden-note"><h2>Results are hidden</h2><p>This list shows who won each race.</p>${resultsSwitch(false)}</div>`}
      </div>
      <aside>
        ${titled("How often they were right", `All ${years.length > 1 ? `races from ${years[0]} to ${years.at(-1)}` : `${year} races`}. First on the grid shows how often simply picking that driver would have been right. Favourite's chance of winning compares the chance it was given with how often it then won.`)}
        ${groups.map(({ title, rows }) => rateTable(title, rows.map((row) => [row.name, row.right, row.total]))).join("")}
      </aside>
    </section>`;
}

const STEPS = {
  is_race_weekend: "Check the race calendar",
  migrate: "Prepare the database",
  extract_f1_site: "Read the Formula 1 website",
  extract_fastf1: "Read FastF1 timing data",
  extract_drivers: "Read driver details",
  extract_circuits: "Read circuits",
  extract_locations: "Find circuit locations",
  extract_forecast: "Read the weather forecast",
  update_lineup: "Read next season's drivers",
  transform_and_load: "Load the database",
  predict: "Predict upcoming races",
};
const STATUSES = { success: "Finished", failed: "Failed", running: "Not finished" };
const HOUR = 3600e3;

const moment = (time) =>
  time
    ? new Date(time).toLocaleString("en-GB", { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })
    : "Not recorded yet";
function fromNow(time) {
  const minutes = (new Date(time) - Date.now()) / 60e3;
  const [amount, unit] =
    Math.abs(minutes) < 60 ? [minutes, "minute"] : Math.abs(minutes) < 48 * 60 ? [minutes / 60, "hour"] : [minutes / 1440, "day"];
  return new Intl.RelativeTimeFormat("en", { numeric: "auto" }).format(Math.round(amount), unit);
}
function duration({ started_at: start, finished_at: end }) {
  if (!end) return "";
  const seconds = Math.round((new Date(end) - new Date(start)) / 1000);
  return seconds < 60 ? `${seconds}s` : `${Math.floor(seconds / 60)}m ${seconds % 60}s`;
}

// The times inside a race weekend at which Airflow starts a run
function runTimes({ start, end }, hours) {
  const times = [];
  const day = new Date(start);
  day.setUTCHours(0, 0, 0, 0);
  for (; day <= new Date(end); day.setUTCDate(day.getUTCDate() + 1))
    for (const hour of hours) {
      const time = day.getTime() + hour * HOUR;
      if (time >= new Date(start) && time <= new Date(end)) times.push(time);
    }
  return times;
}

const state = (status) => `<span class="state ${status}">${STATUSES[status]}</span>`;
const fact = (label, value, more = "") =>
  `<div class="fact"><dt>${label}</dt><dd><b>${value}</b>${more ? `<span>${more}</span>` : ""}</dd></div>`;

async function showPipeline() {
  const page = await load("data/pipeline.json");
  const { runs, windows, sources, stored, last_load: lastLoad, latest_race: latest } = page;
  const [last] = runs;
  // Set if the newest run only looked at the calendar
  const check = page.last_check && !(new Date(page.last_check.started_at) < new Date(last?.started_at)) ? page.last_check : null;
  const newest = check ?? last;
  const judged = check && check.status !== "success" ? check : last;
  const planned = windows.flatMap((event) => runTimes(event, page.run_hours_utc).map((time) => ({ time, event })));
  const next = planned.find(({ time }) => time > Date.now());
  // Give a run two hours to finish and reach the site
  const missed = planned
    .filter(({ time }) => time > new Date(newest?.started_at ?? info.generated) && time < Date.now() - 2 * HOUR)
    .at(-1);
  const failed = judged?.steps.filter((step) => step.status !== "success").map((step) => STEPS[step.step] ?? step.step);
  const [health, detail] = missed
    ? ["Run missed", `Nothing has arrived from the run due ${moment(missed.time)}. Docker may not have been running.`]
    : !judged
      ? ["No runs yet", "The first run will appear here once it has finished."]
      : judged.status === "success"
        ? ["Working", "The last run finished without errors."]
        : ["Needs attention", `The last run stopped at: ${esc(failed.join(", "))}.`];
  const mark = missed || (judged && judged.status !== "success") ? "failed" : judged ? "success" : "";
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone.replaceAll("_", " ");
  document.title = "Gridcast Pipeline";
  return `<section class="race-head band"><div class="page-title">
      <h1>Pipeline</h1>
      <p>How this site gets its data, and when it updates next.</p>
    </div></section>
    <section class="race-body band">
      <dl class="facts">
        <div class="fact ${mark}"><dt>Status</dt><dd><b>${health}</b><span>${detail}</span></dd></div>
        ${fact("Last load", moment(lastLoad), lastLoad ? `${fromNow(lastLoad)}, into the database` : "Loads are recorded from the next run on")}
        ${fact("Last run", moment(newest?.due_at ?? newest?.started_at), newest ? `Started ${fromNow(newest.started_at)}, ${newest.type === "manual" ? "by hand" : "on schedule"}${check?.status === "success" ? ". No race weekend, so only the weather forecast and next season's drivers were checked" : ""}` : "")}
        ${next ? fact("Next scheduled run", moment(next.time), `${fromNow(next.time)}, ${esc(next.event.name)}${next.event.confirmed ? "" : " (estimate)"}`) : fact("Next scheduled run", "Not known yet", "Waiting for the next calendar")}
      </dl>
      <div class="pipeline">
        <div>
          <h2>Latest full run</h2>
          ${last
      ? `<table><thead><tr><th>Step</th><th>Result</th><th class="num">Took</th></tr></thead><tbody>${last.steps
        .map((step) => `<tr><td>${esc(STEPS[step.step] ?? step.step)}</td><td>${state(step.status)}</td><td class="num">${duration(step)}</td></tr>`)
        .join("")}</tbody></table>`
      : '<p class="note">No run has been recorded yet.</p>'
    }
          <h2>Recent full runs</h2>
          ${last
      ? `<table><thead><tr><th>Started</th><th>Type</th><th>Result</th><th class="num">Took</th></tr></thead><tbody>${runs
        .map((run) => `<tr><td>${moment(run.started_at)}</td><td>${run.type === "manual" ? "By hand" : "Scheduled"}</td><td>${state(run.status)}</td><td class="num">${duration(run)}</td></tr>`)
        .join("")}</tbody></table>`
      : '<p class="note">The last ten runs will be listed here.</p>'
    }
        </div>
        <aside>
          ${titled("Schedule", "A race weekend counts from its first session until 36 hours after the race starts. Runs need Docker to be running, and missed ones are not made up later. Until the session times are published, the first run is an estimate.")}
          <p class="note">Every ${24 / page.run_hours_utc.length} hours on race weekends, starting at 00:00 UTC.</p>
          <table><thead><tr><th>Weekend</th><th class="num">First run</th></tr></thead><tbody>${windows
      .slice(0, 4)
      .map((event) => `<tr><td>${esc(event.name)}</td><td class="num">${moment(runTimes(event, page.run_hours_utc)[0])}</td></tr>`)
      .join("")}</tbody></table>
          <h2>Sources</h2>
          <table><thead><tr><th>Source</th><th class="num">Saved</th><th class="num">Waiting</th><th class="num">Failed</th></tr></thead><tbody>${sources
      .map(
        ({ name, unit, counts, last_read: read }) =>
          `<tr><td>${esc(name)}<small>Last new data ${moment(read)}</small></td><td class="num">${(counts.success ?? 0).toLocaleString("en")} ${esc(unit)}</td><td class="num">${counts.pending ?? 0}</td><td class="num">${counts.failed ?? 0}</td></tr>`,
      )
      .join("")}</tbody></table>
          <h2>In the database</h2>
          <table class="rates"><tbody>
            ${latest ? `<tr><th scope="row">Latest race</th><td class="num">${esc(latest.name)} ${latest.season}</td></tr>` : ""}
            <tr><th scope="row">Latest predictions</th><td class="num">${moment(page.last_prediction)}</td></tr>
            ${Object.entries(stored)
      .map(([name, count]) => `<tr><th scope="row">${esc(name)}</th><td class="num">${count.toLocaleString("en")}</td></tr>`)
      .join("")}
          </tbody></table>
        </aside>
      </div>
      <p class="note">Site data written ${moment(info.generated)}. Times are in your time zone (${esc(zone)}).</p>
    </section>`;
}

// Replacing the front page's track would restart its lap, so keep it if it is the same
function show(html) {
  const page = document.createElement("template");
  page.innerHTML = html;
  const [old, fresh] = [view, page.content].map((root) => root.querySelector("figure path"));
  if (!old || old.getAttribute("d") !== fresh?.getAttribute("d")) return view.replaceChildren(page.content);
  for (const part of [".news", ".schedule"])
    view.querySelector(part).replaceWith(page.content.querySelector(part));
}

// Fade from one page to the next, in browsers that can
async function fade(change) {
  if (!document.startViewTransition || stillPage()) return change();
  const transition = document.startViewTransition(change);
  transition.ready.catch(() => { }); // skipped: the tab is hidden or a newer page was opened
  await transition.updateCallbackDone;
}

let drawing = 0;
// `arrive` is given when another page is opened, and scrolls to the right place on it
async function draw(arrive) {
  const turn = ++drawing;
  const parts = location.hash.replace(/^#\/?/, "").split("/");
  const [year, round] = parts.map(Number);
  let html;
  try {
    tracks ??= await load("tracks.json");
    info ??= await load("data/index.json");
    const season = info.seasons.includes(year) ? year : currentSeason();
    if (parts[0] === "accuracy") html = await showAccuracy(round);
    else if (parts[0] === "retention") html = await showRetention(round);
    else if (parts[0] === "pipeline") html = await showPipeline();
    else html = round ? await showRace(season, round, parts[2]) : await showSchedule(season);
  } catch (error) {
    console.error(error);
    html = `<p class="wait">This page could not be loaded. <span class="link" role="link" tabindex="0" data-go="#/">Back to the schedule</span></p>`;
  }
  if (turn !== drawing) return; // a newer page was opened meanwhile
  const update = () => {
    show(html);
    drive();
    drawFrame(parts[0]);
    arrive?.();
  };
  await (arrive ? fade(update) : update());
}

// The parts around the page: tabs, setting and footer
function drawFrame(page) {
  const current = TABS.find((tab) => tab.href === `#/${page}`) ?? TABS[0];
  spoilerSwitch.checked = spoilersOn();
  document.getElementById("tabs").innerHTML = TABS.map(
    (tab) => `<button data-go="${tab.href}"${tab === current ? ' aria-current="page"' : ""}>${tab.name}</button>`,
  ).join("");
  if (info)
    document.getElementById("updated").textContent =
      `Data updated ${new Date(info.generated).toLocaleDateString("en-GB", { dateStyle: "long" })}.`;
}

const toSchedule = (behavior) => document.getElementById("schedule")?.scrollIntoView({ behavior });

// A redraw replaces the control that was used, so hand keyboard focus to its successor
async function redraw(focus) {
  await draw();
  if (focus) view.querySelector(focus)?.focus({ preventScroll: true });
}

// Links are data-go attributes: browsers show the address of an <a> in the corner on hover
function follow(event) {
  const go = event.target.closest("[data-go]")?.dataset.go;
  if (!go) return;
  if (!go.startsWith("#") || event.ctrlKey || event.metaKey || event.button === 1) open(go, "_blank", "noopener");
  else if (go === location.hash) scrollTo(0, 0);
  else location.hash = go;
}
document.addEventListener("click", follow);
document.addEventListener("auxclick", (event) => event.button === 1 && follow(event));
document.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && event.target.matches("[role=link]")) follow(event);
});
view.addEventListener("click", (event) => {
  const button = event.target.closest("button:not([data-go], .info)");
  if (!button) return;
  if (button.id === "to-schedule") return toSchedule("smooth");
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
  if (event.target.matches("[data-spoilers]")) {
    setSpoilers(event.target.checked);
    redraw("[data-spoilers]");
  }
  if (event.target.id === "year") location.hash = event.target.dataset.path + event.target.value;
  if (event.target.id === "session") {
    choice.result = event.target.value;
    redraw("#session");
  }
});
function setSpoilers(on) {
  localStorage.setItem("showResults", on ? "yes" : "no");
  revealed.clear();
}
spoilerSwitch.addEventListener("change", () => {
  setSpoilers(spoilerSwitch.checked);
  draw();
});
document.addEventListener("click", (event) => {
  const about = event.target.closest(".info");
  closeBubbles(about);
  about?.setAttribute("aria-expanded", about.getAttribute("aria-expanded") !== "true");
  if (!settings.contains(event.target)) settings.open = false;
});
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  settings.open = false;
  closeBubbles();
});
window.addEventListener("hashchange", (event) => {
  choice.key = null; // a link may ask for another tab than the one last open
  draw(() => arriveFrom(event.oldURL));
});
function arriveFrom(oldURL) {
  // "#/2025" is the schedule: go back to the race just left, else to the top of the list
  if (!/^#\/\d{4}$/.test(location.hash)) return scrollTo({ top: 0, behavior: "instant" });
  const race = new URL(oldURL).hash.split("/").slice(0, 3).join("/");
  const left = view.querySelector(`[data-go="${race}"]`);
  if (!left) return toSchedule("instant");
  left.scrollIntoView({ block: "center", behavior: "instant" });
  left.focus({ preventScroll: true });
}

// Show new data on a page that is already open. index.json is written last, so once it
// has changed the other files have too
async function refresh() {
  if (document.hidden) return;
  try {
    const response = await fetch("data/index.json", { cache: "no-cache" });
    if (!response.ok) return;
    const { generated } = await response.json();
    if (generated === info?.generated) return;
  } catch {
    return; // offline: try again next time
  }
  cache.clear();
  info = undefined;
  await redraw(document.activeElement?.id ? `#${document.activeElement.id}` : null);
}
setInterval(refresh, 60e3);
document.addEventListener("visibilitychange", refresh);
draw();
