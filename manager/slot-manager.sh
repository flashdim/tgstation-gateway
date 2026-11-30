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
                if [ "$numeric" -gt "$count" ]; then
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
        id="$(docker container ls -a --no-trunc --filter "name=^/$name\$" --format '{{.ID}}')"
        if [ -n "$id" ]; then
            validate_container
            old_settings="$(docker inspect --format '{{index .Config.Labels "io.tgstation-gateway.settings"}}' "$id")"
            old_generation="$(docker inspect --format '{{index .Config.Labels "io.tgstation-gateway.startup-generation"}}' "$id")"
            if [ "$reset_players" = true ] && [ "$old_generation" != "$generation" ]; then
                echo "Recreating player $name with retained data after manager startup"
                docker rm -f "$id" >/dev/null
                id=""
            elif [ "$old_settings" != "$settings" ]; then
                echo "Recreating player $name with updated settings"
                docker rm -f "$id" >/dev/null
                id=""
            else
                running="$(docker inspect --format '{{.State.Running}}' "$id")"
                if [ "$running" != true ]; then
                    docker start "$id" >/dev/null
                fi
            fi
        fi
        if [ -z "$id" ]; then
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

generation_file=/run/gateway-lock/startup-generation
if [ ! -f "$generation_file" ]; then
    cat /proc/sys/kernel/random/uuid >"$generation_file.tmp"
    mv -f "$generation_file.tmp" "$generation_file"
fi
generation="$(cat "$generation_file")"
reset_players=true
while :; do
    reconcile
    if [ "$reset_players" = true ]; then
        rm -f "$generation_file"
    fi
    reset_players=false
    sleep 10
done
