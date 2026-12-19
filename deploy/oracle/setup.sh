#!/bin/bash
# GTNH-Status-Checker: one-time (and safe to re-run) server setup for an Ubuntu 24.04 VM.
#
# Usage:   sudo bash setup.sh <hostname> [public-ip] [--desktop | --shared-host [--create-swap]]
# Example: sudo bash setup.sh mygtnh.duckdns.org 152.0.0.1
#   --desktop  also installs a light desktop (XFCE) and xrdp for remote-desktop access. xrdp is made to listen on
#              127.0.0.1 ONLY (reach it through an SSH tunnel, README section 17); port 3389 is never opened.
#   --shared-host  for a machine that ALSO runs other things (for example the Minecraft server). Differences: nothing is
#              installed or changed that other services depend on (no iptables-persistent, no journald change, xrdp/desktop
#              untouched; cannot be combined with --desktop); automatic security updates never reboot the machine;
#              gunicorn is fixed at 2 workers x 4 threads, 700M memory cap, lower CPU priority than other services; no swap
#              unless --create-swap; ports 80/443 are opened by a small systemd unit instead of netfilter-persistent;
#              the service user is gtnh-api (not gtnh). See README.md section 18.
#   --no-port-80   open only port 443 in the machine's firewall (Caddy then has to get its certificate with the TLS-ALPN
#              challenge on 443; unverified until it works). --open-port-80 goes back to 80+443. The choice is remembered in
#              /var/lib/gtnh-deploy/ports for re-runs and for the boot-time firewall service.
#   public-ip is optional (the address of this machine as seen from the internet). With it, the script checks that the
#   hostname points at this server. Without it, you are asked (press Enter to skip).
# Other branch or repository:  sudo env BRANCH=my-branch REPO_URL=https://... bash setup.sh <hostname>
#   (sudo drops environment variables, so they must be passed with "sudo env".)
#
# Re-running is safe and NEVER moves the code to a newer commit: updates are done with "sudo gtnh-deploy".
# BRANCH and REPO_URL only matter for the very first install. The self-test (about 585 checks) runs until it has passed once; SKIP_TESTS=1 skips it, FORCE_TESTS=1 runs it again. Gunicorn sizing follows the machine's RAM; override with
# GUNICORN_WORKERS, GUNICORN_THREADS, GUNICORN_MEMORY_MAX (for example 650M).
# Before running, create the secrets file /etc/gtnh/gtnh.env (see README.md, step 7).
# This script never prints the contents of that file.
set -euo pipefail

INSTALL_DESKTOP=0
SHARED_HOST=0
CREATE_SWAP=0
PORT_FLAG=""
positional=()
for arg in "$@"; do
    case "$arg" in
        --desktop) INSTALL_DESKTOP=1 ;;
        --shared-host) SHARED_HOST=1 ;;
        --create-swap) CREATE_SWAP=1 ;;
        --no-port-80) [ "$PORT_FLAG" != "open" ] || { printf 'ERROR: --no-port-80 and --open-port-80 exclude each other.\n' >&2; exit 1; }; PORT_FLAG="no80" ;;
        --open-port-80) [ "$PORT_FLAG" != "no80" ] || { printf 'ERROR: --no-port-80 and --open-port-80 exclude each other.\n' >&2; exit 1; }; PORT_FLAG="open" ;;
        -*) printf 'ERROR: unknown option %s\n' "$arg" >&2; exit 1 ;;
        *) positional+=("$arg") ;;
    esac
done
if [ "$SHARED_HOST" = "1" ] && [ "$INSTALL_DESKTOP" = "1" ]; then
    printf 'ERROR: --shared-host cannot be combined with --desktop. On a shared machine this script never touches xrdp or desktop packages\n(binding xrdp to localhost would break remote desktop access that other people already use).\n' >&2
    exit 1
fi
if [ "$CREATE_SWAP" = "1" ] && [ "$SHARED_HOST" != "1" ]; then
    printf 'ERROR: --create-swap only applies together with --shared-host (otherwise swap is created automatically when needed).\n' >&2
    exit 1
fi
HOSTNAME_FQDN="${positional[0]:-}"
PUBLIC_IP="${positional[1]:-}"
REPO_URL="${REPO_URL:-https://github.com/sozonokishi/GTNH-Status-Checker.git}"
BRANCH="${BRANCH:-main}"

APP_USER="${APP_USER:-gtnh}"
if [ "$SHARED_HOST" = "1" ]; then APP_USER="${APP_USER_OVERRIDE:-gtnh-api}"; fi   # on a shared machine "gtnh" may already be someone else's user
APP_DIR="/opt/gtnh"
VENV_DIR="/opt/gtnh-venv"
ENV_DIR="/etc/gtnh"
ENV_FILE="$ENV_DIR/gtnh.env"
STATE_DIR="/var/lib/gtnh-deploy"
UNIT_FILE="/etc/systemd/system/gtnh.service"
CADDYFILE="/etc/caddy/Caddyfile"
BIND="127.0.0.1:8000"

say()  { printf '\n==> %s\n' "$*"; }
warn() { printf 'WARNING: %s\n' "$*" >&2; }
die()  { printf '\nERROR: %s\n' "$*" >&2; exit 1; }
# -o DPkg::Lock::Timeout=300: wait up to 5 minutes if another apt/dpkg (e.g. the first automatic update) holds the lock.
# --force-confold: never stop to ask about config files that were changed on purpose (such as the Caddyfile).
apt_get() { apt-get -o DPkg::Lock::Timeout=300 -o Dpkg::Options::=--force-confold -y "$@"; }

