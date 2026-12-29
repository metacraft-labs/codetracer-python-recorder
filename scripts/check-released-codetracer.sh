#!/bin/sh
# Release check: does a RELEASED CodeTracer record Python with THIS recorder?
# Run it against the CodeTracer release this recorder release ships with.
#
# It follows the Python guide (codetracer docs/book/src/getting_started/python.md)
# the way a customer does, on a fresh Ubuntu 24.04 with its own Python: install
# CodeTracer's public .deb, make a virtual environment, install the recorder in
# it, run `ct doctor python`, then `ct record app.py`, and require a recording.
#
# Why it exists: CodeTracer 26.10.1 starts the recorder with `--out-dir`, and
# the recorder on PyPI (0.3.0) only knew `--trace-dir`, so `ct record` failed
# for everyone who followed the guide, while every test passed, because no test
# put the released `ct` together with the released recorder. Run against
# `codetracer_python_recorder==0.3.0` this check fails; that is its negative
# control.
#
# Usage, as root or with sudo, on a fresh Ubuntu 24.04 x86_64 (a container or a
# CI runner; it installs packages system-wide):
#
#   check-released-codetracer.sh <recorder> <codetracer-version>
#
#   <recorder>            what `pip install` gets: a wheel path, a
#                         requirement such as codetracer_python_recorder==0.4.0,
#                         or a requirements file (*.txt), installed with
#                         --require-hashes so each line must carry its hash
#   <codetracer-version>  a CodeTracer release tag, e.g. 26.10.1
#
# CODETRACER_CHECK_EXPECT=fail inverts the verdict, for the negative control.
#
# The .deb is checked against the release's SHA256SUMS, and SHA256SUMS against
# its signature by the CodeTracer release key, whose fingerprint is pinned
# below (the same pin as the public installer at https://get.codetracer.com/sh).
set -eu

RECORDER=${1:?usage: check-released-codetracer.sh <recorder> <codetracer-version>}
CT_VERSION=${2:?usage: check-released-codetracer.sh <recorder> <codetracer-version>}
EXPECT=${CODETRACER_CHECK_EXPECT:-pass}
RELEASE_KEY_URL=https://downloads.codetracer.com/CodeTracer.pub.asc
RELEASE_KEY_FPR=03894920AC595EDF9B795B0DA9417A0B6297F790
RELEASES=https://github.com/metacraft-labs/codetracer/releases/download

case $EXPECT in pass | fail) ;; *)
    echo "CODETRACER_CHECK_EXPECT must be pass or fail, not '$EXPECT'" >&2
    exit 2
    ;;
esac

say() { printf '== %s\n' "$*"; }

SUDO=
[ "$(id -u)" = 0 ] || SUDO=sudo

# A wheel path is resolved now, before the script changes directory.
case $RECORDER in
*.whl) RECORDER=$(cd "$(dirname "$RECORDER")" && pwd)/$(basename "$RECORDER") ;;
esac

say "system packages (the guide needs python3-venv; Ubuntu's Python has no pip)"
export DEBIAN_FRONTEND=noninteractive
$SUDO apt-get update -q
$SUDO apt-get install -y -q --no-install-recommends \
    ca-certificates curl gnupg python3 python3-venv

WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
cd "$WORK"

