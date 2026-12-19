/* Read-only Reels dashboard.
 * 1) Starts from the snapshot JSON that build_dashboard.py embeds in index.html.
 * 2) Then reads the public read-only Google Sheet (CSV) in the visitor's browser and refreshes.
 *    If the live fetch fails, the last good data stays on screen.
 * No credentials, no edit controls, no external libraries.
 * Open-source users: change SHEET_ID to your own spreadsheet id. */
(function () {
  "use strict";

  var SHEET_ID = "1JaLIic8pzwkBH0sni3YELEC3fz8Uxz_G7Xxag4RfYpw";
  var CSV_URL = "https://docs.google.com/spreadsheets/d/" + SHEET_ID +
    "/gviz/tq?tqx=out:csv&headers=1&sheet=Reels_Log";
  var REFRESH_MS = 2 * 60 * 1000;
  var PAGE_SIZE = 12;
  var QUEUE_PREVIEW = 3;

  var PAGES = {
    all: { label: "All Pages", short: "All Pages" },
    rupee: { label: "@RupeeDesk", short: "@RupeeDesk" },
    itihaas: { label: "@itihaasdesk", short: "@itihaasdesk" }
  };

  var ALIASES = {
    date: ["date"], slot: ["slot"], category: ["category"],
    title: ["topic heading", "title", "topic"],
    filename: ["video filename", "filename", "file name"],
    drive: ["drive link", "video link", "url"],
    caption: ["instagram caption", "caption"],
    hashtags: ["hashtags", "tags"], status: ["status"]
  };
  var DEFAULT_COLS = { date: 0, slot: 1, category: 2, title: 3, filename: 5, drive: 6, caption: 7, hashtags: 8, status: 9 };
  var MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"];
  var MONTH_NAMES = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

  var ALL = [];                       // normalized items
  var state = { page: "all", status: "all", q: "", month: "", pageNo: 1 };
  var byRow = {};

  function $(id) { return document.getElementById(id); }
  function esc(v) {
    return String(v == null ? "" : v).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  /* ---------------- parsing ---------------- */

  function parseCSV(text) { // RFC-4180: quotes, escaped quotes, newlines inside captions
    var rows = [], row = [], field = "", inQ = false, i, c;
    if (text.charCodeAt(0) === 0xfeff) text = text.slice(1);
    for (i = 0; i < text.length; i++) {
      c = text[i];
      if (inQ) {
        if (c === '"') { if (text[i + 1] === '"') { field += '"'; i++; } else { inQ = false; } }
        else { field += c; }
      } else if (c === '"') { inQ = true; }
      else if (c === ",") { row.push(field); field = ""; }
      else if (c === "\n" || c === "\r") {
        if (c === "\r" && text[i + 1] === "\n") i++;
        row.push(field); field = ""; rows.push(row); row = [];
      } else { field += c; }
    }
    if (field !== "" || row.length) { row.push(field); rows.push(row); }
    return rows;
  }

  function resolveCols(header) {
    var norm = header.map(function (h) { return String(h || "").trim().toLowerCase(); });
    var cols = {}, matched = 0, key, a, idx;
    for (key in DEFAULT_COLS) cols[key] = DEFAULT_COLS[key];
    for (key in ALIASES) {
      for (a = 0; a < ALIASES[key].length; a++) {
        idx = norm.indexOf(ALIASES[key][a]);
        if (idx !== -1) { cols[key] = idx; matched++; break; }
      }
    }
    return { cols: cols, matched: matched };
  }

  function cell(row, idx) { return idx < row.length && row[idx] ? String(row[idx]).trim() : ""; }

  function mkDate(y, m, d) {
    if (!(m >= 1 && m <= 12 && d >= 1 && d <= 31 && y >= 2000 && y < 2200)) return null;
    var pad = function (n) { return (n < 10 ? "0" : "") + n; };
    return { ts: Date.UTC(y, m - 1, d), key: y + "-" + pad(m) + "-" + pad(d), month: y + "-" + pad(m),
      label: d + " " + MONTH_NAMES[m - 1] + " " + y, monthLabel: MONTH_NAMES[m - 1] + " " + y };
  }

  function parseDate(s) {
    s = String(s || "").trim();
    var m, mi;
    if (!s) return null;
    if ((m = /^(\d{4})[-\/.](\d{1,2})[-\/.](\d{1,2})/.exec(s))) return mkDate(+m[1], +m[2], +m[3]);
    if ((m = /^(\d{1,2})[-\/.](\d{1,2})[-\/.](\d{2,4})/.exec(s))) { // day first (India)
      var y = +m[3]; if (y < 100) y += 2000;
      return mkDate(y, +m[2], +m[1]);
    }
    if ((m = /(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]{3,9})\.?,?\s+(\d{4})/.exec(s))) {
      mi = MONTHS.indexOf(m[2].slice(0, 3).toLowerCase());
      if (mi !== -1) return mkDate(+m[3], mi + 1, +m[1]);
    }
    if ((m = /([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})/.exec(s))) {
      mi = MONTHS.indexOf(m[1].slice(0, 3).toLowerCase());
      if (mi !== -1) return mkDate(+m[3], mi + 1, +m[2]);
    }
    return null;
  }

  function compact(s) { return String(s || "").toLowerCase().replace(/[\s_\-]+/g, ""); }

  // Same rule the uploader uses: slot2 / slot5 (or "itihaasdesk") -> @itihaasdesk.
  // slot1 / slot3 / slot4 (or "rupeedesk") -> @RupeeDesk. The filename decides first
  // (that is what upload_reel.py routes on), the Slot column is the fallback.
  function classify(filename, slot) {
    function pick(text, digitsOnly) {
      var t = compact(text);
      if (!t) return "";
      if (/slot[25](?!\d)/.test(t) || t.indexOf("itihaasdesk") !== -1) return "itihaas";
      if (/slot[134](?!\d)/.test(t) || t.indexOf("rupeedesk") !== -1) return "rupee";
      if (digitsOnly) {
        if (/^[25]$/.test(t)) return "itihaas";
        if (/^[134]$/.test(t)) return "rupee";
      }
      return "";
    }
    return pick(filename, false) || pick(slot, true) || "rupee";
  }

  function slotLabel(slot, filename) {
    var s = String(slot || "").trim();
    if (s) return /^\d$/.test(s) ? "Slot " + s : s;
    var m = /slot[\s_\-]*(\d)/i.exec(filename || "");
    return m ? "Slot " + m[1] : "";
  }

  function driveId(link) {
    var m = /\/d\/([A-Za-z0-9_-]+)/.exec(link || "") || /[?&]id=([A-Za-z0-9_-]+)/.exec(link || "");
    return m ? m[1] : "";
  }

  function normalize(raw, rowNo) {
    var st = String(raw.status || "").trim().toUpperCase();
    var group = st === "READY" ? "queue" : st === "POSTED" ? "posted" : "other";
    var d = parseDate(raw.date);
    var it = {
      row: rowNo, date: String(raw.date || ""), d: d, ts: d ? d.ts : 0,
      slot: String(raw.slot || ""), category: String(raw.category || ""), title: String(raw.title || ""),
      filename: String(raw.filename || ""), drive: String(raw.drive || ""),
      caption: String(raw.caption || ""), hashtags: String(raw.hashtags || ""),
      status: st, group: group, demo: st === "DEMO",
      bad: st === "FAILED" || st.indexOf("TIMEOUT") === 0
    };
    it.page = classify(it.filename, it.slot);
    it.slotText = slotLabel(it.slot, it.filename);
    it.vid = driveId(it.drive);
    it.hay = [it.title, it.caption, it.hashtags, it.date, it.slot, it.slotText, it.filename, it.category, it.status]
      .join(" \n ").toLowerCase();
    return it;
  }

  function fromCsv(text) {
    var rows = parseCSV(text);
    if (!rows.length) throw new Error("empty sheet");
    var r = resolveCols(rows[0]), data = rows.slice(1), first = 2;
    if (r.matched < 2) { r = { cols: DEFAULT_COLS }; data = rows; first = 1; }
    var out = [];
    data.forEach(function (row, i) {
      var c = r.cols, raw = {
        date: cell(row, c.date), slot: cell(row, c.slot), category: cell(row, c.category),
        title: cell(row, c.title), filename: cell(row, c.filename), drive: cell(row, c.drive),
        caption: cell(row, c.caption), hashtags: cell(row, c.hashtags), status: cell(row, c.status)
      };
      if (!raw.status && !raw.title && !raw.filename) return; // blank row
      out.push(normalize(raw, i + first));
    });
    return out;
  }

  function setData(items) {
    ALL = items;
    byRow = {};
    items.forEach(function (it) { byRow[it.row] = it; });
  }

  /* ---------------- selection ---------------- */

  function inPage(it) { return state.page === "all" || it.page === state.page; }
  function pageItems() { return ALL.filter(inPage); }

  function matches(it) {
    if (state.month && !(it.d && it.d.month === state.month)) return false;
    if (state.q) {
      var words = state.q.toLowerCase().split(/\s+/).filter(Boolean);
      for (var i = 0; i < words.length; i++) if (it.hay.indexOf(words[i]) === -1) return false;
    }
    return true;
  }

  function newestFirst(a, b) { return (b.ts - a.ts) || (b.row - a.row); }
  function postingOrder(a, b) { return a.row - b.row; } // next to be posted first

  function todayKeyIST() { return new Date(Date.now() + 330 * 60000).toISOString().slice(0, 10); }

  /* ---------------- rendering ---------------- */

  function pill(page) { return "<span class='pill'>" + esc(PAGES[page].label) + "</span>"; }

  function statusBadge(it) {
    var cls = it.group === "queue" ? "st-ready" : it.group === "posted" ? "st-posted" : it.bad ? "st-bad" : "";
    var text = it.status ? (it.status.indexOf("TIMEOUT") === 0 ? "TIMEOUT" : it.status) : "NO STATUS";
    return "<span class='badge " + cls + "'>" + esc(text) + "</span>";
  }

  function card(it, rank) {
    var heading = it.title || it.filename || "Untitled Reel";
    return "<article class='card pg-" + it.page + "' data-row='" + it.row + "'>" +
      "<div class='card-head'>" + pill(it.page) +
      (it.slotText ? "<span class='badge' title='" + esc(it.slotText) + "'>" + esc(it.slotText) + "</span>" : "") +
      statusBadge(it) +
      "<span class='date'>" + esc(it.d ? it.d.label : it.date || "-") + "</span></div>" +
      (rank ? "<div class='next-tag'>NEXT #" + rank + " TO POST</div>" : "") +
      "<h3>" + esc(heading) + "</h3>" +
      "<p class='cap'>" + esc(it.caption || "No caption provided.") + "</p>" +
      (it.hashtags ? "<p class='tags'>" + esc(it.hashtags) + "</p>" : "") +
      "<div class='copy-row'><button type='button' class='btn' data-act='copy'>Copy caption</button>" +
      "<span class='copied' hidden>Copied</span></div>" +
      "<div class='card-actions'>" +
      "<button type='button' class='btn' data-act='cap' aria-expanded='false'>View / Copy Caption</button>" +
      (it.vid
        ? "<button type='button' class='btn primary' data-act='watch'>\u25b6 Preview / Watch Reel</button>"
        : "<button type='button' class='btn' disabled>No video link</button>") +
      "</div>" +
      (it.filename ? "<div class='file'>" + esc(it.filename) + "</div>" : "") +
      "</article>";
  }

  function cardsWithDays(list, rankOf) {
    var html = "", lastKey = null, i, it, key;
    for (i = 0; i < list.length; i++) {
      it = list[i];
      key = it.d ? it.d.key : "nodate";
      if (key !== lastKey) {
        if (lastKey !== null) html += "</div>";
        var count = 0, j;
        for (j = i; j < list.length && (list[j].d ? list[j].d.key : "nodate") === key; j++) count++;
        html += "<div class='day'>" + esc(it.d ? it.d.label : "No date") + " \u00b7 " + count +
          (count === 1 ? " reel" : " reels") + "</div><div class='cards'>";
        lastKey = key;
      }
      html += card(it, rankOf ? rankOf(it) : 0);
    }
    return list.length ? html + "</div>" : "";
  }

  function renderTabs() {
    var html = "";
    ["rupee", "itihaas", "all"].forEach(function (p) {
      var items = p === "all" ? ALL : ALL.filter(function (it) { return it.page === p; });
      var ready = items.filter(function (it) { return it.group === "queue"; }).length;
      var total = items.filter(function (it) { return !it.demo; }).length;
      html += "<button type='button' role='tab' class='tab' data-page='" + p + "' aria-selected='" +
        (state.page === p) + "'><span class='tab-name'>" + esc(PAGES[p].label) + "</span>" +
        "<span class='tab-badge'><b>" + ready + "</b> ready \u00b7 " + total + " total</span></button>";
    });
    $("page-tabs").innerHTML = html;
  }

  function accentFor(page) { return page === "rupee" ? "var(--rupee)" : page === "itihaas" ? "var(--itihaas)" : "var(--all)"; }

  function renderKpis(items) {
    var real = items.filter(function (it) { return !it.demo; });
    var today = todayKeyIST();
    var vals = [
      ["Total Reels", real.length],
      ["Ready in Queue", real.filter(function (it) { return it.group === "queue"; }).length],
      ["Posted", real.filter(function (it) { return it.group === "posted"; }).length],
      ["Today's Posts", real.filter(function (it) { return it.group === "posted" && it.d && it.d.key === today; }).length]
    ];
    $("kpis").innerHTML = vals.map(function (v) {
      return "<div class='kpi'><div class='kpi-val'>" + v[1] + "</div><div class='kpi-label'>" + v[0] + "</div></div>";
    }).join("");
  }

  function renderMonths(items) {
    var seen = {}, opts = [];
    items.forEach(function (it) {
      if (it.d && !seen[it.d.month]) { seen[it.d.month] = it.d.monthLabel; opts.push(it.d.month); }
    });
    opts.sort().reverse();
    if (state.month && !seen[state.month]) state.month = "";
    var html = "<option value=''>All dates</option>" + opts.map(function (m) {
      return "<option value='" + m + "'" + (state.month === m ? " selected" : "") + ">" + esc(seen[m]) + "</option>";
    }).join("");
    $("month").innerHTML = html;
  }

  function renderChips(items) {
    var n = { queue: 0, posted: 0, other: 0 };
    items.forEach(function (it) { n[it.group]++; });
    var defs = [["queue", "Queue / READY", n.queue], ["posted", "Posted", n.posted],
      ["other", "Failed/Other", n.other], ["all", "All", items.length]];
    $("chips").innerHTML = defs.map(function (d) {
      return "<button type='button' class='chip-btn' data-status='" + d[0] + "' aria-pressed='" + (state.status === d[0]) +
        "'>" + d[1] + "<span class='n'>" + d[2] + "</span></button>";
    }).join("");
    var bad = items.filter(function (it) { return it.bad; }).length;
    var el = $("attn");
    el.hidden = !(bad && state.status !== "other");
    el.textContent = "\u26a0 " + bad + " Reel(s) FAILED / TIMEOUT \u2014 tap to review (fix the file, then set the row back to READY in the sheet).";
  }

  function pager(total, pageNo, pages) {
    var from = total ? (pageNo - 1) * PAGE_SIZE + 1 : 0, to = Math.min(total, pageNo * PAGE_SIZE);
    return "<div class='pager'><button type='button' class='btn' data-pg='prev'" + (pageNo <= 1 ? " disabled" : "") +
      ">\u2039 Prev</button><div class='info'>Page " + pageNo + " of " + pages + "<br>" + from + "\u2013" + to +
      " of " + total + "</div><button type='button' class='btn' data-pg='next'" + (pageNo >= pages ? " disabled" : "") +
      ">Next \u203a</button></div>";
  }

  function renderList(items) {
    var filtered = items.filter(matches);
    var queueAll = items.filter(function (it) { return it.group === "queue"; }).sort(postingOrder);
    var rank = {};
    queueAll.forEach(function (it, i) { rank[it.row] = i + 1; });
    var rankOf = function (it) { return rank[it.row] || 0; };

    var queue = filtered.filter(function (it) { return it.group === "queue"; }).sort(postingOrder);
    var html = "", list, pages, slice, st = state.status;

    if (st === "all") {
      if (queue.length) {
        html += "<div class='sec-head'><h2>Queue \u00b7 next up</h2><span class='sec-note'>" + queue.length +
          " ready</span></div>";
        html += "<div class='cards'>" + queue.slice(0, QUEUE_PREVIEW).map(function (it) { return card(it, rankOf(it)); }).join("") + "</div>";
        if (queue.length > QUEUE_PREVIEW) {
          html += "<button type='button' class='link-btn' data-status='queue'>Show all " + queue.length + " queued \u203a</button>";
        }
      }
      list = filtered.filter(function (it) { return it.group !== "queue"; }).sort(newestFirst);
      html += "<div class='sec-head'><h2>Archive</h2><span class='sec-note'>newest first</span></div>";
    } else if (st === "queue") {
      list = queue;
      html += "<div class='sec-head'><h2>Queue</h2><span class='sec-note'>in posting order</span></div>";
    } else {
      list = filtered.filter(function (it) { return it.group === st; }).sort(newestFirst);
      html += "<div class='sec-head'><h2>" + (st === "posted" ? "Posted" : "Failed / Other") +
        "</h2><span class='sec-note'>newest first</span></div>";
    }

    pages = Math.max(1, Math.ceil(list.length / PAGE_SIZE));
    if (state.pageNo > pages) state.pageNo = pages;
    slice = list.slice((state.pageNo - 1) * PAGE_SIZE, state.pageNo * PAGE_SIZE);

    if (!list.length) {
      html += "<div class='empty'>" + (state.q || state.month ? "No Reels match this search / date." : "Nothing here yet.") + "</div>";
    } else {
      html += cardsWithDays(slice, st === "queue" ? rankOf : null);
      if (list.length > PAGE_SIZE) html += pager(list.length, state.pageNo, pages);
    }
    $("list").innerHTML = html;
  }

  function render() {
    var items = pageItems();
    document.documentElement.style.setProperty("--accent", accentFor(state.page));
    renderTabs();
    renderKpis(items);
    renderMonths(items);
    renderChips(items);
    renderList(items);
  }

  /* ---------------- video modal ---------------- */

  function openModal(it) {
    $("modal-title").textContent = it.title || it.filename || "Reel";
    $("modal-open").href = "https://drive.google.com/file/d/" + it.vid + "/view";
    $("modal-frame").innerHTML = "<iframe src='https://drive.google.com/file/d/" + it.vid +
      "/preview' allow='autoplay; fullscreen' allowfullscreen></iframe>";
    $("modal").hidden = false;
    document.body.classList.add("modal-open");
    $("modal-close").focus();
  }
  function closeModal() {
    $("modal").hidden = true;
    $("modal-frame").innerHTML = ""; // stops playback
    document.body.classList.remove("modal-open");
  }

  function copyText(text, done) {
    function fallback() {
      var ta = document.createElement("textarea");
      ta.value = text; ta.style.position = "fixed"; ta.style.opacity = "0";
      document.body.appendChild(ta); ta.select();
      try { document.execCommand("copy"); done(true); } catch (e) { done(false); }
      document.body.removeChild(ta);
    }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(function () { done(true); }, fallback);
    } else { fallback(); }
  }

  /* ---------------- events ---------------- */

  function rerender(resetPage) { if (resetPage) state.pageNo = 1; render(); }

  document.addEventListener("click", function (e) {
    var t = e.target && e.target.closest ? e.target : null;
    if (!t) return;
    var el;
    if ((el = t.closest(".tab"))) { state.page = el.getAttribute("data-page"); return rerender(true); }
    if ((el = t.closest("[data-status]"))) { state.status = el.getAttribute("data-status"); return rerender(true); }
    if (t.closest("#attn")) { state.status = "other"; return rerender(true); }
    if ((el = t.closest("[data-pg]"))) {
      state.pageNo += el.getAttribute("data-pg") === "next" ? 1 : -1;
      if (state.pageNo < 1) state.pageNo = 1;
      render();
      $("list").scrollIntoView({ behavior: "smooth", block: "start" });
      return;
    }
    if ((el = t.closest("[data-act]"))) {
      var cardEl = el.closest(".card"), it = cardEl && byRow[cardEl.getAttribute("data-row")];
      if (!it) return;
      var act = el.getAttribute("data-act");
      if (act === "cap") {
        var open = cardEl.classList.toggle("open");
        el.setAttribute("aria-expanded", String(open));
      } else if (act === "watch") {
        openModal(it);
      } else if (act === "copy") {
        var msg = el.parentNode.querySelector(".copied");
        copyText([it.caption, it.hashtags].filter(Boolean).join("\n\n"), function (ok) {
          msg.textContent = ok ? "Copied" : "Copy failed";
          msg.hidden = false;
          setTimeout(function () { msg.hidden = true; }, 1800);
        });
      }
      return;
    }
    if (t.id === "modal" || t.closest("#modal-close")) closeModal();
  });

  document.addEventListener("keydown", function (e) { if (e.key === "Escape" && !$("modal").hidden) closeModal(); });

  var searchTimer = null;
  $("search").addEventListener("input", function () {
    var v = this.value;
    clearTimeout(searchTimer);
    searchTimer = setTimeout(function () { state.q = v.trim(); rerender(true); }, 150);
  });
  $("month").addEventListener("change", function () { state.month = this.value; rerender(true); });

  /* ---------------- data loading ---------------- */

  function setLive(ok, msg) {
    var el = $("live-status");
    el.textContent = msg;
    el.className = "live-line" + (ok ? " live-ok" : "");
  }

  function load() {
    var ctrl = typeof AbortController === "function" ? new AbortController() : null;
    var timer = ctrl ? setTimeout(function () { ctrl.abort(); }, 15000) : null;
    fetch(CSV_URL + "&_=" + Date.now(), { cache: "no-store", signal: ctrl ? ctrl.signal : undefined })
      .then(function (res) { if (!res.ok) throw new Error("HTTP " + res.status); return res.text(); })
      .then(function (text) {
        if (/^\s*<(!doctype|html)/i.test(text)) throw new Error("sheet is not public");
        setData(fromCsv(text));
        render();
        setLive(true, "LIVE from Google Sheet \u2022 updated " + new Date().toLocaleTimeString());
      })
      .catch(function (err) {
        setLive(false, "Live sheet unavailable (" + (err && err.message ? err.message : "error") +
          ") \u2022 showing last saved snapshot");
      })
      .then(function () { if (timer) clearTimeout(timer); });
  }

  function boot() {
    var snap = [];
    try {
      var raw = JSON.parse($("reel-data").textContent || "[]");
      snap = raw.map(function (r) { return normalize(r, r.row); });
    } catch (e) { /* no snapshot: wait for live data */ }
    setData(snap);
    render();
    load();
    setInterval(load, REFRESH_MS);
  }

  boot();
})();
