// Decode the base64 FileDescriptorProto blobs in the game's proto bundle and list
// proto file names + message/field-ish identifiers related to the market.
const fs = require('fs');
const src = fs.readFileSync(process.argv[2], 'utf8');
const blobs = [...src.matchAll(/t\(`([A-Za-z0-9+/=]{40,})`/g)].map(m => Buffer.from(m[1], 'base64'));
const files = [];
for (const b of blobs) {
  const s = b.toString('latin1');
  const name = (s.match(/leveling\/v1\/[a-z_]+\.proto/) || ['?'])[0];
  const ids = [...new Set((s.match(/[A-Za-z_][A-Za-z0-9_]{3,}/g) || []))];
  files.push({ name, size: b.length, ids });
}
console.log('proto files:', files.map(f => f.name + '(' + f.size + ')').join(' '));
const re = /market|exchange|mail|listing|order|request|offer|claim|bid|ask/i;
for (const f of files) {
  const hit = f.ids.filter(x => re.test(x));
  if (hit.length) console.log('\n## ' + f.name + '\n' + hit.join(' '));
}
