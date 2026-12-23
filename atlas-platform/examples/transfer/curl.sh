#!/bin/bash
# Small-file examples. Pass the key through stdin to curl, never the URL.
set -eu
: "${ATLAS_URL:?Set ATLAS_URL}" "${ATLAS_KEY:?Set ATLAS_KEY}"
api(){
  printf 'Authorization: Bearer %s\n' "$ATLAS_KEY" | curl -fsS -H @- "$@"
}
base="${ATLAS_URL%/}/api/v1"
case "$1" in
 upload)
  manifest=$2; index=${3:-0}
  item=$(jq -ce ".[$index]" "$manifest")
  cd "$(dirname "$manifest")"
  spec=$(printf '%s' "$item"|jq -c 'del(.paths,.request_id) | .files=[]')
  for ((i=0;i<$(printf '%s' "$item"|jq '.paths|length');i++));do
   f=$(printf '%s' "$item"|jq -er ".paths[$i]")
   [[ "$f" =~ ^[a-zA-Z0-9_][a-zA-Z0-9_.-]+$ && -f "$f" && ! -L "$f" ]] || exit 2
   bytes=$(wc -c < "$f"|tr -d ' ')
   test "$bytes" -le 8388608 || exit 2
   h=$(shasum -a 256 "$f"|cut -d' ' -f1)
   spec=$(printf '%s' "$spec"|jq -c --arg n "$f" --arg h "$h" --argjson b "$bytes" '.files+=[{path:$n,size:$b,sha256:$h}]')
  done
  jid=$(printf '%s' "$spec"|shasum -a 256|cut -d' ' -f1)
  job=$(api -H "Idempotency-Key: curl-$jid" -H 'Content-Type: application/json' -d "$spec" "$base/uploads")
  url="$base/uploads/$(printf '%s' "$job"|jq -r .id)"
  state=$(printf '%s' "$job"|jq -r .state)
  if [[ "$state" == published || "$state" == review || "$state" == draft || "$state" == rejected ]];then printf '%s\n' "$job"|jq '{id,state,revision,result}';exit;fi
  while IFS=$'\t' read -r fileid f h;do
   api -X PATCH -H 'Content-Type: application/octet-stream' -H 'Upload-Offset: 0' -H "X-Chunk-SHA256: $h" --data-binary "@$f" "$url/files/$fileid" >/dev/null
  done < <(printf '%s' "$job"|jq -r '.spec.files[]|select(.received==0)|[.file_id,.path,.sha256]|@tsv')
  api -X POST "$url/validate"|jq -e '{id,state,revision,result}';;
 submit|withdraw|publish) api -X POST "$base/uploads/$2/$1?revision=$3"|jq -e '{id,state,revision,result}';;
 export)
  test ! -e "$3" && test ! -L "$3" || exit 3
  jid=$(api -H 'Content-Type: application/json' --data-binary "@$2" "$base/exports"|jq -er .id)
  echo "$jid"
  for i in {1..900};do
   job=$(api "$base/exports/$jid")
   state=$(printf '%s' "$job"|jq -r .state)
   if [[ "$state" == ready ]];then
    tmp=$(mktemp "$3.XXXXXX")
    api "$base/downloads/$jid" -o "$tmp"
    test "$(shasum -a 256 "$tmp"|cut -d' ' -f1)" = "$(printf '%s' "$job"|jq -r .result.sha256)"
    mv -n "$tmp" "$3";exit 0
   fi
   [[ "$state" == queued ]] || { printf '%s\n' "$job"|jq '.error';exit 4; }
   sleep 2
  done
  exit 5;;
 *) echo "upload MANIFEST INDEX | submit|withdraw|publish JOB REVISION | export SPEC DEST";exit 2;;
esac
