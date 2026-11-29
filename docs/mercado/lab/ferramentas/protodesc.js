// Minimal FileDescriptorProto reader (no deps): prints messages and fields of chosen protos.
const fs = require('fs');
const src = fs.readFileSync(process.argv[2], 'utf8');
const want = process.argv.slice(3);
const blobs = [...src.matchAll(/t\(`([A-Za-z0-9+/=]{40,})`/g)].map(m => Buffer.from(m[1], 'base64'));
function readVarint(b, o) { let r = 0n, s = 0n, x; do { x = b[o++]; r |= BigInt(x & 0x7f) << s; s += 7n; } while (x & 0x80); return [Number(r), o]; }
function parse(b) { const out = []; let o = 0; while (o < b.length) { let k; [k, o] = readVarint(b, o); const f = k >> 3, w = k & 7; if (w === 0) { let v; [v, o] = readVarint(b, o); out.push([f, v]); } else if (w === 2) { let l; [l, o] = readVarint(b, o); out.push([f, b.subarray(o, o + l)]); o += l; } else if (w === 5) { out.push([f, b.readUInt32LE(o)]); o += 4; } else if (w === 1) { o += 8; } else break; } return out; }
const T = {1:'double',2:'float',3:'int64',4:'uint64',5:'int32',8:'bool',9:'string',11:'msg',12:'bytes',13:'uint32',14:'enum',17:'sint32',18:'sint64'};
function msg(b, ind) { const p = parse(b); const name = p.find(x => x[0] === 1)[1].toString(); const fields = p.filter(x => x[0] === 2).map(x => { const q = parse(x[1]); const g = n => (q.find(y => y[0] === n) || [])[1]; const tn = g(6) ? g(6).toString().replace('.leveling.v1.', '') : T[g(5)]; return `${g(1).toString()}=${g(3)}:${g(4) === 3 ? 'repeated ' : ''}${tn}`; }); const nested = p.filter(x => x[0] === 3).map(x => msg(x[1], ind + '  ')); return ind + name + ' { ' + fields.join(', ') + ' }' + (nested.length ? '\n' + nested.join('\n') : ''); }
for (const b of blobs) { const p = parse(b); const fname = p.find(x => x[0] === 1)[1].toString(); if (!want.some(w => fname.includes(w))) continue; console.log('#### ' + fname); for (const x of p.filter(x => x[0] === 4)) console.log(msg(x[1], '')); }
