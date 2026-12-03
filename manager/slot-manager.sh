#!/bin/sh
set -eu

deployment="${GATEWAY_DEPLOYMENT_ID:-tgportals}"
count="${GATEWAY_SLOT_COUNT:-4}"
network="${GATEWAY_TRAEFIK_NETWORK:-public}"
player_network="${GATEWAY_PLAYER_NETWORK:-$network}"
entrypoint="${GATEWAY_TRAEFIK_ENTRYPOINT:-https}"
host="${GATEWAY_PLAY_HOST:?GATEWAY_PLAY_HOST is required}"
image="${GATEWAY_PLAYER_IMAGE:-ghcr.io/flashdim/tgstation-gateway-player:latest}"
image_policy="${GATEWAY_IMAGE_POLICY:-pull}"
server="${BYOND_SERVER:?BYOND_SERVER is required}"
wayland="${SELKIES_WAYLAND:-true}"
gpu="${GATEWAY_MANAGER_GPU:-false}"
render_gid="${DRI_RENDER_GID:-}"
auth="${GATEWAY_CLIENT_AUTH:-false}"
master_secret="${GATEWAY_SELKIES_MASTER_SECRET:-}"
pause_idle="${GATEWAY_PAUSE_IDLE_SECONDS:-0}"
stop_paused="${GATEWAY_STOP_PAUSED_SECONDS:-0}"
max_active="${GATEWAY_MAX_ACTIVE_SLOTS:-$count}"
wake_timeout="${GATEWAY_WAKE_TIMEOUT_SECONDS:-120}"
control="${GATEWAY_CONTROL_DIR:-/run/gateway-control}"
private="${GATEWAY_MANAGER_STATE_DIR:-/run/gateway-lock/on-demand}"

if ! printf '%s' "$deployment" | grep -Eq '^[a-z0-9][a-z0-9_-]{0,47}$'; then
    echo "GATEWAY_DEPLOYMENT_ID must be 1-48 lowercase letters, digits, _ or -" >&2
    exit 1
fi
if ! printf '%s' "$count" | grep -Eq '^[1-9][0-9]?$'; then
    echo "GATEWAY_SLOT_COUNT must be between 1 and 99" >&2
    exit 1
fi
if [ "${#host}" -gt 253 ] || ! printf '%s' "$host" | grep -Eq '^([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)*[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?$'; then
    echo "GATEWAY_PLAY_HOST must be a DNS name without a port" >&2
    exit 1
fi
if ! printf '%s' "$entrypoint" | grep -Eq '^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$'; then
    echo "GATEWAY_TRAEFIK_ENTRYPOINT must name one Traefik entrypoint" >&2
    exit 1
fi
if ! printf '%s' "$network" | grep -Eq '^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$'; then
    echo "GATEWAY_TRAEFIK_NETWORK must name one Docker network" >&2
    exit 1
fi
if ! printf '%s' "$player_network" | grep -Eq '^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$'; then
    echo "GATEWAY_PLAYER_NETWORK must name one Docker network" >&2
    exit 1
fi
if ! printf '%s' "$server" | grep -Eq '^([a-zA-Z0-9._-]+|\[[0-9a-fA-F:.]+\]):[0-9]{1,5}$'; then
    echo "BYOND_SERVER must specify the operator's host and port" >&2
    exit 1
fi
port="${server##*:}"
if [ "$port" -lt 1 ] || [ "$port" -gt 65535 ]; then
    echo "BYOND_SERVER port must be between 1 and 65535" >&2
    exit 1
fi
case "$wayland" in
    true | false) ;;
    *)
        echo "SELKIES_WAYLAND must be true or false" >&2
        exit 1
        ;;
esac
case "$image_policy" in
    pull | local) ;;
    *)
        echo "GATEWAY_IMAGE_POLICY must be pull or local" >&2
        exit 1
        ;;
esac
case "$auth" in
    true)
        if [ "${#master_secret}" -lt 32 ]; then
            echo "GATEWAY_SELKIES_MASTER_SECRET must contain at least 32 bytes" >&2
            exit 1
        fi
        ;;
    false) ;;
    *)
        echo "GATEWAY_CLIENT_AUTH must be true or false" >&2
        exit 1
        ;;
