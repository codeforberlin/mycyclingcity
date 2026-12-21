-- Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
-- SPDX-License-Identifier: AGPL-3.0-or-later
--
-- MCC Luanti bridge: HTTP auth/session/inventory/shop + optional WS commands.

local http = core.request_http_api and core.request_http_api()
local modname = core.get_current_modname()
local modpath = core.get_modpath(modname)
local S = core.get_translator(modname)
local storage = core.get_mod_storage()
local mcc_auth = dofile(modpath .. "/auth_handler.lua")

local function settings_get(key, default)
    local v = core.settings:get("mcc_bridge." .. key)
    if v == nil or v == "" then
        return default
    end
    return v
end

local CFG = {
    base_url = settings_get("base_url", "http://127.0.0.1:8000"),
    server_id = settings_get("server_id", "luanti-1"),
    shared_secret = settings_get("shared_secret", "SECRET"),
    heartbeat_seconds = tonumber(settings_get("heartbeat_seconds", "5")) or 5,
    -- Periodic inventory push (0 = off). Catches programmatic add_item without player events.
    inventory_backup_sync_seconds = tonumber(settings_get("inventory_backup_sync_seconds", "60")) or 60,
}

local bridge_dbg = dofile(modpath .. "/debug.lua")
local motion_arena = dofile(modpath .. "/motion_arena.lua")
local ws_queue = dofile(modpath .. "/ws_queue.lua")
-- request_insecure_environment() is only valid at mod load, and only for trusted_mods.
local insecure_env = nil
if type(core.request_insecure_environment) == "function" then
    insecure_env = core.request_insecure_environment()
end
if insecure_env and insecure_env.io and type(insecure_env.io.open) == "function" then
    ws_queue.set_open(insecure_env.io.open)
else
    local queue_path = core.settings:get("mcc_bridge.ws_cmd_queue_path") or ""
    if queue_path ~= "" then
        core.log(
            "warning",
            "[mcc_bridge] ws_queue needs secure.trusted_mods = mcc_bridge "
                .. "(request_insecure_environment); JSONL motion stays off"
        )
    end
end
bridge_dbg.setup(
    bridge_dbg.parse_channels(settings_get("debug", "")),
    { debug_heartbeat = tostring(settings_get("debug_heartbeat", "false")):lower() == "true" }
)

local function http_path_logs_as_heartbeat(path)
    return path == "/api/luanti/heartbeat/"
end

local function http_debug_should_log(path)
    if not bridge_dbg.debug_enabled("http") then
        return false
    end
    if http_path_logs_as_heartbeat(path) and not bridge_dbg.http_heartbeat_enabled() then
        return false
    end
    return true
end

local function http_debug_request(path, body)
    if not http_debug_should_log(path) then
        return
    end
    local who = ""
    if type(body) == "table" then
        who = tostring(body.player or body.login_name or "")
    end
    bridge_dbg.logf("http", "req path=%s player=%s", path, who)
end

local function http_debug_response(path, code, data, ok_cb)
    if not http_debug_should_log(path) then
        return
    end
    local extra = ""
    if type(data) == "table" then
        if path:find("/session/join", 1, true) then
            extra = string.format(
                " join_ok=%s wait=%s mode=%s err=%s",
                tostring(data.ok),
                tostring(data.wait),
                tostring(data.mode or ""),
                tostring(data.error or "")
            )
        elseif data.error then
            extra = " err=" .. tostring(data.error)
        else
            extra = " ok=" .. tostring(data.ok)
        end
    end
    bridge_dbg.logf("http", "res path=%s code=%s cb_ok=%s%s", path, tostring(code), tostring(ok_cb), extra)
end

local function mcc_world_name()
    local override = settings_get("world_name", "")
    if override ~= "" then
        return override
    end
    local wp = core.get_worldpath and core.get_worldpath() or ""
    if type(wp) == "string" and wp ~= "" then
        local base = wp:match("([^/\\]+)[/\\]?$")
        if base and base ~= "" then
            return base
        end
    end
    return "mycyclingcity"
end

local function json_encode(tbl)
    return core.write_json(tbl)
end

local function json_decode(str)
    if not str or str == "" then
        return nil
    end
    return core.parse_json(str)
end

-- Simple HMAC-SHA256 via core if available is not portable; send timestamp + secret header
-- Matching Django: body without signature is signed. For Lua we use a lightweight
-- token: sha256(secret .. canonical_json) approximated with core.sha1 fallback note.
-- Production: prefer installing a HMAC helper; here we use shared secret header
-- plus body hash for Smoke tests. Django verifies HMAC of JSON payload.

local function api_post(path, body, callback)
    if not http then
        core.log("error", "[mcc_bridge] HTTP API not available (secure.http_mods?)")
        if callback then callback(false, nil) end
        return
    end
    body = body or {}
    body.server_id = CFG.server_id
    body.timestamp = os.time()
    -- Django accepts auth_token == shared_secret (HMAC optional for Lua).
    body.auth_token = CFG.shared_secret
    body.signature = ""
    http_debug_request(path, body)
    http.fetch({
        url = CFG.base_url .. path,
        method = "POST",
        timeout = 10,
        data = json_encode(body),
        extra_headers = {
            "Content-Type: application/json",
        },
    }, function(result)
        if not result or not result.succeeded then
            core.log("warning", "[mcc_bridge] HTTP failed " .. path)
            http_debug_response(path, 0, { ok = false, error = "http_unreachable" }, false)
            if callback then callback(false, { ok = false, error = "http_unreachable" }) end
            return
        end
        local code = tonumber(result.code) or 0
        local data = json_decode(result.data)
        if not data or type(data) ~= "table" then
            core.log(
                "warning",
                "[mcc_bridge] HTTP " .. tostring(code) .. " non-JSON " .. path
            )
            if callback then
                callback(false, {
                    ok = false,
                    error = code >= 500 and "server_error" or ("http_" .. tostring(code)),
                })
            end
            return
        end
        if code >= 400 and data.error == nil then
            data.ok = false
            data.error = "http_" .. tostring(code)
        end
        local ok_cb = code < 400
        http_debug_response(path, code, data, ok_cb)
        if callback then callback(ok_cb, data) end
    end)
end

-- Shared bridge API table (used by heartbeat command dispatch + shop GUI).
local mcc_bridge = rawget(_G, "mcc_bridge") or {}
rawset(_G, "mcc_bridge", mcc_bridge)
mcc_bridge.mcc_world_name = mcc_world_name
mcc_bridge.debug_log = function(channel, msg)
    bridge_dbg.log(channel, msg)
end
mcc_bridge.debug_logf = function(channel, fmt, ...)
    bridge_dbg.logf(channel, fmt, ...)
end

local mod_availability = dofile(modpath .. "/mod_availability.lua")
local registry_export = dofile(modpath .. "/registry_export.lua")
mcc_bridge.has_plan_mod = mod_availability.has_plan_mod
mcc_bridge.has_texture_painter_mod = mod_availability.has_texture_painter_mod
mcc_bridge.plan_api = mod_availability.plan_api

local function mcc_plan_api()
    return mod_availability.plan_api()
end

dofile(modpath .. "/purchase_meta.lua")
dofile(modpath .. "/world_tickets.lua")
dofile(modpath .. "/vehicle_tickets.lua")

dofile(modpath .. "/shop_gui.lua")
mcc_bridge.init_shop_gui(api_post)

local region_outline = dofile(modpath .. "/region_outline.lua")

mcc_bridge.apply_city_steps = function(steps)
    for _, step in ipairs(steps or {}) do
        local op = step.op
        if op == "set_time" and step.value ~= nil then
            -- Preset ticks: 0 = midnight, 6000 = noon (see city_preset_defaults).
            -- Luanti timeofday is 0..1 with 0.5 = noon; do NOT use ticks/24000
            -- (that mapped 6000 → 0.25 ≈ dawn and looked dark).
            local ticks = (tonumber(step.value) or 0) % 24000
            local tod = (ticks / 12000) % 1
            core.set_timeofday(tod)
            core.log(
                "action",
                "[mcc_bridge] time ticks=" .. tostring(ticks) .. " tod=" .. string.format("%.3f", tod)
            )
        elseif op == "set_time_speed" and step.value ~= nil then
            -- 0 = freeze day/night (always bright after set_time noon); ~72 = default.
            local speed = tonumber(step.value) or 72
            if speed < 0 then
                speed = 0
            end
            core.settings:set("time_speed", tostring(speed))
            core.log("action", "[mcc_bridge] time_speed=" .. tostring(speed))
        elseif op == "set_weather" then
            local w = tostring(step.value or step.weather or "clear")
            if w == "clear" then
                w = "none"
            end
            core.log("action", "[mcc_bridge] weather step skipped (" .. w .. ")")
        elseif op == "chat" and step.message then
            core.chat_send_all(tostring(step.message))
        end
    end
end

mcc_bridge.cart_command = function(cmd)
    motion_arena.handle_cart_command(cmd or {})
end

mcc_bridge.report_arena_lap = function(lane_id, device_id)
    api_post("/api/luanti/arena/lap/", {
        lane_id = tostring(lane_id or ""),
        device_id = tostring(device_id or ""),
    })
end

mcc_bridge.report_arena_measure = function(lane_id, device_id, blocks, path_m)
    api_post("/api/luanti/arena/measure/", {
        lane_id = tostring(lane_id or ""),
        device_id = tostring(device_id or ""),
        blocks = tonumber(blocks) or 0,
        path_m = tonumber(path_m) or 0,
    })
end

mcc_bridge.report_arena_paths = function(lanes)
    api_post("/api/luanti/arena/paths/", {
        lanes = lanes or {},
    })
end

mcc_bridge.report_motion_latency = function(cmd)
    api_post("/api/luanti/motion-latency/", {
        probe_id = tostring(cmd.probe_id or ""),
        device_id = tostring(cmd.device_id or ""),
        enqueue_ts_ms = tonumber(cmd.enqueue_ts_ms) or 0,
        bridge_ts_ms = tonumber(cmd.bridge_ts_ms) or 0,
        server_ts_ms = tonumber(cmd.server_ts_ms) or 0,
    })
end

-- Players waiting for Admin session freigabe (poll join until granted).
local waiting_poll = {} -- name -> true
-- True from join until first apply_join_result (HTTP auth/join in flight).
local pending_auth = {} -- name -> true
-- Monotonic join request id per player (ignore stale async HTTP responses).
local join_seq = {}
-- One session/join HTTP per player; parallel polls + SESSION_STARTED used to bump seq and drop grants.
local join_in_flight = {}
local join_resync_after = {} -- name -> opts (run one extra join after in-flight completes)
-- Avoid repeating the waiting-room chat on every poll.
local waiting_intro_sent = {}
-- Personal MCC-Box assignment HUD (not arena race HUD).
local mcc_box_hud_ids = {} -- player_name -> hud id
local clear_player_inventories -- forward decl (defined below)

local function clear_mcc_box_hud(name)
    if not name or name == "" then
        return
    end
    local hid = mcc_box_hud_ids[name]
    if hid then
        local player = core.get_player_by_name(name)
        if player then
            player:hud_remove(hid)
        end
    end
    mcc_box_hud_ids[name] = nil
    if motion_arena and motion_arena.clear_steering_hud then
        motion_arena.clear_steering_hud(name)
    end
end

