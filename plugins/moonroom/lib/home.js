'use strict';
// Where moonroom keeps its small data files, plus safe JSON helpers.
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

function moonroomHome() {
  return process.env.MOONROOM_HOME || path.join(os.homedir(), '.moonroom');
}

function file(name) {
  return path.join(moonroomHome(), name);
}

function readJson(p, fallback) {
  try {
    return JSON.parse(fs.readFileSync(p, 'utf8'));
  } catch {
    return fallback;
  }
}

// moonroom's files are private to you: folders 0700, files 0600.
function writeJsonAtomic(p, value) {
  fs.mkdirSync(path.dirname(p), { recursive: true, mode: 0o700 });
  const tmp = `${p}.${process.pid}.${Date.now()}.tmp`;
  fs.writeFileSync(tmp, JSON.stringify(value, null, 2) + '\n', { mode: 0o600 });
  fs.renameSync(tmp, p);
}

function appendJsonl(p, obj) {
  fs.mkdirSync(path.dirname(p), { recursive: true, mode: 0o700 });
  fs.appendFileSync(p, JSON.stringify(obj) + '\n', { mode: 0o600 });
}

function readJsonl(p) {
  let text;
  try {
    text = fs.readFileSync(p, 'utf8');
  } catch {
    return [];
  }
  const out = [];
  for (const line of text.split('\n')) {
    if (!line.trim()) continue;
    try {
      out.push(JSON.parse(line));
    } catch {
      /* skip corrupt line */
    }
  }
  return out;
}

module.exports = { moonroomHome, file, readJson, writeJsonAtomic, appendJsonl, readJsonl };
