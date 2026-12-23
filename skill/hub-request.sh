# hub-request.sh: the /agent-knowledge-hub client's only route to the catalog, and the only
# reader of the S3DF token. Run as:  sh hub-request.sh <GET|POST> <path>
#
# Where the image has `cogito-token` (a Cogito host), that helper's answer is final: it asks the node's
# oidc-agent, and for the production catalog the token file when the agent gives nothing; this script
# then reads no token file of its own, and exits 3 when the helper gives no login. Anywhere else this
# script reads the production token file itself, and the development catalog is refused. Either way the
# token reaches this script as the helper's output or the file's text and nothing else.
#
# The token never appears in a process's arguments or in a file: it reaches curl on file
# descriptor 3 through a pipe from the printf builtin, and every other command that touches it
# reads it from the token file or a pipe. Requests go only to one of the two origins below, the
# production catalog or, when the environment holds AKH_INSTANCE=dev, its development instance.
# Each origin takes its own token file, so a value steered text could set chooses only which of
# the catalog's own instances gets that instance's token, never another host, and never the
# production token anywhere but production. A POST body comes on standard input; a GET reads none.
#
# Exit statuses (skill/SKILL.md › Error handling depends on these):
#   0  HTTP 2xx: body on stdout
#   2  argument refused: nothing sent
#   3  no token file: nothing sent
#   4  token file malformed: nothing sent
#   5  HTTP 401: body on stdout, which the client does not show
#   6  any other HTTP status, including an unfollowed redirect: body on stdout
#   7  curl failed (resolve, connect, TLS, or a cut-off transfer): nothing on stdout
#   1  anything else, such as the response file failing to open: nothing sent
# The last line of stderr names the outcome, starting "agent-knowledge-hub:".
#
# Decision record: docs/adr/adr-u42-client-token-helper.md. Tests:
# backend/tests/test_hub_request_helper.py, which run a copy with the two origin lines and the
# real-home line replaced, never this file. The development instance: #057.

# Prologue, before anything else. Tracing and allexport off; functions an exported environment
# could have defined in place of the commands below removed; every variable this script assigns
# cleared, because one that arrives exported would carry the token into curl's environment.
set +aeux
unset -f printf test command umask ulimit getent id cut tr rm cat mktemp curl
unset origin tokfile home tok f checked name code rc slug rest IFS helper account login
PATH=/usr/bin:/bin
LC_ALL=C
export PATH LC_ALL
# Nothing in the caller's environment may steer which login the helper returns or what code it loads:
# the account comes from AKH_INSTANCE below, and a preloaded library would run inside the helper.
unset COGITO_OIDC_ACCOUNT COGITO_OIDC_DIR LD_PRELOAD LD_LIBRARY_PATH
ulimit -c 0

origin=https://agent-knowledge-hub.slac.stanford.edu
tokfile=.s3df-access-token
helper=/usr/local/bin/cogito-token
account=
case ${AKH_INSTANCE-} in
    dev)
        origin=https://agent-knowledge-hub-dev.slac.stanford.edu
        tokfile=.s3df-dev-access-token
        account=s3df-dev ;;
esac

refuse() {
    printf 'agent-knowledge-hub: refused %s\n' "$1" >&2
    exit 2
}

# Arguments, checked before the token file is opened. Checks use case and test, never [, which
# bash 4.4 run as sh lets an exported function replace for good.
case $# in
    2) ;;
    0|1) refuse "missing argument" ;;
    *) refuse "$3" ;;
esac
case $1 in
    GET|POST) ;;
    *) refuse "$1" ;;
esac
case $2 in
    /cli/api/*) ;;
    *) refuse "$2" ;;
esac
case $2 in
    *[!ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._~/-]*) refuse "$2" ;;
    *//*) refuse "$2" ;;
esac
case $2/ in
    */./*|*/../*) refuse "$2" ;;
esac

# The route table: the only method and path pairs the client sends. <slug> is one segment.
case "$1 $2" in
    "GET /cli/api/skills/summary") ;;
    "GET /cli/api/skills/"*) slug=${2#/cli/api/skills/} ;;
    "POST /cli/api/me/installs/"*) slug=${2#/cli/api/me/installs/} ;;
    "POST /cli/api/skills/"*/rate) rest=${2#/cli/api/skills/}; slug=${rest%/rate} ;;
    "POST /cli/api/skills") ;;
    "GET /cli/api/skillsets/"*) slug=${2#/cli/api/skillsets/} ;;
    *) refuse "$1 $2" ;;
