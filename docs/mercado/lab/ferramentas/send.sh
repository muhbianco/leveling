#!/bin/sh
# send.sh <file.js> [wait_s]: envia um comando ao laboratório sem corrida (nome .tmp + mv) e imprime o resultado
f="$1"; w="${2:-10}"; n=$(basename "$f" .js)
scp -O -q -o BatchMode=yes "$f" root@62.238.104.94:/tmp/lvl-lab/cmd/$n.tmp || exit 1
ssh -o BatchMode=yes root@62.238.104.94 "chown 1001:1001 /tmp/lvl-lab/cmd/$n.tmp && mv /tmp/lvl-lab/cmd/$n.tmp /tmp/lvl-lab/cmd/$n.js; for i in \$(seq 1 $w); do [ -f /tmp/lvl-lab/out/$n.json ] && break; sleep 1; done; cat /tmp/lvl-lab/out/$n.json" > out-$n.json
echo "bytes=$(wc -c < out-$n.json)"; head -c 300 out-$n.json; echo
