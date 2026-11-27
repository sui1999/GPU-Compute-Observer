#!/bin/sh
set -eu

if [ "$(id -u)" -eq 0 ]; then
    echo "Do not run this installer with sudo or as root." >&2
    exit 1
fi

agent_source=${1:-./gpu_observer_agent.py}
config_source=${2:-./agent.json}
username=$(id -un)
install_root=${GPU_OBSERVER_HOME:-$HOME/gpu-observer}

case "$install_root" in
    *[!A-Za-z0-9_./-]*)
        echo "GPU_OBSERVER_HOME contains unsupported characters: $install_root" >&2
        exit 1
        ;;
esac

parent_dir=$(dirname "$install_root")
if [ ! -d "$parent_dir" ] || [ ! -w "$parent_dir" ]; then
    echo "$parent_dir must already exist and be writable by $username." >&2
    echo "Ask the server administrator to create and assign that directory once; do not give this agent sudo." >&2
    exit 1
fi

for command_name in python3 flock crontab install mktemp grep pgrep nohup sleep; do
    if ! command -v "$command_name" >/dev/null 2>&1; then
        echo "Required command is missing: $command_name" >&2
        exit 1
    fi
done

python_bin=$(command -v python3)
flock_bin=$(command -v flock)
umask 077
install -d -m 0700 "$install_root"
install -m 0700 "$agent_source" "$install_root/gpu_observer_agent.py"
install -m 0600 "$config_source" "$install_root/agent.json"

cron_file=$(mktemp)
trap 'rm -f "$cron_file"' EXIT HUP INT TERM
crontab -l 2>/dev/null | grep -vF '# gpu-compute-observer' >"$cron_file" || true
printf '%s\n' "* * * * * $flock_bin -n -F $install_root/agent.lock $python_bin $install_root/gpu_observer_agent.py --config $install_root/agent.json >>$install_root/agent.log 2>&1 # gpu-compute-observer" >>"$cron_file"
crontab "$cron_file"

existing_pids=$(pgrep -u "$(id -u)" -f "$install_root/gpu_observer_agent.py --config $install_root/agent.json" || true)
if [ -n "$existing_pids" ]; then
    kill $existing_pids || true
    sleep 1
fi

nohup "$flock_bin" -n -F "$install_root/agent.lock" \
    "$python_bin" "$install_root/gpu_observer_agent.py" \
    --config "$install_root/agent.json" \
    >>"$install_root/agent.log" 2>&1 </dev/null &
sleep 2

if "$flock_bin" -n "$install_root/agent.lock" true; then
    echo "Agent did not stay running. Check: $install_root/agent.log" >&2
    exit 1
fi

echo "GPU observer installed for user $username without sudo."
echo "Program: $install_root/gpu_observer_agent.py"
echo "Config:  $install_root/agent.json"
echo "Log:     $install_root/agent.log"
echo "Cron will restart it within one minute if it exits."
