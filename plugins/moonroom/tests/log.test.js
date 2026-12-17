const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { tmpdir, run } = require('./helpers');

const read = (home) => fs.readFileSync(path.join(home, 'activity.jsonl'), 'utf8').trim().split('\n').map(JSON.parse);

test('logs tool calls with secrets hidden and private permissions', () => {
  const home = tmpdir();
  const env = { MOONROOM_HOME: home };
  run('moonroom-log', [], { env, input: JSON.stringify({ tool_name: 'Bash', cwd: '/p', tool_input: { command: 'curl -H "Authorization: Bearer abcdefghijklmnop" https://x?key=SECRET', description: 'fetch' } }) });
  run('moonroom-log', [], { env, input: JSON.stringify({ tool_name: 'Read', cwd: '/p', tool_input: {} }) });
  const l = read(home);
  assert.equal(l.length, 1);
  assert.ok(!JSON.stringify(l).includes('abcdefghijklmnop'));
  assert.ok(!JSON.stringify(l).includes('SECRET'));
  assert.equal(fs.statSync(path.join(home, 'activity.jsonl')).mode & 0o777, 0o600);
});

test('garbage never fails the hook', () => {
  assert.equal(run('moonroom-log', [], { env: { MOONROOM_HOME: tmpdir() }, input: '{' }).code, 0);
});

test('moonroom-activity filters by folder and failure', () => {
  const home = tmpdir();
  const cwd = tmpdir();
  const now = Date.now();
  const L = (o) => JSON.stringify(o) + '\n';
  fs.writeFileSync(path.join(home, 'activity.jsonl'),
    L({ ts: new Date(now - 3000).toISOString(), cwd, tool: 'Bash', summary: 'skim scan', ok: true }) +
    L({ ts: new Date(now - 2000).toISOString(), cwd: '/other', tool: 'Bash', summary: 'elsewhere', ok: true }) +
    L({ ts: new Date(now - 1000).toISOString(), cwd, tool: 'Bash', summary: 'skim cut A', ok: false, error: 'exit 1' }));
  const r = run('moonroom-activity', [], { env: { MOONROOM_HOME: home }, cwd });
  assert.match(r.out, /skim scan/);
  assert.doesNotMatch(r.out, /elsewhere/);
  const f = run('moonroom-activity', ['--failed'], { env: { MOONROOM_HOME: home }, cwd });
  assert.doesNotMatch(f.out, /skim scan/);
  assert.match(f.out, /FAIL.*skim cut A/);
});