# ---------------------------------------------------------------- checks
[ "$(id -u)" -eq 0 ] || die "Run this with sudo:  sudo bash setup.sh <hostname>"

if [ -z "$HOSTNAME_FQDN" ]; then
    die "Missing hostname. Example:  sudo bash setup.sh mygtnh.duckdns.org"
fi
HOSTNAME_FQDN="$(printf '%s' "$HOSTNAME_FQDN" | tr 'A-Z' 'a-z')"
if ! printf '%s' "$HOSTNAME_FQDN" | grep -Eq '^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$'; then
    die "'$HOSTNAME_FQDN' does not look like a hostname (expected something like mygtnh.duckdns.org, no https://, no slash)."
fi

if [ -z "$PUBLIC_IP" ] && [ -t 0 ]; then
    read -r -p "Public IP of this machine (shown in your provider's console; Enter to skip the DNS check): " PUBLIC_IP || true
fi
if [ -n "$PUBLIC_IP" ] && ! printf '%s' "$PUBLIC_IP" | grep -Eq '^([0-9]{1,3}\.){3}[0-9]{1,3}$'; then
    die "'$PUBLIC_IP' is not an IPv4 address like 152.0.0.1."
fi

mkdir -p "$STATE_DIR"
# A re-run keeps the service user chosen the first time (gtnh-deploy reads it from here too).
if [ -s "$STATE_DIR/app_user" ]; then APP_USER="$(cat "$STATE_DIR/app_user")"; fi
# Which web ports the firewall step opens: 80 and 443 by default; the choice is remembered between runs.
case "$PORT_FLAG" in
    no80) PORTS="443" ;;
    open) PORTS="80 443" ;;
    *) if [ -s "$STATE_DIR/ports" ]; then PORTS="$(cat "$STATE_DIR/ports")"; else PORTS="80 443"; fi ;;
esac
case "$PORTS" in "80 443"|"443") ;; *) die "$STATE_DIR/ports has an unexpected content; it must be '80 443' or '443'." ;; esac
printf '%s\n' "$PORTS" > "$STATE_DIR/ports"
exec 9>"$STATE_DIR/lock"      # same lock as gtnh-deploy: never run both at once
flock -n 9 || die "A deploy or another setup is running right now. Wait for it to finish."

if [ ! -f /etc/os-release ] || ! grep -q '^ID=ubuntu' /etc/os-release; then
    warn "This script was written for Ubuntu 24.04. Other systems are untested."
fi

# The secrets file must exist before anything is installed. Read the checks below without ever printing values.
if [ ! -f "$ENV_FILE" ]; then
    die "The secrets file $ENV_FILE does not exist.
Create it first (README.md, step 7), then run this script again.
It needs two lines:  DATABASE_URL=...   and   UPDATE_API_KEY=..."
fi
for key in DATABASE_URL UPDATE_API_KEY; do
    if ! grep -Eq "^${key}=.+" "$ENV_FILE"; then
        die "$ENV_FILE has no non-empty line starting with '${key}='. Edit it (sudo nano $ENV_FILE) and run this script again."
    fi
done
if [ "$(tr -d '\r' < "$ENV_FILE" | wc -c)" -ne "$(wc -c < "$ENV_FILE")" ]; then
    die "$ENV_FILE contains Windows line endings (carriage returns). Re-create it on the server with nano instead of copying a file from Windows."
fi
if ! grep -Eq '^DATABASE_URL=postgresql\+psycopg://' "$ENV_FILE"; then
    die "DATABASE_URL must start with postgresql+psycopg:// (the app uses the psycopg 3 driver). Copy it exactly from Render -> Environment."
fi
if grep -Eq '^DATABASE_URL=.*@db\.[A-Za-z0-9]+\.supabase\.co' "$ENV_FILE"; then
    if [ "${ALLOW_DIRECT_DB:-0}" != "1" ]; then
        die "DATABASE_URL looks like the Supabase DIRECT connection (db.<something>.supabase.co). That one is IPv6-only on the free plan
and Oracle's VM normally has no IPv6, so it will not connect. Replace it with the Session pooler string
(Supabase -> Connect -> Session pooler; host like aws-N-<region>.pooler.supabase.com, user like postgres.<project-ref>).
README.md step 7 explains how. (Only if you bought the Supabase IPv4 add-on: run again with ALLOW_DIRECT_DB=1.)"
    fi
    warn "Direct Supabase host accepted because ALLOW_DIRECT_DB=1."
fi
if grep -Eq '^DATABASE_URL=.*:6543/' "$ENV_FILE"; then
    warn "DATABASE_URL uses port 6543 (transaction pooler). Render used the session connection; use port 5432 on the pooler host unless you know why."
fi

# ---------------------------------------------------------------- swap (small-RAM machines; done before apt so installs cannot run out of memory)
mem_mb="$(awk '/^MemTotal:/ {printf "%d", $2/1024}' /proc/meminfo)"
SWAP_SIZE="1G"
if [ "$INSTALL_DESKTOP" = "1" ] && [ "$mem_mb" -lt 1500 ]; then SWAP_SIZE="2G"; fi   # a desktop on 1 GB needs more room
if [ "$SHARED_HOST" = "1" ] && [ "$CREATE_SWAP" != "1" ]; then
    say "Shared machine: not creating swap (${mem_mb} MB RAM; $(swapon --show --noheadings | grep -c . || true) swap area(s) active). Add --create-swap if you want a 1 GB swap file."