say "CodeTracer $CT_VERSION, the public .deb, verified"
DEB=codetracer_${CT_VERSION}-1_amd64.deb
curl -fsSLO "$RELEASES/$CT_VERSION/$DEB"
curl -fsSLO "$RELEASES/$CT_VERSION/SHA256SUMS"
curl -fsSLO "$RELEASES/$CT_VERSION/SHA256SUMS.asc"
curl -fsSL -o release-key.asc "$RELEASE_KEY_URL"
export GNUPGHOME="$WORK/gnupg"
mkdir -m 700 "$GNUPGHOME"
gpg --batch --quiet --import release-key.asc
gpg --batch --with-colons --fingerprint | grep -q "^fpr:::::::::$RELEASE_KEY_FPR:$" || {
    echo "the release key at $RELEASE_KEY_URL is not $RELEASE_KEY_FPR" >&2
    exit 1
}
# The signature must be a GOOD one by THE pinned key, and neither the key nor
# the signature may be expired or revoked. VALIDSIG names the signing key in its
# 3rd field and its primary key in its 12th; a signature by an expired or revoked
# key is reported as EXPKEYSIG / REVKEYSIG instead of GOODSIG, an expired
# signature as EXPSIG, and KEYEXPIRED / KEYREVOKED may accompany either
# (https://github.com/gpg/gnupg/blob/master/doc/DETAILS, "Status codes"). A key
# file that carried a second key would otherwise let that key sign the sums.
gpg --batch --status-fd 1 --verify SHA256SUMS.asc SHA256SUMS >gpg-status.txt || true
awk -v fpr="$RELEASE_KEY_FPR" '
    $1 != "[GNUPG:]" { next }
    $2 == "GOODSIG" { good = 1 }
    $2 == "VALIDSIG" && ($3 == fpr || $12 == fpr) { valid = 1 }
    $2 ~ /^(EXPKEYSIG|REVKEYSIG|EXPSIG|BADSIG|ERRSIG|KEYEXPIRED|KEYREVOKED)$/ { bad = bad " " $2 }
    END { if (bad != "") print "refused:" bad > "/dev/stderr"; exit !(good && valid && bad == "") }
' gpg-status.txt || {
        echo "SHA256SUMS is not validly signed by the CodeTracer release key $RELEASE_KEY_FPR" >&2
        cat gpg-status.txt >&2
        exit 1
}
# The line for exactly this file name (a literal comparison, no pattern), and
# exactly one such line.
awk -v name="$DEB" '$2 == name || $2 == "*" name { print; n++ } END { exit n != 1 }' SHA256SUMS >deb.sha256 || {
        echo "SHA256SUMS does not hold exactly one line for $DEB" >&2
        exit 1
}
sha256sum -c deb.sha256
$SUDO apt-get install -y -q "./$DEB"
ct --version

say "a virtual environment with the recorder: $RECORDER"
python3 -m venv venv
. venv/bin/activate
case $RECORDER in
*.txt) python -m pip install --quiet --require-hashes -r "$RECORDER" ;;
*) python -m pip install --quiet "$RECORDER" ;;
esac
python -m pip show codetracer_python_recorder | grep -E '^(Name|Version):'

cat >app.py <<'PY'
def square(n):
        return n * n


total = 0
for i in range(4):
        total += square(i)
print("total", total)
PY

# Both steps run to the end, so a failing run shows every symptom at once.
say "ct doctor python"
doctor_rc=0
ct doctor python >doctor.log 2>&1 || doctor_rc=$?
cat doctor.log

say "ct record app.py"
record_rc=0
ct record app.py >record.log 2>&1 || record_rc=$?
cat record.log

faults=""
[ "$doctor_rc" = 0 ] || faults="$faults; ct doctor python exited $doctor_rc"
[ "$record_rc" = 0 ] || faults="$faults; ct record exited $record_rc"
grep -q '^recordingId:' record.log || faults="$faults; ct record printed no recordingId"
grep -q '^total 14$' record.log || faults="$faults; the program's own output is missing"
# The recorder writes <program>.ct into the recording's folder, wherever ct keeps it.
container=$(find "$HOME" "$WORK" -name app.ct -type f -size +0 -newer app.py 2>/dev/null | head -n 1)
[ -n "$container" ] || faults="$faults; no app.ct was written"
[ -z "$container" ] || say "recording: $container"

if [ -z "$faults" ]; then
    verdict=pass
    say "PASS: CodeTracer $CT_VERSION records Python with $RECORDER"
else
    verdict=fail
    say "FAIL: CodeTracer $CT_VERSION with $RECORDER${faults}"
fi
if [ "$verdict" != "$EXPECT" ]; then
    say "expected $EXPECT, got $verdict"
    exit 1
fi
say "verdict $verdict, as expected"
