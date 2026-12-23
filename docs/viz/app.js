// Results explorer. Plain SVG, no dependencies; every number comes from data.js, which
// scripts/build_viz.py generates from results/.
(function () {
  "use strict";
  const D = window.VIZ_DATA;
  const CM = window.CostModel;
  const REPO = "https://github.com/ManasShouche/spot-resilient-serving/tree/main/";
  const NS = "http://www.w3.org/2000/svg";

  // ------------------------------------------------------------------ helpers
  function el(tag, attrs, parent) {
    const node = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (k === "text") node.textContent = v;
      else if (k === "style") node.setAttribute("style", v);
      else node.setAttribute(k, v);
    }
    if (parent) parent.appendChild(node);
    return node;
  }
  function svgRoot(container, w, h, label) {
    container.textContent = "";
    return el("svg", { viewBox: `0 0 ${w} ${h}`, role: "img", "aria-label": label }, container);
  }
  function linear(d0, d1, r0, r1) {
    const f = (v) => r0 + ((v - d0) / (d1 - d0)) * (r1 - r0);
    f.invert = (px) => d0 + ((px - r0) / (r1 - r0)) * (d1 - d0);
    return f;
  }
  function logScale(d0, d1, r0, r1) {
    const a = Math.log10(d0), b = Math.log10(d1);
    return (v) => r0 + ((Math.log10(v) - a) / (b - a)) * (r1 - r0);
  }
  const fmt = (v, d = 1) => Number(v).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
  const fmtInt = (v) => Math.round(v).toLocaleString("en-US");
  const kTok = (t) => (t >= 1000 ? `${fmt(t / 1000, t >= 10000 ? 0 : 1)}k` : `${t}`);
  function txt(parent, x, y, s, opts = {}) {
    return el("text", {
      x, y, text: s, "font-size": opts.size || 12, "text-anchor": opts.anchor || "start",
      "font-weight": opts.weight || 400,
      style: `fill:var(${opts.color || "--text-secondary"})`,
      ...(opts.attrs || {}),
    }, parent);
  }
  function hline(g, x1, x2, y, v = "--grid") {
    el("line", { x1, x2, y1: y, y2: y, style: `stroke:var(${v})`, "stroke-width": 1 }, g);
  }
  function vline(g, x, y1, y2, v = "--grid", extra = {}) {
    el("line", { x1: x, x2: x, y1, y2, style: `stroke:var(${v})`, "stroke-width": 1, ...extra }, g);
  }
  function table(container, head, rows) {
    container.textContent = "";
    const t = document.createElement("table");
    const tr = t.createTHead().insertRow();
    head.forEach((h) => { const th = document.createElement("th"); th.textContent = h; tr.appendChild(th); });
    const body = t.createTBody();
    rows.forEach((r) => { const row = body.insertRow(); r.forEach((c) => { row.insertCell().textContent = c; }); });
    container.appendChild(t);
  }
  function sourceLink(rel) {
    return `<a href="${REPO}${rel}">${rel}</a>`;
  }

  // Tooltip: bound to a hit target larger than the mark.
  const tip = document.getElementById("tip");
  function bindTip(node, html) {
    node.style.cursor = "default";
    const show = (ev) => {
      tip.innerHTML = typeof html === "function" ? html() : html;
      tip.hidden = false;
      const pad = 14, r = tip.getBoundingClientRect();
      let x = ev.clientX + pad, y = ev.clientY + pad;
      if (x + r.width > window.innerWidth - 8) x = ev.clientX - r.width - pad;
      if (y + r.height > window.innerHeight - 8) y = ev.clientY - r.height - pad;
      tip.style.left = `${x}px`; tip.style.top = `${y}px`;
    };
    node.addEventListener("mousemove", show);
    node.addEventListener("mouseleave", () => { tip.hidden = true; });
    node.addEventListener("touchstart", (e) => show(e.touches[0]), { passive: true });
  }
  function segmented(container, label, options, current, onPick) {
    const wrap = document.createElement("span");
    wrap.className = "controls-group";
    const lab = document.createElement("span");
    lab.className = "group-label"; lab.textContent = label;
    const seg = document.createElement("span");
    seg.className = "seg"; seg.setAttribute("role", "group"); seg.setAttribute("aria-label", label);
    const buttons = options.map(([value, text]) => {
      const b = document.createElement("button");
      b.type = "button"; b.textContent = text;
      b.setAttribute("aria-pressed", String(value === current));
      b.addEventListener("click", () => {
        buttons.forEach((x) => x.setAttribute("aria-pressed", "false"));
        b.setAttribute("aria-pressed", "true");
        onPick(value);
      });
      seg.appendChild(b);
      return b;
    });
    wrap.append(lab, " ", seg);
    container.appendChild(wrap);
  }

  // ------------------------------------------------------------------ theme
  const themeBtn = document.getElementById("theme");
  function setTheme(t) {
    document.documentElement.setAttribute("data-theme", t);
    themeBtn.textContent = t === "dark" ? "Light" : "Dark";
    document.body.style.background = t === "dark" ? "#0b0b0b" : "#f9f9f9";
  }
  setTheme(window.matchMedia && matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
  themeBtn.addEventListener("click", () =>
    setTheme(document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark"));

  // ------------------------------------------------------------------ headline tiles
  function tiles() {
    const n = D.notice, big = D.flushes[0];
    const l40 = D.restore.filter((r) => r.setup.includes("L40S"));
    const long = l40.reduce((a, b) => (a.tokens > b.tokens ? a : b));
    const fl = D.fleet.settings;
    const ev = (name) => fl.find((s) => s.name === name).rows.find((r) => r.policy === "evacuate").reduction_pct;
    const items = [
      ["m", `${fmt(n.announced_s, 0)} s`, `notice before a real spot reclaim; the instance ran ≥${fmt(n.observed_s, 0)} s of it`],
      ["m", `${fmt(big.GB, 1)} GB in ${fmt(big.flush_s, 1)} s`, "session KV moved off an L40S node to a peer's DRAM"],
      ["m", `${fmt(long.restored_s, 1)} s vs ${fmt(long.cold_s, 1)} s`, `restore vs recompute, ${kTok(long.tokens)}-token turn (8B, L40S): parity, not a win`],
      ["c", `${fmt(ev("correlated, W=120s"), 0)}–${fmt(ev("independent, W=120s"), 0)}%`, "of reclaim-induced recompute recovered at a 120 s notice"],
      ["m", "No better", "planner vs most-recent, largest-first and random orders (all within 95% CIs)"],
    ];
    const host = document.getElementById("tiles");
    items.forEach(([p, v, k]) => {
      const d = document.createElement("div");
      d.className = "tile";
      d.innerHTML = `<span class="prov ${p}">${p.toUpperCase()}</span><div class="v"></div><div class="k"></div>`;
      d.querySelector(".v").textContent = v;
      d.querySelector(".k").textContent = k;
      host.appendChild(d);
    });
  }

  // ------------------------------------------------------------------ 1. notice timeline
  function noticeChart() {
    const n = D.notice;
    const [big, tight] = D.flushes;
    const W = 900, H = 300, L = 200, R = 24, T = 34;
    const x = linear(-6, 124, L, W - R);
    const host = document.getElementById("chart-notice");
    const svg = svgRoot(host, W, H, "Timeline of a spot notice and two KV evacuations");
    const defs = el("defs", {}, svg);
    const pat = el("pattern", { id: "hatch-notice", width: 6, height: 6, patternUnits: "userSpaceOnUse", patternTransform: "rotate(45)" }, defs);
    el("line", { x1: 1, y1: 0, x2: 1, y2: 6, style: "stroke:var(--neutral-mark)", "stroke-width": 1.5 }, pat);
    const g = el("g", {}, svg);
    for (let s = 0; s <= 120; s += 20) {
      vline(g, x(s), T - 6, H - 36);
      txt(g, x(s), H - 18, `${s} s`, { anchor: "middle", size: 11 });
    }
    const rows = [
      { y: T + 22, label: "EC2 spot notice", sub: "m7i spot instance, 1 run" },
      { y: T + 110, label: "Flush 10.2 GB", sub: "8B on L40S → peer DRAM" },
      { y: T + 192, label: "Flush, 30 s deadline", sub: "8B on L4, link capped" },
    ];
    rows.forEach((r) => {
      txt(g, 12, r.y + 4, r.label, { color: "--text-primary", weight: 600, size: 13 });
      txt(g, 12, r.y + 21, r.sub, { size: 11.5 });
    });
    const bh = 18;
    // Row 1: notice
    const r1 = rows[0].y - bh / 2;
    const alive = el("rect", { x: x(0), y: r1, width: x(n.observed_s) - x(0), height: bh, rx: 4, style: "fill:var(--strong-mark)" }, g);
    const unseen = el("rect", { x: x(n.observed_s), y: r1, width: x(n.announced_s) - x(n.observed_s), height: bh, rx: 4, fill: "url(#hatch-notice)", style: "stroke:var(--neutral-mark)", "stroke-width": 1 }, g);
    bindTip(alive, `<b>Instance observed running</b><br>${fmt(n.observed_s, 1)} s after the notice (${n.heartbeats} heartbeats over the serial console)`);
    bindTip(unseen, `<b>Not observed</b><br>The last ${fmt(n.announced_s - n.observed_s, 0)} s before the announced termination had no heartbeat. Plan against ~95 s.`);
    const mk = (s, label, above) => {
      vline(g, x(s), r1 - 14, r1 + bh + 4, "--text-primary");
      txt(g, x(s) + (above === "left" ? -4 : 4), r1 - 16, label, { anchor: above === "left" ? "end" : "start", size: 11.5, color: "--text-primary" });
    };
    mk(n.rebalance_s, `rebalance signal ${fmt(-n.rebalance_s, 0)} s earlier`, "left");
    mk(0, "notice", "right");
    mk(n.announced_s, `announced termination ${fmt(n.announced_s, 0)} s`, "left");
    txt(g, x(n.observed_s) - 4, r1 + bh + 16, `last heartbeat ${fmt(n.observed_s, 0)} s`, { anchor: "end", size: 11 });

    // Row 2: big flush
    const r2 = rows[1].y - bh / 2;
    el("rect", { x: x(0), y: r2, width: x(big.flush_s) - x(0), height: bh, rx: 4, style: "fill:var(--faint-mark)" }, g);
    const fill2 = el("rect", { x: x(0), y: r2, width: 0, height: bh, rx: 4, style: "fill:var(--s1)" }, g);
    const hit2 = el("rect", { x: x(0) - 4, y: r2 - 6, width: x(big.flush_s) - x(0) + 8, height: bh + 12, fill: "transparent" }, g);
    bindTip(hit2, `<b>${fmt(big.GB, 1)} GB in ${fmt(big.flush_s, 2)} s</b><br>${big.planned.length} sessions (${big.planned.map((s) => kTok(big.tokens[s])).join(" + ")} tokens), plugin projected ${fmt(big.projected_s, 1)} s<br><span class="muted">${big.setup}</span>`);
    txt(g, x(big.flush_s) + 8, r2 + 13, `done at ${fmt(big.flush_s, 1)} s: ${fmt(n.observed_s / big.flush_s, 0)}× inside the observed notice`, { size: 12, color: "--text-primary" });

    // Row 3: tight flush, per session, then deadline
    const r3 = rows[2].y - bh / 2;
    const segs = [];
    const totalBytes = tight.GB * 1e9;
    let t0 = 0;
    tight.planned.forEach((s) => {
      let bytes = 0, state = "skipped";
      if (tight.complete.includes(s)) { bytes = tight.GB_by_session[s] * 1e9; state = "complete"; }
      else if (s in tight.partial) { bytes = tight.partial[s] * tight.bytes_per_key; state = "partial"; }
      const dur = (bytes / totalBytes) * tight.flush_s;
      segs.push({ s, state, t0, t1: t0 + dur, bytes });
      t0 += dur;
    });
    const fills3 = [];
    segs.forEach((sg) => {
      if (sg.state === "skipped") return;
      el("rect", { x: x(sg.t0), y: r3, width: Math.max(1, x(sg.t1) - x(sg.t0) - 2), height: bh, rx: 3, style: "fill:var(--faint-mark)" }, g);
      const f = el("rect", { x: x(sg.t0), y: r3, width: 0, height: bh, rx: 3, style: "fill:var(--s1)" }, g);
      fills3.push({ f, sg });
      const hit = el("rect", { x: x(sg.t0), y: r3 - 6, width: x(sg.t1) - x(sg.t0), height: bh + 12, fill: "transparent" }, g);
      const whole = tight.GB_by_session[sg.s];
      bindTip(hit, `<b>Session ${sg.s}</b>, ${kTok(tight.tokens[sg.s])} tokens<br>${sg.state === "complete" ? "saved whole" : `saved ${fmt(sg.bytes / 1e9, 2)} of ${fmt(whole, 2)} GB (prefix)`}<br>${fmt(sg.t0, 1)}–${fmt(sg.t1, 1)} s`);
      if (x(sg.t1) - x(sg.t0) > 26) txt(g, (x(sg.t0) + x(sg.t1)) / 2, r3 + bh + 14, sg.s, { anchor: "middle", size: 11 });
    });
    const skipped = segs.filter((s) => s.state === "skipped").map((s) => s.s);
    vline(g, x(tight.deadline_s), r3 - 14, r3 + bh + 4, "--text-primary");
    txt(g, x(tight.deadline_s) + 4, r3 - 4, `deadline ${fmt(tight.deadline_s, 0)} s`, { size: 11.5, color: "--text-primary" });
    txt(g, x(tight.deadline_s) + 4, r3 + 12, `finished ${fmt(tight.deadline_s - tight.flush_s, 1)} s early; ${skipped.join(", ")} skipped`, { size: 11.5 });

    // Clock cursor
    const cursor = el("line", { x1: x(0), x2: x(0), y1: T - 6, y2: H - 36, style: "stroke:var(--text-primary)", "stroke-width": 1.5, opacity: 0 }, g);
    const clock = document.getElementById("clock");
    function draw(t) {
      cursor.setAttribute("x1", x(t)); cursor.setAttribute("x2", x(t));
      cursor.setAttribute("opacity", t > 0 && t < 120 ? 0.6 : 0);
      const p2 = Math.min(1, t / big.flush_s);
      fill2.setAttribute("width", (x(big.flush_s) - x(0)) * p2);
      fills3.forEach(({ f, sg }) => {
        const p = Math.max(0, Math.min(1, (t - sg.t0) / (sg.t1 - sg.t0)));
        f.setAttribute("width", Math.max(0, (x(sg.t1) - x(sg.t0) - 2) * p));
      });
      const moved = big.GB * p2;
      clock.textContent = t >= 120 ? "Showing the whole notice" : `t = ${fmt(t, 1)} s · ${fmt(moved, 1)} GB moved on the L40S`;
    }
    draw(124);
    let raf = null;
    document.getElementById("play").onclick = () => {
      if (raf) cancelAnimationFrame(raf);
      const start = performance.now(), dur = 9000;
      const step = (now) => {
        const p = Math.min(1, (now - start) / dur);
        // ease the first seconds so the short flush is visible
        const t = p < 0.4 ? (p / 0.4) * 30 : 30 + ((p - 0.4) / 0.6) * 90;
        draw(t);
        if (p >= 1) draw(124);
        raf = p < 1 ? requestAnimationFrame(step) : null;
      };
      raf = requestAnimationFrame(step);
    };
    document.getElementById("cap-notice").innerHTML =
      `The clock runs at a varying speed: the first 30 s take 40% of the playback. Sources: ${sourceLink(n.source)}, ${sourceLink(big.source)}, ${sourceLink(tight.source)}. The 30 s deadline in the third row was emulated; the notice in the first row was real.`;
    table(document.getElementById("table-notice"), ["Event", "Seconds after notice"], [
      ["Rebalance recommendation", fmt(n.rebalance_s, 2)],
      ["Interruption notice", "0"],
      ["Last heartbeat observed", fmt(n.observed_s, 2)],
      ["Announced termination", fmt(n.announced_s, 2)],
      [`L40S flush of ${fmt(big.GB, 2)} GB finished`, fmt(big.flush_s, 2)],
      [`L4 flush of ${fmt(tight.GB, 2)} GB finished (deadline ${tight.deadline_s} s)`, fmt(tight.flush_s, 2)],
    ]);
  }

  // ------------------------------------------------------------------ 2. sweep summary
  const POLICY = {
    planner: { label: "planner", color: "--s1" },
    recent: { label: "most recent", color: "--s2" },
    largest: { label: "largest first", color: "--s3" },
    random: { label: "random", color: "--s4" },
    oracle: { label: "oracle (upper bound)", color: "--neutral-mark", hollow: true },
  };

  // At 1000 MB/s with W >= 30 s the flushes ran into the memory node's 20 GB limit.
  const capped = (link, w) => link >= 1000 && w >= 30;

  function sweepChart() {
    const S = D.sweep;
    const cells = [];
    S.links_MBps.forEach((l) => S.notices_s.forEach((w) => cells.push({ l, w, name: `${l.toFixed(0)}MB/s W=${w.toFixed(0)}s` })));
    const W = 900, H = 360, L = 64, R = 16, T = 46, B = 70;
    const host = document.getElementById("chart-sweep");
    const svg = svgRoot(host, W, H, "Recompute time saved per reclaim by flush order, with 95% intervals");
    const g = el("g", {}, svg);
    let maxV = 0;
    cells.forEach((c) => S.policies.forEach((p) => {
      const v = S.summary[c.name] && S.summary[c.name][p];
      if (v) maxV = Math.max(maxV, v.mean + v.ci95);
    }));
    maxV = Math.ceil(maxV / 2) * 2;
    const y = linear(0, maxV, H - B, T);
    for (let v = 0; v <= maxV; v += 2) {
      hline(g, L, W - R, y(v), v === 0 ? "--axis" : "--grid");
      txt(g, L - 8, y(v) + 4, `${v}`, { anchor: "end", size: 11 });
    }
    txt(g, 14, (T + H - B) / 2, "Recompute seconds saved per reclaim", { anchor: "middle", size: 11.5, attrs: { transform: `rotate(-90 14 ${(T + H - B) / 2})` } });
    // legend
    let lx = L;
    S.policies.forEach((p) => {
      const P = POLICY[p];
      el("circle", { cx: lx + 5, cy: 16, r: 5, style: P.hollow ? `fill:var(--surface-1);stroke:var(${P.color})` : `fill:var(${P.color})`, "stroke-width": 2 }, g);
      const t = txt(g, lx + 15, 20, P.label, { size: 12, color: "--text-primary" });
      lx += 30 + P.label.length * 6.6;
    });
    const band = (W - L - R) / cells.length;
    const cx = (i) => L + band * (i + 0.5);
    cells.forEach((c, i) => {
      if (i === 4) vline(g, L + band * 4, T - 8, H - B + 50, "--axis");
      const sum = S.summary[c.name];
      txt(g, cx(i), H - B + 18, `W = ${c.w} s`, { anchor: "middle", size: 11.5, color: "--text-primary" });
      txt(g, cx(i), H - B + 33, sum && sum.rho_mean != null ? `ρ ≈ ${fmt(sum.rho_mean, 2)}` : "", { anchor: "middle", size: 11 });
      if (capped(c.l, c.w)) txt(g, cx(i), T - 2, "capped†", { anchor: "middle", size: 11 });
      S.policies.forEach((p, k) => {
        const v = sum && sum[p];
        const px = cx(i) + (k - 2) * 13;
        const P = POLICY[p];
        if (!v) {
          txt(g, px, y(0) - 6, "×", { anchor: "middle", size: 11, attrs: { opacity: 0.7 } });
          return;
        }
        if (v.ci95 > 0) el("line", { x1: px, x2: px, y1: y(Math.max(0, v.mean - v.ci95)), y2: y(v.mean + v.ci95), style: `stroke:var(${P.color})`, "stroke-width": 2, opacity: 0.55 }, g);
        el("circle", { cx: px, cy: y(v.mean), r: 4.5, style: P.hollow ? `fill:var(--surface-1);stroke:var(${P.color})` : `fill:var(${P.color});stroke:var(--surface-1)`, "stroke-width": 2 }, g);
        const hit = el("rect", { x: px - 6.5, y: T - 8, width: 13, height: H - B - T + 14, fill: "transparent" }, g);
        let pairedLine = "";
        const pr = p !== "planner" && p !== "oracle" ? S.paired[`${c.name} planner-${p}`] : null;
        if (pr) pairedLine = `<br>planner − ${P.label}: ${fmt(pr.mean, 2)} ± ${fmt(pr.ci95, 2)} s (planner ahead on ${pr.planner_ahead}, behind on ${pr.behind} of ${pr.n})`;
        bindTip(hit, `<b>${P.label}</b>, ${c.l} MB/s link, ${c.w} s notice<br>${fmt(v.mean, 2)} ± ${fmt(v.ci95, 2)} s saved (mean ± 95% CI, n = ${v.n} snapshots)${pairedLine}`);
      });
    });
    txt(g, L + band * 2, H - 12, "250 MB/s link to the memory node", { anchor: "middle", size: 12, color: "--text-primary", weight: 600 });
    txt(g, L + band * 6, H - 12, "1000 MB/s link to the memory node", { anchor: "middle", size: 12, color: "--text-primary", weight: 600 });
    txt(g, cx(0.5), y(0) - 16, "nothing worth saving fits", { anchor: "middle", size: 11 });

    const w60 = S.summary["250MB/s W=60s"];
    document.getElementById("cap-sweep").innerHTML =
      `<b>Negative result.</b> † These cells ran into the memory node's 20 GB limit, so they are not a clean test. In every cell the planner's interval overlaps every simple order's. At 250 MB/s with a 60 s notice, largest-first was numerically best (${fmt(w60.largest.mean, 1)} s vs the planner's ${fmt(w60.planner.mean, 1)} s); the oracle, which knows who returns, reached ${fmt(w60.oracle.mean, 1)} s. ρ is the share of resident session KV the link can move before the deadline. × marks runs that did not happen: at 1000 MB/s and W ≥ 30 s some flushes hit the memory node's 20 GB limit (n is in the tooltip). With 10 snapshots, only large differences are ruled out. Source: ${sourceLink(S.source)}.`;
    const rows = [];
    cells.forEach((c) => S.policies.forEach((p) => {
      const v = S.summary[c.name] && S.summary[c.name][p];
      rows.push([`${c.l} MB/s`, `${c.w} s`, POLICY[p].label, v ? fmt(v.mean, 2) : "not run", v ? fmt(v.ci95, 2) : "", v ? v.n : ""]);
    }));
    table(document.getElementById("table-sweep"), ["Link", "Notice", "Order", "Saved (s, mean)", "95% CI ±", "n"], rows);
  }

  // ------------------------------------------------------------------ 2b. replay
  const replay = { link: 250, notice: 60, snapshot: null };
  function replayControls() {
    const host = document.getElementById("replay-controls");
    const S = D.sweep;
    const snaps = [...new Set(S.trials.map((t) => t.snapshot))].sort((a, b) => a - b);
    replay.snapshot = snaps[0];
    segmented(host, "Link", S.links_MBps.map((l) => [l, `${l} MB/s`]), replay.link, (v) => { replay.link = v; replayChart(); });
    segmented(host, "Notice", S.notices_s.map((w) => [w, `${w} s`]), replay.notice, (v) => { replay.notice = v; replayChart(); });
    segmented(host, "Snapshot", snaps.map((s) => [s, `${s + 1}`]), replay.snapshot, (v) => { replay.snapshot = v; replayChart(); });
  }

  function replayChart() {
    const S = D.sweep;
    const sessions = S.snapshots[String(replay.snapshot)];
    const ids = Object.keys(sessions);
    const bpt = D.cost_model.kv_bytes_per_token;
    const gb = (t) => (t * bpt) / 1e9;
    const totalGB = ids.reduce((a, s) => a + gb(sessions[s].tokens), 0);
    const trials = S.policies.map((p) => S.trials.find((t) => t.snapshot === replay.snapshot && t.link_MBps === replay.link && t.notice_s === replay.notice && t.policy === p));
    const W = 900, rowH = 46, T = 40, L = 150, R = 170;
    const H = T + rowH * S.policies.length + 66;
    const host = document.getElementById("chart-replay");
    const svg = svgRoot(host, W, H, "Replay of one flush for each order");
    const g = el("g", {}, svg);
    const x = linear(0, totalGB, L, W - R);
    for (let v = 0; v <= totalGB + 1e-9; v += totalGB > 24 ? 5 : 2) {
      vline(g, x(v), T - 10, H - 56);
      txt(g, x(v), H - 40, `${v} GB`, { anchor: "middle", size: 11 });
    }
    const capGB = (replay.notice - 2) * S.link_GBps[String(replay.link.toFixed(1))];
    if (capGB < totalGB) {
      vline(g, x(capGB), T - 18, H - 56, "--text-primary", { "stroke-width": 1.5 });
      txt(g, x(capGB) + 4, T - 22, `link × (notice − 2 s) ≈ ${fmt(capGB, 1)} GB`, { size: 11.5, color: "--text-primary" });
    } else {
      txt(g, W - R, T - 22, `everything fits: link × (notice − 2 s) ≈ ${fmt(capGB, 1)} GB`, { size: 11.5, anchor: "end", color: "--text-primary" });
    }
    // legend
    const lgY = H - 4;
    const items = [["--strong-mark", "returns"], ["--neutral-mark", "does not return"]];
    let lx = L;
    items.forEach(([c, l]) => {
      el("rect", { x: lx, y: lgY - 10, width: 12, height: 10, rx: 2, style: `fill:var(${c})` }, g);
      txt(g, lx + 16, lgY, l, { size: 11.5 }); lx += 130;
    });
    el("rect", { x: lx, y: lgY - 10, width: 12, height: 10, rx: 2, style: "fill:none;stroke:var(--axis)" }, g);
    txt(g, lx + 16, lgY, "not saved before the deadline", { size: 11.5 });

    S.policies.forEach((p, i) => {
      const t = trials[i];
      const yy = T + i * rowH;
      txt(g, 12, yy + 17, POLICY[p].label, { size: 13, color: "--text-primary", weight: 600 });
      el("rect", { x: 4, y: yy + 6, width: 3, height: 14, rx: 1.5, style: `fill:var(${POLICY[p].color})` }, g);
      if (!t) { txt(g, L, yy + 17, "not run in this cell", { size: 12 }); return; }
      const order = [...t.order, ...t.planned.filter((s) => !t.order.includes(s))];
      ids.forEach((s) => { if (!order.includes(s)) order.push(s); });
      let acc = 0;
      order.forEach((s) => {
        const info = sessions[s];
        const whole = gb(info.tokens);
        const saved = gb(Math.min(t.saved_tokens[s] || 0, info.tokens));
        const x0 = x(acc), x1 = x(acc + whole) - 2;
        el("rect", { x: x0, y: yy, width: Math.max(1, x1 - x0), height: 24, rx: 3, style: "fill:none;stroke:var(--axis)" }, g);
        if (saved > 0) el("rect", { x: x0, y: yy, width: Math.max(1, Math.min(x1, x(acc + saved)) - x0), height: 24, rx: 3, style: `fill:var(${info.returns ? "--strong-mark" : "--neutral-mark"})` }, g);
        if (x1 - x0 > 34) txt(g, (x0 + x1) / 2, yy + 37, kTok(info.tokens), { anchor: "middle", size: 10.5 });
        const hit = el("rect", { x: x0, y: yy - 4, width: Math.max(4, x1 - x0), height: 32, fill: "transparent" }, g);
        bindTip(hit, `<b>${s}</b>: ${fmtInt(info.tokens)} tokens (${fmt(whole, 1)} GB)<br>idle ${fmt(info.idle_s, 0)} s at the reclaim · ${info.returns ? "<b>returns</b>" : "does not return"}<br>saved ${fmt(saved, 1)} GB${saved > 0 && saved < whole - 0.01 ? " (prefix)" : ""}`);
        acc += whole;
      });
      if (t.keys_submitted > 0 && t.keys_on_time === 0) txt(g, L + 8, yy + 16, "nothing confirmed on the memory node by the deadline", { size: 11.5, color: "--text-primary" });
      txt(g, W - R + 10, yy + 12, `${fmt(t.value_s, 1)} s saved`, { size: 12.5, color: "--text-primary", weight: 600 });
      txt(g, W - R + 10, yy + 27, `of ${fmt(t.possible_s, 1)} s possible`, { size: 11 });
    });
    const back = ids.filter((s) => sessions[s].returns).length;
    document.getElementById("cap-replay").innerHTML = (capped(replay.link, replay.notice) ? "<b>Caution:</b> in this cell the flushes ran into the memory node's 20 GB limit; some confirmed nothing. Treat it as a failed run, not a policy result. " : "") +
      `Snapshot ${replay.snapshot + 1}: ${ids.length} idle sessions, ${fmt(totalGB, 1)} GB, ${back} of which really returned. "Possible" is the recompute time avoided if every returning session were restored whole; restoring a short context is worth nothing because recompute is faster. Blocks were confirmed on the memory node by the deadline as measured by the plugin.`;
  }

  // ------------------------------------------------------------------ 3. cost model
  function costParams() {
    const C = D.cost_model;
    const bw = Math.pow(10, Number(document.getElementById("bw").value)) * 1e9;
    const pf = Math.pow(2, Number(document.getElementById("pf").value));
    return {
      setup_s: C.setup_s, prefill_tokens_per_s: C.prefill_tokens_per_s * pf,
      attention_knee_tokens: C.attention_knee_tokens, kv_bytes_per_token: C.kv_bytes_per_token,
      restore_Bps: bw, pf,
    };
  }

  function costChart() {
    const p = costParams();
    document.getElementById("bw-out").textContent = `${fmt(p.restore_Bps / 1e9, p.restore_Bps < 1e9 ? 2 : 1)} GB/s`;
    document.getElementById("pf-out").textContent = `${fmt(p.pf, 2)}× L40S (${fmtInt(p.prefill_tokens_per_s)} tok/s)`;
    const W = 900, H = 380, L = 64, R = 150, T = 24, B = 48;
    const maxT = 128000, maxY = 40;
    const x = linear(0, maxT, L, W - R), y = linear(0, maxY, H - B, T);
    const host = document.getElementById("chart-cost");
    const svg = svgRoot(host, W, H, "Restore and recompute time against context length");
    const g = el("g", {}, svg);
    const cross = CM.crossoverTokens(p, 1000000);
    if (cross !== null && cross < maxT) {
      el("rect", { x: x(cross), y: T, width: x(maxT) - x(cross), height: H - B - T, style: "fill:var(--s2)", opacity: 0.07 }, g);
      vline(g, x(cross), T, H - B, "--text-primary", { "stroke-width": 1 });
      txt(g, x(cross) + 6, T + 14, cross < 2000 ? "restore wins everywhere" : `restore wins above ${kTok(cross)} tokens`, { size: 12, color: "--text-primary" });
    }
    for (let v = 0; v <= maxY; v += 10) { hline(g, L, W - R, y(v), v === 0 ? "--axis" : "--grid"); txt(g, L - 8, y(v) + 4, `${v} s`, { anchor: "end", size: 11 }); }
    for (let t = 0; t <= maxT; t += 16000) { txt(g, x(t), H - B + 18, kTok(t), { anchor: "middle", size: 11 }); }
    txt(g, (L + W - R) / 2, H - 8, "Context length of the returning session (tokens)", { anchor: "middle", size: 11.5 });
    txt(g, 14, (T + H - B) / 2, "Time to first token", { anchor: "middle", size: 11.5, attrs: { transform: `rotate(-90 14 ${(T + H - B) / 2})` } });
    const clip = el("clipPath", { id: "cm-clip" }, svg);
    el("rect", { x: L, y: T, width: W - R - L, height: H - B - T }, clip);
    const lines = el("g", { "clip-path": "url(#cm-clip)" }, g);
    const path = (fn) => {
      let d = "";
      for (let t = 0; t <= maxT; t += 1000) d += `${t ? "L" : "M"}${x(t).toFixed(1)},${y(fn(t)).toFixed(1)}`;
      return d;
    };
    el("path", { d: path((t) => CM.recomputeS(t, p)), fill: "none", style: "stroke:var(--s1)", "stroke-width": 2 }, lines);
    el("path", { d: path((t) => CM.restoreS(t, p)), fill: "none", style: "stroke:var(--s2)", "stroke-width": 2 }, lines);
    const endLabel = (fn, label, color) => {
      const v = fn(maxT);
      const yy = v > maxY ? T + 10 : y(v);
      txt(g, W - R + 8, yy + 4, label, { size: 12, color: "--text-primary" });
      el("rect", { x: W - R + 2, y: yy - 1, width: 4, height: 4, style: `fill:var(${color})` }, g);
    };
    const rec = CM.recomputeS(maxT, p), res = CM.restoreS(maxT, p);
    const sep = Math.abs(y(Math.min(rec, maxY)) - y(Math.min(res, maxY))) < 16 ? 9 : 0;
    endLabel((t) => CM.recomputeS(t, p) - sep * maxY / (H - B - T) * (rec > res ? -1 : 1), "recompute", "--s1");
    endLabel((t) => CM.restoreS(t, p) + sep * maxY / (H - B - T) * (rec > res ? -1 : 1), "restore", "--s2");
    // Measured points: only the setup the curve is fitted to (8B, L40S).
    const pts = D.restore.filter((r) => r.setup.includes("L40S"));
    pts.forEach((r) => {
      [["cold_s", "--s1", "recompute (cold)"], ["restored_s", "--s2", "restore"]].forEach(([k, c, lab]) => {
        const dot = el("circle", { cx: x(r.tokens), cy: y(r[k]), r: 5.5, style: `fill:var(--surface-1);stroke:var(${c})`, "stroke-width": 2.5 }, g);
        const hit = el("circle", { cx: x(r.tokens), cy: y(r[k]), r: 11, fill: "transparent" }, g);
        bindTip(hit, `<b>Measured ${lab}</b> <span class="muted">(M)</span><br>${fmtInt(r.tokens)} tokens: ${fmt(r[k], 2)} s<br><span class="muted">${r.setup}, single run</span>`);
        void dot;
      });
    });
    const atMeasured = p.pf === 1 && Math.abs(p.restore_Bps - D.cost_model.restore_Bps) / D.cost_model.restore_Bps < 0.03;
    document.getElementById("cap-cost").innerHTML =
      `${atMeasured ? "<b>At the measured values</b> (L40S prefill fit, 0.9 GB/s end-to-end restore from the memory node), restore" : "With these settings, restore"} ${cross === null ? "never beats recompute below 1M tokens" : cross < 2000 ? "beats recompute at every context length shown" : `beats recompute above <b>${fmtInt(cross)} tokens</b>`}. Read-back, not the network, was the bottleneck in the two-node run (vLLM restored at about 0.9 GB/s over a link that moved 10.2 GB in 6.6 s). Slow prefill (a bigger model, a smaller GPU, 4-bit kernels) moves the crossover left; that is the likely reason the 24B run below gains more. Open circles: Llama-3.1-8B on the L40S, single runs. Model: ${sourceLink("kvevac/costmodel.py")}, fit ${sourceLink(D.cost_model.source)}.`;
  }

  function ratioChart() {
    const rows = D.restore;
    const setups = [...new Set(rows.map((r) => r.setup))];
    const W = 900, rowH = 26, T = 30, L = 300, R = 40;
    const H = T + rows.length * rowH + setups.length * 30 + 40;
    const x = logScale(0.5, 4, L, W - R);
    const host = document.getElementById("chart-ratio");
    const svg = svgRoot(host, W, H, "Recompute time divided by restore time, per measured session");
    const g = el("g", {}, svg);
    [0.5, 0.75, 1, 1.5, 2, 3, 4].forEach((v) => {
      vline(g, x(v), T - 8, H - 34, v === 1 ? "--text-primary" : "--grid", v === 1 ? { "stroke-width": 1.5 } : {});
      txt(g, x(v), H - 18, `${v}×`, { anchor: "middle", size: 11 });
    });
    txt(g, x(1) - 6, T - 14, "← recompute faster", { anchor: "end", size: 11.5 });
    txt(g, x(1) + 6, T - 14, "restore faster →", { size: 11.5 });
    let yy = T;
    setups.forEach((s) => {
      const rs = rows.filter((r) => r.setup === s);
      txt(g, 12, yy + 16, s, { size: 12.5, color: "--text-primary", weight: 600 });
      yy += 24;
      rs.forEach((r) => {
        const ratio = r.cold_s / r.restored_s;
        const cy = yy + rowH / 2;
        txt(g, L - 12, cy + 4, `${r.session} · ${kTok(r.tokens)} tokens`, { anchor: "end", size: 11 });
        hline(g, x(1), x(ratio), cy, "--grid");
        const full = r.flush_state === "complete";
        el("circle", { cx: x(ratio), cy, r: 5.5, style: full ? "fill:var(--s2);stroke:var(--surface-1)" : "fill:var(--surface-1);stroke:var(--neutral-mark)", "stroke-width": 2 }, g);
        const hit = el("rect", { x: L, y: cy - rowH / 2, width: W - R - L, height: rowH, fill: "transparent" }, g);
        bindTip(hit, `<b>${r.session}</b>, ${fmtInt(r.tokens)} tokens<br>recompute ${fmt(r.cold_s, 2)} s · restore ${fmt(r.restored_s, 2)} s → ${fmt(ratio, 2)}×<br>${full ? "KV fully saved before the deadline" : r.flush_state === "partial" ? "only a prefix was saved; the rest was recomputed" : "not saved; this is a second recompute"}<br>greedy output ${r.parity ? "identical" : "diverged (exact top-2 logit tie)"}`);
        yy += rowH;
      });
      yy += 6;
    });
    const lgY = H - 2;
    el("circle", { cx: L + 6, cy: lgY - 4, r: 5, style: "fill:var(--s2)" }, g);
    txt(g, L + 16, lgY, "KV fully saved", { size: 11.5 });
    el("circle", { cx: L + 136, cy: lgY - 4, r: 5, style: "fill:var(--surface-1);stroke:var(--neutral-mark)", "stroke-width": 2 }, g);
    txt(g, L + 146, lgY, "partly saved or skipped (not a real restore)", { size: 11.5 });
    document.getElementById("cap-ratio").innerHTML =
      `Each row is one session's first token after the reclaim, cold recompute divided by restore. For 8B the two are at parity. The 24B 4-bit run on an L4 restored 2.8–3.7× faster, but model, GPU and quantization changed at once, so model size alone cannot take the credit. Every restored output matched recompute except one, where the next token was an exact floating-point tie. Sources: ${[...new Set(rows.map((r) => r.source))].map(sourceLink).join(", ")}.`;
    table(document.getElementById("table-restore"), ["Setup", "Session", "Tokens", "Recompute (s)", "Restore (s)", "Ratio", "Saved", "Output identical"],
      rows.map((r) => [r.setup, r.session, fmtInt(r.tokens), fmt(r.cold_s, 2), fmt(r.restored_s, 2), fmt(r.cold_s / r.restored_s, 2), r.flush_state, r.parity ? "yes" : "no"]));
  }

  // ------------------------------------------------------------------ 4. fleet
  const FLEET = {
    evacuate: "evacuate on notice",
    hybrid: "hybrid (replicate + evacuate)",
    replicate: "write-through replication",
    inflight_replicate: "in-flight replication",
    pool: "shared KV pool",
    "pool x2": "shared pool, 2 copies",
  };
  const fleetState = { reclaim: "independent", W: 120 };
  function fleetControls() {
    const host = document.getElementById("fleet-controls");
    segmented(host, "Reclaims", [["independent", "independent"], ["correlated", "correlated (whole zone)"]], fleetState.reclaim, (v) => { fleetState.reclaim = v; fleetChart(); });
    segmented(host, "Notice", [[0, "none"], [30, "30 s"], [120, "120 s"]], fleetState.W, (v) => { fleetState.W = v; fleetChart(); });
  }
  function fleetChart() {
    const F = D.fleet;
    const st = F.settings.find((s) => s.name === `${fleetState.reclaim}, W=${fleetState.W}s`);
    const W = 900, H = 400, L = 64, R = 210, T = 24, B = 52;
    const minX = 0.05, maxX = 1000;
    const x = logScale(minX, maxX, L, W - R), y = linear(-20, 100, H - B, T);
    const host = document.getElementById("chart-fleet");
    const svg = svgRoot(host, W, H, "Recompute recovered against network traffic, per policy");
    const g = el("g", {}, svg);
    for (let v = -20; v <= 100; v += 20) { hline(g, L, W - R, y(v), v === 0 ? "--axis" : "--grid"); txt(g, L - 8, y(v) + 4, `${v}%`, { anchor: "end", size: 11 }); }
    [0.1, 1, 10, 100, 1000].forEach((v) => { vline(g, x(v), T, H - B); txt(g, x(v), H - B + 18, `${v}`, { anchor: "middle", size: 11 }); });
    txt(g, (L + W - R) / 2, H - 10, "Extra network traffic over the simulated run (TB, log scale)", { anchor: "middle", size: 11.5 });
    txt(g, 14, (T + H - B) / 2, "Reclaim recompute recovered vs recompute", { anchor: "middle", size: 11.5, attrs: { transform: `rotate(-90 14 ${(T + H - B) / 2})` } });
    const pts = st.rows.map((r) => ({ ...r, tb: r.replication_TB + r.notice_TB }));
    const others = pts.filter((r) => r.policy !== "evacuate").sort((a, b) => b.reduction_pct - a.reduction_pct);
    const labelY = {};
    let last = -Infinity;
    others.forEach((r) => { const want = y(r.reduction_pct) + 4; const ly = Math.max(want, last + 16); labelY[r.policy] = ly; last = ly; });
    pts.forEach((r) => {
      const xx = x(Math.max(minX, r.tb));
      const yy = y(r.reduction_pct);
      const mine = r.policy === "evacuate";
      const color = mine ? "--s1" : "--neutral-mark";
      if (r.ci_pct > 0) el("line", { x1: xx, x2: xx, y1: y(r.reduction_pct - r.ci_pct), y2: y(r.reduction_pct + r.ci_pct), style: `stroke:var(${color})`, "stroke-width": 2, opacity: 0.5 }, g);
      el("circle", { cx: xx, cy: yy, r: mine ? 6.5 : 5, style: `fill:var(${color});stroke:var(--surface-1)`, "stroke-width": 2 }, g);
      if (mine) {
        txt(g, xx + 11, yy + 4, FLEET[r.policy] + (r.tb < minX ? " (no traffic)" : ""), { size: 12.5, color: "--text-primary", weight: 650 });
      } else {
        const lx = W - R + 14, ly = labelY[r.policy];
        el("polyline", { points: `${xx + 6},${yy} ${lx - 10},${ly - 4} ${lx - 4},${ly - 4}`, fill: "none", style: "stroke:var(--axis)", "stroke-width": 1 }, g);
        txt(g, lx, ly, FLEET[r.policy], { size: 12, color: "--text-primary" });
      }
      const hit = el("circle", { cx: xx, cy: yy, r: 14, fill: "transparent" }, g);
      bindTip(hit, `<b>${FLEET[r.policy]}</b><br>${fmt(r.reduction_pct, 0)}% ± ${fmt(r.ci_pct, 0)} of reclaim recompute recovered (95% CI, ${st.seeds} paired seeds)<br>replication ${fmt(r.replication_TB, 1)} TB · notice-time ${fmt(r.notice_TB * 1000, 0)} GB`);
    });
    const ev = pts.find((r) => r.policy === "evacuate");
    const rep = pts.find((r) => r.policy === "replicate");
    document.getElementById("cap-fleet").innerHTML = fleetState.W === 0
      ? `With no notice, evacuation has nothing to work with and recovers nothing; only always-on copies help. Source: ${sourceLink(F.source)}.`
      : `Evacuation recovers <b>${fmt(ev.reduction_pct, 0)}% ± ${fmt(ev.ci_pct, 0)}</b> while moving ${fmt(ev.notice_TB * 1000, 0)} GB, only when a notice arrives. Write-through replication recovers ${fmt(rep.reduction_pct, 0)}% but copies ${fmt(rep.replication_TB, 0)} TB in steady state. At a 30 s notice evacuation recovers far less, because only a fraction of the node's KV can leave in time. ${st.seeds} seeds, real AgentX sessions, constants calibrated on an L40S. Source: ${sourceLink(F.source)}.`;
    table(document.getElementById("table-fleet"), ["Policy", "Recovered (%)", "95% CI ±", "Replication (TB)", "Notice-time (GB)"],
      pts.map((r) => [FLEET[r.policy], fmt(r.reduction_pct, 1), fmt(r.ci_pct, 1), fmt(r.replication_TB, 2), fmt(r.notice_TB * 1000, 0)]));
  }

  // ------------------------------------------------------------------ boot
  tiles();
  noticeChart();
  sweepChart();
  replayControls();
  replayChart();
  const bw = document.getElementById("bw"), pf = document.getElementById("pf");
  bw.value = Math.log10(D.cost_model.restore_Bps / 1e9);
  bw.addEventListener("input", costChart);
  pf.addEventListener("input", costChart);
  document.getElementById("reset-cm").addEventListener("click", () => {
    bw.value = Math.log10(D.cost_model.restore_Bps / 1e9); pf.value = 0; costChart();
  });
  costChart();
  ratioChart();
  fleetControls();
  fleetChart();
})();