esac
check_uint() {
    if ! printf '%s' "$2" | grep -Eq '^[0-9]{1,7}$'; then
        echo "$1 must be a non-negative integer" >&2
        exit 1
    fi
}
check_uint GATEWAY_PAUSE_IDLE_SECONDS "$pause_idle"
check_uint GATEWAY_STOP_PAUSED_SECONDS "$stop_paused"
check_uint GATEWAY_MAX_ACTIVE_SLOTS "$max_active"
check_uint GATEWAY_WAKE_TIMEOUT_SECONDS "$wake_timeout"
on_demand=false
if [ "$pause_idle" -ne 0 ]; then
    on_demand=true
    if [ "$pause_idle" -lt 60 ]; then
        echo "GATEWAY_PAUSE_IDLE_SECONDS must be 0 (disabled) or at least 60" >&2
        exit 1
    fi
    if [ "$auth" != true ]; then
        echo "GATEWAY_PAUSE_IDLE_SECONDS requires GATEWAY_CLIENT_AUTH=true so resume requests are authenticated" >&2
        exit 1
    fi
fi
if [ "$stop_paused" -ne 0 ] && { [ "$on_demand" != true ] || [ "$stop_paused" -lt 60 ]; }; then
    echo "GATEWAY_STOP_PAUSED_SECONDS must be 0 or at least 60, and requires GATEWAY_PAUSE_IDLE_SECONDS" >&2
    exit 1
fi
if [ "$max_active" -lt 1 ] || [ "$max_active" -gt "$count" ]; then
    echo "GATEWAY_MAX_ACTIVE_SLOTS must be between 1 and GATEWAY_SLOT_COUNT" >&2
    exit 1
fi
if [ "$wake_timeout" -lt 10 ] || [ "$wake_timeout" -gt 3600 ]; then
    echo "GATEWAY_WAKE_TIMEOUT_SECONDS must be between 10 and 3600" >&2
    exit 1
fi
case "$gpu" in
    true)
        if [ -z "$render_gid" ]; then
            set -- /dev/dri/renderD*
            if [ "$#" -ne 1 ] || [ ! -c "$1" ]; then
                echo "Cannot auto-detect DRI_RENDER_GID: mount /dev/dri read-only into the manager with exactly one render node, or set DRI_RENDER_GID explicitly" >&2
                exit 1
            fi
            render_gid="$(stat -Lc '%g' "$1")"
            echo "Detected DRI_RENDER_GID=$render_gid from $1"
        fi
        if ! printf '%s' "$render_gid" | grep -Eq '^[0-9]{1,10}$' || [ "$render_gid" -gt 4294967294 ]; then
            echo "DRI_RENDER_GID must be a numeric host render-node group ID when GATEWAY_MANAGER_GPU=true" >&2
            exit 1
        fi
        ;;
    false) render_gid="" ;;
    *)
        echo "GATEWAY_MANAGER_GPU must be true or false" >&2
        exit 1
        ;;
esac

exec 9>/run/gateway-lock/manager.lock
if ! flock -n 9; then
    echo "Another manager already owns deployment $deployment" >&2
    exit 1
fi
docker info >/dev/null
docker network inspect "$network" >/dev/null
if [ "$auth" = true ]; then
    docker network inspect "$player_network" >/dev/null
fi
if [ "$image_policy" = pull ]; then
    docker pull "$image"
fi

if ! image_id="$(docker image inspect --format '{{.Id}}' "$image")"; then
    echo "Player image is unavailable locally: $image" >&2
    exit 1
fi
profile_hash="$(sha256sum /opt/gateway/seccomp.json | cut -d ' ' -f 1)"
selkies_env() {
    env -0 | grep -zE '^SELKIES_[A-Za-z0-9_]+=' | grep -zv '^SELKIES_SUBFOLDER=' | LC_ALL=C sort -z
}
selkies_hash="$(selkies_env | sha256sum | cut -d ' ' -f 1)"
selkies_names="$(selkies_env | xargs -0 -r sh -c '
    for entry do
        printf "%s\n" "${entry%%=*}"
    done
