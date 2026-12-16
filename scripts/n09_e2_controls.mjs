// N09/N12: score complete request streams separately from message boundaries.
// Offline only. The default runs public controls. Optional input is a private
// dictionary of ten original v1 specifications. Never print fields or bytes.
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { rebuildRequest } from './n12-e2-batch.mjs';
import { validateWireSpec, decodeMessage, encodeMessage } from './wire-spec.mjs';

const source = fileURLToPath(new URL('./n09_framing.py', import.meta.url));
const python = process.env.PYTHON || (process.platform === 'win32' ? 'python' : 'python3');
const reference = spawnSync(python, ['-I', '-B', '-c', `
import json, runpy, sys
m = runpy.run_path(sys.argv[1])
streams, refs = m["public_data"]()
rule = m["fit"]([s for pair in streams for s in pair])[1]
print(json.dumps([rule, [[f.hex() for f in req] for req, _ in refs]]))
`, source], {encoding: 'utf8'});
assert.equal(reference.status, 0, 'Cannot read the public capture. Check PYTHON and the repository checkout.');
const [rule, trace] = JSON.parse(reference.stdout);
const [offset, width, endian, extra] = rule;
const requests = trace.map(group => group.map(hex => Buffer.from(hex, 'hex')));
assert.equal(requests.length, 6);
assert.equal(requests.flat().length, 22);
assert.equal(extra, 1);

// Post hoc controls use the fitted length rule. Identify changing bytes from
// all public requests, including later turns. This is deliberately in-sample.
const changing = Array.from({length: offset}, (_, i) =>
  new Set(requests.flat().map(f => f[i])).size > 1);
const uint = name => ({name, type:'uint', bytes:1, endian:'big'});
function control(fields) {
  return validateWireSpec({format:'wire-spec-v1', transport:'tcp',
    request:{fields}, response:{fields}, semantics:'diagnostic control'});
}
const oneByte = control([uint('byte')]);
const frozen = control([
  ...Array.from({length: offset}, (_, i) => ({
    name:'head'+i, type:'const', hex:requests[0][0].subarray(i,i+1).toString('hex')
  })),
  {name:'size',type:'length',bytes:width,endian,of:'body'}, {name:'body',type:'bytes'}
]);

// Split constant fields only where public prefix bytes vary. Do not move
// length fields, change their endianness, or substitute a reference cut.
function relax(spec) {
  const result = structuredClone(spec);
  const names = new Set(spec.request.fields.map(f => f.name));
  let pos = 0;
  result.request.fields = spec.request.fields.flatMap(f => {
    if (f.type !== 'const') {
      pos += f.bytes ?? 0;
      return [f];
    }
    const start = pos;
    pos += f.hex.length / 2;
    if (!changing.slice(start, pos).some(Boolean)) return [f];
    return f.hex.match(/../g).map((hex, i) => {
      const name = 'observedByte'+(start+i);
      assert(!names.has(name));
      return changing[start+i] ? uint(name) : {name, type:'const', hex};
    });
  });
  return validateWireSpec(result);
}
const xor = frame => frame.reduce((a,b) => a ^ b, 0);
function rebuild(spec, input, trailer) {
  let tail = input;
  const frames = [];
  while (tail.length) {
    let decoded;
    try {
      decoded = decodeMessage(spec, 'request', tail.subarray(0,4096));
    } catch (err) {
      if (err.code !== 'WIRE_SPEC') throw err;
      return {frames, failure:'decode'};
    }
    if (!decoded.complete) return {frames, failure:'short'};
    const n = decoded.bytes_consumed;
    assert(n > 0);
    if (trailer && (tail.length <= n || xor(tail.subarray(0,n)) !== tail[n]))
      return {frames, failure:'check'};
    let bytes = encodeMessage(spec, 'request', {...decoded.values});
    if (trailer) bytes = Buffer.concat([bytes, Buffer.from([xor(bytes)])]);
    frames.push(bytes);
    tail = tail.subarray(n + Number(trailer));
  }
  return {frames, failure:null};
}

const columns = ['cohort','variant','sessions','first_exact','frames','frames_exact',
  'stream_exact','session_exact','all_six_specs','short','decode','check'];
function score(cohort, variant, specs, trailer) {
  const counts = {cohort, variant, sessions:0, first_exact:0, frames:0, frames_exact:0,
    stream_exact:0, session_exact:0, all_six_specs:0, short:0, decode:0, check:0};
  const bySpec = new Map();
  for (const spec of specs) for (const gold of requests) {
    const input = Buffer.concat(gold);
    const {frames, failure} = rebuild(spec, input, trailer);
    if (!trailer) {
      const original = rebuildRequest(spec, input);
      assert.equal(Boolean(original.gap), Boolean(failure));
      if (!failure) assert(original.identical && Buffer.concat(original.frames).equals(input));
    }
    const bytesOK = !failure && Buffer.concat(frames).equals(input);
    let correct = 0;
    while (correct < gold.length && frames[correct]?.equals(gold[correct])) correct++;
    counts.sessions++;
    counts.frames += gold.length;
    counts.first_exact += Number(correct > 0);
    counts.frames_exact += correct;
    counts.stream_exact += Number(bytesOK);
    if (bytesOK && correct === gold.length && frames.length === gold.length) {
      counts.session_exact++;
      bySpec.set(spec, (bySpec.get(spec) || 0) + 1);
    }
    if (failure) counts[failure]++;
  }
  counts.all_six_specs = [...bySpec.values()].filter(n => n === requests.length).length;
  return counts;
}
function compare(label, specs) {
  const variable = specs.map(relax);
  return [score(label,'v1',specs,false), score(label,'xor',specs,true),
    score(label,'vary',variable,false), score(label,'vary_xor',variable,true)];
}
const rows = [...compare('public',[frozen]), score('public','byte_copy',[oneByte],false)];
assert.deepEqual(rows.map(r => [r.first_exact,r.frames_exact,r.stream_exact,r.session_exact]),
  [[0,0,0,0],[6,6,0,0],[0,0,0,0],[6,22,6,6],[0,0,6,0]]);
if (process.argv.length > 2) {
  assert(process.argv.length === 4 && process.argv[2] === '--specs', 'usage: [--specs file]');
  const specs = JSON.parse(readFileSync(process.argv[3], 'utf8'));
  assert.equal(Object.keys(specs).length, 10);
  for (const arm of ['A','B']) {
    const group = Array.from({length:5}, (_,i) => validateWireSpec(specs[arm+(i+1)]));
    rows.push(...compare(arm,group));
  }
}
console.log(columns.join(','));
for (const r of rows) console.log(columns.map(c => r[c]).join(','));
