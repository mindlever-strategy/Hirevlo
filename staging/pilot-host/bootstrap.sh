#!/usr/bin/env bash
# Set up (or bring up to date) the IMS pilot host. Amazon Linux 2023, arm64 (t4g) or x86_64. Run as root.
#
#   First boot: the stack's user data clones the app to /opt/ims/app and runs this script with the values it wrote
#   to /etc/ims/bootstrap.env.
#   By hand (Session Manager):  sudo IMS_DOMAIN=hiring.example.com bash /opt/ims/app/staging/pilot-host/bootstrap.sh
#
# Safe to run again; that is also how a new version is deployed (check out the new code in /opt/ims/app first).
# Each step checks before it acts: packages are only installed when missing, the data volume is only formatted when it
# carries no filesystem or other signature at all, /etc/ims/ims.env is never overwritten, and the virtual environment
# is rebuilt only when a lock file changed. The API and the worker are stopped, migrated and started again on every run.
#
# Settings (environment variables; values in /etc/ims/bootstrap.env fill in any that are unset):
#   IMS_DOMAIN               required  public host name, e.g. hiring.example.com
#   IMS_ACME_EMAIL           optional  Let's Encrypt expiry notices
#   IMS_AWS_REGION           optional  default: the instance's Region (from IMDSv2)
#   IMS_TRANSCRIBE_BUCKET    optional  written into a new ims.env
#   IMS_BACKUP_BUCKET        optional  written into a new ims.env as INTERVIEW_BACKUP_URL=s3://<bucket>/pilot
#   IMS_BACKUP_KMS_KEY       optional  the stack's DataKey ARN, written into a new ims.env
#   IMS_DATA_DEVICE          optional  e.g. /dev/nvme1n1, when the data volume cannot be told apart automatically
#   IMS_SWAP_SIZE            optional  swap file size (default 2G); 0 for none (e.g. on t4g.medium)
#   IMS_WITH_TESTS           optional  1 (default) also installs the test tools from requirements-dev.txt, which
#                                      `python -m interview_mvp.rehearsal` needs; 0 skips them
set -Eeuo pipefail
umask 022

readonly CADDY_VERSION=2.11.9
# SHA-512 of the release tarballs, from caddy_2.11.9_checksums.txt on the GitHub release. Change both together.
declare -Ar CADDY_SHA512=(
  [arm64]=9e5e76d7888542924de2c25353ae87c5f77e2a22c5b1198633cae13688922282e05383d142599205c88d8d80eee5e967d291214d7abce4835329a191b20dd6e0
  [amd64]=0e85544340290a16ce4bfb76fe7d65e9de1bf3a6e67f5ccfff30b30d27ea4c73e078077b7bf3e58ae60b6b12e44327705287059c775bca5782e8ee85ea7edd75
)
# The lock files are compiled with Python 3.14 (staging/Update-Locks.ps1); dependency markers resolve per version.
readonly PYTHON=python3.14
readonly PYTHON_VERSION=3.14
# clamav1.5 carries /etc/certs/clamav.crt, which freshclam and clamd 1.5 need to verify signature databases.
readonly PACKAGES=("$PYTHON" clamav1.5 clamd1.5 clamav1.5-freshclam git tar xfsprogs util-linux sqlite)

readonly APP_DIR=/opt/ims/app
readonly VENV=/opt/ims/venv
readonly DATA=/var/lib/ims
readonly ENV_FILE=/etc/ims/ims.env
readonly BOOTSTRAP_ENV=/etc/ims/bootstrap.env
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
readonly HERE

log() { printf '[bootstrap] %s\n' "$*" >&2; }
die() { printf '[bootstrap] ERROR: %s\n' "$*" >&2; exit 1; }
trap 'die "line $LINENO: \"$BASH_COMMAND\" failed"' ERR