' sh)"
derive_master_token() {
    printf '%s' "$master_secret" |
        GATEWAY_DEPLOYMENT_ID="$deployment" GATEWAY_SLOT="$1" python3 -c '
import base64, hashlib, hmac, os, sys
secret = sys.stdin.buffer.read()
message = b"tgstation-gateway/selkies-master/v1\0" + os.environ["GATEWAY_DEPLOYMENT_ID"].encode() + b"\0" + os.environ["GATEWAY_SLOT"].encode()
print(base64.urlsafe_b64encode(hmac.new(secret, message, hashlib.sha256).digest()).rstrip(b"=").decode())
'
}
master_hash=""
if [ "$auth" = true ]; then
    master_hash="$(
        for number in $(seq 1 "$count"); do
            slot_number="$(printf '%02d' "$number")"
            derive_master_token "LGplayer$slot_number"
        done | sha256sum | cut -d ' ' -f 1
    )"
fi
settings="$(
    printf '%s\n' v9 "$image_id" "$server" "$network" "$player_network" "$wayland" "$profile_hash" "$host" "$entrypoint" "$gpu" "$render_gid" "$selkies_hash" "$auth" "$master_hash" |
        sha256sum | cut -d ' ' -f 1
)"

owner_label="io.tgstation-gateway.deployment"
role_label="io.tgstation-gateway.role"
slot_label="io.tgstation-gateway.slot"

volume_exists() {
    volumes="$(docker volume ls --filter "name=^$1\$" --format '{{.Name}}')" || exit $?
    [ "$volumes" = "$1" ]
}

check_volume() {
    volume="$1"
    owner="$(docker volume inspect --format '{{index .Labels "io.tgstation-gateway.deployment"}}' "$volume")"
    volume_slot="$(docker volume inspect --format '{{index .Labels "io.tgstation-gateway.slot"}}' "$volume")"
    volume_role="$(docker volume inspect --format '{{index .Labels "io.tgstation-gateway.role"}}' "$volume")"
    if [ "$owner" != "$deployment" ] || [ "$volume_slot" != "$slot" ] || [ "$volume_role" != "$2" ]; then
        echo "Refusing to use unowned volume $volume" >&2
        exit 1
    fi
}

validate_volume() {
    if volume_exists "$1"; then
        check_volume "$1" "$2"
    fi
}

ensure_volume() {
    if ! volume_exists "$1"; then
        docker volume create --label "$owner_label=$deployment" --label "$slot_label=$slot" \
            --label "$role_label=$2" "$1" >/dev/null
    fi
    check_volume "$1" "$2"
}

validate_container() {
    project="$(docker inspect --format '{{index .Config.Labels "io.tgstation-gateway.project"}}' "$id")"
    owner="$(docker inspect --format '{{index .Config.Labels "io.tgstation-gateway.deployment"}}' "$id")"
    role="$(docker inspect --format '{{index .Config.Labels "io.tgstation-gateway.role"}}' "$id")"
    owned_slot="$(docker inspect --format '{{index .Config.Labels "io.tgstation-gateway.slot"}}' "$id")"
    if [ "$project" != tgstation-gateway ] || [ "$owner" != "$deployment" ] || [ "$role" != player ] || [ "$owned_slot" != "$slot" ]; then
        echo "Refusing to modify unowned container $name" >&2
        exit 1
    fi
}