elif swapon --show=NAME --noheadings | grep -qx '/swapfile'; then
    say "Swap file already active, leaving it alone"
    if [ "$SWAP_SIZE" = "2G" ] && [ "$(swapon --show=NAME,SIZE --bytes --noheadings | awk '$1=="/swapfile"{print $2}')" -lt 1900000000 ]; then
        warn "A desktop on this small machine wants 2 GB of swap, but /swapfile is smaller. To grow it (while the machine is quiet):
  sudo swapoff /swapfile && sudo fallocate -l 2G /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile
(if swapoff fails with an out-of-memory error, reboot first and run the four commands right after login). The script does not do this itself."
    fi
elif swapon --show --noheadings | grep -q .; then
    say "Some swap is already active, leaving it alone"
elif [ "$mem_mb" -ge 4096 ] && [ "$CREATE_SWAP" != "1" ]; then
    say "${mem_mb} MB of RAM: no swap file needed"
else
    say "Creating a $SWAP_SIZE swap file (safety net for a small-RAM machine; ${mem_mb} MB RAM)"
    # Re-use /swapfile only if it really is a swap area; otherwise (leftover or half-made file) replace it.
    if [ "$(blkid -p -o value -s TYPE /swapfile 2>/dev/null || true)" != "swap" ]; then
        rm -f /swapfile
        fallocate -l "$SWAP_SIZE" /swapfile
        chmod 600 /swapfile
        mkswap /swapfile >/dev/null
    fi
    chmod 600 /swapfile
    swapon /swapfile
    # Only entered into fstab when this script set the swap file up just now (not for swap that someone else configured).
    grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

# ---------------------------------------------------------------- packages
say "Installing packages (this can take a few minutes)"
export DEBIAN_FRONTEND=noninteractive
apt_get update
packages=(python3 python3-venv libpq5 git curl ca-certificates gnupg debian-keyring debian-archive-keyring apt-transport-https unattended-upgrades)
if [ "$SHARED_HOST" != "1" ]; then
    # Not on a shared machine: netfilter-persistent would store the whole current ruleset, including other software's
    # dynamic chains (README section 18).
    packages+=(iptables-persistent netfilter-persistent)
fi
apt_get install "${packages[@]}"

python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' \
    || die "python3 is older than 3.11 (the app needs datetime.UTC). Use Ubuntu 24.04, not 22.04."

# ---------------------------------------------------------------- service user, code, venv
say "Service user and code"
if ! id "$APP_USER" >/dev/null 2>&1; then
    useradd --system --home-dir "$APP_DIR" --no-create-home --shell /usr/sbin/nologin "$APP_USER"
elif [ "$SHARED_HOST" = "1" ] && [ ! -d "$APP_DIR/.git" ]; then
    die "The user '$APP_USER' already exists on this machine and $APP_DIR is not ours yet. Choose another name:  sudo env APP_USER_OVERRIDE=<name> bash setup.sh ..."
fi
printf '%s\n' "$APP_USER" > "$STATE_DIR/app_user"
mkdir -p "$APP_DIR" "$VENV_DIR"
chown "$APP_USER:$APP_USER" "$APP_DIR" "$VENV_DIR"

enable_service() { systemctl enable "$1" >/dev/null 2>&1 || die "Could not enable the service '$1' (it would not start at boot). Run  sudo systemctl enable $1  to see why."; }

as_app() { runuser -u "$APP_USER" -- env HOME="$APP_DIR" "$@"; }

if [ -d "$APP_DIR/.git" ]; then
    # Re-run: the code is deliberately NOT moved. New versions go through "sudo gtnh-deploy" (which can roll back).
    say "Code already present; leaving it at commit $(as_app git -C "$APP_DIR" log -1 --format='%h %s')"
else
    [ -z "$(ls -A "$APP_DIR")" ] || die "$APP_DIR exists, is not empty and is not a git clone. Move it away and run again."
    as_app git clone --branch "$BRANCH" "$REPO_URL" "$APP_DIR"
fi

[ -x "$VENV_DIR/bin/python" ] || as_app python3 -m venv "$VENV_DIR"
as_app "$VENV_DIR/bin/pip" install --no-cache-dir --upgrade pip
as_app "$VENV_DIR/bin/pip" install --no-cache-dir -r "$APP_DIR/requirements.txt"

# Deploy state: which branch to follow and which commits have been running (used by gtnh-deploy --rollback)
if [ -s "$STATE_DIR/branch" ] && [ "$(cat "$STATE_DIR/branch")" != "$BRANCH" ]; then
    warn "BRANCH=$BRANCH was ignored: the installed branch is '$(cat "$STATE_DIR/branch")'. setup.sh does not switch branches; use:  sudo env BRANCH=$BRANCH gtnh-deploy"
fi
[ -s "$STATE_DIR/branch" ] || printf '%s\n' "$BRANCH" > "$STATE_DIR/branch"
if [ ! -s "$STATE_DIR/history" ]; then
    as_app git -C "$APP_DIR" rev-parse HEAD > "$STATE_DIR/history"
fi

# deploy.sh as a short command: sudo gtnh-deploy
if [ -f "$APP_DIR/deploy/oracle/deploy.sh" ]; then
    install -m 755 "$APP_DIR/deploy/oracle/deploy.sh" /usr/local/sbin/gtnh-deploy
elif [ -f "$(dirname "$0")/deploy.sh" ]; then
    install -m 755 "$(dirname "$0")/deploy.sh" /usr/local/sbin/gtnh-deploy
else
    warn "deploy.sh not found; 'sudo gtnh-deploy' will not exist. Push deploy/oracle/ to GitHub or copy deploy.sh next to setup.sh and run this again."
fi

