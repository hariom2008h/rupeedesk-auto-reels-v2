/* Live queue view: reads the public read-only Google Sheet in the visitor's browser.
 * If the fetch/parse fails for any reason, the static snapshot that GitHub Actions
 * committed into index.html stays on screen (nothing is removed until data is parsed OK). */
(function () {
  "use strict";

  var SHEET_ID = "1JaLIic8pzwkBH0sni3YELEC3fz8Uxz_G7Xxag4RfYpw";
  var CSV_URL =
    "https://docs.google.com/spreadsheets/d/" + SHEET_ID +
    "/gviz/tq?tqx=out:csv&headers=1&sheet=Reels_Log";
  var REFRESH_MS = 2 * 60 * 1000;
  var NEXT_LIMIT = 3, POSTED_LIMIT = 25, DEMO_LIMIT = 10;

  var ALIASES = {
    date: ["date"],
    slot: ["slot"],
    category: ["category"],
    title: ["topic heading", "title", "topic"],
    filename: ["video filename", "filename", "file name"],
    drive: ["drive link", "video link", "url"],
    caption: ["instagram caption", "caption"],
    hashtags: ["hashtags", "tags"],
    status: ["status"]
  };
  var DEFAULT_COLS = { date: 0, slot: 1, category: 2, title: 3, filename: 5, drive: 6, caption: 7, hashtags: 8, status: 9 };

  function $(id) { return document.getElementById(id); }

  function esc(v) {
    return String(v == null ? "" : v).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  // RFC-4180 CSV parser (handles quoted fields, escaped quotes, newlines inside captions).
  function parseCSV(text) {
    var rows = [], row = [], field = "", inQ = false, i, c;
    if (text.charCodeAt(0) === 0xfeff) text = text.slice(1);
    for (i = 0; i < text.length; i++) {
      c = text[i];
      if (inQ) {
        if (c === '"') {
          if (text[i + 1] === '"') { field += '"'; i++; } else { inQ = false; }
        } else { field += c; }
      } else if (c === '"') { inQ = true; }
      else if (c === ",") { row.push(field); field = ""; }
      else if (c === "\n" || c === "\r") {
        if (c === "\r" && text[i + 1] === "\n") i++;
        row.push(field); field = "";
        rows.push(row); row = [];
      } else { field += c; }
    }
    if (field !== "" || row.length) { row.push(field); rows.push(row); }
    return rows;
  }

  function resolveCols(header) {
    var norm = header.map(function (h) { return String(h || "").trim().toLowerCase(); });
    var cols = {}, matched = 0, key, a, idx;
    for (key in DEFAULT_COLS) { cols[key] = DEFAULT_COLS[key]; }
    for (key in ALIASES) {
      for (a = 0; a < ALIASES[key].length; a++) {
        idx = norm.indexOf(ALIASES[key][a]);
        if (idx !== -1) { cols[key] = idx; matched++; break; }
      }
    }
    return { cols: cols, matched: matched };
  }

  function cell(row, idx) { return idx < row.length && row[idx] ? String(row[idx]).trim() : ""; }

  function toItems(rows) {
    if (!rows.length) throw new Error("empty sheet");
    var r = resolveCols(rows[0]);
    var dataRows = rows.slice(1);
    // gviz normally returns the header row first. If it did not (header guessed as data),
    // the default column positions are used and the first row is kept as data.
    if (r.matched < 2) { r = { cols: DEFAULT_COLS }; dataRows = rows; }
    var cols = r.cols, out = { ready: [], posted: [], demo: [], attention: 0 };
    dataRows.forEach(function (row) {
      var status = cell(row, cols.status).toUpperCase();
      var item = {
        date: cell(row, cols.date), slot: cell(row, cols.slot), category: cell(row, cols.category),
        title: cell(row, cols.title), filename: cell(row, cols.filename), drive: cell(row, cols.drive),
        caption: cell(row, cols.caption), hashtags: cell(row, cols.hashtags)
      };
      if (status === "READY") out.ready.push(item);
      else if (status === "POSTED") out.posted.push(item);
      else if (status === "DEMO") out.demo.push(item);
      else if (status.indexOf("TIMEOUT") === 0 || status === "FAILED") out.attention++;
    });
    return out;
  }

  // Embedded Drive player (only works if the file/folder is shared "Anyone with the link").
  function playerHtml(id) {
    return "<div class='video-box'><iframe src='https://drive.google.com/file/d/" + id +
      "/preview' loading='lazy' allow='autoplay; fullscreen' allowfullscreen></iframe></div>";
  }

  // eager=true (upcoming): player shown directly. Otherwise a tap-to-load button
  // (keeps the page light when many Reels are listed).
  function preview(link, eager) {
    var m = /\/d\/([A-Za-z0-9_-]+)/.exec(link || "") || /[?&]id=([A-Za-z0-9_-]+)/.exec(link || "");
    if (!m) return "";
    var id = m[1];
    return (eager ? playerHtml(id) : "<button type='button' class='play-btn' data-id='" + id + "'>\u25b6 Preview video</button>") +
      "<a class='open-link' href='https://drive.google.com/file/d/" + id +
      "/view' target='_blank' rel='noopener'>Open video in Drive</a>";
  }

  document.addEventListener("click", function (e) {
    var b = e.target && e.target.closest ? e.target.closest(".play-btn") : null;
    if (!b) return;
    var id = b.getAttribute("data-id") || "";
    if (/^[A-Za-z0-9_-]+$/.test(id)) b.outerHTML = playerHtml(id);
  });

  function card(item, badgeText, badgeClass, orderLabel) {
    var prefix = orderLabel ? "<span class='order-pill'>" + esc(orderLabel) + "</span>" : "";
    return (
      "<article class='card'><div class='card-top'><div class='meta-row'>" + prefix +
      "<span class='chip'>" + esc(item.date || "-") + "</span>" +
      "<span class='chip'>" + esc(item.slot || "-") + "</span>" +
      "<span class='chip chip-cat'>" + esc(item.category || "General") + "</span></div>" +
      "<span class='badge " + badgeClass + "'>" + esc(badgeText) + "</span></div>" +
      "<h3 class='card-title'>" + esc(item.title || item.filename || "Untitled Reel") + "</h3>" +
      "<div class='file-line'>File: <code>" + esc(item.filename || "-") + "</code></div>" +
      preview(item.drive, !!orderLabel) +
      "<details class='cap-box'" + (orderLabel ? " open" : "") + "><summary>Caption &amp; Hashtags</summary>" +
      "<p class='caption-text'>" + esc(item.caption || "No caption provided.") + "</p>" +
      (item.hashtags ? "<p class='hashtags'>" + esc(item.hashtags) + "</p>" : "") +
      "</details></article>"
    );
  }

  function render(d) {
    var ready = d.ready, posted = d.posted.slice().reverse().slice(0, POSTED_LIMIT);

    $("stat-ready").textContent = d.ready.length;
    $("stat-posted").textContent = d.posted.length;
    $("stat-demo").textContent = d.demo.length;
    $("cnt-ready").textContent = d.ready.length;
    $("cnt-posted").textContent = d.posted.length;
    $("cnt-demo").textContent = d.demo.length;

    $("upcoming-list").innerHTML = ready.length
      ? ready.slice(0, NEXT_LIMIT).map(function (it, i) { return card(it, "UPCOMING", "badge-amber", "NEXT #" + (i + 1)); }).join("")
      : "<div class='empty'>No READY Reels in queue right now.</div>";
    $("upcoming-note").innerHTML = ready.length > NEXT_LIMIT
      ? "<p class='sub-note'>Showing next " + NEXT_LIMIT + " of " + ready.length + " READY Reels in queue.</p>" : "";

    $("posted-list").innerHTML = posted.length
      ? posted.map(function (it) { return card(it, "POSTED", "badge-green", ""); }).join("")
      : "<div class='empty'>No Reels uploaded yet.</div>";

    $("demo-list").innerHTML = d.demo.length
      ? d.demo.slice(0, DEMO_LIMIT).map(function (it) { return card(it, "DEMO", "badge-grey", ""); }).join("")
      : "<div class='empty'>No DEMO rows.</div>";
  }

  function setLive(ok, msg) {
    var el = $("live-status");
    if (!el) return;
    el.textContent = msg;
    el.className = "live-line" + (ok ? " live-ok" : "");
  }

  function load() {
    var ctrl = typeof AbortController === "function" ? new AbortController() : null;
    var timer = ctrl ? setTimeout(function () { ctrl.abort(); }, 15000) : null;
    fetch(CSV_URL + "&_=" + Date.now(), { cache: "no-store", signal: ctrl ? ctrl.signal : undefined })
      .then(function (res) {
        if (!res.ok) throw new Error("HTTP " + res.status);
        return res.text();
      })
      .then(function (text) {
        // A sheet that is not shared publicly returns an HTML sign-in page, not CSV.
        if (/^\s*<(!doctype|html)/i.test(text)) throw new Error("sheet is not public");
        var data = toItems(parseCSV(text));
        render(data);
        setLive(true, "LIVE from Google Sheet • updated " + new Date().toLocaleTimeString() +
          (data.attention ? " • " + data.attention + " row(s) TIMEOUT/FAILED - check sheet" : ""));
      })
      .catch(function (err) {
        // Keep whatever is already on screen (static snapshot or last good live data).
        setLive(false, "Live sheet unavailable (" + (err && err.message ? err.message : "error") +
          ") • showing last saved snapshot");
      })
      .then(function () { if (timer) clearTimeout(timer); });
  }

  load();
  setInterval(load, REFRESH_MS);
})();