reconcile() {
    only_slot="${1:-}"
    docker info >/dev/null
    existing="$(docker container ls -a --filter "label=io.tgstation-gateway.project=tgstation-gateway" \
        --filter "label=$owner_label=$deployment" \
        --filter "label=$role_label=player" --format '{{.Names}}')"
    for name in $existing; do
        case "$name" in
            "$deployment"-player[0-9][0-9])
                number="${name#"$deployment"-player}"
                case "$number" in
                    0[1-9] | [1-9][0-9]) ;;
                    *) continue ;;
                esac
                slot="$(docker inspect --format '{{index .Config.Labels "io.tgstation-gateway.slot"}}' "$name")"
                if [ "$slot" != "$number" ]; then
                    echo "Refusing to modify $name with mismatched ownership labels" >&2
                    exit 1
                fi
                ;;
        esac
    done
    number=1
    while [ "$number" -le "$count" ]; do
        slot="$(printf '%02d' "$number")"
        name="$deployment-player$slot"
        if [ -n "$only_slot" ] && [ "$slot" != "$only_slot" ]; then
            number=$((number + 1))
            continue
        fi
        id="$(docker container ls -a --no-trunc --filter "name=^/$name\$" --format '{{.ID}}')"
        if [ -n "$id" ]; then
            validate_container
        fi
        validate_volume "$deployment-player$slot-wine" wine
        validate_volume "$deployment-player$slot-byond" byond
        validate_volume "$deployment-player$slot-data" data
        number=$((number + 1))
    done
    for name in $existing; do
        case "$name" in
            "$deployment"-player[0-9][0-9])
                number="${name#"$deployment"-player}"
                case "$number" in
                    0[1-9] | [1-9][0-9]) ;;
                    *) continue ;;
                esac
                numeric="${number#0}"
                if [ -z "$only_slot" ] && [ "$numeric" -gt "$count" ]; then
                    echo "Removing extra player $name; retaining its volumes"
                    docker rm -f "$name" >/dev/null
                fi
                ;;
        esac
    done
    number=1
    while [ "$number" -le "$count" ]; do
        slot="$(printf '%02d' "$number")"
        name="$deployment-player$slot"
        if [ -n "$only_slot" ] && [ "$slot" != "$only_slot" ]; then
            number=$((number + 1))
            continue
        fi
        id="$(docker container ls -a --no-trunc --filter "name=^/$name\$" --format '{{.ID}}')"
        removed=false
        if [ -n "$id" ]; then
            validate_container
            old_settings="$(docker inspect --format '{{index .Config.Labels "io.tgstation-gateway.settings"}}' "$id")"
            old_generation="$(docker inspect --format '{{index .Config.Labels "io.tgstation-gateway.startup-generation"}}' "$id")"
            if [ "$reset_players" = true ] && [ "$old_generation" != "$generation" ]; then
                echo "Recreating player $name with retained data after manager startup"
                docker rm -f "$id" >/dev/null
                id=""
                removed=true
            elif [ "$old_settings" != "$settings" ]; then
                echo "Recreating player $name with updated settings"
                docker rm -f "$id" >/dev/null
                id=""
                removed=true
            else
                running="$(docker inspect --format '{{.State.Running}}' "$id")"
                if [ "$running" != true ] && { [ "$on_demand" != true ] || [ ! -e "$private/parked/$slot" ]; }; then
                    docker start "$id" >/dev/null
                elif [ "$running" != true ] && [ "$on_demand" = true ] &&
                    [ -f "$private/result/$slot" ] && [ ! -e "$control/wake/LGplayer$slot" ] &&
                    lease_fresh "$slot"; then
                    read -r result result_nonce <"$private/result/$slot" || true
                    if { [ "$result" = failed ] || [ "$result" = limit ]; } &&
                        [ "$result_nonce" = 00000000000000000000000000000000 ]; then
                        (refresh_listing && start_wake "$slot" "$result_nonce")
                    fi
                fi
            fi
        fi
        if [ -z "$id" ]; then
            if [ "$on_demand" = true ] && [ "$reset_players" != true ] && [ -z "$only_slot" ] && [ "$removed" != true ]; then
                if lease_fresh "$slot" && [ ! -e "$control/wake/LGplayer$slot" ] && [ ! -e "$private/waking/$slot" ]; then
                    (refresh_listing && start_wake "$slot" 00000000000000000000000000000000)
                fi
                number=$((number + 1))
                continue
            fi
            if [ ! -e "$private/waking/$slot" ]; then
                clear_slot_state "$slot"
            fi
            wine="$deployment-player$slot-wine"
            byond="$deployment-player$slot-byond"
            data="$deployment-player$slot-data"
            ensure_volume "$byond" byond
            ensure_volume "$data" data
            set --
            if volume_exists "$wine"; then
                check_volume "$wine" wine
                set -- --mount "type=volume,source=$wine,target=/legacy,readonly,volume-nocopy"
            fi
            docker run --rm --name "$name-migration" --network none --user 0:0 --entrypoint /bin/sh \
                --mount "type=volume,source=$byond,target=/target,volume-nocopy" \
                "$@" "$image_id" -ec '
                    if [ ! -f /target/.gateway-migration-complete ]; then
                        source=/legacy/drive_c/users/steamuser/Documents/BYOND
                        if [ -L "$source" ] || [ -L /legacy/drive_c/users/steamuser/Documents ]; then
                            echo "Cannot migrate a symlinked BYOND documents directory" >&2
                            exit 1
                        fi
                        mkdir -p /target/documents
                        if [ -d "$source" ]; then
                            cp -a "$source/." /target/documents/
                        fi
                        chown 1000:1000 /target/documents
                        touch /target/.gateway-migration-complete
                    fi
                ' >/dev/null
            echo "Starting player $name"
            slot_master_token=""
            if [ "$auth" = true ]; then
                slot_master_token="$(derive_master_token "LGplayer$slot")"
            fi
            set --
            if [ "$gpu" = true ]; then
                set -- --device /dev/dri:/dev/dri --group-add "$render_gid"
            fi
            for variable in $selkies_names; do
                set -- "$@" -e "$variable"
            done
            if [ "$auth" = true ]; then
                set -- "$@" -e "SELKIES_MASTER_TOKEN=$slot_master_token" \
                    -e "SELKIES_ALLOWED_ORIGINS=https://$host"
            else
                set -- "$@" \
                    --label traefik.enable=true \
                    --label "traefik.docker.network=$network" \
                    --label "traefik.http.routers.$name.rule=Host(\`$host\`) && PathPrefix(\`/LGplayer$slot/\`)" \
                    --label "traefik.http.routers.$name.entrypoints=$entrypoint" \
                    --label "traefik.http.routers.$name.priority=100" \
                    --label "traefik.http.routers.$name.tls=true" \
                    --label "traefik.http.routers.$name.service=$name" \
                    --label "traefik.http.routers.$name.middlewares=$name-sanitize" \
                    --label "traefik.http.services.$name.loadbalancer.server.port=8080" \
                    --label "traefik.http.middlewares.$name-sanitize.headers.customrequestheaders.Cookie=" \
                    --label "traefik.http.middlewares.$name-sanitize.headers.customrequestheaders.Authorization=" \
                    --label "traefik.http.middlewares.$name-sanitize.headers.customrequestheaders.X-Gateway-Client-ID=" \
                    --label "traefik.http.middlewares.$name-sanitize.headers.customrequestheaders.X-Gateway-Session-ID=" \
                    --label "traefik.http.middlewares.$name-sanitize.headers.customrequestheaders.X-Gateway-Role=" \
                    --label "traefik.http.middlewares.$name-sanitize.headers.customrequestheaders.Cf-Access-Jwt-Assertion=" \
                    --label "traefik.http.middlewares.$name-sanitize.headers.customrequestheaders.Cf-Access-Authenticated-User-Email=" \
                    --label "traefik.http.middlewares.$name-sanitize.headers.customrequestheaders.Cf-Access-Client-Id=" \
                    --label "traefik.http.middlewares.$name-sanitize.headers.customrequestheaders.Cf-Access-Client-Secret="
            fi
            set -- "$@" \
                --label "io.tgstation-gateway.project=tgstation-gateway" \
                --label "$owner_label=$deployment" --label "$role_label=player" \
                --label "$slot_label=$slot" \
                --label "io.tgstation-gateway.account=LGplayer$slot" \
                --label "io.tgstation-gateway.settings=$settings" \
                --label "io.tgstation-gateway.startup-generation=$generation"
            docker run -d --name "$name" --platform linux/amd64 --init \
                --restart unless-stopped --network "$player_network" \
                --memory 8g --cpus 2 --pids-limit 2048 --shm-size 6g \
                --security-opt seccomp=/opt/gateway/seccomp.json \
                --health-cmd "curl -fsS --max-time 2 -o /dev/null http://localhost:8080/LGplayer$slot/api/health" \
                --health-interval 5s --health-timeout 5s --health-start-period 60s --health-retries 3 \
                "$@" \
                -e "BYOND_SERVER=$server" -e "BYOND_ACCOUNT=LGplayer$slot" \
                -e "SELKIES_MODE=websockets" -e "SELKIES_WAYLAND=$wayland" \
                -e SELKIES_ENABLE_COLLAB=false \
                -e SELKIES_GAMEPAD_ENABLED=false -e SELKIES_MICROPHONE_ENABLED=false \
                -e SELKIES_WEBCAM_ENABLED=false -e SELKIES_FILE_TRANSFERS=none \
                -e SELKIES_PRINTING_ENABLED=false \
                -e "SELKIES_SUBFOLDER=/LGplayer$slot/" \
                --mount "type=volume,source=$byond,target=/home/ubuntu/.wine/drive_c/users/steamuser/Documents/BYOND,volume-subpath=documents" \
                -v "$data:/home/ubuntu/.local/share" \
                "$image_id" >/dev/null
        fi
        number=$((number + 1))
    done
}