# ---------------------------------------------------------------- package baseline and self-test
# requirements.txt is unpinned, so the packages installed today are whatever pip found today. Save the exact list.
if [ ! -s "$STATE_DIR/freeze.setup" ]; then
    as_app "$VENV_DIR/bin/pip" freeze > "$STATE_DIR/freeze.setup"
    head_commit="$(as_app git -C "$APP_DIR" rev-parse HEAD)"
    cp "$STATE_DIR/freeze.setup" "$STATE_DIR/freeze.$head_commit"
    say "Saved the installed package list to $STATE_DIR/freeze.setup (the setup-day baseline)"
fi

# The repo's own test suite, run with the packages that were just installed. It uses a throwaway SQLite file in a
# temp folder: tests/test_inventory.py sets its own DATABASE_URL, and "env -i" starts it with an EMPTY environment, so no
# DATABASE_URL (and not /etc/gtnh/gtnh.env, which only systemd reads) can reach it.
if [ "${SKIP_TESTS:-0}" != "1" ] && [ -f "$APP_DIR/tests/test_inventory.py" ] && { [ ! -f "$STATE_DIR/tests.passed" ] || [ "${FORCE_TESTS:-0}" = "1" ]; }; then
    say "Running the test suite on this machine (about 585 checks, SQLite, no real database)."
    echo "It takes about 3 minutes on a fast PC. On a 1 GB / 1/8-core VM 30 minutes or more is plausible. It is NOT hung:"
    echo "a status line is printed every 2 minutes. Do not interrupt it."
    test_log="$(mktemp)"
    nice_prefix=()
    if [ "$SHARED_HOST" = "1" ]; then nice_prefix=(nice -n 15); fi   # do not starve the other services (the Minecraft server)
    (cd "$APP_DIR" && as_app "${nice_prefix[@]}" env -i HOME="$APP_DIR" PATH=/usr/bin:/bin PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 "$VENV_DIR/bin/python" tests/test_inventory.py) > "$test_log" 2>&1 &
    test_pid=$!
    ticks=0
    while kill -0 "$test_pid" 2>/dev/null; do
        sleep 5
        ticks=$((ticks + 1))
        if [ $((ticks % 24)) -eq 0 ]; then echo "  ... still running ($((ticks / 12)) minutes so far, $(grep -c '^PASS' "$test_log" || true) checks passed)"; fi
    done
    set +e
    wait "$test_pid"
    test_status=$?
    set -e
    if [ "$test_status" -ne 0 ] || ! grep -q '^FAILURES: none' "$test_log"; then
        tail -n 25 "$test_log" >&2
        die "The test suite did not pass with the packages just installed (full output kept in $test_log). Nothing was started. Tell Claude. To skip this check at your own risk: sudo env SKIP_TESTS=1 bash setup.sh <hostname>"
    fi
    echo "Tests passed: $(grep -c '^PASS' "$test_log") checks, 'FAILURES: none'."
    date -u +%FT%TZ > "$STATE_DIR/tests.passed"
    rm -f "$test_log"
else
    warn "Test suite not run this time (it runs until it has passed once; FORCE_TESTS=1 runs it again, SKIP_TESTS=1 skips it)."
fi

# ---------------------------------------------------------------- secrets file permissions
# Only root can read it. That is enough: systemd (root) reads the file and hands the values to the service.
say "Locking down $ENV_FILE (owner root, mode 0600)"
chown root:root "$ENV_DIR" "$ENV_FILE"; chmod 755 "$ENV_DIR"
chmod 600 "$ENV_FILE"

# ---------------------------------------------------------------- database check (no secrets printed)
say "Checking the database connection"
if ! env ENV_FILE="$ENV_FILE" PYTHONDONTWRITEBYTECODE=1 "$VENV_DIR/bin/python" - <<'PY'
import os, sys
from sqlalchemy import create_engine, text
values = {}
with open(os.environ["ENV_FILE"]) as f:
    for line in f:
        key, sep, value = line.rstrip("\n").partition("=")
        if sep and not key.startswith("#"):
            values[key.strip()] = value.strip().strip('"').strip("'")
try:
    engine = create_engine(values["DATABASE_URL"], connect_args={"connect_timeout": 10})
    with engine.connect() as conn:
        conn.execute(text("select 1"))
except Exception as exc:  # print only the class name: the message can contain the host or user
    print("FAILED: " + type(exc).__name__)
    sys.exit(1)