esac
case ${slug-x} in
    ""|*/*) refuse "$2" ;;
esac

# The token: from the account's real home, or from $HOME when the real home has none. A file in
# the real home that fails the shape check is refused, not skipped.
home=$(getent passwd "$(id -un)" 2>/dev/null | cut -d: -f6)
# The host's login helper, where the image has one, and its answer is final: when it gives no login,
# no token file is read here instead (cogito TODO #372). It is given, and never the token, the
# development account alone on the development instance, where no file is ever read, and on production
# the production account `s3df` (the one `s3df login` leaves) with the production file's path, which it
# reads only when the node's sign-in session gives nothing (cogito TODO #372 P4a).
# An answer that fails the token's shape check counts as none and is never printed. Without the helper,
# production reads its file below, and the development instance refuses.
tok=
if test -x "$helper"; then
    if test -n "$account"; then
        tok=$("$helper" --account "$account" 2>/dev/null | tr -d '\r\n')
    else
        f=${home:+$home/$tokfile}
        case $f in "") f=${HOME:+$HOME/$tokfile} ;; esac
        case $f in "") ;; *) tok=$("$helper" --account s3df "$f" 2>/dev/null | tr -d '\r\n') ;; esac
    fi
    case $tok in
        ""|*[!ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-]*)
            case $account in "") login="s3df login" ;; *) login="s3df login --dev" ;; esac
            printf "agent-knowledge-hub: no sign-in: the host's login helper gave none; run: %s\n" "$login" >&2
            exit 3 ;;
    esac
else
    case $account in
        "") ;;
        *) printf "agent-knowledge-hub: no sign-in: the development catalog takes only the host's login helper; run: s3df login --dev\n" >&2
           exit 3 ;;
    esac
fi
checked=
case $tok in
"")
for f in "${home:+$home/$tokfile}" "${HOME:+$HOME/$tokfile}"; do
    case $f in "" | "$checked") continue ;; esac
    checked="${checked:+$checked, }$f"
    if test -f "$f"; then
        tok=$(tr -d '\r\n' < "$f")
        case $tok in
            ""|*[!ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-]*)
                printf 'agent-knowledge-hub: malformed token file: %s\n' "$f" >&2
                exit 4 ;;
        esac
        break
    fi
done ;;
esac
case ${tok-} in
    "") printf 'agent-knowledge-hub: no token file: %s\n' "${checked:-no home directory}" >&2
        exit 3 ;;
esac

# The response file, opened once and never by name again, so a link put in its place cannot
# redirect the write; its name is removed before curl starts.
umask 077
set -C
name=$(mktemp -u) || exit 1
command exec 5>"$name" || exit 1
rm -f "$name"

unset CURL_CA_BUNDLE SSL_CERT_FILE SSL_CERT_DIR SSLKEYLOGFILE CURL_HOME
exec 4<&0
if test "$1" = POST; then
    code=$(printf 'Authorization: Bearer %s\n' "$tok" | /usr/bin/curl -q -sS -o /dev/fd/5 -w '%{http_code}' \
        -H @/dev/fd/3 -H 'Content-Type: application/json' --data-binary @- "$origin$2" 3<&0 0<&4)
else
    code=$(printf 'Authorization: Bearer %s\n' "$tok" | /usr/bin/curl -q -sS -o /dev/fd/5 -w '%{http_code}' \
        -H @/dev/fd/3 "$origin$2" 3<&0 0</dev/null)
fi
rc=$?
unset tok
case $rc in
    0) ;;
    *) printf '\nagent-knowledge-hub: network error (curl exit %s)\n' "$rc" >&2
       exit 7 ;;
esac

cat /dev/fd/5
printf '\nagent-knowledge-hub: HTTP %s\n' "$code" >&2
case $code in
    2??) exit 0 ;;
    401) exit 5 ;;
    *) exit 6 ;;
esac