now() {
    date +%s
}

clear_slot_state() {
    [ "$on_demand" = true ] || return 0
    rm -f "$private/idle/$1" "$private/paused/$1" "$private/parked/$1" \
        "$private/result/$1" "$private/waking/$1"
}

write_state() {
    printf '%s %s\n' "$2" "${3:-}" >"$control/state/LGplayer$1.tmp" &&
        mv -f "$control/state/LGplayer$1.tmp" "$control/state/LGplayer$1"
}

refresh_listing() {
    listing="$(docker container ls -a --filter "label=io.tgstation-gateway.project=tgstation-gateway" \
        --filter "label=$owner_label=$deployment" --filter "label=$role_label=player" \
        --format '{{.Names}} {{.State}}')"
}

slot_state() {
    printf '%s\n' "$listing" | awk -v name="$deployment-player$1" '
        $1 == name { found = 1; state = $2 }
        END { print (!found ? "absent" : (state == "running" || state == "paused") ? state : "stopped") }'
}

active_count() {
    active=0
    number=1
    while [ "$number" -le "$count" ]; do
        if [ "$(slot_state "$(printf '%02d' "$number")")" = running ]; then
            active=$((active + 1))
        fi
        number=$((number + 1))
    done
}

# Sets name and id for an existing container whose labels match this project.
find_owned() {
    slot="$1"
    name="$deployment-player$slot"
    id="$(docker container ls -a --no-trunc --filter "name=^/$name\$" --format '{{.ID}}')" || return 1
    [ -n "$id" ] || return 1
    (validate_container) || return 1
}