print("OK: the database answered")
PY
then
    die "Could not connect to the database. Most likely causes:
  1. DATABASE_URL is the Supabase direct host (IPv6 only) -> use the Session pooler string.
  2. A typo or a wrong password (a password with @ : / # must be URL-encoded, exactly as in Render).
  3. Supabase network restrictions block this server.
Fix with:  sudo nano $ENV_FILE   then run this script again."
fi

# ---------------------------------------------------------------- systemd unit for gunicorn
# 2 workers x 4 threads on 1 GB (as on Render); scales up with RAM. Rationale in README.md section 15.
# Sizing follows the RAM: a 1 GB machine gets 2 workers, bigger machines a few more.
# The load is small (the game posts about once a minute plus the dashboard), so more workers mostly cost memory.
if [ "$mem_mb" -lt 1500 ]; then workers=2; memory_max="650M"
elif [ "$mem_mb" -lt 6000 ]; then workers=3; memory_max="1500M"
else workers=4; memory_max="3000M"; fi
if [ "$SHARED_HOST" = "1" ]; then workers=2; memory_max="700M"; fi   # fixed on a shared machine, whatever the RAM
workers="${GUNICORN_WORKERS:-$workers}"; threads="${GUNICORN_THREADS:-4}"; memory_max="${GUNICORN_MEMORY_MAX:-$memory_max}"
printf '%s' "$workers$threads" | grep -Eq '^[0-9]+$' || die "GUNICORN_WORKERS and GUNICORN_THREADS must be whole numbers."
printf '%s' "$memory_max" | grep -Eq '^[0-9]+[MG]$' || die "GUNICORN_MEMORY_MAX must look like 650M or 2G."
say "Gunicorn: $workers workers x $threads threads, memory cap $memory_max (machine has ${mem_mb} MB RAM)"
extra_unit_lines=""
if [ "$SHARED_HOST" = "1" ]; then
    # Lower priority than the other services on this machine: under CPU contention the Minecraft server gets the CPU first
    # (Nice=5, CPUWeight=50 against the default 100), and if memory runs out the kernel is more likely to stop this service than java.
    extra_unit_lines="Nice=5
CPUWeight=50
IOWeight=50
OOMScoreAdjust=500"
fi
say "Writing $UNIT_FILE"
cat > "$UNIT_FILE" <<UNIT
[Unit]
Description=GTNH Status Checker API (gunicorn)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$APP_USER
Group=$APP_USER
WorkingDirectory=$APP_DIR
EnvironmentFile=$ENV_FILE
ExecStart=$VENV_DIR/bin/gunicorn app:app --bind $BIND --workers $workers --threads $threads --timeout 60 --graceful-timeout 20 --access-logfile - --error-logfile -
Restart=always
RestartSec=3
# Keep a runaway process from taking the whole 1 GB machine down with it: systemd restarts just this service.
MemoryMax=$memory_max
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=full
ProtectHome=true
Environment=PYTHONDONTWRITEBYTECODE=1
$extra_unit_lines

[Install]
WantedBy=multi-user.target
UNIT
chmod 644 "$UNIT_FILE"

# Keep journal logs from filling the disk (not on a shared machine: that is a system-wide setting)
if [ "$SHARED_HOST" != "1" ]; then
    mkdir -p /etc/systemd/journald.conf.d
    cat > /etc/systemd/journald.conf.d/gtnh.conf <<'JOURNAL'
[Journal]
SystemMaxUse=200M
JOURNAL
    systemctl restart systemd-journald || true
fi

systemctl daemon-reload
# Port 8000 (localhost only) must be free, or already held by our own running service (a re-run). Checked before the service is enabled.
if ! systemctl is-active --quiet gtnh; then
    busy8000="$(ss -ltnpH 'sport = :8000' 2>/dev/null || true)"
    if [ -n "$busy8000" ]; then
        printf '%s\n' "$busy8000" >&2
        die "Something else already listens on port 8000 (lines above show which program); the API needs it on 127.0.0.1. Stop that program, then run this script again."
    fi
fi
enable_service gtnh
systemctl restart gtnh

# ---------------------------------------------------------------- ports 80/443 must be free (checked BEFORE any firewall change)
# The Caddy package starts a default site on port 80 when it is installed, and Caddy listens on 80 and 443 itself.
busy="$(ss -ltnpH '( sport = :80 or sport = :443 )' 2>/dev/null | grep -v '"caddy"' || true)"
if [ -n "$busy" ]; then
    printf '%s\n' "$busy" >&2
    die "Something else already listens on port 80 or 443 (lines above show which program). Stop or move it, then run this script again. Nothing was changed in the firewall or for Caddy."
fi

# ---------------------------------------------------------------- firewall (the machine's own iptables)
# Ubuntu images from Oracle (and possibly others) ship iptables rules that end in a REJECT rule, so the web ports must be allowed
# here AND in the provider's network firewall (for Oracle: the VCN security list).
if [ "$SHARED_HOST" != "1" ]; then
    say "Opening port(s) $PORTS in the VM firewall (persistent)"
    open_port() {
        local tool="$1" port="$2"
        if ! "$tool" -C INPUT -p tcp --dport "$port" -m conntrack --ctstate NEW -j ACCEPT 2>/dev/null; then
            "$tool" -I INPUT 1 -p tcp --dport "$port" -m conntrack --ctstate NEW -j ACCEPT
        fi
    }
    for port in $PORTS; do
        open_port iptables "$port"
        if ip6tables -S INPUT >/dev/null 2>&1; then open_port ip6tables "$port"; fi
    done
    case " $PORTS " in
        *" 80 "*) ;;
        *)  # --no-port-80: remove the rule this script added earlier (exactly that text), so port 80 really closes
            for tool in iptables ip6tables; do
                "$tool" -S INPUT >/dev/null 2>&1 || continue
                while "$tool" -C INPUT -p tcp --dport 80 -m conntrack --ctstate NEW -j ACCEPT 2>/dev/null; do
                    "$tool" -D INPUT -p tcp --dport 80 -m conntrack --ctstate NEW -j ACCEPT || break
                done
            done ;;
    esac
    netfilter-persistent save >/dev/null
else
    say "Opening port(s) $PORTS with a small boot-time service (no netfilter-persistent on a shared machine)"
    if dpkg -s netfilter-persistent >/dev/null 2>&1; then
        echo "netfilter-persistent is installed here. It is NOT used: its 'save' stores the whole current ruleset, including other software's dynamic chains."
    fi
    cat > /usr/local/sbin/gtnh-open-web-ports <<'FWSCRIPT'