load_settings() {
  # KEY=value lines only, IMS_ keys only: the file is read, never executed.
  if [[ -f $BOOTSTRAP_ENV ]]; then
    local key value
    while IFS='=' read -r key value; do
      [[ $key =~ ^IMS_[A-Z0-9_]+$ ]] || continue
      if [[ -z ${!key:-} ]]; then
        printf -v "$key" '%s' "$value"
      fi
    done <"$BOOTSTRAP_ENV"
  fi
  IMS_DOMAIN=${IMS_DOMAIN:-}
  IMS_ACME_EMAIL=${IMS_ACME_EMAIL:-}
  IMS_AWS_REGION=${IMS_AWS_REGION:-}
  IMS_TRANSCRIBE_BUCKET=${IMS_TRANSCRIBE_BUCKET:-}
  IMS_BACKUP_BUCKET=${IMS_BACKUP_BUCKET:-}
  IMS_BACKUP_KMS_KEY=${IMS_BACKUP_KMS_KEY:-}
  IMS_DATA_DEVICE=${IMS_DATA_DEVICE:-}
  IMS_WITH_TESTS=${IMS_WITH_TESTS:-1}
  IMS_SWAP_SIZE=${IMS_SWAP_SIZE:-2G}

  [[ $IMS_DOMAIN =~ ^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$ ]] \
    || die "set IMS_DOMAIN to the public host name, e.g. IMS_DOMAIN=hiring.example.com"
  [[ -z $IMS_ACME_EMAIL || $IMS_ACME_EMAIL =~ ^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$ ]] \
    || die "IMS_ACME_EMAIL is not an email address"
  [[ -z $IMS_TRANSCRIBE_BUCKET || $IMS_TRANSCRIBE_BUCKET =~ ^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$ ]] \
    || die "IMS_TRANSCRIBE_BUCKET is not a bucket name"
  [[ -z $IMS_BACKUP_BUCKET || $IMS_BACKUP_BUCKET =~ ^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$ ]] \
    || die "IMS_BACKUP_BUCKET is not a bucket name"
  [[ -z $IMS_BACKUP_KMS_KEY || $IMS_BACKUP_KMS_KEY =~ ^arn:aws[a-z-]*:kms:[a-z0-9-]+:[0-9]{12}:key/[0-9a-f-]+$ ]] \
    || die "IMS_BACKUP_KMS_KEY is not a KMS key ARN"
  [[ $IMS_WITH_TESTS == 0 || $IMS_WITH_TESTS == 1 ]] || die "IMS_WITH_TESTS must be 0 or 1"
  [[ $IMS_SWAP_SIZE =~ ^(0|[1-9][0-9]*[MG])$ ]] || die "IMS_SWAP_SIZE must look like 2G, 1536M or 0"
  if [[ -z $IMS_AWS_REGION ]]; then
    local token
    token=$(curl -fsS -m 3 -X PUT http://169.254.169.254/latest/api/token \
      -H 'X-aws-ec2-metadata-token-ttl-seconds: 60' 2>/dev/null || true)
    if [[ -n $token ]]; then
      IMS_AWS_REGION=$(curl -fsS -m 3 -H "X-aws-ec2-metadata-token: $token" \
        http://169.254.169.254/latest/meta-data/placement/region 2>/dev/null || true)
    fi
  fi
  [[ -z $IMS_AWS_REGION || $IMS_AWS_REGION =~ ^[a-z]{2}(-[a-z]+)+-[0-9]$ ]] || die "IMS_AWS_REGION looks wrong"
}

check_host() {
  [[ $(id -u) -eq 0 ]] || die "run as root (sudo)"
  if ! grep -q '^ID="amzn"' /etc/os-release || ! grep -q '^VERSION_ID="2023"' /etc/os-release; then
    die "this script targets Amazon Linux 2023"
  fi
  case $(uname -m) in
    aarch64) ARCH=arm64 ;;
    x86_64) ARCH=amd64 ;;
    *) die "unsupported CPU $(uname -m)" ;;
  esac
  [[ -f $APP_DIR/backend/interview_mvp/__main__.py && -f $APP_DIR/requirements-staging.txt ]] \
    || die "put the app at $APP_DIR first (git clone, or copy the repository there)"
  [[ $HERE == "$APP_DIR/staging/pilot-host" ]] \
    || log "note: running $HERE/bootstrap.sh; config files are taken from $HERE"
}