# The gateway touches the lease while it holds a grant for the slot or is
# about to hand one out.
lease_fresh() {
    modified="$(stat -c %Y "$control/lease/LGplayer$1" 2>/dev/null)" || return 1
    [ "$(($(now) - modified))" -le 15 ]
}

# Prints occupied, empty or unknown; unknown is treated as occupied.
slot_occupancy() {
    if ! body="$(docker exec "$id" sh -c '
        set --
        [ -z "$SELKIES_MASTER_TOKEN" ] || set -- -H "Authorization: Bearer $SELKIES_MASTER_TOKEN"
        exec curl -fsS --max-time 3 "$@" "http://localhost:8080/LGplayer$0/api/sessions"
    ' "$slot" 2>/dev/null)"; then
        echo unknown
        return 0
    fi
    printf '%s' "$body" | python3 -c '
import json, sys
try:
    data = sys.stdin.read(65537)
    sessions = json.loads(data)["sessions"] if len(data) <= 65536 else None
    valid = isinstance(sessions, list) and all(isinstance(item, dict) for item in sessions)
except Exception:
    valid = False
print("unknown" if not valid else "occupied" if sessions else "empty")
' || echo unknown
}

slot_ready() {
    docker exec "$id" curl -fsS --max-time 2 -o /dev/null "http://localhost:8080/LGplayer$slot/api/health" >/dev/null 2>&1
}

finish_wake() {
    printf '%s %s\n' "$2" "$3" >"$private/result/$1"
    rm -f "$private/waking/$1"
}

fail_wake() {
    echo "Resume of $name failed: $3" >&2
    if find_owned "$1"; then
        docker unpause "$id" >/dev/null 2>&1 || true
        docker stop -t 10 "$id" >/dev/null 2>&1 || docker kill "$id" >/dev/null 2>&1 || true
    fi
    touch "$private/parked/$1"
    rm -f "$private/paused/$1"
    finish_wake "$1" failed "$2"
}