#!/bin/bash
# Keeps the web ports of the INPUT chain right, IN FRONT OF the first unconditional catch-all REJECT/DROP rule.
# Ports: the arguments, else the file /var/lib/gtnh-deploy/ports ("80 443" or "443"), else "80 443".
# Safe to run any number of times. Exit status 0 only if, at the end, every wanted rule is in place before the catch-all.
# Positions and rule texts come from "iptables -w -S INPUT" (the same format on every iptables version; "-L" is not used,
# newer versions may print protocol numbers there). Only rules that this script itself adds are ever deleted, by their exact text.
if [ "$#" -gt 0 ]; then ports="$*"
elif [ -s /var/lib/gtnh-deploy/ports ]; then ports="$(cat /var/lib/gtnh-deploy/ports)"
else ports="80 443"; fi
case "$ports" in *[!0-9\ ]*|"") echo "ERROR: bad port list '$ports'" >&2; exit 1 ;; esac
rc=0
want() { case " $ports " in *" $1 "*) return 0 ;; esac; return 1; }
# number of the first unconditional "-A INPUT -j REJECT|DROP ..." rule, or nothing (stdin = the -S output)
catchall_index() { awk '/^-A INPUT /{n++; if (!f && $0 ~ /^-A INPUT -j (REJECT|DROP)( |$)/) {print n; f=1}}'; }
# number of the first unrestricted "tcp, NEW, dport PORT, ACCEPT" rule (anybody's), or nothing
accept_index() { awk -v port="$1" '/^-A INPUT /{n++; if (!f && index($0, " -j ACCEPT") && index($0, " -p tcp") && $0 ~ ("--dport " port "( |$)") && $0 ~ /NEW/ && $0 !~ / -s / && $0 !~ / -i / && $0 !~ / ! /) {print n; f=1}}'; }
# "number<TAB>text" of every rule that is exactly what this script adds for the port
our_rules() { awk -v port="$1" '/^-A INPUT /{n++; if ($0 ~ ("^-A INPUT -p tcp( -m tcp)? --dport " port " -m conntrack --ctstate NEW -j ACCEPT$")) print n "\t" $0}'; }
last_rule() { awk '/^-A INPUT /{l=$0} END{print l}'; }
# delete a rule by its exact text (the -S line with "-A" turned into "-D"), never by number
delete_rule() { local tool="$1" line="$2" spec; read -r -a spec <<< "${line#-A INPUT }"; "$tool" -w -D INPUT "${spec[@]}"; }
for tool in iptables ip6tables; do
    command -v "$tool" >/dev/null 2>&1 || continue
    "$tool" -w -S INPUT >/dev/null 2>&1 || continue
    # 1. our own rule for a port that is no longer wanted (for example 80 after --no-port-80)
    for port in 80 443; do
        want "$port" && continue
        for _ in 1 2 3 4 5 6; do
            line="$("$tool" -w -S INPUT | our_rules "$port" | head -n 1 | cut -f2-)"
            [ -n "$line" ] || break
            delete_rule "$tool" "$line" || { echo "ERROR: could not remove our $tool rule for port $port: $line" >&2; rc=1; break; }
        done
    done
    # 2. the wanted ports
    for port in $ports; do
        rules="$("$tool" -w -S INPUT)"
        cat_idx="$(printf '%s\n' "$rules" | catchall_index)"
        have="$(printf '%s\n' "$rules" | accept_index "$port")"
        if [ -n "$have" ] && { [ -z "$cat_idx" ] || [ "$have" -lt "$cat_idx" ]; }; then continue; fi
        if [ -z "$cat_idx" ]; then
            last="$(printf '%s\n' "$rules" | last_rule)"
            if printf '%s' "$last" | grep -Eq -- '-j (REJECT|DROP)( |$)'; then
                echo "ERROR: the $tool INPUT chain ends in a limited REJECT/DROP rule ($last). Not adding a rule after it. Add the ACCEPT for TCP $port in front of it by hand." >&2
                rc=1; continue
            fi
        else
            # our own rule exists but sits after the catch-all, where it never takes effect: remove it (by text), then insert it in front
            for _ in 1 2 3 4 5 6; do
                line="$(printf '%s\n' "$rules" | our_rules "$port" | awk -F'\t' -v c="$cat_idx" '$1 > c {print $2; exit}')"
                [ -n "$line" ] || break
                delete_rule "$tool" "$line" || { echo "ERROR: could not remove the misplaced $tool rule for port $port: $line" >&2; rc=1; break; }
                rules="$("$tool" -w -S INPUT)"
                cat_idx="$(printf '%s\n' "$rules" | catchall_index)"
            done
        fi
        if [ -n "$cat_idx" ]; then
            "$tool" -w -I INPUT "$cat_idx" -p tcp --dport "$port" -m conntrack --ctstate NEW -j ACCEPT || rc=1
        else
            "$tool" -w -A INPUT -p tcp --dport "$port" -m conntrack --ctstate NEW -j ACCEPT || rc=1
        fi
    done
    # 3. verify: every wanted rule sits before the catch-all, and no rule of ours is left for an unwanted port
    rules="$("$tool" -w -S INPUT)"
    cat_idx="$(printf '%s\n' "$rules" | catchall_index)"
    for port in $ports; do
        have="$(printf '%s\n' "$rules" | accept_index "$port")"
        if [ -z "$have" ] || { [ -n "$cat_idx" ] && [ "$have" -gt "$cat_idx" ]; }; then
            echo "ERROR: the $tool rule for TCP port $port is missing or after the catch-all REJECT/DROP rule" >&2
            rc=1
        fi
    done
    for port in 80 443; do
        want "$port" && continue
        if [ -n "$(printf '%s\n' "$rules" | our_rules "$port")" ]; then echo "ERROR: our $tool rule for TCP port $port is still there" >&2; rc=1; fi
    done
