{ pkgs, umlKernel, fullmac, execute, suiteTimeout }:
let
  # PID 1 starts with just a static shell on a read-only hostfs root.
  init = pkgs.writeText "owd-uml-init" ''
    #!/bin/busybox sh
    set -ex
    trap '/bin/busybox poweroff -f' EXIT
    /bin/busybox mount -n -r -t hostfs -o /nix/store none /nix/store
    export PATH=${pkgs.coreutils}/bin:${pkgs.util-linux}/bin
    export HOME=/tmp TMPDIR=/tmp TZ=UTC0
    mount -n -t proc none /proc
    mount -n -t sysfs none /sys
    mount -n -t cgroup2 none /sys/fs/cgroup
    mkdir -p /dev/pts /dev/shm
    mount -n -t devpts none /dev/pts
    mount -n -t tmpfs none /dev/shm
    ln -s /proc/self/fd /dev/fd
    ln -s /proc/self/fd/0 /dev/stdin
    ln -s /proc/self/fd/1 /dev/stdout
    ln -s /proc/self/fd/2 /dev/stderr
    mount -n -t tmpfs none /tmp
    mount -n -t tmpfs none /run
    mount -n -t tmpfs none /ci
    /bin/busybox mount -n -t hostfs -o "$CI_OUTPUT" none /out
    test "$(cat /sys/devices/system/clocksource/clocksource0/current_clocksource)" = time-travel-clock
    ${pkgs.lib.optionalString fullmac ''
      ${pkgs.kmod}/bin/insmod ${umlKernel}/vwifi.ko station=0
    ''}
    status=0
    ${execute} || status=$?
    cp -R /ci/logs /out/
    echo "$status" > /out/status
    sync
  '';
  root = pkgs.runCommand "owd-uml-root" {} ''
    mkdir -p "$out"/{bin,ci,dev,etc,nix/store,out,proc,run,sbin,sys,tmp}
    mkdir -p "$out"/{usr/share/dbus-1,var/lib/{dhcp,iwd}}
    cp ${pkgs.pkgsStatic.busybox}/bin/busybox "$out/bin/"
    ln -s ${pkgs.bash}/bin/bash "$out/bin/bash"
    ln -s bash "$out/bin/sh"
    ln -s ${pkgs.iproute2}/bin/ip "$out/sbin/ip"
    ln -s ${pkgs.ofono-phonesim}/share/phonesim "$out/usr/share/phonesim"
    ln -s /run "$out/var/run"
    ln -s /proc/mounts "$out/etc/mtab"
    echo 'root:x:0:0:root:/tmp:/bin/sh' > "$out/etc/passwd"
    echo 'root:x:0:' > "$out/etc/group"
    echo '127.0.0.1 localhost' > "$out/etc/hosts"
    echo '80d54cf754844d34baefdb083c06b916' > "$out/etc/machine-id"
    install -m755 ${init} "$out/init"
  '';
in
pkgs.writeShellScriptBin "owd-uml" ''
  set -euo pipefail
  export PATH=${pkgs.coreutils}/bin
  mkdir -p "$1"
  logs=$(realpath "$1")/test-logs
  mkdir "$logs"
  HOME=$(mktemp -d)
  export HOME TMPDIR="$HOME"
  trap 'rm -rf "$HOME"' EXIT
  # UML runs a single virtual CPU. Keep the frequent ptrace handoffs
  # between it and its userspace processes on one host CPU.
  cpu=$(${pkgs.gawk}/bin/awk '/^Cpus_allowed_list:/ {print int($2)}' /proc/self/status)
  # Both the deadline and the measurement use host wall time.
  SECONDS=0
  timeout -k 30 ${toString (suiteTimeout + 1800)} \
    ${pkgs.util-linux}/bin/taskset -c "$cpu" ${umlKernel}/linux \
    mem=4096M rootfstype=hostfs rootflags=${root} ro init=/init \
    con=null con0=null,fd:1 ssl=null panic=1 printk.time=1 earlyprintk \
    time-travel=inf-cpu mac80211_hwsim.radios=0 rcupdate.rcu_expedited=1 \
    "CI_OUTPUT=$logs"
  echo "$SECONDS" > "$logs/wall-seconds"
  echo "UML elapsed time $(cat "$logs/wall-seconds") s"
  test "$(cat "$logs/status")" = 0
''