start_wake() {
    slot="$1"
    nonce="$2"
    name="$deployment-player$slot"
    if [ -e "$private/waking/$slot" ]; then
        read -r pending_nonce deadline fallback mode <"$private/waking/$slot" || return 0
        if [ "$pending_nonce" = 00000000000000000000000000000000 ]; then
            printf '%s %s\n' starting "$nonce" >"$private/result/$slot"
            printf '%s %s %s %s\n' "$nonce" "$deadline" "$fallback" "$mode" >"$private/waking/$slot"
        fi
        return 0
    fi
    state="$(slot_state "$slot")"
    if [ "$state" = running ]; then
        write_state "$slot" running "$nonce"
        return 0
    fi
    active_count
    if [ "$active" -ge "$max_active" ]; then
        echo "Not resuming $name: $active of $max_active active slots are in use" >&2
        printf '%s %s\n' limit "$nonce" >"$private/result/$slot"
        return 0
    fi
    printf '%s %s\n' starting "$nonce" >"$private/result/$slot"
    mode=unpause
    started="$(now)"
    printf '%s %s %s %s\n' "$nonce" "$((started + wake_timeout))" "$((started + wake_timeout / 2))" "$mode" >"$private/waking/$slot"
    if [ "$state" = absent ]; then
        if (reconcile "$slot"); then
            slot="$1"
            name="$deployment-player$slot"
            mode=start
            refresh_listing || true
        else
            slot="$1"
            fail_wake "$slot" "$nonce" "recreating the container failed"
            return 0
        fi
    elif ! find_owned "$slot"; then
        fail_wake "$slot" "$nonce" "container is not owned by this deployment"
        return 0
    elif [ "$state" = stopped ]; then
        mode=start
        rm -f "$private/parked/$slot"
        docker start "$id" >/dev/null || {
            fail_wake "$slot" "$nonce" "docker start failed"
            return 0
        }
    else
        docker unpause "$id" >/dev/null || {
            fail_wake "$slot" "$nonce" "docker unpause failed"
            return 0
        }
    fi
    rm -f "$private/paused/$slot" "$private/idle/$slot" "$private/parked/$slot"
    echo "Resuming $name ($mode)"
    printf '%s %s %s %s\n' "$nonce" "$((started + wake_timeout))" "$((started + wake_timeout / 2))" "$mode" >"$private/waking/$slot"
}

handle_wakes() {
    for file in "$control"/wake/LGplayer[0-9][0-9]; do
        if [ ! -e "$file" ] && [ ! -L "$file" ]; then
            continue
        fi
        nonce=""
        if [ -f "$file" ] && [ ! -L "$file" ]; then
            nonce="$(head -c 33 "$file" 2>/dev/null)" || nonce=""
        fi
        rm -f "$file"
        number="${file##*LGplayer}"
        case "$number" in
            0[1-9] | [1-9][0-9]) ;;
            *) continue ;;
        esac
        if [ "${number#0}" -gt "$count" ] || ! printf '%s' "$nonce" | grep -Eq '^[0-9a-f]{32}$'; then
            continue
        fi
        refresh_listing || return 1
        start_wake "$number" "$nonce"
    done
}

check_waking() {
    for marker in "$private"/waking/*; do
        [ -f "$marker" ] || continue
        slot="${marker##*/}"
        name="$deployment-player$slot"
        read -r nonce deadline fallback mode <"$marker" || continue
        if ! find_owned "$slot"; then
            fail_wake "$slot" "$nonce" "container disappeared or is not owned by this deployment"
        elif slot_ready; then
            rm -f "$private/waking/$slot" "$private/result/$slot"
            write_state "$slot" running "$nonce"
            echo "Resumed $name"
        elif [ "$(now)" -ge "$deadline" ]; then
            fail_wake "$slot" "$nonce" "not healthy before the timeout"
        elif [ "$mode" = unpause ] && [ "$(now)" -ge "$fallback" ]; then
            echo "Unpaused $name is not healthy; falling back to stop/start" >&2
            docker unpause "$id" >/dev/null 2>&1 || true
            if docker stop -t 10 "$id" >/dev/null && docker start "$id" >/dev/null; then
                printf '%s %s %s %s\n' "$nonce" "$deadline" "$deadline" start >"$marker"
            else
                fail_wake "$slot" "$nonce" "stop/start fallback failed"
            fi
        fi
    done
}