install_packages() {
  local missing=() package
  for package in "${PACKAGES[@]}"; do
    rpm -q "$package" >/dev/null 2>&1 || missing+=("$package")
  done
  if ((${#missing[@]})); then
    log "installing ${missing[*]}"
    dnf -y -q install "${missing[@]}"
  fi
}

install_caddy() {
  if [[ -x /usr/local/bin/caddy ]] && grep -q "^v$CADDY_VERSION " <<<"$(/usr/local/bin/caddy version 2>/dev/null)"; then
    return
  fi
  log "installing Caddy $CADDY_VERSION ($ARCH)"
  local tmp
  tmp=$(mktemp -d)
  curl -fsSL --proto '=https' --tlsv1.2 -o "$tmp/caddy.tar.gz" \
    "https://github.com/caddyserver/caddy/releases/download/v$CADDY_VERSION/caddy_${CADDY_VERSION}_linux_$ARCH.tar.gz"
  printf '%s  %s\n' "${CADDY_SHA512[$ARCH]}" "$tmp/caddy.tar.gz" | sha512sum -c --quiet - \
    || die "Caddy download does not match the pinned checksum"
  tar -xzf "$tmp/caddy.tar.gz" -C "$tmp" caddy
  install -m 0755 -o root -g root "$tmp/caddy" /usr/local/bin/caddy
  rm -rf "$tmp"
}

create_users() {
  getent group ims >/dev/null || groupadd --system ims
  id -u ims >/dev/null 2>&1 \
    || useradd --system --gid ims --home-dir "$DATA" --no-create-home --shell /sbin/nologin ims
  getent group caddy >/dev/null || groupadd --system caddy
  id -u caddy >/dev/null 2>&1 \
    || useradd --system --gid caddy --home-dir /var/lib/caddy --no-create-home --shell /sbin/nologin caddy
  install -d -m 0750 -o caddy -g caddy /var/lib/caddy
}

add_swap() {
  # 2 GiB of RAM is tight for clamd's signatures plus the API and the worker. The root disk is KMS-encrypted.
  if [[ $IMS_SWAP_SIZE == 0 ]]; then
    return
  fi
  if ! grep -qx /swapfile <<<"$(swapon --show=NAME --noheadings)"; then
    if [[ ! -f /swapfile ]]; then
      log "adding a ${IMS_SWAP_SIZE} swap file"
      # Built under another name and moved into place only when complete, so a failed run leaves no half-made file.
      rm -f /swapfile.new
      fallocate -l "$IMS_SWAP_SIZE" /swapfile.new
      chmod 0600 /swapfile.new
      mkswap /swapfile.new >/dev/null
      mv /swapfile.new /swapfile
    fi
    swapon /swapfile || die "swapon /swapfile failed; remove /swapfile and run again, or set IMS_SWAP_SIZE=0"
  fi
  grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap defaults 0 0' >>/etc/fstab
  printf 'vm.swappiness = 10\n' >/etc/sysctl.d/90-ims.conf
  sysctl -q -p /etc/sysctl.d/90-ims.conf
}

find_data_device() {
  # The only whole disk that is not the root disk and has nothing mounted from it. The stack attaches it after the
  # instance starts, so wait for it.
  local root_disk attempt disk
  root_disk=$(lsblk -no PKNAME "$(findmnt -no SOURCE /)" | head -n1)
  for attempt in $(seq 1 60); do
    local candidates=()
    while read -r disk; do
      [[ $(basename "$disk") == "$root_disk" ]] && continue
      [[ -n $(lsblk -no MOUNTPOINTS "$disk" | tr -d '[:space:]') ]] && continue
      candidates+=("$disk")
    done < <(lsblk -dnpo NAME,TYPE | awk '$2 == "disk" && $1 ~ /^\/dev\/(nvme|xvd|sd)/ {print $1}')
    if ((${#candidates[@]} == 1)); then
      printf '%s\n' "${candidates[0]}"
      return
    fi
    if ((${#candidates[@]} > 1)); then
      die "several unused disks (${candidates[*]}): set IMS_DATA_DEVICE to the one whose serial is the DataVolumeId output"
    fi
    ((attempt == 1)) && log "waiting for the data volume to be attached"
    sleep 5
  done
  die "no data volume attached after 5 minutes (stack resource DataVolumeAttachment)"
}

mount_data_volume() {
  if mountpoint -q "$DATA"; then
    log "data volume already mounted at $DATA"
  else
    local device fstype uuid
    device=${IMS_DATA_DEVICE:-$(find_data_device)}
    [[ -b $device ]] || die "$device is not a block device"
    log "data volume: $device (serial $(lsblk -dno SERIAL "$device" | tr -d '[:space:]'))"
    fstype=$(blkid -o value -s TYPE "$device" || true)
    if [[ -z $fstype ]]; then
      # Never format anything that carries a partition table or any other signature.
      [[ $(lsblk -no NAME "$device" | wc -l) -eq 1 ]] || die "$device has partitions; refusing to format it"
      if blkid -p "$device" >/dev/null 2>&1; then
        die "$device carries a signature blkid recognises; refusing to format it"
      fi
      log "formatting the new, empty data volume (xfs)"
      mkfs.xfs -q -L ims-data "$device"
      udevadm settle
    elif [[ $fstype != xfs ]]; then
      die "$device holds a $fstype filesystem, expected xfs; refusing to touch it"
    fi
    uuid=$(blkid -o value -s UUID "$device")
    install -d -m 0755 "$DATA"
    if ! grep -q "^UUID=$uuid " /etc/fstab; then
      sed -i '\#^[^[:space:]#]\+[[:space:]]\+/var/lib/ims[[:space:]]#d' /etc/fstab
      # nofail keeps the machine bootable (and reachable through Session Manager) if the volume is missing;
      # RequiresMountsFor in the units keeps the app stopped in that case.
      echo "UUID=$uuid $DATA xfs defaults,noatime,nofail,x-systemd.device-timeout=90s 0 2" >>/etc/fstab
    fi
    systemctl daemon-reload
    mount "$DATA"
  fi
  chown ims:ims "$DATA"
  chmod 0700 "$DATA"
}

secure_code() {
  # The services run as ims and must not be able to change their own code.
  chown -R root:root "$APP_DIR"
  chmod -R go-w "$APP_DIR"
}

build_venv() {
  local locks=("$APP_DIR/requirements-staging.txt") digest
  [[ $IMS_WITH_TESTS == 1 ]] && locks+=("$APP_DIR/requirements-dev.txt")
  digest=$( (printf '%s\n' "$PYTHON_VERSION" "${locks[@]##*/}"; cat "${locks[@]}") | sha256sum | cut -d' ' -f1)
  if [[ -x $VENV/bin/python && $(cat "$VENV/.ims-locks.sha256" 2>/dev/null) == "$digest" ]]; then
    log "virtual environment matches the lock files"
  else
    log "building the virtual environment from the hash-locked requirements"
    systemctl stop ims-worker.service ims-api.service 2>/dev/null || true
    rm -rf "$VENV"
    install -d -m 0755 "$(dirname "$VENV")"
    "$PYTHON" -m venv "$VENV"
    local lock
    for lock in "${locks[@]}"; do
      # Every package pinned with its SHA-256; wheels only, so nothing is compiled on the host.
      "$VENV/bin/python" -m pip install --no-input --disable-pip-version-check --quiet \
        --require-hashes --only-binary=:all: -r "$lock"
    done
    printf '%s\n' "$digest" >"$VENV/.ims-locks.sha256"
  fi
  # Bytecode ahead of time: the services cannot write next to the code (ProtectSystem=strict).
  "$VENV/bin/python" -m compileall -q -j 0 "$APP_DIR/backend" "$APP_DIR/interview_mvp" >/dev/null
}

install_config() {
  install -m 0644 "$HERE/ims-api.service" "$HERE/ims-worker.service" "$HERE/caddy.service" /etc/systemd/system/
  # Nightly backup (docs/Backup and Restore.md), when this checkout has it.
  if [[ -f $HERE/ims-backup.service && -f $HERE/ims-backup.timer ]]; then
    install -m 0644 "$HERE/ims-backup.service" "$HERE/ims-backup.timer" /etc/systemd/system/
  fi
  install -m 0644 "$HERE/clamd-scan.conf" /etc/clamd.d/scan.conf
  install -m 0644 "$HERE/freshclam.conf" /etc/freshclam.conf

  install -d -m 0755 /etc/caddy
  local caddyfile=/etc/caddy/Caddyfile.new email_line='# email acme@example.com'
  [[ -n $IMS_ACME_EMAIL ]] && email_line="email $IMS_ACME_EMAIL"
  sed -e "s/hiring\.example\.com/$IMS_DOMAIN/g" -e "s|# email acme@example.com|$email_line|" \
    "$HERE/Caddyfile" >"$caddyfile"
  XDG_DATA_HOME=$(mktemp -d) XDG_CONFIG_HOME=$(mktemp -d) \
    /usr/local/bin/caddy validate --adapter caddyfile --config "$caddyfile" >/dev/null 2>&1 \
    || die "the rendered Caddyfile does not validate: caddy validate --config $caddyfile"
  mv -f "$caddyfile" /etc/caddy/Caddyfile

  install -d -m 0755 /etc/ims
  if [[ -f $ENV_FILE ]]; then
    grep -qx "INTERVIEW_PUBLIC_ORIGIN=https://$IMS_DOMAIN" "$ENV_FILE" \
      || log "WARNING: $ENV_FILE has a different INTERVIEW_PUBLIC_ORIGIN than https://$IMS_DOMAIN"
  else
    log "writing $ENV_FILE from ims.env.example (fill in the model ids and email settings)"
    local region=${IMS_AWS_REGION:-us-east-1} backup_url=
    [[ -n $IMS_BACKUP_BUCKET ]] && backup_url="s3://$IMS_BACKUP_BUCKET/pilot"
    sed -E \
      -e "s|^INTERVIEW_PUBLIC_ORIGIN=.*|INTERVIEW_PUBLIC_ORIGIN=https://$IMS_DOMAIN|" \
      -e "s/^(AWS_REGION|AWS_DEFAULT_REGION|INTERVIEW_SES_REGION|INTERVIEW_ASSESSMENT_TRANSCRIBE_REGION)=.*/\1=$region/" \
      -e "s/^INTERVIEW_ASSESSMENT_TRANSCRIBE_BUCKET=.*/INTERVIEW_ASSESSMENT_TRANSCRIBE_BUCKET=$IMS_TRANSCRIBE_BUCKET/" \
      -e "s|^INTERVIEW_BACKUP_URL=.*|INTERVIEW_BACKUP_URL=$backup_url|" \
      -e "s|^INTERVIEW_BACKUP_KMS_KEY=.*|INTERVIEW_BACKUP_KMS_KEY=$IMS_BACKUP_KMS_KEY|" \
      "$HERE/ims.env.example" >"$ENV_FILE.new"
    chmod 0600 "$ENV_FILE.new"
    mv -f "$ENV_FILE.new" "$ENV_FILE"
  fi
  chown root:root "$ENV_FILE"
  chmod 0600 "$ENV_FILE"
  systemctl daemon-reload
}

start_scanner() {
  if ! compgen -G '/var/lib/clamav/daily.c[lv]d' >/dev/null || [[ ! -s $(compgen -G '/var/lib/clamav/daily.c[lv]d' | head -n1) ]]; then
    log "downloading ClamAV signatures (first run takes a minute)"
    freshclam --quiet || die "freshclam failed; clamd cannot start without signatures (check outbound 443)"
  fi
  systemctl enable --quiet clamav-freshclam.service clamd@scan.service
  systemctl start clamav-freshclam.service
  systemctl is-active --quiet clamd@scan.service || systemctl start clamd@scan.service
  local reply
  reply=$(printf 'zPING\0' | timeout 10 bash -c 'exec 3<>/dev/tcp/127.0.0.1/3310; cat >&3; cat <&3' | tr -d '\0' || true)
  [[ $reply == PONG ]] || die "clamd does not answer on 127.0.0.1:3310 (journalctl -u clamd@scan)"
  log "clamd answers on 127.0.0.1:3310"
}

start_app() {
  systemctl stop ims-worker.service ims-api.service 2>/dev/null || true
  log "applying database migrations"
  (cd "$APP_DIR" && umask 077 && runuser -u ims -- "$VENV/bin/python" -m interview_mvp --db "$DATA/recruiting.db" migrate)
  systemctl enable --quiet caddy.service ims-api.service ims-worker.service
  systemctl start ims-api.service
  local attempt
  for attempt in $(seq 1 30); do
    curl -fsS -o /dev/null -m 3 http://127.0.0.1:8031/ && break
    ((attempt == 30)) && die "the API did not answer on 127.0.0.1:8031 (journalctl -u ims-api)"
    sleep 2
  done
  systemctl start ims-worker.service
  if [[ -f /etc/systemd/system/ims-backup.timer ]]; then
    systemctl enable --quiet --now ims-backup.timer
    grep -q '^INTERVIEW_BACKUP_URL=s3://' "$ENV_FILE" \
      || log "WARNING: INTERVIEW_BACKUP_URL is not set in $ENV_FILE, so the nightly backup will fail"
  fi
  if systemctl is-active --quiet caddy.service; then
    systemctl reload caddy.service
  else
    systemctl start caddy.service
  fi
}

summary() {
  log "done. Services:"
  systemctl --no-pager --plain list-units caddy.service clamd@scan.service clamav-freshclam.service \
    ims-api.service ims-worker.service ims-backup.timer | sed -n '1,8p'
  log "app: $(git -C "$APP_DIR" rev-parse --short HEAD 2>/dev/null || echo 'not a git checkout')," \
    "python: $("$VENV/bin/python" -V 2>&1), caddy: $(/usr/local/bin/caddy version | cut -d' ' -f1)"
  log "next: DNS A record for $IMS_DOMAIN, fill in $ENV_FILE, create staff accounts and enrol MFA (staging/Pilot Host Guide.md)"
}

main() {
  load_settings
  check_host
  install_packages
  install_caddy
  create_users
  add_swap
  mount_data_volume
  secure_code
  build_venv
  install_config
  start_scanner
  start_app
  summary
}

# Everything runs from inside main, so the script keeps working even if a checkout changes this file mid-run.
main "$@"
exit 0