done
exit "$rc"
FWSCRIPT
    chmod 755 /usr/local/sbin/gtnh-open-web-ports
    cat > /etc/systemd/system/gtnh-firewall.service <<'FWUNIT'
[Unit]
Description=Open the web ports (80/443) for the GTNH API in front of the final REJECT rule
# After the services that load or add firewall rules, so their rules do not wipe ours.
After=network-online.target netfilter-persistent.service tailscaled.service
Wants=network-online.target
Before=caddy.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/local/sbin/gtnh-open-web-ports
ExecReload=/usr/local/sbin/gtnh-open-web-ports

[Install]
WantedBy=multi-user.target
FWUNIT
    systemctl daemon-reload
    enable_service gtnh-firewall
    systemctl restart gtnh-firewall || die "The firewall service failed (it reports which rule could not be placed in front of the REJECT rule): sudo journalctl -u gtnh-firewall -n 20 --no-pager"
    echo "Current INPUT rules (for your information):"
    iptables -w -S INPUT
fi

# ---------------------------------------------------------------- Caddy
if ! command -v caddy >/dev/null 2>&1; then
    say "Installing Caddy from the official Caddy apt repository"
    curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | gpg --dearmor --yes -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
    curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' > /etc/apt/sources.list.d/caddy-stable.list
    chmod o+r /usr/share/keyrings/caddy-stable-archive-keyring.gpg /etc/apt/sources.list.d/caddy-stable.list
    apt_get update
    apt_get install caddy
fi

say "Writing $CADDYFILE for $HOSTNAME_FQDN"
NEW_CADDYFILE="$(mktemp)"
cat > "$NEW_CADDYFILE" <<CADDY
{
	# Plain HTTP/1.1 and HTTP/2 over TCP only: no HTTP/3 (UDP 443 is not opened).
	servers {
		protocols h1 h2
	}
}

$HOSTNAME_FQDN {
	# There is deliberately NO "encode" directive here: the app already gzips selectively
	# (never for the in-game script), and Caddy must not compress anything itself.
	# ETag / If-None-Match / 304 and the CORS headers pass through untouched: Caddy only changes
	# response headers if told to with header_down, which is not used.
	reverse_proxy $BIND {
		transport http {
			# Do not add "Accept-Encoding: gzip" to requests that did not have one (the game sends none).
			compression off
		}
	}
}
CADDY
if ! caddy validate --config "$NEW_CADDYFILE" --adapter caddyfile >/dev/null 2>&1; then
    caddy validate --config "$NEW_CADDYFILE" --adapter caddyfile || true
    rm -f "$NEW_CADDYFILE"
    die "The generated Caddyfile did not validate (message above). Nothing was changed in $CADDYFILE."
fi
install -m 644 -o root -g root "$NEW_CADDYFILE" "$CADDYFILE"
rm -f "$NEW_CADDYFILE"
enable_service caddy
systemctl restart caddy

# ---------------------------------------------------------------- unattended upgrades
if [ "$SHARED_HOST" = "1" ]; then
    say "Automatic updates on this shared machine: leaving the existing apt setup alone"
    # Only one setting is added, in a file of its own: never reboot by itself (a reboot would end the Minecraft server's session).
    cat > /etc/apt/apt.conf.d/52gtnh-no-reboot <<'APT'
// Added by the GTNH API setup: this machine is shared, so it must never reboot by itself.
// Reboot by hand, agreed with whoever else uses the machine (README.md section 18).
Unattended-Upgrade::Automatic-Reboot "false";
APT
    echo "Current state (read only):  unattended-upgrades service: $(systemctl is-enabled unattended-upgrades 2>/dev/null || echo unknown)"
    apt-config dump 2>/dev/null | grep -E '^(APT::Periodic::(Update-Package-Lists|Unattended-Upgrade)|Unattended-Upgrade::Automatic-Reboot) ' || echo "(no APT::Periodic settings found: automatic updates may be off)"
else
    say "Turning on automatic security updates"
    cat > /etc/apt/apt.conf.d/20auto-upgrades <<'APT'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
APT
    # Security updates are on by default on Ubuntu. This adds: reboot automatically, but only when an update needs it,
    # at 20:00 server time (UTC) = 04:00 in GMT+8. The API restarts by itself afterwards.
    cat > /etc/apt/apt.conf.d/52gtnh-unattended-upgrades <<'APT'
// To stop automatic reboots, change "true" to "false" and reboot by hand (README.md, "Rebooting safely").
Unattended-Upgrade::Automatic-Reboot "true";
Unattended-Upgrade::Automatic-Reboot-Time "20:00";
Unattended-Upgrade::Remove-Unused-Dependencies "true";
APT
    systemctl enable --now unattended-upgrades >/dev/null 2>&1 || true
fi