pause_slot() {
    slot="$1"
    case "$(slot_state "$slot")" in
        running)
            if lease_fresh "$slot" || [ -e "$private/waking/$slot" ] || [ -e "$control/wake/LGplayer$slot" ]; then
                rm -f "$private/idle/$slot"
                return 0
            fi
            find_owned "$slot" || return 0
            if [ "$(cat "$private/occupancy/$slot" 2>/dev/null || echo unknown)" != empty ]; then
                rm -f "$private/idle/$slot"
                return 0
            fi
            if [ ! -f "$private/idle/$slot" ]; then
                now >"$private/idle/$slot"
                return 0
            fi
            since="$(cat "$private/idle/$slot")"
            if [ "$(($(now) - since))" -lt "$pause_idle" ]; then
                return 0
            fi
            [ "$pause_candidate" = false ] || return 0
            pause_candidate=true
            # Publish the intent, then look again: the gateway touches its
            # lease before reading the state, so one side always sees the other.
            write_state "$slot" pausing
            if lease_fresh "$slot" || [ -e "$control/wake/LGplayer$slot" ] ||
                [ "$(slot_occupancy)" != empty ]; then
                rm -f "$private/idle/$slot"
                return 0
            fi
            if docker pause "$id" >/dev/null; then
                echo "Paused idle $name"
                now >"$private/paused/$slot"
                rm -f "$private/idle/$slot"
            fi
            ;;
        paused)
            [ "$stop_paused" -ne 0 ] || return 0
            if [ ! -f "$private/paused/$slot" ]; then
                now >"$private/paused/$slot"
                return 0
            fi
            since="$(cat "$private/paused/$slot")"
            if [ "$(($(now) - since))" -lt "$stop_paused" ] || [ -e "$control/wake/LGplayer$slot" ]; then
                return 0
            fi
            find_owned "$slot" || return 0
            docker unpause "$id" >/dev/null 2>&1 || true
            if docker stop -t 30 "$id" >/dev/null; then
                echo "Stopped $name after being paused too long"
                touch "$private/parked/$slot"
                rm -f "$private/paused/$slot"
            fi
            ;;
        *)
            rm -f "$private/idle/$slot" "$private/paused/$slot"
            ;;
    esac
}

publish_states() {
    number=1
    while [ "$number" -le "$count" ]; do
        slot="$(printf '%02d' "$number")"
        if [ -f "$private/result/$slot" ]; then
            read -r result nonce <"$private/result/$slot" || true
            write_state "$slot" "$result" "$nonce"
        else
            write_state "$slot" "$(slot_state "$slot")"
        fi
        number=$((number + 1))
    done
}

lifecycle_pass() {
    pass_started="$(now)"
    handle_wakes || return 1
    check_waking
    refresh_listing || return 1
    publish_states
    if [ "$((pass_started - last_pause_pass))" -ge 5 ]; then
        last_pause_pass="$pass_started"
        number=1
        while [ "$number" -le "$count" ]; do
            slot="$(printf '%02d' "$number")"
            rm -f "$private/occupancy/$slot"
            if [ "$(slot_state "$slot")" = running ]; then
                (
                    if find_owned "$slot"; then
                        slot_occupancy >"$private/occupancy/$slot"
                    fi
                ) &
            fi
            number=$((number + 1))
        done
        wait
        pause_candidate=false
        number=1
        pause_index="$next_pause_slot"
        while [ "$number" -le "$count" ]; do
            pause_slot "$(printf '%02d' "$pause_index")"
            pause_index=$((pause_index % count + 1))
            number=$((number + 1))
        done
        next_pause_slot=$((next_pause_slot % count + 1))
        refresh_listing || return 1
    fi
    publish_states
}

generation_file=/run/gateway-lock/startup-generation
if [ ! -f "$generation_file" ]; then
    cat /proc/sys/kernel/random/uuid >"$generation_file.tmp"
    mv -f "$generation_file.tmp" "$generation_file"
fi
generation="$(cat "$generation_file")"
reset_players=true
last_pause_pass=0
next_pause_slot=1
if [ "$on_demand" = true ]; then
    rm -rf "$private"
    mkdir -p "$private/idle" "$private/paused" "$private/parked" "$private/result" "$private/waking" "$private/occupancy" \
        "$control/wake" "$control/state" "$control/lease"
    chmod 0777 "$control/wake" "$control/lease"
    chmod 0755 "$control/state"
    rm -f "$control"/wake/* "$control"/state/*
fi
while :; do
    reconcile
    if [ "$reset_players" = true ]; then
        rm -f "$generation_file"
    fi
    reset_players=false
    if [ "$on_demand" = true ]; then
        waited=0
        while [ "$waited" -lt 10 ]; do
            lifecycle_pass || echo "Lifecycle pass failed; retrying" >&2
            sleep 1
            waited=$((waited + 1))
        done
    else
        sleep 10
    fi
done