local function update_mcc_box_hud(name, box_name)
    if not name or name == "" then
        return
    end
    local label = tostring(box_name or ""):gsub("^%s+", ""):gsub("%s+$", "")
    if label == "" then
        clear_mcc_box_hud(name)
        if motion_arena and motion_arena.clear_steering_hud then
            motion_arena.clear_steering_hud(name)
        end
        return
    end
    local player = core.get_player_by_name(name)
    if not player then
        return
    end
    local text = "MCC-Box: " .. label
    local hid = mcc_box_hud_ids[name]
    if not hid then
        hid = player:hud_add({
            hud_elem_type = "text",
            position = { x = 0.5, y = 0.84 },
            alignment = { x = 0, y = 0 },
            offset = { x = 0, y = 0 },
            text = text,
            number = 0xC8F0FF,
            size = { x = 1.1, y = 1.1 },
            style = 1,
            z_index = 205,
        })
        mcc_box_hud_ids[name] = hid
    else
        player:hud_change(hid, "text", text)
    end
    -- Always show angle HUD under the box line while a box is assigned.
    if motion_arena and motion_arena.ensure_steering_hud then
        motion_arena.ensure_steering_hud(name, 0)
    end
end

local function set_player_frozen(player, frozen)
    if not player then
        return
    end
    if frozen then
        -- Completely lock locomotion (walk/jump/fly). Privs alone cannot stop walking.
        player:set_physics_override({
            speed = 0,
            jump = 0,
            gravity = 1,
            sneak = false,
            sneak_glitch = false,
            new_move = true,
        })
    else
        player:set_physics_override({
            speed = 1,
            jump = 1,
            gravity = 1,
            sneak = true,
            sneak_glitch = false,
            new_move = true,
        })
    end
end

local function session_id_storage_key(name)
    return "mcc_session_id_" .. tostring(name or "")
end

local function clear_stored_session_id(name)
    if not name or name == "" then
        return
    end
    storage:set_string(session_id_storage_key(name), "")
end

local function should_freeze_movement(name)
    if not name or name == "" then
        return false
    end
    if storage:get_string("paused_" .. name) == "1" then
        return true
    end
    if waiting_poll[name] or pending_auth[name] then
        return true
    end
    return false
end

local function lock_waiting_player(player, name)
    if name then
        waiting_poll[name] = true
        pending_auth[name] = nil
    end
    if player then
        set_player_frozen(player, true)
    end
end

local function bump_join_seq(name)
    if not name or name == "" then
        return 0
    end
    local n = (join_seq[name] or 0) + 1
    join_seq[name] = n
    return n
end

--- Force the client out of fly / free_move when join grants fly/noclip.
--- Important: do NOT grant fly and revoke it in the same server step — the client
--- may only see the final privs and keep free_move on. Strip fly/noclip for at
--- least one network tick, then optionally restore the privilege (K to enable).
--- restore_fly / restore_noclip come from the join priv list (not mode names).
local function force_exit_fly_mode(player, restore_fly, restore_noclip)
    if not player then
        return
    end
    local name = player:get_player_name()
    restore_noclip = restore_noclip and true or false

    local function strip_fly_privs()
        local p = core.get_player_by_name(name)
        if not p then
            return
        end
        local privs = core.get_player_privs(name) or {}
        privs.fly = nil
        privs.noclip = nil
        core.set_player_privs(name, privs)
        -- Gravity on; free_move cannot stick without fly/noclip.
        p:set_physics_override({
            speed = 1,
            jump = 1,
            gravity = 1,
            sneak = true,
            sneak_glitch = false,
            new_move = true,
        })
    end

    strip_fly_privs()
    -- Repeat next ticks so the client must observe fly=false before any restore.
    core.after(0.1, strip_fly_privs)
    core.after(0.35, strip_fly_privs)

    if restore_fly then
        core.after(0.9, function()
            local p = core.get_player_by_name(name)
            if not p then
                return
            end
            if storage:get_string("paused_" .. name) == "1" then
                return
            end
            -- Re-read session intent (may have changed via SET_MODE / allow_fly toggle).
            local want_fly = storage:get_string("want_fly_" .. name) == "1"
            local want_noclip = storage:get_string("want_noclip_" .. name) == "1"
            if not want_fly then
                return
            end
            local pr = core.get_player_privs(name) or {}
            pr.fly = true
            if want_noclip then
                pr.noclip = true
            end
            core.set_player_privs(name, pr)
            -- Privilege alone must not re-enable free_move; player uses K.
            core.chat_send_player(
                name,
                "Flugmodus aus — mit K einschalten / Fly off — press K to enable"
            )
        end)
    end
end

local function is_player_paused(name)
    return storage:get_string("paused_" .. name) == "1"
end

-- Region catalog (used by command dispatch + is_protected). Declared early so
-- apply_bridge_commands closures can see these locals.
local protected_regions = {}
local has_protect_build_region = false

local function floor_block(n)
    n = tonumber(n) or 0
    if n >= 0 then
        return math.floor(n)
    end
    return math.ceil(n) - 1
end