# ---------------------------------------------------------------- optional desktop + xrdp (--desktop)
if [ "$INSTALL_DESKTOP" = "1" ]; then
    say "Installing the XFCE desktop and xrdp (remote desktop)"
    if [ "$mem_mb" -lt 1500 ]; then
        warn "Only ${mem_mb} MB RAM: a desktop next to the API will be slow and can run out of memory. README section 17 recommends the A1.Flex shape for a desktop."
    fi
    desktop_user="${SUDO_USER:-ubuntu}"
    id "$desktop_user" >/dev/null 2>&1 || die "User '$desktop_user' does not exist (run this with sudo from the ubuntu login)."
    # --no-install-recommends keeps out a display manager, office apps and other extras that would use memory.
    apt_get install --no-install-recommends xfce4 xfce4-terminal dbus-x11 x11-xserver-utils xrdp xorgxrdp
    # This machine has no screen: make sure no local login screen is running.
    for dm in lightdm gdm3 sddm; do systemctl disable --now "$dm" >/dev/null 2>&1 || true; done
    usermod -aG ssl-cert xrdp 2>/dev/null || true       # lets xrdp read its TLS key
    desktop_home="$(getent passwd "$desktop_user" | cut -d: -f6)"
    printf 'xfce4-session\n' > "$desktop_home/.xsession"
    chown "$desktop_user:$(id -gn "$desktop_user")" "$desktop_home/.xsession"

    # xrdp must listen on localhost only (the man page: "port=" with an address limits the interface).
    xrdp_ini="/etc/xrdp/xrdp.ini"
    [ -f "$xrdp_ini" ] || die "$xrdp_ini not found after installing xrdp."
    if ! grep -q '^port=127\.0\.0\.1:3389$' "$xrdp_ini"; then
        [ -f "$xrdp_ini.orig" ] || cp "$xrdp_ini" "$xrdp_ini.orig"
        sed -i '0,/^port=/s|^port=.*|port=127.0.0.1:3389|' "$xrdp_ini"
    fi
    systemctl enable xrdp >/dev/null 2>&1 || true
    # The xrdp man page documents "address:port" for the port option, so that form is tried first. xrdp's own example comments
    # in xrdp.ini may use "tcp://127.0.0.1:3389" instead (from memory); if the first form does not give a localhost-only
    # listener, that one is tried. The ss check after each try is what counts.
    listeners=""
    for form in "127.0.0.1:3389" "tcp://127.0.0.1:3389"; do
        sed -i "0,/^port=/s|^port=.*|port=$form|" "$xrdp_ini"
        systemctl restart xrdp || true
        sleep 3
        listeners="$(ss -ltnH 'sport = :3389' | awk '{print $4}')"
        if [ "$listeners" = "127.0.0.1:3389" ]; then break; fi
    done
    # Fail closed: if anything other than 127.0.0.1:3389 listens on 3389, switch xrdp off.
    if [ -z "$listeners" ]; then
        systemctl stop xrdp; systemctl disable xrdp >/dev/null 2>&1 || true
        die "xrdp did not start listening on localhost with either port= form. It was stopped and disabled. Check:  sudo journalctl -u xrdp -n 30 --no-pager"
    elif [ "$listeners" != "127.0.0.1:3389" ]; then
        systemctl stop xrdp; systemctl disable xrdp >/dev/null 2>&1 || true
        die "xrdp would listen on more than localhost ($listeners). It was stopped and disabled for safety. Tell Claude."
    else
        echo "xrdp listens on 127.0.0.1:3389 only. Port 3389 is NOT opened in the VM firewall."
    fi
    pw_state="$(passwd -S "$desktop_user" 2>/dev/null | awk '{print $2}' || true)"
    if [ "$pw_state" != "P" ]; then
        warn "User '$desktop_user' has no password yet, so the RDP login will not work. Set one (README section 17):  sudo passwd $desktop_user"
    fi
fi

# ---------------------------------------------------------------- final report
say "Checking that the API answers locally"
ok=0
for _ in $(seq 1 30); do
    code="$(curl -s -o /dev/null -w '%{http_code}' "http://$BIND/summary" || true)"
    if [ "$code" = "200" ]; then ok=1; break; fi
    sleep 1
done
if [ "$ok" -eq 1 ]; then
    echo "API OK: GET /summary returned 200 on $BIND"
else
    warn "GET /summary did not return 200 (last code: ${code:-none}). Look at:  sudo journalctl -u gtnh -n 50 --no-pager"
    systemctl is-active caddy >/dev/null 2>&1 || warn "caddy is not active either: sudo journalctl -u caddy -n 50 --no-pager"
    exit 1
fi

dns_ip="$(getent ahostsv4 "$HOSTNAME_FQDN" 2>/dev/null | awk 'NR==1{print $1}' || true)"
echo "$HOSTNAME_FQDN points to: ${dns_ip:-nothing yet}"
if [ -n "$PUBLIC_IP" ]; then
    if [ "$PUBLIC_IP" != "$dns_ip" ]; then
        warn "$HOSTNAME_FQDN points to '${dns_ip:-nothing}', not to $PUBLIC_IP. Fix the DuckDNS entry (README step 6). Caddy cannot get its HTTPS certificate until the name points at this server; after fixing it run: sudo systemctl restart caddy"
    else
        echo "DNS OK: $HOSTNAME_FQDN points at $PUBLIC_IP"
    fi
else
    echo "(DNS not compared: no public IP was given. It should be this machine's public address.)"
fi

echo
echo "Done. Services:  gtnh: $(systemctl is-active gtnh)   caddy: $(systemctl is-active caddy)"
echo "Next: from your own PC run  curl -i https://$HOSTNAME_FQDN/summary  (README.md, step 9)."
if [ "$SHARED_HOST" = "1" ]; then
    echo
    echo "Shared machine reminders:"
    echo " - If this is a cloud VM, the provider's network firewall (for Oracle: the VCN security list) must also allow TCP 80 and 443. The machine's owner may have to do that."
    echo " - This script never reboots the machine; reboot it only in agreement with whoever else uses it."
    echo " - After a reboot check:  sudo iptables -S INPUT | grep -E 'dport (80|443)'   (if empty:  sudo systemctl restart gtnh-firewall)"
    echo " - Open ports stored in $STATE_DIR/ports: $PORTS"
fi
