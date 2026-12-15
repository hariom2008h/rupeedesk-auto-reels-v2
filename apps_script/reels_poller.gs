/**
 * RupeeDesk Reels poller (Google Apps Script).
 * Every 5 minutes: if the oldest READY row in Reels_Log has a finished MP4, tell GitHub to post it.
 * No fixed delay: it posts as soon as the file has been unchanged for SETTLE_MIN minutes.
 *
 * SETUP: Project Settings > Script properties > add GITHUB_TOKEN (fine-grained token,
 * only this repo, Actions: Read and write). Then run installTrigger() once.
 * Keep DRY_RUN = true for the first test run (it only logs); set it to false to go live.
 */
const DRY_RUN = true;
const SHEET_ID = '1JaLIic8pzwkBH0sni3YELEC3fz8Uxz_G7Xxag4RfYpw'; // Reels_Topic_Tracker
const TAB = 'Reels_Log';
const REPO = 'hariom2008h/rupeedesk-auto-reels-v2';
const WORKFLOW = 'post_reels.yml';
const SETTLE_MIN = 3;       // MP4 must be unchanged this long (upload finished) before posting
const MIN_BYTES = 100000;   // ignore tiny / partial files
const RETRY_MIN = 30;       // row still READY this long after a dispatch -> dispatch again
const MAX_TRIES = 12;       // then stop and send an email
const COL = { status: 9, link: 6, filename: 5 }; // 0-based defaults, overridden by header names

function checkAndDispatch() {
  const props = PropertiesService.getScriptProperties();
  const token = props.getProperty('GITHUB_TOKEN');
  if (!token) throw new Error('Script property GITHUB_TOKEN is missing.');
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(10000)) return;
  try {
    const rows = SpreadsheetApp.openById(SHEET_ID).getSheetByName(TAB).getDataRange().getValues();
    if (rows.length < 2) return;
    const head = rows[0].map(h => String(h).trim().toLowerCase());
    const col = {
      status: head.indexOf('status') >= 0 ? head.indexOf('status') : COL.status,
      link: head.indexOf('drive link') >= 0 ? head.indexOf('drive link') : COL.link,
      filename: head.indexOf('video filename') >= 0 ? head.indexOf('video filename') : COL.filename,
    };
    const ready = rows.slice(1).filter(r => String(r[col.status]).trim().toUpperCase() === 'READY');
    const state = JSON.parse(props.getProperty('STATE') || '{}');
    const next = {};
    ready.forEach(r => { const k = rowKey(r, col); if (state[k]) next[k] = state[k]; });
    props.setProperty('STATE', JSON.stringify(next)); // forget rows that are no longer READY
    if (!ready.length) { Logger.log('No READY rows.'); return; }

    // upload_reel.py always takes the OLDEST READY row, so only that one matters.
    const row = ready[0], key = rowKey(row, col), now = Date.now();
    const m = String(row[col.link]).match(/\/d\/([\w-]+)|[?&]id=([\w-]+)/);
    const fileId = m ? (m[1] || m[2]) : null;
    if (fileId) {
      let file = null;
      try { file = DriveApp.getFileById(fileId); } catch (e) { Logger.log('File not accessible; dispatching so the workflow can mark it FAILED: ' + e); }
      if (file) {
        const ageMin = (now - file.getLastUpdated().getTime()) / 60000;
        if (file.getSize() < MIN_BYTES || ageMin < SETTLE_MIN) {
          Logger.log('File not finished yet (' + file.getSize() + ' bytes, ' + ageMin.toFixed(1) + ' min old). Waiting.');
          return;
        }
      }
    }
    const s = next[key] || { tries: 0, last: 0 };
    if (s.tries >= MAX_TRIES) { Logger.log('Max tries reached for ' + key); return; }
    if (s.tries > 0 && (now - s.last) / 60000 < RETRY_MIN) { Logger.log('Dispatched recently; waiting for result.'); return; }

    if (DRY_RUN) { Logger.log('[DRY RUN] would dispatch ' + WORKFLOW + ' for ' + key); return; }
    const res = UrlFetchApp.fetch('https://api.github.com/repos/' + REPO + '/actions/workflows/' + WORKFLOW + '/dispatches', {
      method: 'post', contentType: 'application/json', muteHttpExceptions: true,
      headers: { Authorization: 'Bearer ' + token, Accept: 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28' },
      payload: JSON.stringify({ ref: 'main' }),
    });
    if (res.getResponseCode() !== 204) {
      alert('Dispatch failed (HTTP ' + res.getResponseCode() + ')', res.getContentText());
      return;
    }
    s.tries += 1; s.last = now; next[key] = s;
    props.setProperty('STATE', JSON.stringify(next));
    Logger.log('Dispatched (try ' + s.tries + ') for ' + key);
    if (s.tries >= MAX_TRIES) alert('Reel stuck in READY after ' + MAX_TRIES + ' tries', key + ' - check GitHub Actions and Reels_Log.');
  } finally { lock.releaseLock(); }
}

function rowKey(r, col) { return String(r[col.filename] || r[col.link]).trim(); }
function alert(subject, body) { MailApp.sendEmail(Session.getEffectiveUser().getEmail(), '[RupeeDesk] ' + subject, body); }

/** Run ONCE to create the 5-minute trigger (removes older copies first). */
function installTrigger() {
  ScriptApp.getProjectTriggers().filter(t => t.getHandlerFunction() === 'checkAndDispatch').forEach(t => ScriptApp.deleteTrigger(t));
  ScriptApp.newTrigger('checkAndDispatch').timeBased().everyMinutes(5).create();
}