local function apply_regions_catalog(payload_or_rows)
    local payload = payload_or_rows
    local rows = payload_or_rows
    if type(payload_or_rows) == "table" and payload_or_rows.regions then
        payload = payload_or_rows
        rows = payload_or_rows.regions
    end
    protected_regions = {}
    has_protect_build_region = false
    for _, r in ipairs(rows or {}) do
        if type(r) == "table" and r.min and r.max then
            local min = r.min
            local max = r.max
            local members = {}
            for _, m in ipairs(r.members or {}) do
                members[string.lower(tostring(m))] = true
            end
            local protect = r.protect_build ~= false
            if protect then
                has_protect_build_region = true
            end
            protected_regions[#protected_regions + 1] = {
                region_id = tostring(r.region_id or ""),
                display_name = tostring(r.display_name or r.region_id or ""),
                parent_id = r.parent_id and tostring(r.parent_id) or nil,
                protect_build = protect,
                members = members,
                min_x = math.min(tonumber(min[1]) or 0, tonumber(max[1]) or 0),
                min_y = math.min(tonumber(min[2]) or 0, tonumber(max[2]) or 0),
                min_z = math.min(tonumber(min[3]) or 0, tonumber(max[3]) or 0),
                max_x = math.max(tonumber(min[1]) or 0, tonumber(max[1]) or 0),
                max_y = math.max(tonumber(min[2]) or 0, tonumber(max[2]) or 0),
                max_z = math.max(tonumber(min[3]) or 0, tonumber(max[3]) or 0),
            }
        end
    end
    if region_outline and region_outline.apply_catalog then
        region_outline.apply_catalog(payload, rows)
    end
    core.log(
        "action",
        "[mcc_bridge] regions loaded count="
            .. tostring(#protected_regions)
            .. " protect_build="
            .. tostring(has_protect_build_region)
    )
end

local regions_fetch_seq = 0

local function refresh_regions_from_api()
    -- Ignore out-of-order HTTP replies so an older in-flight fetch cannot
    -- restore a stale outline after REGIONS_UPDATE already applied newer bounds.
    regions_fetch_seq = regions_fetch_seq + 1
    local seq = regions_fetch_seq
    api_post("/api/luanti/regions/", {}, function(ok, data)
        if seq ~= regions_fetch_seq then
            return
        end
        if ok and data then
            apply_regions_catalog(data)
        end
    end)
end

local function refresh_vehicle_ticket_costs_from_api()
    api_post("/api/luanti/vehicle-ticket-costs/", {}, function(ok, data)
        if ok and data and mcc_bridge.apply_vehicle_ticket_costs then
            mcc_bridge.apply_vehicle_ticket_costs(data)
        end
    end)
end

mcc_bridge.refresh_vehicle_ticket_costs = refresh_vehicle_ticket_costs_from_api

local apply_join_result -- forward decl (defined below)
local handle_join_response -- forward decl (defined below)
local request_session_join -- forward decl (defined below)

local function parse_static_spawnpoint()
    local sp = core.settings:get("static_spawnpoint") or ""
    local x, y, z = sp:match("^%s*([-%d%.]+)%s*,%s*([-%d%.]+)%s*,%s*([-%d%.]+)")
    if x then
        return { x = tonumber(x), y = tonumber(y), z = tonumber(z) }
    end
    return { x = 0, y = 10, z = 0 }
end

local function node_is_walkable(name)
    if not name or name == "ignore" then
        return false
    end
    local def = core.registered_nodes[name]
    return def and def.walkable == true
end

local function node_is_standable_space(name)
    -- Air / fluids / plants: player feet or head can occupy this node.
    if not name or name == "air" then
        return true
    end
    if name == "ignore" then
        return false
    end
    local def = core.registered_nodes[name]
    if not def then
        return true
    end
    return def.walkable ~= true
end

--- If spawn marks a solid block (Gras Y=8), feet go on top (Y=9).
--- If spawn already marks air (player-capture feet cell), keep that Y.
local function resolve_spawn_feet_pos(pos)
    local bx = math.floor(tonumber(pos.x) or 0)
    local by = math.floor(tonumber(pos.y) or 0)
    local bz = math.floor(tonumber(pos.z) or 0)
    local marked = core.get_node({ x = bx, y = by, z = bz })
    local feet_y = by
    if node_is_walkable(marked.name) then
        feet_y = by + 1
    end
    return { x = bx + 0.5, y = feet_y, z = bz + 0.5 }, bx, feet_y, bz
end

--- Find feet position: free feet+head, solid below. Prefer requested feet Y.
local function find_safe_standing_pos(pos)
    local preferred, bx, by, bz = resolve_spawn_feet_pos(pos)

    local function try_feet_y(fy)
        local feet = core.get_node({ x = bx, y = fy, z = bz })
        local head = core.get_node({ x = bx, y = fy + 1, z = bz })
        local below = core.get_node({ x = bx, y = fy - 1, z = bz })
        if feet.name == "ignore" or head.name == "ignore" or below.name == "ignore" then
            return nil
        end
        if
            node_is_standable_space(feet.name)
            and node_is_standable_space(head.name)
            and node_is_walkable(below.name)
        then
            return { x = bx + 0.5, y = fy, z = bz + 0.5 }
        end
        return nil
    end

    local at_pref = try_feet_y(by)
    if at_pref then
        return at_pref
    end
    for dy = 1, 64 do
        local found = try_feet_y(by + dy)
        if found then
            return found
        end
    end
    for dy = 1, 64 do
        local found = try_feet_y(by - dy)
        if found then
            return found
        end
    end
    return preferred
end

local function teleport_player_to_pos(player, pos, label)
    if not player or type(pos) ~= "table" then
        return
    end
    local x = tonumber(pos.x)
    local y = tonumber(pos.y)
    local z = tonumber(pos.z)
    if not x or not y or not z then
        return
    end
    local target = { x = x, y = y, z = z }
    local minp = { x = math.floor(x) - 1, y = math.floor(y) - 2, z = math.floor(z) - 1 }
    local maxp = { x = math.floor(x) + 1, y = math.floor(y) + 66, z = math.floor(z) + 1 }
    core.emerge_area(minp, maxp, function(_, _, calls_remaining)
        if calls_remaining and calls_remaining > 0 then
            return
        end
        if not player or not player:get_pos() then
            return
        end
        local safe = find_safe_standing_pos(target)
        player:set_pos(safe)
        local pname = player:get_player_name()
        local restore_fly = storage:get_string("want_fly_" .. pname) == "1"
        local restore_noclip = storage:get_string("want_noclip_" .. pname) == "1"
        force_exit_fly_mode(player, restore_fly, restore_noclip)
        local msg = label or "Spawn"
        core.chat_send_player(player:get_player_name(), "Teleport: " .. tostring(msg))
        core.log(
            "action",
            "[mcc_bridge] teleport player="
                .. player:get_player_name()
                .. " requested="
                .. tostring(x)
                .. ","
                .. tostring(y)
                .. ","
                .. tostring(z)
                .. " safe="
                .. tostring(safe.x)
                .. ","
                .. tostring(safe.y)
                .. ","
                .. tostring(safe.z)
                .. " label="
                .. tostring(msg)
        )
    end)
end

local function teleport_player_to_world_spawn(player)
    teleport_player_to_pos(player, parse_static_spawnpoint(), "Welt-Spawn / world spawn")
end

local function stack_to_inventory_entry(stack, slot_index)
    if not stack or stack:is_empty() then
        return nil
    end
    local entry = {
        slot = slot_index,
        name = stack:get_name(),
        count = stack:get_count(),
        wear = stack:get_wear(),
    }
    local im = stack:get_meta()
    if im and im:get_string("mcc_plan") == "1" then
        entry.meta = {
            mcc_plan = im:get_string("mcc_plan"),
            mcc_shop_item_id = im:get_string("mcc_shop_item_id"),
            mcc_purchase_velos = im:get_string("mcc_purchase_velos"),
            mcc_buy_price_velos = im:get_string("mcc_buy_price_velos"),
            mcc_target_name = im:get_string("mcc_target_name"),
            mcc_shop_display_name = im:get_string("mcc_shop_display_name"),
        }
    elseif im and im:get_string("mcc_ticket") == "1" then
        entry.meta = {
            mcc_ticket = "1",
            description = im:get_string("description"),
            short_description = im:get_string("short_description"),
        }
    elseif im and im:get_string("mcc_purchased") == "1" then
        entry.meta = {
            mcc_purchased = "1",
            mcc_wallet_id = im:get_string("mcc_wallet_id"),
            mcc_top_group_id = im:get_string("mcc_top_group_id"),
            mcc_buy_price_velos = im:get_string("mcc_buy_price_velos"),
        }
        local display = im:get_string("mcc_shop_display_name")
        if display ~= "" then
            entry.meta.mcc_shop_display_name = display
        end
    end
    return entry
end

local function collect_main_inventory(player)
    local payload = {}
    if not player then
        return payload
    end
    local inv = player:get_inventory()
    if not inv then
        return payload
    end
    local size = inv:get_size("main") or 0
    for i = 1, size do
        local entry = stack_to_inventory_entry(inv:get_stack("main", i), i)
        if entry then
            payload[#payload + 1] = entry
        end
    end
    return payload
end

local function apply_inventory_list(player, stacks)
    local inv = player:get_inventory()
    if not inv then
        return
    end
    clear_player_inventories(player)
    if type(stacks) ~= "table" then
        return
    end
    local legacy_slot = 1
    for _, stack in ipairs(stacks) do
        if type(stack) == "table" and stack.name then
            local item = ItemStack(stack.name .. " " .. tostring(stack.count or 1))
            if stack.wear then
                item:set_wear(stack.wear)
            end
            local mp_inv = mcc_plan_api()
            if type(stack.meta) == "table" and mp_inv and mp_inv.apply_meta_to_stack then
                if tostring(stack.meta.mcc_plan or "") == "1" then
                    item = mp_inv.apply_meta_to_stack(item, stack.meta)
                end
            end
            if type(stack.meta) == "table" and tostring(stack.meta.mcc_ticket or "") == "1" then
                if mcc_bridge and mcc_bridge.apply_ticket_meta then
                    item = mcc_bridge.apply_ticket_meta(item, stack.meta)
                end
            end
            if type(stack.meta) == "table" and tostring(stack.meta.mcc_purchased or "") == "1" then
                if mcc_bridge and mcc_bridge.apply_purchase_grant_meta then
                    item = mcc_bridge.apply_purchase_grant_meta(item, { meta = stack.meta })
                end
            end
            local idx = tonumber(stack.slot)
            if not idx or idx < 1 or idx > inv:get_size("main") then
                idx = legacy_slot
            end
            inv:set_stack("main", idx, item)
            legacy_slot = legacy_slot + 1
        end
    end
end

-- core.write_json encodes empty Lua {} as JSON object {}; Django expects [].
-- Always send inventory_count so empty inventories still persist.
local function inventory_body_fields(player)
    local items = collect_main_inventory(player)
    return {
        inventory = items,
        inventory_count = #items,
    }
end

local inv_sync_after = {}
local INV_SYNC_DEBOUNCE = 2.0
local inv_backup_last_sig = {}

local function inventory_sync_signature(body)
    if type(body) ~= "table" then
        return ""
    end
    local mode = tostring(body.mode or "")
    return mode
        .. "|"
        .. tostring(body.inventory_count or 0)
        .. "|"
        .. (core.write_json(body.inventory) or "[]")
end

local function remember_inventory_sync_signature(name, body)
    if name and name ~= "" and type(body) == "table" then
        inv_backup_last_sig[name] = inventory_sync_signature(body)
    end
end

local function player_may_sync_inventory(name)
    if pending_auth[name] then
        return false
    end
    if storage:get_string("paused_" .. name) == "1" then
        return false
    end
    local mode = storage:get_string("mode_" .. name)
    if mode == "" or mode == "paused" then
        return false
    end
    return true
end

local function schedule_inventory_sync(player)
    if not player or not player:is_player() then
        return
    end
    local name = player:get_player_name()
    if not player_may_sync_inventory(name) then
        return
    end
    if inv_sync_after[name] then
        return
    end
    inv_sync_after[name] = true
    core.after(INV_SYNC_DEBOUNCE, function()
        inv_sync_after[name] = nil
        local p = core.get_player_by_name(name)
        if not p or not player_may_sync_inventory(name) then
            return
        end
        local body = inventory_body_fields(p)
        body.player = name
        body.mode = storage:get_string("mode_" .. name)
        remember_inventory_sync_signature(name, body)
        api_post("/api/luanti/inventory/sync/", body)
    end)
end

function mcc_bridge.sync_player_inventory_now(player)
    if not player or not player:is_player() then
        return false
    end
    local name = player:get_player_name()
    if not player_may_sync_inventory(name) then
        return false
    end
    local body = inventory_body_fields(player)
    body.player = name
    body.mode = storage:get_string("mode_" .. name)
    remember_inventory_sync_signature(name, body)
    api_post("/api/luanti/inventory/sync/", body)
    return true
end

local function run_inventory_backup_sync()
    local period = CFG.inventory_backup_sync_seconds
    if not period or period <= 0 then
        return
    end
    for _, player in ipairs(core.get_connected_players()) do
        if player and player:is_player() then
            local name = player:get_player_name()
            if player_may_sync_inventory(name) and not inv_sync_after[name] then
                local body = inventory_body_fields(player)
                body.player = name
                body.mode = storage:get_string("mode_" .. name)
                local sig = inventory_sync_signature(body)
                if inv_backup_last_sig[name] ~= sig then
                    inv_backup_last_sig[name] = sig
                    api_post("/api/luanti/inventory/sync/", body)
                end
            end
        end
    end
end

-- Loud session-end notice for kids: colored chat banner + HUD + sound + echo.
local function show_session_end_warning(name, minutes)
    local mins = tonumber(minutes) or 1
    if mins < 1 then
        mins = 1
    end
    local line = "!!! SESSION ENDET IN CA. " .. tostring(mins) .. " MINUTEN !!!"
    local line_en = "!!! SESSION ENDS IN ~" .. tostring(mins) .. " MIN !!!"
    local bar = "################################"
    local colorize = core.colorize or function(_, s)
        return s
    end
    core.chat_send_player(name, colorize("#FF2222", bar))
    core.chat_send_player(name, colorize("#FFEE00", line))
    core.chat_send_player(name, colorize("#FFEE00", line_en))
    core.chat_send_player(name, colorize("#FF2222", bar))

    local player = core.get_player_by_name(name)
    if player then
        local hud_text = "⚠ SESSION ENDET BALD ⚠\nnoch ca. " .. tostring(mins) .. " Minuten"
        local hid = player:hud_add({
            type = "text",
            position = { x = 0.5, y = 0.22 },
            offset = { x = 0, y = 0 },
            alignment = { x = 0, y = 0 },
            text = hud_text,
            number = 0xFF2200,
            size = { x = 2.5, y = 2.5 },
            z_index = 200,
            style = 1,
        })
        if hid then
            core.after(15, function()
                local p = core.get_player_by_name(name)
                if p then
                    p:hud_remove(hid)
                end
            end)
        end
    end

    -- Second chat pulse so it stays visible if they look away briefly.
    core.after(4, function()
        if core.get_player_by_name(name) then
            core.chat_send_player(name, colorize("#FFEE00", line))
        end
    end)
    core.log("action", "[mcc_bridge] SESSION_END_WARNING player=" .. name .. " min=" .. tostring(mins))
end

local function apply_bridge_commands(commands)
    if type(commands) ~= "table" then
        return
    end
    for _, cmd in ipairs(commands) do
        if type(cmd) == "table" then
            local t = tostring(cmd.type or "")
            if bridge_dbg.debug_enabled("command") then
                bridge_dbg.logf(
                    "command",
                    "dispatch type=%s player=%s mode=%s",
                    t,
                    tostring(cmd.player or ""),
                    tostring(cmd.mode or "")
                )
            end
            if t == "RUN_CITY_PRESET" then
                mcc_bridge.apply_city_steps(cmd.steps)
                core.log("action", "[mcc_bridge] city preset " .. tostring(cmd.slug or "?"))
            elseif t == "SESSION_STARTED" and cmd.player then
                -- Do not lock_waiting here: a stale queued SESSION_STARTED after join
                -- would freeze the player while mode/HUD already show build/plan.
                local pname = tostring(cmd.player)
                core.log(
                    "action",
                    "[mcc_bridge] SESSION_STARTED player="
                        .. pname
                        .. " mode="
                        .. tostring(cmd.mode or "?")
                )
                -- Apply box/steering HUD immediately (join poll can lag a second).
                update_mcc_box_hud(pname, cmd.mcc_box_name)
                if motion_arena and motion_arena.set_motion_player_drive then
                    local drive_on = cmd.motion_player_drive == true
                        or cmd.motion_player_drive == "true"
                        or cmd.motion_player_drive == 1
                    -- Always apply explicit on/off (clears stuck drive when Fahrrad unchecked).
                    motion_arena.set_motion_player_drive(pname, drive_on)
                    if drive_on and motion_arena.ensure_steering_hud then
                        motion_arena.ensure_steering_hud(pname, 0)
                    end
                end
                request_session_join(pname, { granted_chat = true })
            elseif t == "SET_MOTION_PLAYER_DRIVE" and cmd.player then
                local pname = tostring(cmd.player)
                if motion_arena and motion_arena.set_motion_player_drive then
                    local drive_on = cmd.motion_player_drive == true
                        or cmd.motion_player_drive == "true"
                        or cmd.motion_player_drive == 1
                    motion_arena.set_motion_player_drive(pname, drive_on)
                    if drive_on and motion_arena.ensure_steering_hud then
                        motion_arena.ensure_steering_hud(pname, 0)
                    elseif not drive_on and motion_arena.clear_steering_hud then
                        -- Drop angle HUD when bike drive is turned off (box line stays).
                        motion_arena.clear_steering_hud(pname)
                    end
                    core.chat_send_player(
                        pname,
                        drive_on and "Fahrrad-Steuerung an / Bike drive on"
                            or "Fahrrad-Steuerung aus / Bike drive off"
                    )
                end
            elseif t == "SET_MODE" and cmd.player then
                local pname = tostring(cmd.player)
                local player = core.get_player_by_name(pname)
                if cmd.paused then
                    -- Persist live inventory before freeze (mode unchanged).
                    if player then
                        local mode_now = storage:get_string("mode_" .. pname)
                        if mode_now == nil or mode_now == "" or mode_now == "paused" then
                            mode_now = "play"
                        end
                        local sync_body = inventory_body_fields(player)
                        sync_body.player = pname
                        sync_body.mode = mode_now
                        api_post("/api/luanti/inventory/sync/", sync_body)
                    end
                    storage:set_string("paused_" .. pname, "1")
                    storage:set_string("mode_" .. pname, "paused")
                    local mp_pause = rawget(_G, "mcc_plan")
                    if mp_pause and mp_pause.refresh_hud then
                        mp_pause.refresh_hud(pname)
                    end
                    waiting_poll[pname] = nil
                    pending_auth[pname] = nil
                    if player then
                        core.set_player_privs(pname, { shout = true })
                        set_player_frozen(player, true)
                        core.chat_send_player(
                            pname,
                            "Session pausiert — keine Bewegung. / Session paused — no movement."
                        )
                    end
                else
                    storage:set_string("paused_" .. pname, "")
                    if player then
                        set_player_frozen(player, false)
                    end
                    local new_mode = tostring(cmd.mode or "")
                    if new_mode ~= "" then
                        -- Save current-mode inventory, switch mode in Django, apply join.
                        local mode_body = inventory_body_fields(player)
                        mode_body.player = pname
                        mode_body.mode = new_mode
                        local mode_seq = bump_join_seq(pname)
                        api_post(
                            "/api/luanti/session/set-mode/",
                            mode_body,
                            function(ok, join)
                                handle_join_response(pname, mode_seq, ok, join, {})
                            end
                        )
                    else
                        lock_waiting_player(player, pname)
                    end
                end
            elseif t == "SESSION_END_WARNING" and cmd.player then
                local pname = tostring(cmd.player)
                local minutes = tonumber(cmd.minutes) or 1
                if minutes < 1 then
                    minutes = 1
                end
                show_session_end_warning(pname, minutes)
            elseif t == "CHAT_PLAYER" and cmd.player then
                local pname = tostring(cmd.player)
                local msg = tostring(cmd.message or "")
                if msg ~= "" then
                    core.chat_send_player(pname, msg)
                    core.log(
                        "action",
                        "[mcc_bridge] CHAT_PLAYER player=" .. pname .. " len=" .. tostring(#msg)
                    )
                end
            elseif t == "VERIFY_PLAN_GHOST_SHOP" then
                local names = cmd.item_names
                if type(names) ~= "table" or #names == 0 then
                    core.log("warning", "[mcc_bridge] VERIFY_PLAN_GHOST_SHOP: empty item_names")
                else
                    local batch = {}
                    local batch_size = 200
                    local mp = rawget(_G, "mcc_plan")
                    local function flush_plan_ghost()
                        if #batch == 0 then
                            return
                        end
                        api_post("/api/luanti/shop/plan-ghost/", { items = batch })
                        batch = {}
                    end
                    for _, raw_name in ipairs(names) do
                        local name = tostring(raw_name or "")
                        if name:find(":", 1, true) then
                            local status = "unknown"
                            local detail = "mcc_plan_offline"
                            if mp and mp.verify_clone_tier then
                                status, detail = mp.verify_clone_tier(name)
                            elseif mp and mp.preview_clone_tier then
                                status = tostring(mp.preview_clone_tier(name))
                                detail = "preview_only"
                            end
                            batch[#batch + 1] = {
                                item_name = name,
                                plan_ghost_status = status,
                                plan_ghost_detail = detail,
                            }
                            if #batch >= batch_size then
                                flush_plan_ghost()
                            end
                        end
                    end
                    flush_plan_ghost()
                    core.log(
                        "action",
                        "[mcc_bridge] VERIFY_PLAN_GHOST_SHOP items=" .. tostring(#names)
                    )
                end
            elseif t == "DUMP_ITEM_REGISTRY" then
                -- Push registered itemstrings to Django for shop import / picker.
                local batch = {}
                local batch_size = 400
                local total = 0
                local first_chunk = true
                local function flush()
                    if #batch == 0 then
                        return
                    end
                    api_post("/api/luanti/shop/registry/", {
                        items = batch,
                        clear = first_chunk,
                    })
                    first_chunk = false
                    batch = {}
                end
                local function plan_ghost_for_kind(nodename, kind)
                    if kind ~= "node" then
                        return "na", ""
                    end
                    local mp = rawget(_G, "mcc_plan")
                    if mp and mp.preview_clone_tier then
                        local tier = tostring(mp.preview_clone_tier(nodename))
                        if tier == "shape" then
                            tier = "preview_shape"
                        end
                        return tier, "registry_preview"
                    end
                    return "unknown", "mcc_plan_offline"
                end
                for name, def in pairs(core.registered_items or {}) do
                    if type(name) == "string" and name:find(":", 1, true) and name:sub(1, 1) ~= ":" then
                        local kind = "item"
                        if core.registered_nodes[name] then
                            kind = "node"
                        elseif core.registered_tools and core.registered_tools[name] then
                            kind = "tool"
                        end
                        local desc = ""
                        local drawtype = ""
                        local inventory_image = ""
                        local wield_image = ""
                        if type(def) == "table" then
                            if def.description then
                                desc = tostring(def.description):gsub("\n", " "):sub(1, 200)
                            end
                            if def.drawtype then
                                drawtype = tostring(def.drawtype):sub(1, 32)
                            end
                            if def.inventory_image then
                                inventory_image = tostring(def.inventory_image):sub(1, 128)
                            end
                            if def.wield_image then
                                wield_image = tostring(def.wield_image):sub(1, 128)
                            end
                        end
                        local extra = registry_export.registry_row_extra(name, def, kind)
                        local plan_ghost_status, plan_ghost_detail = plan_ghost_for_kind(name, kind)
                        batch[#batch + 1] = {
                            name = name,
                            description = desc,
                            kind = kind,
                            type = extra.type,
                            drawtype = drawtype,
                            inventory_image = inventory_image,
                            wield_image = wield_image,
                            not_in_creative_inventory = extra.not_in_creative_inventory,
                            groups = extra.groups,
                            diggable = extra.diggable,
                            is_placeable = extra.is_placeable,
                            is_diggable = extra.is_diggable,
                            plan_ghost_status = plan_ghost_status,
                            plan_ghost_detail = plan_ghost_detail,
                        }
                        total = total + 1
                        if #batch >= batch_size then
                            flush()
                        end
                    end
                end
                flush()
                core.log(
                    "action",
                    "[mcc_bridge] DUMP_ITEM_REGISTRY items=" .. tostring(total)
                )
            elseif t == "GET_PLAYER_POS" and cmd.player then
                local pname = tostring(cmd.player)
                local request_id = tostring(cmd.request_id or "")
                local player = core.get_player_by_name(pname)
                if not player then
                    -- Case-insensitive fallback among connected players.
                    local want = string.lower(pname)
                    for _, p in ipairs(core.get_connected_players()) do
                        if string.lower(p:get_player_name()) == want then
                            player = p
                            pname = p:get_player_name()
                            break
                        end
                    end
                end
                if player and request_id ~= "" then
                    local pos = player:get_pos()
                    if pos then
                        api_post("/api/luanti/player/pos/", {
                            request_id = request_id,
                            player = pname,
                            x = floor_block(pos.x),
                            y = floor_block(pos.y),
                            z = floor_block(pos.z),
                        })
                        core.log(
                            "action",
                            "[mcc_bridge] GET_PLAYER_POS player="
                                .. pname
                                .. " req="
                                .. request_id
                        )
                    end
                else
                    core.log(
                        "warning",
                        "[mcc_bridge] GET_PLAYER_POS miss player="
                            .. pname
                            .. " req="
                            .. request_id
                    )
                end
            elseif t == "PLAN_MATERIALIZE" then
                local mp_mat = mcc_plan_api()
                if mp_mat and mp_mat.materialize_blocks_staggered then
                    mp_mat.materialize_blocks_staggered(cmd.blocks or {}, {
                        layer_delay = cmd.layer_delay,
                        block_delay = cmd.block_delay,
                        fx_stagger = cmd.fx_stagger,
                    })
                elseif mp_mat and mp_mat.materialize_block then
                    for _, block in ipairs(cmd.blocks or {}) do
                        mp_mat.materialize_block(block)
                    end
                end
            elseif t == "PLAN_CLEAR" then
                local mp_clr = mcc_plan_api()
                if mp_clr and mp_clr.clear_hologram_at then
                    for _, block in ipairs(cmd.blocks or {}) do
                        local pos = {
                            x = tonumber(block.x),
                            y = tonumber(block.y),
                            z = tonumber(block.z),
                        }
                        if pos.x and pos.y and pos.z then
                            mp_clr.clear_hologram_at(pos)
                        end
                    end
                end
            elseif t == "REGIONS_UPDATE" then
                -- Apply push immediately (outline spawners are deleted+rebuilt inside
                -- apply_catalog). Bump fetch seq so any older in-flight HTTP refresh
                -- cannot overwrite with stale bounds; then re-pull for full members.
                regions_fetch_seq = regions_fetch_seq + 1
                apply_regions_catalog(cmd)
                refresh_regions_from_api()
            elseif t == "VEHICLE_TICKET_COSTS" then
                if mcc_bridge.apply_vehicle_ticket_costs then
                    mcc_bridge.apply_vehicle_ticket_costs(cmd)
                end
            elseif t == "SAVE_LEAVE_ALL" then
                -- Safe server stop: kick everyone so on_leaveplayer saves inventory.
                local reason = tostring(cmd.reason or "server_shutdown")
                for _, player in ipairs(core.get_connected_players()) do
                    local pname = player:get_player_name()
                    waiting_poll[pname] = nil
                    core.kick_player(pname, reason)
                end
                core.log("action", "[mcc_bridge] SAVE_LEAVE_ALL reason=" .. reason)
            elseif t == "CLEAR_INVENTORY" and cmd.player then
                local pname = tostring(cmd.player)
                local mode = tostring(cmd.mode or "")
                local player = core.get_player_by_name(pname)
                if player then
                    clear_player_inventories(player)
                    if mode == "" then
                        mode = storage:get_string("mode_" .. pname) or "play"
                        if mode == "paused" then
                            mode = "play"
                        end
                    end
                    api_post("/api/luanti/inventory/sync/", {
                        player = pname,
                        mode = mode,
                        inventory = {},
                        inventory_count = 0,
                    })
                    core.chat_send_player(pname, "Inventar geleert. / Inventory cleared.")
                    core.log("action", "[mcc_bridge] CLEAR_INVENTORY player=" .. pname)
                end
            elseif t == "SET_INVENTORY" and cmd.player then
                local pname = tostring(cmd.player)
                local want_mode = tostring(cmd.mode or "")
                local player = core.get_player_by_name(pname)
                if player then
                    local mode_now = storage:get_string("mode_" .. pname) or "play"
                    if mode_now == "paused" then
                        mode_now = "play"
                    end
                    if want_mode == "" or want_mode == mode_now then
                        apply_inventory_list(player, cmd.inventory)
                        core.chat_send_player(
                            pname,
                            "Inventar aktualisiert (Admin). / Inventory updated (admin)."
                        )
                        core.log(
                            "action",
                            "[mcc_bridge] SET_INVENTORY player="
                                .. pname
                                .. " mode="
                                .. mode_now
                                .. " rev="
                                .. tostring(cmd.revision or "?")
                        )
                    else
                        core.log(
                            "warning",
                            "[mcc_bridge] SET_INVENTORY skipped mode mismatch player="
                                .. pname
                                .. " want="
                                .. want_mode
                                .. " now="
                                .. mode_now
                        )
                    end
                end
            elseif t == "KICK_PLAYER" and cmd.player then
                -- Keep Django session active until leave (with inventory) or
                -- offline leave below. Admin must not end_session before kick.
                local pname = tostring(cmd.player)
                local reason = tostring(cmd.reason or "session_ended")
                local player = core.get_player_by_name(pname)
                storage:set_string("paused_" .. pname, "")
                if player then
                    set_player_frozen(player, false)
                    core.kick_player(pname, reason)
                else
                    api_post("/api/luanti/session/leave/", { player = pname })
                    core.log("action", "[mcc_bridge] KICK offline leave player=" .. pname)
                end
            elseif t == "SET_PASSWORD" and cmd.player and cmd.password then
                local pname = tostring(cmd.player)
                local raw = tostring(cmd.password)
                local applied = mcc_auth.apply_django_password(pname, raw)
                if applied then
                    api_post("/api/luanti/password/ack/", {
                        player = pname,
                        account_id = cmd.account_id,
                        ok = true,
                    })
                else
                    core.log("error", "[mcc_bridge] SET_PASSWORD failed player=" .. pname)
                    api_post("/api/luanti/password/ack/", {
                        player = pname,
                        account_id = cmd.account_id,
                        ok = false,
                    })
                end
            elseif t == "CART_COMMAND" then
                mcc_bridge.cart_command(cmd)
            elseif t == "MOTION_TICK" then
                motion_arena.handle_motion_tick(cmd)
            elseif t == "MOTION_LATENCY_PROBE" then
                if mcc_bridge.report_motion_latency then
                    mcc_bridge.report_motion_latency(cmd)
                end
            elseif t == "RACE_CONFIG" then
                motion_arena.handle_race_config(cmd)
            elseif t == "MEASURE_CONFIG" then
                motion_arena.handle_measure_config(cmd)
            elseif t == "RACE_HUD" then
                motion_arena.handle_race_hud(cmd)
            else
                core.log("action", "[mcc_bridge] ignored command type=" .. t)
            end
        end
    end
end

local function connected_player_names()
    local names = {}
    for _, player in ipairs(core.get_connected_players()) do
        names[#names + 1] = player:get_player_name()
    end
    return names
end

local function post_session_leave(player, name)
    local leave_body = inventory_body_fields(player)
    leave_body.player = name
    storage:set_string("paused_" .. name, "")
    clear_stored_session_id(name)
    if player then
        set_player_frozen(player, false)
    end
    api_post("/api/luanti/session/leave/", leave_body)
end

local function heartbeat()
    local names = connected_player_names()
    -- core.write_json encodes empty {} as object {}, not []; send player_count
    -- so Django can reconcile offline sessions after a hard server restart.
    api_post(
        "/api/luanti/heartbeat/",
        { players = names, player_count = #names },
        function(ok, data)
            if ok then
                storage:set_string("last_heartbeat", tostring(os.time()))
                if data then
                    apply_bridge_commands(data.commands)
                end
            end
        end
    )
end

-- Play/watch: city must stay intact (no dig/place), even with shop tools.
-- Build mode: dig/place only inside protect_build regions where the player is a member
-- (once at least one such region exists). Otherwise unrestricted (legacy).
local function pos_in_region(pos, region)
    local x = floor_block(pos.x)
    local y = floor_block(pos.y)
    local z = floor_block(pos.z)
    return x >= region.min_x
        and x <= region.max_x
        and y >= region.min_y
        and y <= region.max_y
        and z >= region.min_z
        and z <= region.max_z
end

local function region_volume(region)
    return (region.max_x - region.min_x + 1)
        * (region.max_y - region.min_y + 1)
        * (region.max_z - region.min_z + 1)
end

local function protected_region_by_id(rid)
    if not rid or rid == "" then
        return nil
    end
    for _, region in ipairs(protected_regions) do
        if region.region_id == rid then
            return region
        end
    end
    return nil
end

--- Member on region or inherited via parent chain (like Django account_is_region_member).
local function account_is_region_member(key, region)
    if not region or not key then
        return false
    end
    if region.members[key] then
        return true
    end
    if region.parent_id then
        local parent = protected_region_by_id(region.parent_id)
        if parent then
            return account_is_region_member(key, parent)
        end
    end
    return false
end

local function player_has_build_access_at(pos, key)
    if not pos or not has_protect_build_region or not key then
        return false
    end
    for _, region in ipairs(protected_regions) do
        if region.protect_build and pos_in_region(pos, region) then
            if account_is_region_member(key, region) then
                return true
            end
        end
    end
    return false
end

--- Smallest protect_build region at pos (sub preferred over master), like Django resolve_build_region_at.
local function resolve_build_region_at_pos(pos)
    if not pos or not has_protect_build_region then
        return nil
    end
    local candidates = {}
    for _, region in ipairs(protected_regions) do
        if region.protect_build and pos_in_region(pos, region) then
            local depth = region.parent_id and 1 or 0
            candidates[#candidates + 1] = {
                region = region,
                depth = depth,
                vol = region_volume(region),
            }
        end
    end
    if #candidates == 0 then
        return nil
    end
    table.sort(candidates, function(a, b)
        if a.depth ~= b.depth then
            return a.depth > b.depth
        end
        return a.vol < b.vol
    end)
    return candidates[1].region
end

function mcc_bridge.build_region_at_player(player_name)
    local player = core.get_player_by_name(player_name)
    if not player then
        return nil
    end
    local key = string.lower(tostring(player_name))
    local pos = player:get_pos()
    if not player_has_build_access_at(pos, key) then
        return nil
    end
    local region = resolve_build_region_at_pos(pos)
    if not region then
        return nil
    end
    return {
        region_id = region.region_id,
        display_name = region.display_name or region.region_id,
    }
end

local function build_mode_is_protected(pos, name)
    if not has_protect_build_region then
        return false
    end
    if core.check_player_privs(name, { protection_bypass = true }) then
        return false
    end
    local key = string.lower(tostring(name))
    local member_here = false
    for _, region in ipairs(protected_regions) do
        if region.protect_build and pos_in_region(pos, region) then
            if account_is_region_member(key, region) then
                member_here = true
                break
            end
        end
    end
    if member_here then
        return false
    end
    -- Outside all protect_build regions, or inside without membership.
    return true
end

local function get_stored_mode(name)
    local mode = storage:get_string("mode_" .. name)
    if mode == nil or mode == "" then
        return "play"
    end
    return mode
end

mcc_bridge.get_stored_mode = get_stored_mode

local function mode_protects_world(name)
    if is_player_paused(name) then
        return true
    end
    local mode = get_stored_mode(name)
    return mode == "play" or mode == "watch" or mode == "paused"
end

local PLAN_REAL_BLOCKS_MSG =
    "Im Planungsmodus nur Geister-Steine — echte Steine im Bau-Modus."
local plan_real_block_hint_at = {}
local PLAN_REAL_BLOCK_HINT_COOLDOWN = 4

local function plan_node_is_hologram(nodename)
    local mp = rawget(_G, "mcc_plan")
    if mp and mp.is_plan_hologram then
        return mp.is_plan_hologram(nodename)
    end
    if not nodename or nodename == "" or nodename == "air" then
        return false
    end
    return core.get_item_group(nodename, "mcc_plan_holo") > 0
        or nodename:sub(1, 9) == "mcc_plan:"
end

local function maybe_plan_real_block_hint(player_name)
    if not player_name or player_name == "" then
        return
    end
    local now = os.time()
    if (plan_real_block_hint_at[player_name] or 0) + PLAN_REAL_BLOCK_HINT_COOLDOWN > now then
        return
    end
    plan_real_block_hint_at[player_name] = now
    core.chat_send_player(
        player_name,
        core.colorize("#FFEE55", PLAN_REAL_BLOCKS_MSG)
    )
end

local function install_play_mode_world_protection()
    local old_is_protected = core.is_protected
    function core.is_protected(pos, name)
        if name and mode_protects_world(name) then
            return true
        end
        local mode_here = name and get_stored_mode(name) or ""
        if name and pos and (mode_here == "build" or mode_here == "plan") then
            if build_mode_is_protected(pos, name) then
                return true
            end
            -- Plan: dig/replace only holograms; allow placing into air (mcc_plan converts on_placenode).
            if mode_here == "plan" then
                local existing = core.get_node(pos).name
                if existing ~= "air" and existing ~= "ignore" then
                    if not plan_node_is_hologram(existing) then
                        return true
                    end
                end
            end
        end
        return old_is_protected(pos, name)
    end

    core.register_on_protection_violation(function(pos, name)
        if not name then
            return
        end
        if mode_protects_world(name) then
            core.chat_send_player(
                name,
                "Im Spielmodus kannst du die Stadt nicht verändern. / Play mode: city is protected."
            )
            return
        end
        local mode_v = get_stored_mode(name)
        if mode_v == "plan" and pos and not build_mode_is_protected(pos, name) then
            maybe_plan_real_block_hint(name)
            return
        end
        if (mode_v == "build" or mode_v == "plan") and build_mode_is_protected(pos, name) then
            local hint = "Hier darfst du nicht bauen (keine Bauzone / kein Member). / Build zone required."
            if mode_v == "plan" then
                hint = "Hier darfst du nicht planen (keine Bauzone / kein Member). / Plan zone required."
            end
            core.chat_send_player(name, hint)
        end
    end)
end

clear_player_inventories = function(player)
    if not player then
        return
    end
    local inv = player:get_inventory()
    if not inv then
        return
    end
    -- Mineclonia survival inventories need a usable main list; older clears via
    -- set_list({}, {}) could shrink size to 0 and block dig/shop inserts.
    if inv:get_size("main") < 36 then
        inv:set_size("main", 36)
    end
    if inv:get_size("craft") < 4 then
        inv:set_size("craft", 4)
    end
    for _, listname in ipairs({ "main", "craft", "offhand", "armor" }) do
        local size = inv:get_size(listname)
        if size > 0 then
            for i = 1, size do
                inv:set_stack(listname, i, ItemStack(""))
            end
        end
    end
end

local VOID_SAFE_DIG_SCOOP_RADIUS = 0.45

local function apply_dig_drop_meta(pos, stack, player_name)
    if mcc_bridge and mcc_bridge.apply_dig_drop_meta then
        return mcc_bridge.apply_dig_drop_meta(pos, stack, player_name)
    end
    return stack
end

local function void_safe_dig_enabled()
    local v = tostring(settings_get("void_safe_dig", "true")):lower()
    return v == "true" or v == "1" or v == "yes"
end

-- Singlenode/void: MCL may spawn dig drops as entities that fall into the void.
-- When enabled, route drops into the digger inventory during this dig only (no wide scoop).
local function install_direct_dig_to_inventory()
    local orig = core.handle_node_drops
    if type(orig) ~= "function" then
        return
    end
    if not void_safe_dig_enabled() then
        core.log("action", "[mcc_bridge] dig drops: Luanti default (mcc_bridge.void_safe_dig=false)")
        return
    end

    local dig_drop_receiver = nil
    local dig_drop_hooked = 0
    local dug_oldnode_by_pos = {}

    local function dig_pos_key(p)
        return string.format("%d,%d,%d", p.x, p.y, p.z)
    end

    core.register_on_dignode(function(pos, oldnode, digger)
        if not pos then
            return
        end
        if mcc_bridge and mcc_bridge.capture_dig_purchase_meta then
            local dug_name = oldnode and oldnode.name or nil
            mcc_bridge.capture_dig_purchase_meta(pos, digger, dug_name)
        end
        local key = dig_pos_key(pos)
        if oldnode and oldnode.name then
            dug_oldnode_by_pos[key] = oldnode
        end
    end)

    local function take_dug_oldnode(pos)
        local key = dig_pos_key(pos)
        local oldnode = dug_oldnode_by_pos[key]
        dug_oldnode_by_pos[key] = nil
        return oldnode
    end

    local function node_harvestable_by_digger(_digger, _oldnode)
        return true
    end

    local function drops_match_dug_node(oldnode, drops)
        if not oldnode or not oldnode.name or type(drops) ~= "table" or #drops == 0 then
            return false
        end
        local def = core.registered_nodes[oldnode.name]
        if not def then
            return true
        end
        local expected = def.drop
        if expected == nil then
            return false
        end
        if expected == "" then
            return false
        end
        if type(expected) ~= "string" then
            return true
        end
        local got = ItemStack(drops[1])
        local want = ItemStack(expected)
        if got:is_empty() or want:is_empty() then
            return false
        end
        return got:get_name() == want:get_name()
    end

    local function give_drop_list_to_inv(inv, drops, pos, old_add_item, player_name)
        if type(drops) ~= "table" or not inv then
            return
        end
        for _, item in ipairs(drops) do
            local stack = ItemStack(item)
            stack = apply_dig_drop_meta(pos, stack, player_name)
            if not stack:is_empty() then
                local leftover = inv:add_item("main", stack)
                if old_add_item and pos and not leftover:is_empty() then
                    old_add_item(pos, leftover)
                end
            end
        end
    end

    local function scoop_item_entities_at_dig_pos(pos, inv, player_name)
        if not pos or not inv then
            return
        end
        for _, obj in ipairs(core.get_objects_inside_radius(pos, VOID_SAFE_DIG_SCOOP_RADIUS) or {}) do
            local ent = obj:get_luaentity()
            if ent and ent.itemstring and ent.itemstring ~= "" and not ent._removed then
                local stack = apply_dig_drop_meta(pos, ItemStack(ent.itemstring), player_name)
                local leftover = inv:add_item("main", stack)
                if leftover:is_empty() then
                    ent._removed = true
                    obj:remove()
                else
                    ent.itemstring = leftover:to_string()
                end
            end
        end
    end

    function core.handle_node_drops(pos, drops, digger)
        if not digger or not digger:is_player() then
            orig(pos, drops, digger)
            return
        end
        local inv = digger:get_inventory()
        if not inv then
            orig(pos, drops, digger)
            return
        end
        if inv:get_size("main") < 36 then
            inv:set_size("main", 36)
        end

        local dug_oldnode = take_dug_oldnode(pos)
        local pname = digger:get_player_name()
        if mcc_bridge and mcc_bridge.capture_dig_purchase_meta then
            local dug_name = dug_oldnode and dug_oldnode.name or nil
            mcc_bridge.capture_dig_purchase_meta(pos, digger, dug_name)
        end
        local harvest_ok = node_harvestable_by_digger(digger, dug_oldnode)

        dig_drop_receiver = digger
        dig_drop_hooked = 0
        local dig_drop_pos = vector.new(pos)
        local old_add_item = core.add_item
        core.add_item = function(p, stack)
            if dig_drop_receiver and dig_drop_pos and p and stack and not stack:is_empty() then
                if vector.distance(vector.new(p), dig_drop_pos) > VOID_SAFE_DIG_SCOOP_RADIUS + 0.1 then
                    return old_add_item(p, stack)
                end
                stack = apply_dig_drop_meta(dig_drop_pos, stack, pname)
                local receiver_inv = dig_drop_receiver:get_inventory()
                if receiver_inv then
                    if receiver_inv:get_size("main") < 36 then
                        receiver_inv:set_size("main", 36)
                    end
                    local leftover = receiver_inv:add_item("main", stack)
                    dig_drop_hooked = dig_drop_hooked + 1
                    if leftover:is_empty() then
                        return nil
                    end
                    return old_add_item(p, leftover)
                end
            end
            return old_add_item(p, stack)
        end
        local ok, err = pcall(orig, pos, drops, digger)
        core.add_item = old_add_item
        dig_drop_receiver = nil
        if not ok then
            error(err)
        end

        if dig_drop_hooked == 0 then
            scoop_item_entities_at_dig_pos(pos, inv, pname)
        end

        if get_stored_mode(pname) == "build"
            and not core.is_creative_enabled(pname)
            and not harvest_ok
            and dig_drop_hooked == 0
            and drops_match_dug_node(dug_oldnode, drops)
        then
            give_drop_list_to_inv(inv, drops, pos, old_add_item, pname)
        end
        if mcc_bridge and mcc_bridge.clear_dig_purchase_meta then
            mcc_bridge.clear_dig_purchase_meta(pos, pname)
        end
        if mcc_bridge and mcc_bridge.stamp_player_inventory_from_loose then
            mcc_bridge.stamp_player_inventory_from_loose(pname)
        end
    end
    core.log(
        "action",
        "[mcc_bridge] dig drops → inventory (void-safe, scoop_r="
            .. tostring(VOID_SAFE_DIG_SCOOP_RADIUS)
            .. ")"
    )
end

apply_join_result = function(name, join)
    local player = core.get_player_by_name(name)
    if not player or not join then
        bridge_dbg.logf(
            "session",
            "apply_join_result noop player=%s has_player=%s has_join=%s",
            tostring(name),
            tostring(player ~= nil),
            tostring(join ~= nil)
        )
        return
    end
    if join.ok == false then
        bridge_dbg.logf("session", "apply_join_result denied player=%s err=%s", name, tostring(join.error or "?"))
        return
    end
    if join.wait then
        local sid = storage:get_string(session_id_storage_key(name))
        if sid and sid ~= "" then
            core.log(
                "action",
                "[mcc_bridge] session/join drop wait (already granted session_id="
                    .. sid
                    .. ") player="
                    .. name
            )
            return
        end
        clear_mcc_box_hud(name)
        if motion_arena and motion_arena.clear_motion_player_drive then
            motion_arena.clear_motion_player_drive(name)
        end
        lock_waiting_player(player, name)
        storage:set_string("paused_" .. name, "")
        clear_player_inventories(player)
        if not waiting_intro_sent[name] then
            waiting_intro_sent[name] = true
            core.chat_send_player(
                name,
                "Warte auf Session-Freigabe — Bewegung gesperrt. / Waiting for session — movement locked."
            )
        end
        core.set_player_privs(name, { shout = true })
        storage:set_string("mode_" .. name, "play")
        bridge_dbg.logf("session", "apply_join_result wait_room player=%s", name)
        return
    end
    waiting_intro_sent[name] = nil
    waiting_poll[name] = nil
    pending_auth[name] = nil
    local paused = join.paused == true or join.mode == "paused"
    if paused then
        storage:set_string("paused_" .. name, "1")
        storage:set_string("mode_" .. name, "paused")
        core.set_player_privs(name, { shout = true })
        set_player_frozen(player, true)
        update_mcc_box_hud(name, join.mcc_box_name)
        core.chat_send_player(
            name,
            "Session pausiert — keine Bewegung. / Session paused — no movement."
        )
        bridge_dbg.logf("session", "apply_join_result paused player=%s", name)
        return
    end
    storage:set_string("paused_" .. name, "")
    storage:set_string(session_id_storage_key(name), tostring(join.session_id or ""))
    set_player_frozen(player, false)
    local privs = {}
    local want_fly = false
    local want_noclip = false
    for _, p in ipairs(join.privs or {}) do
        -- Defer fly/noclip: granting them in the same step as join often leaves
        -- the client in free_move. force_exit restores later from join privs.
        if p == "fly" then
            want_fly = true
        elseif p == "noclip" then
            want_noclip = true
        else
            privs[p] = true
        end
    end
    core.set_player_privs(name, privs)
    local mode = join.mode or "play"
    storage:set_string("mode_" .. name, mode)
    storage:set_string("want_fly_" .. name, want_fly and "1" or "")
    storage:set_string("want_noclip_" .. name, want_noclip and "1" or "")
    local mp = rawget(_G, "mcc_plan")
    if mp and mp.refresh_hud then
        mp.refresh_hud(name)
    end
    force_exit_fly_mode(player, want_fly, want_noclip)
    if mode == "plan" then
        local mp = rawget(_G, "mcc_plan")
        if mp and mp.set_active then
            mp.set_active(name, true)
        end
    elseif mode == "build" then
        local mp = rawget(_G, "mcc_plan")
        if mp and mp.set_active then
            mp.set_active(name, false)
        end
    end
    if player:get_inventory() then
        apply_inventory_list(player, join.inventory)
    end
    if join.mode then
        core.chat_send_player(name, "Modus / Mode: " .. tostring(join.mode))
    end
    core.chat_send_player(
        name,
        "Session aktiv — Bewegung freigegeben. / Session active — movement enabled."
    )
    local box_name = tostring(join.mcc_box_name or ""):gsub("^%s+", ""):gsub("%s+$", "")
    update_mcc_box_hud(name, box_name)
    if box_name ~= "" then
        core.chat_send_player(name, "MCC-Box: " .. box_name)
    end
    if motion_arena and motion_arena.set_motion_player_drive then
        local drive_on = join.motion_player_drive == true
            or join.motion_player_drive == "true"
            or join.motion_player_drive == 1
        motion_arena.set_motion_player_drive(name, drive_on)
        if drive_on then
            core.chat_send_player(name, "Fahrrad-Steuerung aktiv / Bike drive enabled")
            -- Steering HUD even if box name missing (ticks may arrive later).
            if motion_arena.ensure_steering_hud then
                motion_arena.ensure_steering_hud(name, 0)
            end
        end
    end
    if type(join.spawn) == "table" and join.spawn.x ~= nil then
        local label = "Region"
        if join.spawn.region_id then
            label = "Region " .. tostring(join.spawn.region_id)
        end
        teleport_player_to_pos(player, join.spawn, label)
    elseif join.teleport_to_spawn then
        teleport_player_to_world_spawn(player)
    end
    bridge_dbg.logf(
        "session",
        "apply_join_result granted player=%s mode=%s session_id=%s inv=%s",
        name,
        tostring(join.mode or "?"),
        tostring(join.session_id or ""),
        tostring(type(join.inventory) == "table" and #join.inventory or 0)
    )
end

handle_join_response = function(name, seq, ok, join, opts)
    if not name or name == "" then
        return
    end
    if seq ~= join_seq[name] then
        core.log("action", "[mcc_bridge] session/join stale seq player=" .. name .. " seq=" .. tostring(seq))
        bridge_dbg.logf(
            "session",
            "handle_join_response stale seq player=%s seq=%s current=%s wait_poll=%s pending_auth=%s",
            name,
            tostring(seq),
            tostring(join_seq[name]),
            tostring(waiting_poll[name] ~= nil),
            tostring(pending_auth[name] ~= nil)
        )
        return
    end
    opts = opts or {}
    if not ok or not join then
        core.log("warning", "[mcc_bridge] session/join failed player=" .. name)
        lock_waiting_player(core.get_player_by_name(name), name)
        return
    end
    if join.ok == false then
        core.log(
            "warning",
            "[mcc_bridge] session/join denied player=" .. name .. " err=" .. tostring(join.error or "?")
        )
        lock_waiting_player(core.get_player_by_name(name), name)
        return
    end
    if join.wait then
        local sid = storage:get_string(session_id_storage_key(name))
        if sid and sid ~= "" then
            core.log(
                "action",
                "[mcc_bridge] session/join ignore wait (session_id=" .. sid .. ") player=" .. name
            )
            return
        end
        core.log("action", "[mcc_bridge] session/join waiting player=" .. name)
        apply_join_result(name, join)
        return
    end
    -- Grant path: clear wait flags before apply (apply needs player object).
    waiting_poll[name] = nil
    pending_auth[name] = nil
    apply_join_result(name, join)
    core.log(
        "action",
        "[mcc_bridge] session/join granted+applied player="
            .. name
            .. " mode="
            .. tostring(join.mode or "?")
            .. " session_id="
            .. tostring(join.session_id or "?")
    )
    local player = core.get_player_by_name(name)
    if player and should_freeze_movement(name) then
        set_player_frozen(player, false)
        core.after(0.35, function()
            request_session_join(name, opts or {})
        end)
    end
    if opts.granted_chat then
        core.chat_send_player(name, "Session freigegeben! / Session granted!")
    end
end

request_session_join = function(name, opts)
    if not name or name == "" then
        return
    end
    if not core.get_player_by_name(name) then
        return
    end
    opts = opts or {}
    if join_in_flight[name] then
        join_resync_after[name] = opts
        bridge_dbg.logf("session", "request_session_join coalesce player=%s", name)
        return
    end
    join_in_flight[name] = true
    local seq = bump_join_seq(name)
    bridge_dbg.logf(
        "session",
        "request_session_join start player=%s seq=%s wait_poll=%s pending_auth=%s",
        name,
        tostring(seq),
        tostring(waiting_poll[name] ~= nil),
        tostring(pending_auth[name] ~= nil)
    )
    api_post("/api/luanti/session/join/", { player = name }, function(ok, join)
        join_in_flight[name] = nil
        handle_join_response(name, seq, ok, join, opts)
        local again = join_resync_after[name]
        join_resync_after[name] = nil
        if again ~= nil and core.get_player_by_name(name) then
            if waiting_poll[name] or pending_auth[name] then
                request_session_join(name, again)
            end
        end
    end)
end

mcc_bridge.request_session_join = request_session_join

local function poll_waiting_sessions()
    for name, _ in pairs(waiting_poll) do
        if not core.get_player_by_name(name) then
            waiting_poll[name] = nil
            pending_auth[name] = nil
            join_seq[name] = nil
            waiting_intro_sent[name] = nil
        else
            bridge_dbg.logf("session", "poll_waiting_sessions player=%s", name)
            request_session_join(name, { granted_chat = true })
        end
    end
    core.after(5, poll_waiting_sessions)
end

-- Solid spawn pad for singlenode/void worlds — created once, never rebuilt.
-- Re-placing every restart wiped player builds around spawn (stone pad + air column).
local function ensure_spawn_platform()
    if core.settings:get_bool("mcc_bridge.spawn_platform") ~= true then
        return
    end
    local marker = storage:get_string("spawn_platform_v1")
    if marker and marker ~= "" then
        core.log(
            "action",
            "[mcc_bridge] spawn platform already initialized (" .. marker .. "), keeping world"
        )
        return
    end

    local y_floor = 0
    local y_spawn = 4
    local radius = 8
    local minp = { x = -radius, y = y_floor, z = -radius }
    local maxp = { x = radius, y = y_floor + 1, z = radius }
    local node_name = "default:stone"
    if not core.registered_nodes[node_name] then
        node_name = "mapgen_stone"
    end
    local rim_name = "default:obsidian"
    if not core.registered_nodes[rim_name] then
        rim_name = node_name
    end
    core.emerge_area(minp, maxp, function(_, _, calls_remaining)
        if calls_remaining and calls_remaining > 0 then
            return
        end
        -- Another emerge callback may have finished first; do not overwrite builds.
        local again = storage:get_string("spawn_platform_v1")
        if again and again ~= "" then
            return
        end
        local placed = 0
        for x = -radius, radius do
            for z = -radius, radius do
                core.set_node({ x = x, y = y_floor, z = z }, { name = rim_name })
                core.set_node({ x = x, y = y_floor + 1, z = z }, { name = node_name })
                placed = placed + 2
            end
        end
        -- Clear a few air blocks above so spawn is not inside solid (first init only).
        for x = -1, 1 do
            for z = -1, 1 do
                for y = y_floor + 2, y_spawn + 2 do
                    core.set_node({ x = x, y = y, z = z }, { name = "air" })
                end
            end
        end
        storage:set_string("spawn_platform_v1", "stone_v2")
        core.log(
            "action",
            "[mcc_bridge] spawn platform created once node="
                .. node_name
                .. " placed="
                .. tostring(placed)
                .. " spawn_y="
                .. tostring(y_spawn)
        )
    end)
end

local PLAN_HOLO_GROUP = "mcc_plan_holo"

local function node_was_plan_hologram(nodename)
    if not nodename or nodename == "" or nodename == "air" then
        return false
    end
    return core.get_item_group(nodename, PLAN_HOLO_GROUP) > 0
        or nodename:sub(1, 9) == "mcc_plan:"
end

local function install_cart_place_audit()
    core.register_on_placenode(function(pos, newnode, _placer, oldnode, itemstack, _)
        if not _placer or not _placer:is_player() or not pos then
            return
        end
        local newname = (newnode and newnode.name) or ""
        local wield = (itemstack and itemstack:get_name()) or ""
        if wield:sub(1, 6) ~= "carts:" and newname:sub(1, 6) ~= "carts:" then
            return
        end
        local name = _placer:get_player_name()
        local oldname = (oldnode and oldnode.name) or "?"
        local on_holo = node_was_plan_hologram(oldname)
        local px = math.floor(pos.x + 0.5)
        local py = math.floor(pos.y + 0.5)
        local pz = math.floor(pos.z + 0.5)
        local mode = get_stored_mode(name)
        local member_in_build = false
        if mode == "build" or mode == "plan" then
            member_in_build = not build_mode_is_protected(pos, name)
        end
        core.log(
            "action",
            "[mcc_bridge] place_cart player="
                .. name
                .. " mode="
                .. mode
                .. " pos="
                .. tostring(px)
                .. ","
                .. tostring(py)
                .. ","
                .. tostring(pz)
                .. " old="
                .. oldname
                .. " new="
                .. newname
                .. " wield="
                .. wield
                .. " on_holo="
                .. tostring(on_holo)
                .. " build_allowed="
                .. tostring(member_in_build)
                .. " p2="
                .. tostring(newnode and newnode.param2 or 0)
        )
        if bridge_dbg.debug_enabled("place") then
            bridge_dbg.logf(
                "place",
                "place_cart detail wield_wear=%s wield_count=%s old_p2=%s",
                tostring(itemstack and itemstack:get_wear() or 0),
                tostring(itemstack and itemstack:get_count() or 0),
                tostring(oldnode and oldnode.param2 or 0)
            )
        end
    end)
end

core.register_on_mods_loaded(function()
    mod_availability.log_partner_mods()
    install_play_mode_world_protection()
    install_cart_place_audit()
    mcc_bridge.install_purchase_meta_bridge(api_post)
    install_direct_dig_to_inventory()
    -- Always ensure void worlds have a landing pad (independent of HTTP).
    --RR disabled    core.after(1, ensure_spawn_platform)

    -- Re-apply freeze: other mods may reset physics_override.
    -- Also tick region outline particles / enter hints.
    core.register_globalstep(function(dtime)
        for _, player in ipairs(core.get_connected_players()) do
            local name = player:get_player_name()
            if should_freeze_movement(name) then
                set_player_frozen(player, true)
            end
        end
        if region_outline and region_outline.tick then
            region_outline.tick(dtime)
        end
    end)

    if not http then
        core.log("error", "[mcc_bridge] enable secure.http_mods = mcc_bridge")
        return
    end
    -- Defer first heartbeat: get_connected_players is deprecated during mod load.
    local interval = math.max(5, CFG.heartbeat_seconds)
    core.after(1, function()
        heartbeat()
        refresh_regions_from_api()
        refresh_vehicle_ticket_costs_from_api()
        local function loop()
            heartbeat()
            core.after(interval, loop)
        end
        core.after(interval, loop)
        -- Periodic catalog refresh so Admin edits never leave ghost outlines.
        local function regions_loop()
            refresh_regions_from_api()
            core.after(20, regions_loop)
        end
        core.after(20, regions_loop)
        local function vehicle_costs_loop()
            refresh_vehicle_ticket_costs_from_api()
            core.after(60, vehicle_costs_loop)
        end
        core.after(60, vehicle_costs_loop)
        local backup_secs = CFG.inventory_backup_sync_seconds
        if backup_secs and backup_secs > 0 then
            local backup_interval = math.max(15, backup_secs)
            local function inv_backup_loop()
                run_inventory_backup_sync()
                core.after(backup_interval, inv_backup_loop)
            end
            core.after(backup_interval, inv_backup_loop)
        end
    end)
    core.after(5, poll_waiting_sessions)
    local mp_boot = mcc_plan_api()
    if mp_boot and mp_boot.set_api_post then
        mp_boot.set_api_post(api_post)
    end
    core.log(
        "action",
        "[mcc_bridge] loaded server_id="
            .. CFG.server_id
            .. " mod_version=5 shop_ui=hardcoded_de"
            .. " inv_backup_sync_s="
            .. tostring(CFG.inventory_backup_sync_seconds or 0)
            .. " debug="
            .. bridge_dbg.channel_summary()
    )
end)

-- Only Django-provisioned accounts may connect (see auth_handler.lua).
core.register_on_prejoinplayer(function(name, _ip)
    if not name or name == "" then
        return "Invalid name"
    end
    if not mcc_auth.is_provisioned(name) then
        return mcc_auth.MSG_NO_REGISTRATION
    end
end)

core.register_on_joinplayer(function(player)
    local name = player:get_player_name()
    bridge_dbg.logf("session", "on_joinplayer player=%s pending_auth=true", name)
    -- Strip world-file leftovers immediately; Django inventory is applied only
    -- after session freigabe (wait=false).
    clear_player_inventories(player)
    core.set_player_privs(name, { shout = true })
    storage:set_string("mode_" .. name, "play")
    -- Freeze until session freigabe (same feel as pause) — no running ahead.
    pending_auth[name] = true
    set_player_frozen(player, true)
    -- Rescue players stuck in singlenode void from a previous fall.
    local pos = player:get_pos()
    if pos and pos.y < -32 then
        player:set_pos({ x = 0, y = 4, z = 0 })
        core.chat_send_player(name, "Zum Spawn zurückgesetzt / Reset to spawn")
    end
    api_post("/api/luanti/auth/check/", { player = name }, function(ok, data)
        if not ok or not data or not data.allowed then
            pending_auth[name] = nil
            bridge_dbg.logf(
                "session",
                "auth/check denied player=%s ok=%s allowed=%s",
                name,
                tostring(ok),
                tostring(data and data.allowed)
            )
            core.kick_player(name, mcc_auth.MSG_NOT_AUTHORIZED)
            return
        end
        bridge_dbg.logf("session", "auth/check ok player=%s → session/join", name)
        request_session_join(name)
    end)
end)

core.register_on_player_inventory_action(function(player, action, inventory, info)
    if not player or not inventory then
        return
    end
    if type(info) == "table" and info.listname and info.listname ~= "main" then
        return
    end
    schedule_inventory_sync(player)
end)

core.register_on_leaveplayer(function(player)
    local name = player:get_player_name()
    inv_sync_after[name] = nil
    inv_backup_last_sig[name] = nil
    waiting_poll[name] = nil
    pending_auth[name] = nil
    join_seq[name] = nil
    join_in_flight[name] = nil
    join_resync_after[name] = nil
    waiting_intro_sent[name] = nil
    clear_mcc_box_hud(name)
    if motion_arena and motion_arena.clear_motion_player_drive then
        motion_arena.clear_motion_player_drive(name)
    end
    clear_stored_session_id(name)
    if region_outline and region_outline.clear_player then
        region_outline.clear_player(name)
    end
    if mcc_bridge.shop_gui_on_leave then
        mcc_bridge.shop_gui_on_leave(name)
    end
    post_session_leave(player, name)
end)

-- Hard stop/restart: attempt leave before process exit (best-effort HTTP).
core.register_on_shutdown(function()
    core.log(
        "action",
        "[mcc_bridge] server_shutdown players="
            .. tostring(#core.get_connected_players())
    )
    for _, player in ipairs(core.get_connected_players()) do
        local name = player:get_player_name()
        waiting_poll[name] = nil
        pending_auth[name] = nil
        if mcc_bridge.shop_gui_on_leave then
            mcc_bridge.shop_gui_on_leave(name)
        end
        post_session_leave(player, name)
    end
end)

-- Re-fetch session/join from Django (fix desync after Admin freigabe).
core.register_chatcommand("mccsession", {
    description = S("Re-request MCC session join from the server"),
    func = function(name)
        waiting_intro_sent[name] = nil
        request_session_join(name, { granted_chat = true })
        return true
    end,
})

-- Open graphical shop (Buy / Sell formspec).
core.register_chatcommand("mccshop", {
    description = S("Open the MCC shop window"),
    func = function(name)
        if mcc_bridge.open_shop_gui then
            mcc_bridge.open_shop_gui(name)
        else
            core.chat_send_player(name, S("Shop GUI unavailable"))
        end
        return true
    end,
})

-- Text catalog fallback for operators / debugging.
core.register_chatcommand("mccshop_list", {
    description = S("List MCC shop items in chat"),
    func = function(name)
        api_post("/api/luanti/shop/catalog/", { player = name }, function(ok, data)
            if not ok or not data then
                core.chat_send_player(name, S("Shop offline"))
                return
            end
            for _, cat in ipairs(data.categories or {}) do
                core.chat_send_player(name, "[" .. (cat.name or "?") .. "]")
                for _, item in ipairs(cat.items or {}) do
                    core.chat_send_player(
                        name,
                        string.format(
                            "  #%s %s = %s Velos",
                            tostring(item.id),
                            item.display_name or item.item_name,
                            tostring(item.buy_price_velos)
                        )
                    )
                end
            end
            core.chat_send_player(name, S("Buy: /mccbuy <id> [qty]  |  Sell: /mccsell <id> [qty]"))
        end)
        return true
    end,
})

core.register_chatcommand("mccbuy", {
    params = "<item_id> [qty]",
    description = S("Buy a shop item for Velos"),
    func = function(name, param)
        local id, qty = param:match("^(%d+)%s*(%d*)$")
        id = tonumber(id)
        qty = tonumber(qty) or 1
        if not id then
            return false, "Usage: /mccbuy <id> [qty]"
        end
        local tx = name .. "-" .. tostring(os.time()) .. "-" .. tostring(id)
        local planning = get_stored_mode(name) == "plan"
        api_post("/api/luanti/shop/buy/", {
            player = name,
            item_id = id,
            quantity = qty,
            client_tx_id = tx,
            planning = planning,
        }, function(ok, data)
            if not ok or not data or not data.ok then
                local err = (data and data.error) or "buy_failed"
                core.chat_send_player(name, S("Buy failed: @1", tostring(err)))
                return
            end
            local player = core.get_player_by_name(name)
            if player and data.grant then
                local inv = player:get_inventory()
                for _, g in ipairs(data.grant) do
                    local stack = ItemStack((g.item_name or "") .. " " .. tostring(g.count or 1))
                    if type(g.meta) == "table" and mcc_bridge.apply_purchase_grant_meta then
                        stack = mcc_bridge.apply_purchase_grant_meta(stack, g)
                    end
                    if mcc_bridge.remember_loose_purchase_meta and type(g.meta) == "table" then
                        mcc_bridge.remember_loose_purchase_meta(name, { stack:get_name() }, g.meta)
                    end
                    inv:add_item("main", stack)
                end
            end
            core.chat_send_player(name, S("Velos: @1", tostring(data.velos_spendable or "?")))
        end)
        return true
    end,
})

local function count_item_in_main(inv, item_name)
    local total = 0
    if not inv or not item_name or item_name == "" then
        return 0
    end
    for i = 1, inv:get_size("main") do
        local stack = inv:get_stack("main", i)
        if stack:get_name() == item_name then
            total = total + stack:get_count()
        end
    end
    return total
end

local function take_item_from_main(inv, item_name, count)
    local left = tonumber(count) or 0
    if left <= 0 then
        return true
    end
    for i = 1, inv:get_size("main") do
        if left <= 0 then
            break
        end
        local stack = inv:get_stack("main", i)
        if stack:get_name() == item_name then
            local n = stack:get_count()
            local remove = math.min(n, left)
            stack:take_item(remove)
            inv:set_stack("main", i, stack)
            left = left - remove
        end
    end
    return left <= 0
end

core.register_chatcommand("mccsell", {
    params = "<item_id> [qty]",
    description = S("Sell a bought shop item for Velos"),
    func = function(name, param)
        local id, qty = param:match("^(%d+)%s*(%d*)$")
        id = tonumber(id)
        qty = tonumber(qty) or 1
        if not id then
            return false, "Usage: /mccsell <id> [qty]"
        end
        local player = core.get_player_by_name(name)
        if not player then
            return false, "Player offline"
        end
        local inv = player:get_inventory()
        if not inv then
            return false, "No inventory"
        end
        -- Resolve item_name from catalog, then take from inv before API credit.
        api_post("/api/luanti/shop/catalog/", {}, function(ok, cat)
            if not ok or not cat then
                core.chat_send_player(name, S("Shop offline"))
                return
            end
            local item_name = nil
            for _, c in ipairs(cat.categories or {}) do
                for _, item in ipairs(c.items or {}) do
                    if tonumber(item.id) == id then
                        item_name = item.item_name
                        break
                    end
                end
                if item_name then
                    break
                end
            end
            if not item_name then
                core.chat_send_player(name, S("Unknown shop item id"))
                return
            end
            local need = math.max(1, qty)
            if count_item_in_main(inv, item_name) < need then
                core.chat_send_player(name, S("Not enough items in inventory"))
                return
            end
            if not take_item_from_main(inv, item_name, need) then
                core.chat_send_player(name, S("Could not remove items from inventory"))
                return
            end
            local tx = name .. "-sell-" .. tostring(os.time()) .. "-" .. tostring(id)
            api_post("/api/luanti/shop/sell/", {
                player = name,
                item_id = id,
                quantity = qty,
                client_tx_id = tx,
            }, function(ok2, data)
                if not ok2 or not data or not data.ok then
                    -- Restore items if sell rejected (e.g. no purchase credit).
                    inv:add_item("main", ItemStack(item_name .. " " .. tostring(need)))
                    local err = (data and data.error) or "sell_failed"
                    core.chat_send_player(name, S("Sell failed: @1", tostring(err)))
                    return
                end
                core.chat_send_player(
                    name,
                    "Verkauf +"
                        .. tostring(data.refunded or "?")
                        .. " Velos, Stand: "
                        .. tostring(data.velos_spendable or "?")
                )
            end)
        end)
        return true
    end,
})

ws_queue.start_globalstep(apply_bridge_commands)

-- ESP/MQTT player-drive moves via add_velocity only; player_api walk/stand is WASD-only.
-- Force walk while driving on foot. Do NOT let default globalstep flip stand↔walk every
-- tick (that restarts the mesh animation → twitch). Use model default anim speed (30).
core.register_on_mods_loaded(function()
    if not player_api or type(player_api.globalstep) ~= "function" then
        return
    end
    if not motion_arena or not motion_arena.is_motion_player_drive then
        return
    end

    local old_globalstep = player_api.globalstep
    local drive_anim_active = {} -- player_name -> true while local anim suspended for drive
    local none = { x = 0, y = 0 }

    local function model_anim_speed(player)
        local data = player_api.get_animation and player_api.get_animation(player)
        local model_name = data and data.model
        local model = model_name and player_api.registered_models and player_api.registered_models[model_name]
        return (model and model.animation_speed) or 30
    end

    local function restore_local_animation(player)
        if not player or not player.set_local_animation then
            return
        end
        local data = player_api.get_animation and player_api.get_animation(player)
        local model_name = data and data.model
        local model = model_name and player_api.registered_models and player_api.registered_models[model_name]
        if not model or not model.animations then
            return
        end
        local a = model.animations
        player:set_local_animation(
            a.stand,
            a.walk,
            a.mine,
            a.walk_mine,
            model.animation_speed or 30
        )
    end

    local function suspend_local_animation(player)
        if player and player.set_local_animation then
            player:set_local_animation(none, none, none, none, 1)
        end
    end

    local function want_drive_walk(player, name)
        if not motion_arena.is_motion_player_drive(name) then
            return false
        end
        -- Never hijack attach/anim while seated (cars/bikes need free controls).
        if player.get_attach and player:get_attach() then
            return false
        end
        if player_api.player_attached and player_api.player_attached[name] then
            return false
        end
        local speed_eps = 0.04
        if motion_arena.get_drive_speed_stop_eps then
            speed_eps = motion_arena.get_drive_speed_stop_eps()
        end
        if motion_arena.get_player_drive_speed(name) <= speed_eps then
            return false
        end
        local mode = "walk"
        if motion_arena.get_player_drive_mode then
            mode = motion_arena.get_player_drive_mode(name) or "walk"
        end
        return mode == "walk"
    end

    function player_api.globalstep(dtime)
        -- Mark ESP walkers as attached for one step so default logic skips stand/walk.
        local skipped = {}
        for _, player in ipairs(core.get_connected_players()) do
            local name = player:get_player_name()
            if want_drive_walk(player, name) and not (player_api.player_attached and player_api.player_attached[name]) then
                player_api.player_attached[name] = true
                skipped[name] = player
            end
        end

        old_globalstep(dtime)

        for name, player in pairs(skipped) do
            -- If the player mounted a vehicle during this step, keep vehicle attach flag.
            if player.get_attach and player:get_attach() then
                player_api.player_attached[name] = true
                drive_anim_active[name] = nil
                restore_local_animation(player)
            else
                player_api.player_attached[name] = false
                local anim_speed = model_anim_speed(player)
                if not drive_anim_active[name] then
                    suspend_local_animation(player)
                end
                if player_api.set_animation then
                    player_api.set_animation(player, "walk", anim_speed)
                end
                if not drive_anim_active[name] then
                    suspend_local_animation(player)
                end
                drive_anim_active[name] = true
            end
        end

        for name, _ in pairs(drive_anim_active) do
            if not skipped[name] then
                drive_anim_active[name] = nil
                local player = core.get_player_by_name(name)
                if player then
                    if player_api.set_animation then
                        player_api.set_animation(player, "stand")
                    end
                    restore_local_animation(player)
                end
            end
        end
    end
end)

dofile(modpath .. "/api/http_note.lua")
