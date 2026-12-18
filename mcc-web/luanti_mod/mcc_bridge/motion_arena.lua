-- Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
-- SPDX-License-Identifier: AGPL-3.0-or-later
-- Arena carts: spawn, clear, drive from CART_COMMAND / MOTION_TICK.
-- Drive sets speed along carts rail direction; carts on_step follows curves.

local M = {}

local entities_by_device = {} -- device_id -> ObjectRef
local entities_by_lane = {} -- lane_id -> ObjectRef
-- Personal steering HUD (not arena race board): device -> Luanti login
local player_login_by_device = {} -- device_id -> player_name
local steering_hud_ids = {} -- player_name -> hud id
local last_steering_deg = {} -- player_name -> number
-- preferred lane hint only (not a straight-line integrator)
local preferred_dir = {} -- key -> {x,y,z}
-- Last accepted forward course (follows curves; rejects 180° slope rollbacks).
local course_dir = {} -- key -> {x,y,z}
-- Smoothed applied speed (m/s) so MQTT target drops do not hard-stop the cart.
local applied_speed = {} -- key -> number
local applied_speed_t = {} -- key -> last update monotonic seconds
-- Handbrake: hold cart still on slopes during pedaling pauses (no MQTT / speed≈0).
local handbrake = {} -- key -> true
local last_drive_t = {} -- key -> monotonic seconds of last MOTION_TICK/drive
local zero_target_streak = {} -- key -> consecutive near-zero MQTT targets

-- Max change of applied speed (m/s^2): faster on accel, gentler coast down.
local SPEED_SLEW_UP = 10.0
local SPEED_SLEW_DOWN = 2.2
-- Faster stop when MQTT reports 0 (pause), without waiting for long coast.
local SPEED_SLEW_BRAKE = 14.0
local SPEED_STOP_EPS = 0.04
-- MQTT silent: only then hold (must be > ESP interval + jitter; avoid mid-ride jerks).
local HAND_BRAKE_STALE_S = 1.25
-- Consecutive zero-speed ticks before snapping handbrake (filters single dropouts).
local HAND_BRAKE_ZERO_STREAK = 2
-- On stale MQTT while still moving fast: decay instead of hard stop.
local HAND_BRAKE_STALE_SNAP_MPS = 0.6

local function vec_normalize(v)
    local len = vector.length(v)
    if len < 0.001 then
        return { x = 1, y = 0, z = 0 }
    end
    return vector.multiply(v, 1.0 / len)
end

local function horiz_dot(a, b)
    return (tonumber(a.x) or 0) * (tonumber(b.x) or 0)
        + (tonumber(a.z) or 0) * (tonumber(b.z) or 0)
end

local function now_s()
    return core.get_us_time() / 1e6
end

local function hold_cart_still(obj, key)
    if not obj then
        return
    end
    pcall(function()
        obj:set_velocity({ x = 0, y = 0, z = 0 })
        obj:set_acceleration({ x = 0, y = 0, z = 0 })
        local lua = obj:get_luaentity()
        if lua then
            lua.punched = false
            lua.velocity = { x = 0, y = 0, z = 0 }
            -- Keep facing course so the next pedal impulse climbs again.
            local course = (key and course_dir[key]) or (key and preferred_dir[key])
            if course and not vector.equals(course, { x = 0, y = 0, z = 0 }) then
                lua.old_dir = {
                    x = course.x or 0,
                    y = 0,
                    z = course.z or 0,
                }
            end
        end
    end)
end

local function engage_handbrake(key, obj)
    if key then
        handbrake[key] = true
        applied_speed[key] = 0
    end
    hold_cart_still(obj, key)
end

local function release_handbrake(key)
    if key then
        handbrake[key] = nil
        zero_target_streak[key] = nil
    end
end

--- Pick drive heading: follow rails/curves via old_dir, but never keep a
--- reversed heading after rolling back down a slope (new impulses must climb).
local function resolve_drive_heading(key, hint, lua, obj)
    local course = hint
    if key and course_dir[key] then
        course = course_dir[key]
    end
    local heading = course
    if lua and lua.old_dir and not vector.equals(lua.old_dir, { x = 0, y = 0, z = 0 }) then
        heading = lua.old_dir
    else
        local vel_now = obj:get_velocity()
        if vel_now and (math.abs(vel_now.x) + math.abs(vel_now.z)) > 0.05 then
            heading = carts and carts.velocity_to_dir and carts:velocity_to_dir(vel_now) or course
        end
    end
    -- Axis-aligned rails: 90° turns have dot≈0 (keep); 180° reverse has dot<0 (reject).
    if horiz_dot(heading, course) < 0 then
        heading = course
    elseif key then
        course_dir[key] = vec_normalize({
            x = heading.x or 0,
            y = 0,
            z = heading.z or 0,
        })
    end
    return heading
end

local function as_xyz(v, default)
    default = default or { x = 1, y = 0, z = 0 }
    if type(v) ~= "table" then
        return { x = default.x, y = default.y, z = default.z }
    end
    if v.x ~= nil then
        return {
            x = tonumber(v.x) or default.x,
            y = tonumber(v.y) or default.y,
            z = tonumber(v.z) or default.z,
        }
    end
    if #v >= 3 then
        return {
            x = tonumber(v[1]) or default.x,
            y = tonumber(v[2]) or default.y,
            z = tonumber(v[3]) or default.z,
        }
    end
    return { x = default.x, y = default.y, z = default.z }
end

local function find_entity(ref)
    if not ref then
        return nil
    end
    if type(ref) == "userdata" and ref.get_luaentity then
        return ref
    end
    return nil
end

local function entity_name_of(obj)
    if not obj then
        return ""
    end
    if obj.get_entity_name then
        local n = obj:get_entity_name()
        if n and n ~= "" then
            return tostring(n)
        end
    end
    local ok, lua = pcall(function()
        return obj:get_luaentity()
    end)
    if ok and lua and lua.name then
        return tostring(lua.name)
    end
    return ""
end

local function is_target_cart(obj, allowed)
    local name = entity_name_of(obj)
    if name == "" then
        return false
    end
    return allowed[name] == true
end

local function remove_ref(ref)
    local ent = find_entity(ref)
    if ent then
        pcall(function()
            ent:remove()
        end)
    end
end

local function collect_centers_from_tracked()
    local centers = {}
    local function add_from(map)
        for _, ref in pairs(map) do
            local ent = find_entity(ref)
            if ent and ent.get_pos then
                local pos = ent:get_pos()
                if pos then
                    centers[#centers + 1] = pos
                end
            end
        end
    end
    add_from(entities_by_device)
    add_from(entities_by_lane)
    return centers
end

local function centers_from_cmd(cmd)
    local centers = {}
    local positions = cmd.positions
    if type(positions) ~= "table" then
        return centers
    end
    for _, pos in ipairs(positions) do
        centers[#centers + 1] = as_xyz(pos, { x = 0, y = 0, z = 0 })
    end
    return centers
end

local function allowed_entity_names(cmd)
    local allowed = { ["carts:cart"] = true }
    local single = tostring(cmd.entity_name or "")
    if single ~= "" then
        allowed[single] = true
    end
    if type(cmd.entity_names) == "table" then
        for _, name in ipairs(cmd.entity_names) do
            local n = tostring(name or "")
            if n ~= "" then
                allowed[n] = true
            end
        end
    end
    return allowed
end

local function pos_in_aabb(pos, minp, maxp)
    if not pos or not minp or not maxp then
        return false
    end
    return pos.x >= minp.x
        and pos.x <= maxp.x
        and pos.y >= minp.y
        and pos.y <= maxp.y
        and pos.z >= minp.z
        and pos.z <= maxp.z
end

local function parse_aabb(cmd)
    local raw = cmd and cmd.aabb
    if type(raw) ~= "table" then
        return nil
    end
    local raw_min = raw.min or raw[1]
    local raw_max = raw.max or raw[2]
    if type(raw_min) ~= "table" or type(raw_max) ~= "table" then
        return nil
    end
    local amin = as_xyz(raw_min, { x = 0, y = 0, z = 0 })
    local amax = as_xyz(raw_max, { x = 0, y = 0, z = 0 })
    local minp = {
        x = math.min(amin.x, amax.x),
        y = math.min(amin.y, amax.y),
        z = math.min(amin.z, amax.z),
    }
    local maxp = {
        x = math.max(amin.x, amax.x),
        y = math.max(amin.y, amax.y),
        z = math.max(amin.z, amax.z),
    }
    return { min = minp, max = maxp }
end

local function aabb_grid_centers(minp, maxp, step)
    step = math.max(4, tonumber(step) or 24)
    local centers = {}
    local function add(x, y, z)
        centers[#centers + 1] = { x = x, y = y, z = z }
    end
    local x = minp.x
    while x <= maxp.x + 1e-6 do
        local y = minp.y
        while y <= maxp.y + 1e-6 do
            local z = minp.z
            while z <= maxp.z + 1e-6 do
                add(x, y, z)
                z = z + step
            end
            y = y + step
        end
        x = x + step
    end
    -- Always include corners and center so thin volumes still get coverage.
    add(minp.x, minp.y, minp.z)
    add(maxp.x, minp.y, minp.z)
    add(minp.x, maxp.y, minp.z)
    add(maxp.x, maxp.y, minp.z)
    add(minp.x, minp.y, maxp.z)
    add(maxp.x, minp.y, maxp.z)
    add(minp.x, maxp.y, maxp.z)
    add(maxp.x, maxp.y, maxp.z)
    add((minp.x + maxp.x) * 0.5, (minp.y + maxp.y) * 0.5, (minp.z + maxp.z) * 0.5)
    return centers
end

local function is_mcc_arena_cart(obj)
    local ok, lua = pcall(function()
        return obj:get_luaentity()
    end)
    return ok and lua and lua.mcc_arena == true
end

local function sweep_carts_near(centers, radius, allowed, aabb_filter, opts)
    opts = opts or {}
    local keep_arena = opts.keep_arena == true
    local removed = 0
    local seen = {}
    for _, center in ipairs(centers) do
        local objs = core.get_objects_inside_radius(center, radius) or {}
        for _, obj in ipairs(objs) do
            if is_target_cart(obj, allowed) then
                local pos = obj.get_pos and obj:get_pos() or nil
                local skip = aabb_filter
                    and pos
                    and not pos_in_aabb(pos, aabb_filter.min, aabb_filter.max)
                -- Neighboring lanes are < clear_radius apart; do not wipe carts
                -- already claimed by a previous spawn in the same Init batch.
                if keep_arena and is_mcc_arena_cart(obj) then
                    skip = true
                end
                if not skip then
                    local id = tostring(obj)
                    if not seen[id] then
                        seen[id] = true
                        pcall(function()
                            obj:remove()
                        end)
                        removed = removed + 1
                    end
                end
            end
        end
    end
    return removed
end

local function player_sweep_centers()
    local centers = {}
    for _, player in ipairs(core.get_connected_players() or {}) do
        local pos = player:get_pos()
        if pos then
            centers[#centers + 1] = pos
        end
    end
    return centers
end

local function state_key(device_id, lane_id)
    if device_id and device_id ~= "" then
        return "d:" .. device_id
    end
    if lane_id and lane_id ~= "" then
        return "l:" .. lane_id
    end
    return nil
end

local function is_rail_at(pos)
    if carts and carts.is_rail then
        return carts:is_rail(pos)
    end
    local node = core.get_node(pos)
    return core.get_item_group(node.name, "rail") > 0
end

local function find_rail_near(pos, max_r)
    max_r = max_r or 3
    local base = {
        x = math.floor((pos.x or 0) + 0.5),
        y = math.floor((pos.y or 0) + 0.5),
        z = math.floor((pos.z or 0) + 0.5),
    }
    for r = 0, max_r do
        for dy = -1, 1 do
            for dx = -r, r do
                for dz = -r, r do
                    if r == 0 or math.abs(dx) == r or math.abs(dz) == r then
                        local p = { x = base.x + dx, y = base.y + dy, z = base.z + dz }
                        if is_rail_at(p) then
                            return p
                        end
                    end
                end
            end
        end
    end
    return nil
end

local function railtype_at(pos)
    local node = core.get_node(pos)
    return core.get_item_group(node.name, "connect_to_raillike")
end

local function ensure_cart_rail_state(obj, lua, hint_dir)
    local pos = obj:get_pos()
    if not pos then
        return nil
    end
    local rail_pos = vector.round(pos)
    if not is_rail_at(rail_pos) then
        local found = find_rail_near(pos, 2)
        if found then
            rail_pos = found
            pcall(function()
                obj:set_pos(rail_pos)
            end)
            pos = rail_pos
        end
    end
    if lua then
        if not lua.railtype or lua.railtype == 0 then
            lua.railtype = railtype_at(rail_pos)
        end
        if not lua.old_dir or vector.equals(lua.old_dir, { x = 0, y = 0, z = 0 }) then
            lua.old_dir = hint_dir or { x = 1, y = 0, z = 0 }
        end
    end
    return pos
end

local function rail_direction_at(pos, hint, railtype)
    if not (carts and carts.get_rail_direction) then
        return hint
    end
    local dir = carts:get_rail_direction(pos, hint, nil, nil, railtype)
    if dir and not vector.equals(dir, { x = 0, y = 0, z = 0 }) then
        return dir
    end
    -- Try opposite horizontal direction (spawn facing wrong way).
    local back = { x = -(hint.x or 0), y = 0, z = -(hint.z or 0) }
    dir = carts:get_rail_direction(pos, back, nil, nil, railtype)
    if dir and not vector.equals(dir, { x = 0, y = 0, z = 0 }) then
        return dir
    end
    return nil
end

local function max_cart_speed()
    if carts and carts.speed_max then
        return tonumber(carts.speed_max) or 7
    end
    return 7
end

function M.clear_all(cmd)
    cmd = cmd or {}
    local allowed = allowed_entity_names(cmd)
    local radius = tonumber(cmd.radius) or 48
    local aabb = parse_aabb(cmd)
    local aabb_filter = nil
    local centers = centers_from_cmd(cmd)

    if aabb then
        aabb_filter = aabb
        -- Grid the arena cuboid; only remove carts whose position lies inside.
        local grid_step = math.max(8, math.min(radius * 0.75, 32))
        for _, pos in ipairs(aabb_grid_centers(aabb.min, aabb.max, grid_step)) do
            centers[#centers + 1] = pos
        end
    else
        for _, pos in ipairs(collect_centers_from_tracked()) do
            centers[#centers + 1] = pos
        end
        local include_players = cmd.include_players
        if include_players == nil or include_players == true or include_players == "true" then
            for _, pos in ipairs(player_sweep_centers()) do
                centers[#centers + 1] = pos
            end
        end
    end

    -- Always include tracked cart positions (even with AABB — then filtered by bounds).
    if aabb then
        for _, pos in ipairs(collect_centers_from_tracked()) do
            centers[#centers + 1] = pos
        end
    end

    -- Sweep orphans first (while positions of tracked carts are still known), then drop refs.
    local swept = 0
    if #centers > 0 then
        swept = sweep_carts_near(centers, radius, allowed, aabb_filter)
    end

    for key, ref in pairs(entities_by_device) do
        remove_ref(ref)
        entities_by_device[key] = nil
    end
    for key, ref in pairs(entities_by_lane) do
        remove_ref(ref)
        entities_by_lane[key] = nil
    end
    for key in pairs(preferred_dir) do
        preferred_dir[key] = nil
    end
    for key in pairs(course_dir) do
        course_dir[key] = nil
    end
    for key in pairs(applied_speed) do
        applied_speed[key] = nil
        applied_speed_t[key] = nil
    end
    for key in pairs(handbrake) do
        handbrake[key] = nil
    end
    for key in pairs(last_drive_t) do
        last_drive_t[key] = nil
    end
    for key in pairs(zero_target_streak) do
        zero_target_streak[key] = nil
    end

    -- Second pass after removing tracked refs (covers stragglers near same centers).
    if #centers > 0 then
        swept = swept + sweep_carts_near(centers, radius, allowed, aabb_filter)
    end
    local aabb_log = "none"
    if aabb then
        aabb_log = string.format(
            "%.0f,%.0f,%.0f..%.0f,%.0f,%.0f",
            aabb.min.x,
            aabb.min.y,
            aabb.min.z,
            aabb.max.x,
            aabb.max.y,
            aabb.max.z
        )
    end
    core.log(
        "action",
        "[mcc_bridge] cart clear centers="
            .. tostring(#centers)
            .. " radius="
            .. tostring(radius)
            .. " aabb="
            .. aabb_log
            .. " swept="
            .. tostring(swept)
    )
end

function M.spawn_cart(cmd)
    -- Optional arena-wide clear in the same command (Init): avoids clear/spawn
    -- races when clear is a separate WebSocket message.
    if cmd.clear_first == true or cmd.clear_first == "true" or cmd.clear_first == 1 then
        M.clear_all(type(cmd.clear) == "table" and cmd.clear or cmd)
    end

    local lane_id = tostring(cmd.lane_id or "")
    local device_id = tostring(cmd.device_id or lane_id or "lane")
    if entities_by_device[device_id] then
        remove_ref(entities_by_device[device_id])
        entities_by_device[device_id] = nil
    end
    if lane_id ~= "" and entities_by_lane[lane_id] then
        remove_ref(entities_by_lane[lane_id])
        entities_by_lane[lane_id] = nil
    end

    local pos = cmd.pos or cmd.start
    if type(pos) ~= "table" then
        core.log("warning", "[mcc_bridge] cart spawn missing pos")
        return
    end
    local raw_pos = as_xyz(pos, { x = 0, y = 3, z = 0 })
    local allowed = allowed_entity_names(cmd)
    -- Orphans only: keep carts from other lanes (starts are ~2 blocks apart).
    sweep_carts_near({ raw_pos }, tonumber(cmd.clear_radius) or 4, allowed, nil, {
        keep_arena = true,
    })

    -- Place on rail node (same as carts craftitem on_place).
    local spawn_pos = find_rail_near(raw_pos, 4) or vector.round(raw_pos)
    local name = tostring(cmd.entity_name or "carts:cart")
    local obj = core.add_entity(spawn_pos, name)
    if not obj then
        core.log("error", "[mcc_bridge] cart spawn failed entity=" .. name)
        return
    end

    local dir = vec_normalize(as_xyz(cmd.direction, { x = 1, y = 0, z = 0 }))
    dir.y = 0
    dir = vec_normalize(dir)

    pcall(function()
        obj:set_velocity({ x = 0, y = 0, z = 0 })
        obj:set_acceleration({ x = 0, y = 0, z = 0 })
        local lua = obj:get_luaentity()
        if lua then
            lua.mcc_arena = true
            lua.mcc_device_id = device_id
            lua.mcc_lane_id = lane_id
            lua.punched = false
            lua.velocity = { x = 0, y = 0, z = 0 }
            lua.old_dir = dir
            lua.old_pos = vector.round(spawn_pos)
            lua.railtype = railtype_at(spawn_pos)
        end
    end)

    entities_by_device[device_id] = obj
    if lane_id ~= "" then
        entities_by_lane[lane_id] = obj
    end
    local key = state_key(device_id, lane_id)
    if key then
        preferred_dir[key] = dir
        course_dir[key] = dir
        applied_speed[key] = 0
        applied_speed_t[key] = now_s()
        last_drive_t[key] = now_s()
        -- Spawned carts stay parked until the first forward MOTION_TICK.
        handbrake[key] = true
    end
    -- Nametag: cyclist name only by default (live metrics go to screen HUD).
    local nametag = tostring(cmd.nametag or cmd.cyclist or "")
    if nametag ~= "" then
        player_login_by_device[device_id] = nametag
        pcall(function()
            obj:set_nametag_attributes({
                text = nametag,
                color = { a = 255, r = 255, g = 255, b = 255 },
                bgcolor = { a = 120, r = 0, g = 0, b = 0 },
            })
        end)
    end
    local on_rail = is_rail_at(spawn_pos)
    core.log(
        "action",
        "[mcc_bridge] cart spawned device="
            .. device_id
            .. " lane="
            .. lane_id
            .. " nametag="
            .. nametag
            .. " pos="
            .. core.pos_to_string(spawn_pos)
            .. " rail="
            .. tostring(on_rail)
    )
end

local function resolve_connected_player_name(login)
    if not login or login == "" then
        return nil
    end
    if core.get_player_by_name(login) then
        return login
    end
    local want = string.lower(login)
    for _, p in ipairs(core.get_connected_players()) do
        local n = p:get_player_name()
        if string.lower(n) == want then
            return n
        end
    end
    return nil
end

local function steering_chevron_line(deg)
    local raw = tonumber(deg) or 0
    -- Snap near zero (matches firmware null hysteresis ~2°).
    if math.abs(raw) < 2.0 then
        raw = 0
    end
    local mag = math.abs(raw)
    local level = 0
    if mag >= 25 then
        level = 3
    elseif mag >= 12 then
        level = 2
    elseif mag >= 3 then
        level = 1
    end
    local left = ({ "", "<", "<<", "<<<" })[level + 1]
    local right = ({ "", ">", ">>", ">>>" })[level + 1]
    if raw < 0 then
        right = ""
    elseif raw > 0 then
        left = ""
    else
        left, right = "", ""
    end
    return string.format("%-3s  %5.0f°  %3s", left, raw, right)
end

local function update_steering_hud(player_name, steering_deg)
    local name = resolve_connected_player_name(player_name)
    if not name then
        return
    end
    local player = core.get_player_by_name(name)
    if not player then
        return
    end
    last_steering_deg[name] = tonumber(steering_deg) or 0
    local text = steering_chevron_line(last_steering_deg[name])
    local hid = steering_hud_ids[name]
    if not hid then
        -- Below MCC-Box HUD (y≈0.84): always show angles while box is bound.
        hid = player:hud_add({
            hud_elem_type = "text",
            position = { x = 0.5, y = 0.91 },
            alignment = { x = 0, y = 0 },
            offset = { x = 0, y = 0 },
            text = text,
            number = 0xA0E0FF,
            size = { x = 1.2, y = 1.2 },
            style = 1,
            z_index = 210,
        })
        steering_hud_ids[name] = hid
    else
        player:hud_change(hid, "text", text)
    end
end

function M.clear_steering_hud(player_name)
    local name = resolve_connected_player_name(player_name) or player_name
    if not name or name == "" then
        return
    end
    local hid = steering_hud_ids[name]
    if hid then
        local player = core.get_player_by_name(name)
        if player then
            player:hud_remove(hid)
        end
    end
    steering_hud_ids[name] = nil
    last_steering_deg[name] = nil
    -- Also clear any case-variant keys.
    if player_name and player_name ~= name then
        steering_hud_ids[player_name] = nil
        last_steering_deg[player_name] = nil
    end
end

--- Ensure personal steering HUD exists (does not reset live angle if already shown).
function M.ensure_steering_hud(player_name, steering_deg)
    local name = resolve_connected_player_name(player_name)
    if not name then
        return
    end
    if steering_hud_ids[name] then
        return
    end
    update_steering_hud(name, steering_deg or last_steering_deg[name] or 0)
end

-- Session freigabe: drive player (or attached vehicle) from MQTT motion.
-- Look-yaw via gamma-shaped bicycle kinematics + forward along look.
-- Speed uses the same slew as arena carts (SPEED_SLEW_*) so MQTT pulses feel smooth.
-- add_velocity at ~12 Hz (not move_to: engine anti-cheat "moved too fast" resets).
-- Arena cart motion stays in M.drive below (rails / slew); intentionally separate.
local motion_player_drive = {} -- player_name -> true
local last_player_cmd = {} -- player_name -> {speed_mps, steering_deg, t, server_ts_ms}
local steer_filt = {} -- player_name -> EMA-filtered steering_deg
local player_applied_speed = {} -- player_name -> slewed m/s (arena-style)
local player_motion_accum = 0
local latency_warn_last_t = {} -- player_name -> last warn time

-- Tunables (player drive only; arena carts use their own constants).
local MOTION_SPEED_SCALE = {
    walk = 1.15,
    bike = 1.4,
    car = 1.8,
    train = 1.5,
}
local SPEED_DEADZONE_MPS = 0.08
local STEER_DEADZONE_DEG = 4.0
local STEER_MAX_ANGLE_DEG = 20.0 -- normalize usable bar throw to u in [-1,1]
local STEER_GAMMA = 1.5 -- >1: fine near center, full at rim
local STEER_SMOOTH_ALPHA = 0.35
local WHEELBASE_M = 1.4
local MAX_STEER_RAD = 0.50 -- virtual delta_max (~28°)
local MAX_TURN_RATE_RAD_S = 2.5 -- safety clamp on omega
local MIN_SPEED_FOR_TURN = 0.05 -- no spin-in-place when nearly stopped
local MOTION_CMD_STALE_S = 0.5 -- telemetry timeout → slew target to 0
local LATENCY_WARN_MS = 150
local PLAYER_MOTION_HZ = 12

function M.set_motion_player_drive(player_name, enabled)
    local name = resolve_connected_player_name(player_name) or player_name
    if not name or name == "" then
        return
    end
    -- Clear raw + resolved keys so a case/alias mismatch cannot leave drive stuck on.
    local raw = tostring(player_name or "")
    if enabled then
        motion_player_drive[name] = true
        if raw ~= "" and raw ~= name then
            motion_player_drive[raw] = nil
        end
    else
        motion_player_drive[name] = nil
        if raw ~= "" then
            motion_player_drive[raw] = nil
        end
        last_player_cmd[name] = nil
        steer_filt[name] = nil
        player_applied_speed[name] = nil
        if raw ~= "" and raw ~= name then
            last_player_cmd[raw] = nil
            steer_filt[raw] = nil
            player_applied_speed[raw] = nil
        end
    end
end

function M.clear_motion_player_drive(player_name)
    M.set_motion_player_drive(player_name, false)
end

local function entity_name_of(obj)
    if not obj or not obj.get_luaentity then
        return ""
    end
    local ent = obj:get_luaentity()
    if not ent then
        return ""
    end
    return tostring(ent.name or "")
end

local function detect_motion_mode(player)
    if not player or not player.get_attach then
        return "walk"
    end
    local parent = player:get_attach()
    if not parent then
        return "walk"
    end
    local ename = string.lower(entity_name_of(parent))
    if ename == "" then
        return "car"
    end
    if ename:find("bike", 1, true) or ename:find("bicycle", 1, true) then
        return "bike"
    end
    if ename:find("advtrains", 1, true) or ename:find("carts:", 1, true) or ename:find("train", 1, true) then
        return "train"
    end
    if ename:find("vehicle", 1, true) or ename:find("car", 1, true) or ename:find("auto", 1, true) then
        return "car"
    end
    -- Unknown attachment → treat as generic vehicle
    return "car"
end

--- True while MQTT player-drive is enabled for this login (resolved name).
function M.is_motion_player_drive(player_name)
    local name = resolve_connected_player_name(player_name) or player_name
    if not name or name == "" then
        return false
    end
    return motion_player_drive[name] == true
end

--- Slewed applied horizontal speed (m/s) for ESP/MQTT drive, or 0.
function M.get_player_drive_speed(player_name)
    local name = resolve_connected_player_name(player_name) or player_name
    if not name or name == "" then
        return 0
    end
    return tonumber(player_applied_speed[name]) or 0
end

--- Motion mode for animation gating: walk | bike | car | train.
function M.get_player_drive_mode(player_name)
    local name = resolve_connected_player_name(player_name) or player_name
    if not name or name == "" then
        return "walk"
    end
    local player = core.get_player_by_name(name)
    return detect_motion_mode(player)
end

--- Same epsilon as internal stop/coast (for walk-anim wrappers).
function M.get_drive_speed_stop_eps()
    return SPEED_STOP_EPS
end

local function drive_target_for_player(player)
    if player and player.get_attach then
        local parent = player:get_attach()
        if parent then
            return parent
        end
    end
    return player
end

--- Store latest MQTT sample; motion applied on throttled globalstep.
local function apply_player_motion_from_tick(player_name, cmd)
    local name = resolve_connected_player_name(player_name)
    if not name or not motion_player_drive[name] then
        return
    end
    local server_ts = tonumber(cmd.server_ts_ms)
    if server_ts then
        local age_ms = (now_s() * 1000.0) - server_ts
        if age_ms > LATENCY_WARN_MS then
            local last_w = latency_warn_last_t[name] or 0
            if (now_s() - last_w) >= 2.0 then
                latency_warn_last_t[name] = now_s()
                core.log(
                    "warning",
                    string.format(
                        "[mcc_bridge] motion latency player=%s age_ms=%.0f",
                        name,
                        age_ms
                    )
                )
            end
        end
    end
    last_player_cmd[name] = {
        speed_mps = math.max(0, tonumber(cmd.speed_mps) or 0),
        steering_deg = tonumber(cmd.steering_deg) or 0,
        server_ts_ms = server_ts,
        t = now_s(),
    }
end

local function apply_horizontal_velocity(obj, vx, vz)
    if not obj then
        return
    end
    if obj.add_velocity then
        -- Cancel prior horizontal drift, then apply target (keeps gravity/vertical).
        local cur = obj.get_velocity and obj:get_velocity() or nil
        if cur then
            obj:add_velocity({ x = -cur.x + vx, y = 0, z = -cur.z + vz })
        else
            obj:add_velocity({ x = vx, y = 0, z = vz })
        end
        return
    end
    if obj.set_velocity then
        local cur = obj.get_velocity and obj:get_velocity() or { x = 0, y = 0, z = 0 }
        obj:set_velocity({ x = vx, y = cur.y or 0, z = vz })
    end
end

--- EMA on raw steering_deg (degrees).
local function ema_steering_deg(name, raw_deg)
    local raw = tonumber(raw_deg) or 0
    local prev = steer_filt[name]
    local filt
    if prev == nil then
        filt = raw
    else
        filt = STEER_SMOOTH_ALPHA * raw + (1.0 - STEER_SMOOTH_ALPHA) * prev
    end
    steer_filt[name] = filt
    return filt
end

--- theta_deg → u in [-1,1] with deadzone + max angle, then gamma shaping.
local function shaped_steer_u(theta_deg)
    local mag = math.abs(theta_deg)
    if mag < STEER_DEADZONE_DEG then
        return 0
    end
    local span = STEER_MAX_ANGLE_DEG - STEER_DEADZONE_DEG
    if span < 0.1 then
        span = 0.1
    end
    local u = (mag - STEER_DEADZONE_DEG) / span
    if u > 1 then
        u = 1
    end
    local sign = (theta_deg < 0) and -1 or 1
    return sign * (u ^ STEER_GAMMA)
end

--- Bicycle kinematics: omega = (v/L)*tan(delta); 0 when nearly stopped.
--- Negate for Luanti yaw so +steering_deg (HUD right) turns look right.
local function bike_omega_rad_s(u_shaped, v_mps)
    if v_mps < MIN_SPEED_FOR_TURN then
        return 0
    end
    local delta = u_shaped * MAX_STEER_RAD
    local L = WHEELBASE_M
    if L < 0.1 then
        L = 0.1
    end
    local omega = (v_mps / L) * math.tan(delta)
    if omega > MAX_TURN_RATE_RAD_S then
        omega = MAX_TURN_RATE_RAD_S
    elseif omega < -MAX_TURN_RATE_RAD_S then
        omega = -MAX_TURN_RATE_RAD_S
    end
    return -omega
end

local function wrap_pi(yaw)
    local two_pi = math.pi * 2
    yaw = yaw % two_pi
    if yaw > math.pi then
        yaw = yaw - two_pi
    elseif yaw < -math.pi then
        yaw = yaw + two_pi
    end
    return yaw
end

--- Same slew curve as arena carts (accel fast, coast soft, brake on zero target).
local function slew_applied_speed(prev, target, dt)
    local slowing = target < prev
    local slew = SPEED_SLEW_UP
    if slowing then
        slew = (target < SPEED_STOP_EPS) and SPEED_SLEW_BRAKE or SPEED_SLEW_DOWN
    end
    local max_delta = slew * dt
    local speed = prev
    if math.abs(target - prev) <= max_delta then
        speed = target
    elseif target > prev then
        speed = prev + max_delta
    else
        speed = prev - max_delta
    end
    if speed < SPEED_STOP_EPS then
        speed = 0
    end
    return speed
end

local function apply_player_motion_step(name, dt)
    if not motion_player_drive[name] then
        return
    end
    local cmd = last_player_cmd[name]
    local now = now_s()
    local stale = (not cmd) or ((now - (cmd.t or 0)) > MOTION_CMD_STALE_S)
    if stale and cmd then
        last_player_cmd[name] = nil
        steer_filt[name] = nil
        cmd = nil
    end

    local prev = tonumber(player_applied_speed[name]) or 0
    -- No telemetry and already stopped → nothing to do (keyboard free).
    if stale and prev < SPEED_STOP_EPS then
        player_applied_speed[name] = nil
        return
    end

    local player = core.get_player_by_name(name)
    if not player then
        return
    end

    local mode = detect_motion_mode(player)
    local scale = MOTION_SPEED_SCALE[mode] or MOTION_SPEED_SCALE.walk
    local target_speed = 0
    if cmd then
        target_speed = math.max(0, tonumber(cmd.speed_mps) or 0) * scale
        if target_speed < SPEED_DEADZONE_MPS then
            target_speed = 0
        end
    end

    local speed = slew_applied_speed(prev, target_speed, dt)
    player_applied_speed[name] = speed

    local yaw = player.get_look_horizontal and player:get_look_horizontal() or 0
    -- Look-yaw from bike kinematics while telemetry is fresh (stale → coast, omega=0).
    -- On foot / cars: IMU adjusts look (vehicles-mod cars follow look, not A/D).
    -- Bikes (A/D yaw): do not fight keyboard — yaw applied on entity below only for bike+MQTT.
    if cmd and mode ~= "bike" then
        local theta = ema_steering_deg(name, cmd.steering_deg)
        local u = shaped_steer_u(theta)
        local omega = bike_omega_rad_s(u, speed)
        if omega ~= 0 and player.set_look_horizontal then
            yaw = wrap_pi(yaw + omega * dt)
            player:set_look_horizontal(yaw)
        end
    end

    if speed < SPEED_STOP_EPS then
        if stale then
            player_applied_speed[name] = nil
        end
        return
    end

    local fx = -math.sin(yaw)
    local fz = math.cos(yaw)
    local vx = fx * speed
    local vz = fz * speed

    local target = drive_target_for_player(player)
    apply_horizontal_velocity(target, vx, vz)
    -- Never set_yaw on look-steered cars (vehicles mod): that blocked mouse/A-D feel.
    -- Bike mod uses A/D for yaw — only override when MQTT bike-drive is active.
    if target ~= player and mode == "bike" and target.set_yaw and cmd then
        local theta = ema_steering_deg(name, cmd.steering_deg)
        local u = shaped_steer_u(theta)
        local omega = bike_omega_rad_s(u, speed)
        if omega ~= 0 then
            local eyaw = target.get_yaw and target:get_yaw() or yaw
            target:set_yaw(wrap_pi(eyaw + omega * dt))
        end
    end
end

local function apply_all_player_motion_steps(dt)
    for name, _ in pairs(motion_player_drive) do
        apply_player_motion_step(name, dt)
    end
end

function M.drive(cmd)
    if cmd.drive_enabled == false or cmd.drive_enabled == "false" or cmd.drive_enabled == 0 then
        return
    end
    local device_id = tostring(cmd.device_id or "")
    local lane_id = tostring(cmd.lane_id or "")
    local ref = entities_by_device[device_id]
    if not ref and lane_id ~= "" then
        ref = entities_by_lane[lane_id]
    end
    local obj = find_entity(ref)
    if not obj then
        return
    end

    local key = state_key(device_id, lane_id)
    local hint = (key and preferred_dir[key]) or as_xyz(cmd.direction, { x = 1, y = 0, z = 0 })
    hint = vec_normalize({ x = hint.x, y = 0, z = hint.z })
    if key and cmd.direction ~= nil then
        preferred_dir[key] = hint
    end

    local target = tonumber(cmd.speed_mps) or 0
    local max_speed = max_cart_speed()
    if target > max_speed then
        target = max_speed
    end
    if target < 0 then
        target = 0
    end

    -- Slew applied speed toward MQTT target (gentler when slowing / stopping).
    local now = now_s()
    if key then
        last_drive_t[key] = now
    end
    local prev = 0
    local dt = 0.1
    if key then
        prev = tonumber(applied_speed[key]) or 0
        local last_t = applied_speed_t[key]
        if last_t then
            dt = now - last_t
        end
        applied_speed_t[key] = now
    end
    if dt < 0 then
        dt = 0
    elseif dt > 0.5 then
        dt = 0.5
    end
    local slowing = target < prev
    local slew = SPEED_SLEW_UP
    if slowing then
        -- Snap toward stop faster on intentional zero target; keep gentle coast otherwise.
        slew = (target < SPEED_STOP_EPS) and SPEED_SLEW_BRAKE or SPEED_SLEW_DOWN
    end
    local max_delta = slew * dt
    local speed = prev
    if math.abs(target - prev) <= max_delta then
        speed = target
    elseif target > prev then
        speed = prev + max_delta
    else
        speed = prev - max_delta
    end
    if speed < SPEED_STOP_EPS then
        speed = 0
    end
    if key then
        applied_speed[key] = speed
    end

    local lua = nil
    pcall(function()
        lua = obj:get_luaentity()
    end)
    local pos = ensure_cart_rail_state(obj, lua, hint)
    if not pos then
        return
    end

    -- Pedaling pause / stop: require sustained zero target (or already slewed to rest)
    -- so a single MQTT dropout does not slam the handbrake mid-ride.
    if key then
        if target < SPEED_STOP_EPS then
            zero_target_streak[key] = (tonumber(zero_target_streak[key]) or 0) + 1
        else
            zero_target_streak[key] = 0
        end
    end
    local zero_streak = key and (tonumber(zero_target_streak[key]) or 0) or 0
    local want_brake = speed < SPEED_STOP_EPS
        or (target < SPEED_STOP_EPS and zero_streak >= HAND_BRAKE_ZERO_STREAK)
    if want_brake then
        engage_handbrake(key, obj)
        return
    end
    release_handbrake(key)

    -- Follow curves via cart heading, but reject 180° reverse after slope rollback.
    local heading = resolve_drive_heading(key, hint, lua, obj)

    local railtype = lua and lua.railtype or nil
    local rail_dir = rail_direction_at(pos, heading, railtype)
    if not rail_dir then
        -- Not on a usable rail: do not apply free-space velocity (avoids flying away).
        pcall(function()
            obj:set_velocity({ x = 0, y = 0, z = 0 })
            if lua then
                lua.punched = false
            end
        end)
        return
    end
    -- If rail lookup still points opposite the course (dead-end reverse), flip once.
    local course = (key and course_dir[key]) or hint
    if horiz_dot(rail_dir, course) < 0 then
        local flipped = rail_direction_at(
            pos,
            { x = -(rail_dir.x or 0), y = 0, z = -(rail_dir.z or 0) },
            railtype
        )
        if flipped and horiz_dot(flipped, course) >= 0 then
            rail_dir = flipped
        end
    end

    local vel = vector.multiply(rail_dir, speed)
    pcall(function()
        -- Direct velocity (no punched): carts on_step follows rails/curves and
        -- would ADD punched velocity on top of set_velocity.
        obj:set_velocity(vel)
        if lua then
            lua.punched = false
            lua.velocity = { x = 0, y = 0, z = 0 }
            lua.old_dir = rail_dir
            if not lua.old_pos then
                lua.old_pos = vector.round(pos)
            end
            if not lua.railtype or lua.railtype == 0 then
                lua.railtype = railtype_at(vector.round(pos))
            end
        end
    end)
end

function M.reverse_cart(cmd)
    local device_id = tostring(cmd.device_id or "")
    local lane_id = tostring(cmd.lane_id or "")
    local ref = entities_by_device[device_id]
    if not ref and lane_id ~= "" then
        ref = entities_by_lane[lane_id]
    end
    local obj = find_entity(ref)
    if not obj then
        core.log(
            "warning",
            "[mcc_bridge] cart reverse: no entity device="
                .. device_id
                .. " lane="
                .. lane_id
        )
        return
    end

    local key = state_key(device_id, lane_id)
    local current = (key and course_dir[key])
        or (key and preferred_dir[key])
        or { x = 1, y = 0, z = 0 }
    local flipped = vec_normalize({
        x = -(tonumber(current.x) or 0),
        y = 0,
        z = -(tonumber(current.z) or 0),
    })
    if key then
        preferred_dir[key] = flipped
        course_dir[key] = flipped
        -- Keep last_drive_t fresh so stale handbrake does not immediately re-hold.
        last_drive_t[key] = now_s()
        release_handbrake(key)
    end

    pcall(function()
        local vel = obj:get_velocity() or { x = 0, y = 0, z = 0 }
        local speed = math.abs(tonumber(vel.x) or 0) + math.abs(tonumber(vel.z) or 0)
        obj:set_acceleration({ x = 0, y = 0, z = 0 })
        if speed > 0.05 then
            obj:set_velocity({
                x = -(tonumber(vel.x) or 0),
                y = tonumber(vel.y) or 0,
                z = -(tonumber(vel.z) or 0),
            })
        else
            obj:set_velocity({ x = 0, y = 0, z = 0 })
        end
        local lua = obj:get_luaentity()
        if lua then
            lua.punched = false
            lua.velocity = { x = 0, y = 0, z = 0 }
            lua.old_dir = {
                x = flipped.x or 0,
                y = 0,
                z = flipped.z or 0,
            }
        end
    end)

    core.log(
        "action",
        "[mcc_bridge] cart reverse device="
            .. device_id
            .. " lane="
            .. lane_id
            .. " dir="
            .. string.format("%.0f,%.0f,%.0f", flipped.x or 0, flipped.y or 0, flipped.z or 0)
    )
end

function M.handle_cart_command(cmd)
    local op = tostring(cmd.op or "")
    if op == "clear" then
        M.clear_all(cmd)
        return
    end
    if op == "spawn" then
        M.spawn_cart(cmd)
        return
    end
    if op == "drive" then
        M.drive(cmd)
        return
    end
    if op == "reverse" then
        M.reverse_cart(cmd)
        return
    end
    core.log("action", "[mcc_bridge] cart op=" .. op)
end

-- ---- Lane length measure + race finish state (declared early for sampling) --

local measure_enabled = false
-- blocks = unique rail cells (measure / lane length)
-- steps = traversed rail cells including revisits (timed races / multi-lap)
local measure_lanes = {} -- lane_id -> { visited={}, blocks=0, steps=0, path_m=0, last_pos=nil, last_key=nil, done=false }
local race_lanes = {} -- lane_id -> finish config
local last_lap_at = {} -- lane_id -> monotonic seconds
local last_z = {} -- lane_id -> last z
local was_in_finish = {} -- lane_id -> bool (for band edge)
local lane_armed = {} -- lane_id -> true after leaving finish once (avoids spawn false lap)

local function rail_pos_key(pos)
    local r = vector.round(pos)
    return string.format("%d,%d,%d", r.x, r.y, r.z), r
end

local function ensure_measure_lane(lane_id)
    if lane_id == "" then
        return nil
    end
    local row = measure_lanes[lane_id]
    if not row then
        row = {
            visited = {},
            blocks = 0,
            steps = 0,
            path_m = 0,
            last_pos = nil,
            last_key = nil,
            done = false,
        }
        measure_lanes[lane_id] = row
    end
    return row
end

local function sample_path(lane_id, pos)
    -- Accumulate rail path for measure runs and normal races (1 block ≈ 1 m).
    if not pos then
        return
    end
    lane_id = tostring(lane_id or "")
    if lane_id == "" then
        return
    end
    local tracking = measure_enabled or (race_lanes[lane_id] ~= nil)
    if not tracking then
        return
    end
    -- Same arming as laps: ignore until cart has left the start/finish zone.
    if not lane_armed[lane_id] then
        return
    end
    local row = ensure_measure_lane(lane_id)
    if not row then
        return
    end
    if measure_enabled and row.done then
        return
    end
    local key, rounded = rail_pos_key(pos)
    if is_rail_at(rounded) then
        -- Unique cells: lane-length measure / drift check.
        if not row.visited[key] then
            row.visited[key] = true
            row.blocks = row.blocks + 1
        end
        -- Traversed cells (incl. revisits): timed races over multiple laps.
        if row.last_key ~= key then
            row.steps = (tonumber(row.steps) or 0) + 1
            row.last_key = key
        end
    end
    if row.last_pos then
        local dx = (pos.x or 0) - (row.last_pos.x or 0)
        local dy = (pos.y or 0) - (row.last_pos.y or 0)
        local dz = (pos.z or 0) - (row.last_pos.z or 0)
        local dist = math.sqrt(dx * dx + dy * dy + dz * dz)
        -- Ignore teleports / respawns.
        if dist > 0.001 and dist < 8 then
            row.path_m = row.path_m + dist
        end
    end
    row.last_pos = { x = pos.x, y = pos.y, z = pos.z }
end

-- Back-compat alias used by measure finish path.
local function sample_measure(lane_id, pos)
    sample_path(lane_id, pos)
end

local function report_path_snapshot()
    if not (mcc_bridge and mcc_bridge.report_arena_paths) then
        return
    end
    if not next(race_lanes) and not measure_enabled then
        return
    end
    local lanes = {}
    for lane_id, row in pairs(measure_lanes) do
        -- Measure UI wants unique rail cells; live race table wants traversed steps
        -- so multi-lap timed runs stay consistent with path_m (1 block ≈ 1 m).
        local block_count
        if measure_enabled then
            block_count = tonumber(row.blocks) or 0
        else
            block_count = tonumber(row.steps) or tonumber(row.blocks) or 0
        end
        lanes[#lanes + 1] = {
            lane_id = lane_id,
            blocks = block_count,
            path_m = tonumber(row.path_m) or 0,
            done = row.done == true,
        }
    end
    if #lanes == 0 then
        return
    end
    mcc_bridge.report_arena_paths(lanes)
end

local function finish_measure(lane_id, device_id)
    lane_id = tostring(lane_id or "")
    local row = measure_lanes[lane_id]
    if not row or row.done then
        return
    end
    row.done = true
    local blocks = tonumber(row.blocks) or 0
    local path_m = tonumber(row.path_m) or 0
    if mcc_bridge and mcc_bridge.report_arena_measure then
        mcc_bridge.report_arena_measure(lane_id, device_id, blocks, path_m)
    end
    core.log(
        "action",
        "[mcc_bridge] measure done lane="
            .. lane_id
            .. " blocks="
            .. tostring(blocks)
            .. " path_m="
            .. string.format("%.2f", path_m)
    )
end

function M.handle_measure_config(cmd)
    cmd = cmd or {}
    if cmd.clear or cmd.enabled == false or cmd.enabled == "false" then
        measure_enabled = false
        measure_lanes = {}
        core.log("action", "[mcc_bridge] measure cleared")
        return
    end
    if cmd.enabled == true or cmd.enabled == "true" or cmd.enabled == 1 then
        measure_enabled = true
        measure_lanes = {}
        core.log("action", "[mcc_bridge] measure enabled")
    end
end

function M.handle_motion_tick(cmd)
    local device_id = tostring(cmd.device_id or "")
    local login = tostring(cmd.player_login or "")
    if login ~= "" then
        player_login_by_device[device_id] = login
    else
        login = tostring(player_login_by_device[device_id] or "")
    end
    local resolved = resolve_connected_player_name(login)
    if resolved then
        player_login_by_device[device_id] = resolved
        update_steering_hud(resolved, cmd.steering_deg)
        apply_player_motion_from_tick(resolved, cmd)
    elseif login ~= "" then
        -- Player not online yet; keep mapping for when they join.
        update_steering_hud(login, cmd.steering_deg)
    end
    M.drive(cmd)
    -- High-rate path sample while MQTT drives (race + measure).
    local lane_id = tostring(cmd.lane_id or "")
    if measure_enabled or (lane_id ~= "" and race_lanes[lane_id]) then
        local ref = entities_by_device[device_id]
            or (lane_id ~= "" and entities_by_lane[lane_id])
        local obj = find_entity(ref)
        if obj and obj.get_pos then
            sample_path(lane_id, obj:get_pos())
        end
    end
end

-- ---- Race finish zones + HUD ------------------------------------------------
local rider_hud_ids = {} -- player_name -> hud id
local board_hud_ids = {} -- player_name -> hud id
local last_hud_payload = nil
local hud_ends_at = nil -- unix seconds; local 1 Hz countdown for velos header
local hud_last_remaining_s = nil

local function lane_has_finish(cfg)
    if not cfg then
        return false
    end
    if cfg.finish_x_min == nil or cfg.finish_x_max == nil then
        return false
    end
    if cfg.finish_z_trigger ~= nil then
        return true
    end
    return cfg.finish_z_min ~= nil and cfg.finish_z_max ~= nil
end

local function in_finish_band(cfg, pos)
    if not pos or not cfg then
        return false
    end
    local xmin = math.min(cfg.finish_x_min, cfg.finish_x_max)
    local xmax = math.max(cfg.finish_x_min, cfg.finish_x_max)
    if pos.x < xmin or pos.x > xmax then
        return false
    end
    if cfg.finish_z_trigger ~= nil then
        -- Trigger mode: "inside" means near the line (for arming leave-detection).
        return math.abs(pos.z - cfg.finish_z_trigger) < 1.5
    end
    if cfg.finish_z_min ~= nil and cfg.finish_z_max ~= nil then
        local zmin = math.min(cfg.finish_z_min, cfg.finish_z_max)
        local zmax = math.max(cfg.finish_z_min, cfg.finish_z_max)
        return pos.z >= zmin and pos.z <= zmax
    end
    return false
end

function M.handle_race_config(cmd)
    cmd = cmd or {}
    if cmd.clear then
        race_lanes = {}
        last_lap_at = {}
        last_z = {}
        was_in_finish = {}
        lane_armed = {}
        if not measure_enabled then
            measure_lanes = {}
        end
        return
    end
    race_lanes = {}
    last_lap_at = {}
    last_z = {}
    was_in_finish = {}
    lane_armed = {}
    -- Fresh path counters for each race/init unless a measure run owns them.
    if not measure_enabled then
        measure_lanes = {}
    end
    if type(cmd.lanes) ~= "table" then
        return
    end
    for _, row in ipairs(cmd.lanes) do
        local lid = tostring(row.lane_id or "")
        if lid ~= "" and lane_has_finish(row) then
            race_lanes[lid] = {
                lane_id = lid,
                device_id = tostring(row.device_id or ""),
                finish_x_min = tonumber(row.finish_x_min),
                finish_x_max = tonumber(row.finish_x_max),
                finish_z_trigger = tonumber(row.finish_z_trigger),
                finish_z_min = tonumber(row.finish_z_min),
                finish_z_max = tonumber(row.finish_z_max),
                lap_cooldown_s = tonumber(row.lap_cooldown_s) or 3.0,
            }
            -- Must leave the finish area once before laps count (spawn on/near finish).
            lane_armed[lid] = false
        end
    end
    core.log("action", "[mcc_bridge] race_config lanes=" .. tostring(#cmd.lanes))
end

local function report_lap(lane_id, device_id)
    if mcc_bridge and mcc_bridge.report_arena_lap then
        mcc_bridge.report_arena_lap(lane_id, device_id)
    end
end

local function crossed_finish(cfg, prev_z, pos, prev_in)
    -- Edge/crossing only — never "still inside band".
    if not pos or not cfg then
        return false
    end
    local xmin = math.min(cfg.finish_x_min, cfg.finish_x_max)
    local xmax = math.max(cfg.finish_x_min, cfg.finish_x_max)
    if pos.x < xmin or pos.x > xmax then
        return false
    end
    -- Prefer Z-trigger line crossing when configured (Minecraft-style).
    if cfg.finish_z_trigger ~= nil then
        if prev_z == nil then
            return false
        end
        local zt = cfg.finish_z_trigger
        return (prev_z < zt and pos.z >= zt) or (prev_z > zt and pos.z <= zt)
    end
    -- Z-band: count only the transition outside -> inside.
    if cfg.finish_z_min ~= nil and cfg.finish_z_max ~= nil then
        local zmin = math.min(cfg.finish_z_min, cfg.finish_z_max)
        local zmax = math.max(cfg.finish_z_min, cfg.finish_z_max)
        local now_in = pos.z >= zmin and pos.z <= zmax
        return now_in and prev_in == false
    end
    return false
end

local function check_laps()
    local now = core.get_us_time() / 1e6
    for lane_id, cfg in pairs(race_lanes) do
        local ref = entities_by_lane[lane_id] or entities_by_device[cfg.device_id or ""]
        local obj = find_entity(ref)
        if obj and obj.get_pos then
            local pos = obj:get_pos()
            if pos then
                local inside = in_finish_band(cfg, pos)
                if not lane_armed[lane_id] then
                    -- Arm after the cart has been clearly outside the finish area.
                    if not inside then
                        lane_armed[lane_id] = true
                        core.log("action", "[mcc_bridge] lap armed lane=" .. lane_id)
                    end
                elseif crossed_finish(cfg, last_z[lane_id], pos, was_in_finish[lane_id]) then
                    local last = last_lap_at[lane_id] or 0
                    local cool = cfg.lap_cooldown_s or 3
                    if (now - last) >= cool then
                        last_lap_at[lane_id] = now
                        if measure_enabled then
                            sample_measure(lane_id, pos)
                            finish_measure(lane_id, cfg.device_id)
                        end
                        report_lap(lane_id, cfg.device_id)
                        core.log(
                            "action",
                            "[mcc_bridge] lap lane=" .. lane_id .. " z=" .. tostring(pos.z)
                        )
                    end
                end
                sample_path(lane_id, pos)
                was_in_finish[lane_id] = inside
                last_z[lane_id] = pos.z
            end
        end
    end
end

-- Compact top-right race table (watch/beamer + rider). Layout v2 recreates HUD elems.
local HUD_LAYOUT_VERSION = 2
local HUD_POS = { x = 1, y = 0 }
local HUD_ALIGN = { x = -1, y = 1 }
local HUD_OFFSET = { x = -12, y = 8 }
local HUD_SIZE = { x = 1.0 }
local NAME_COL = 10
local PLACE_COL = 2
local VELOS_COL = 5
local SPEED_COL = 4
local LAPS_COL = 4
local TIME_COL = 6

local function pad_right(s, width)
    s = tostring(s or "")
    if #s > width then
        return s:sub(1, width)
    end
    return s .. string.rep(" ", width - #s)
end

local function pad_left(s, width)
    s = tostring(s or "")
    if #s > width then
        return s:sub(1, width)
    end
    return string.rep(" ", width - #s) .. s
end

local function row_shows_velos(payload, row)
    return row.velos ~= nil
end

local function format_table_row(row, payload)
    local place = row.place and tostring(row.place) or "-"
    local name = tostring(row.cyclist or row.lane_name or "?")
    local cols = {
        pad_left(place, PLACE_COL),
        pad_right(name, NAME_COL),
    }
    if row_shows_velos(payload, row) then
        cols[#cols + 1] = pad_left(tostring(tonumber(row.velos) or 0), VELOS_COL)
    end
    cols[#cols + 1] = pad_left(
        string.format("%.0f", tonumber(row.speed_kmh) or 0),
        SPEED_COL
    )
    if payload.uses_laps then
        local lap_txt
        if row.finished and row.finish_time_s ~= nil then
            lap_txt = string.format("%.0fs", tonumber(row.finish_time_s) or 0)
            cols[#cols + 1] = pad_left(lap_txt, TIME_COL)
        else
            local lap = tonumber(row.lap) or 0
            local tl = tonumber(row.target_laps)
            if tl then
                lap_txt = tostring(lap) .. "/" .. tostring(tl)
            else
                lap_txt = tostring(lap)
            end
            cols[#cols + 1] = pad_left(lap_txt, LAPS_COL)
        end
    elseif row.finished then
        cols[#cols + 1] = pad_left("Ziel", LAPS_COL)
    end
    return table.concat(cols, " ")
end

local function format_table_header(payload)
    local cols = {
        pad_left("#", PLACE_COL),
        pad_right("Name", NAME_COL),
    }
    local any_velos = false
    for _, row in ipairs(payload.lines or {}) do
        if row_shows_velos(payload, row) then
            any_velos = true
            break
        end
    end
    if any_velos then
        cols[#cols + 1] = pad_left("Velos", VELOS_COL)
    end
    cols[#cols + 1] = pad_left("km/h", SPEED_COL)
    if payload.uses_laps then
        cols[#cols + 1] = pad_left("Rd", LAPS_COL)
    end
    return table.concat(cols, " ")
end

local function format_board(payload)
    local lines = {
        tostring(payload.header or "- LIVE -"),
        format_table_header(payload),
    }
    for _, row in ipairs(payload.lines or {}) do
        lines[#lines + 1] = format_table_row(row, payload)
    end
    return table.concat(lines, "\n")
end

local function format_rider_hud(payload, mine)
    local lines = {
        tostring(payload.header or "- LIVE -"),
        format_table_header(payload),
        format_table_row(mine, payload),
    }
    return table.concat(lines, "\n")
end

local function ensure_corner_hud(player, hid_map, pname, text)
    local hid = hid_map[pname]
    if hid then
        -- Recreate if layout version changed (old centered oversized HUD).
        local ver = hid_map[pname .. "_layout"]
        if ver ~= HUD_LAYOUT_VERSION then
            pcall(function()
                player:hud_remove(hid)
            end)
            hid = nil
            hid_map[pname] = nil
        end
    end
    if not hid then
        hid = player:hud_add({
            hud_elem_type = "text",
            position = HUD_POS,
            alignment = HUD_ALIGN,
            offset = HUD_OFFSET,
            text = text,
            number = 0xFFFFFF,
            size = HUD_SIZE,
            style = 1,
            z_index = 200,
        })
        hid_map[pname] = hid
        hid_map[pname .. "_layout"] = HUD_LAYOUT_VERSION
    else
        player:hud_change(hid, "text", text)
        pcall(function()
            player:hud_change(hid, "position", HUD_POS)
            player:hud_change(hid, "alignment", HUD_ALIGN)
            player:hud_change(hid, "offset", HUD_OFFSET)
            player:hud_change(hid, "size", HUD_SIZE)
        end)
    end
    return hid
end

local function session_mode_of(player_name)
    if mcc_bridge and mcc_bridge.get_stored_mode then
        return mcc_bridge.get_stored_mode(player_name)
    end
    return nil
end

local function clear_hud_for(player_name)
    local player = core.get_player_by_name(player_name)
    if not player then
        rider_hud_ids[player_name] = nil
        rider_hud_ids[player_name .. "_layout"] = nil
        board_hud_ids[player_name] = nil
        board_hud_ids[player_name .. "_layout"] = nil
        return
    end
    if rider_hud_ids[player_name] then
        pcall(function()
            player:hud_remove(rider_hud_ids[player_name])
        end)
        rider_hud_ids[player_name] = nil
        rider_hud_ids[player_name .. "_layout"] = nil
    end
    if board_hud_ids[player_name] then
        pcall(function()
            player:hud_remove(board_hud_ids[player_name])
        end)
        board_hud_ids[player_name] = nil
        board_hud_ids[player_name .. "_layout"] = nil
    end
end

local function format_remaining_mmss(remaining_s)
    remaining_s = math.max(0, math.floor(tonumber(remaining_s) or 0))
    local minutes = math.floor(remaining_s / 60)
    local seconds = remaining_s % 60
    return string.format("%d:%02d", minutes, seconds)
end

local function mode_letter_from_payload(payload)
    if payload and payload.uses_time_limit then
        return "V"
    end
    return "R"
end

local function header_with_remaining(payload, remaining_s)
    local letter = mode_letter_from_payload(payload)
    if payload and payload.frozen then
        return string.format("- %s ERGEBNIS -", letter)
    end
    if payload and payload.uses_time_limit and remaining_s ~= nil then
        return string.format("- %s %s -", letter, format_remaining_mmss(remaining_s))
    end
    return tostring((payload and payload.header) or "- LIVE -")
end

local function refresh_visible_huds()
    local payload = last_hud_payload
    if not payload then
        return
    end
    local by_login = {}
    for _, row in ipairs(payload.lines or {}) do
        local login = tostring(row.luanti_login or "")
        if login ~= "" then
            by_login[login] = row
        end
        local cyclist = tostring(row.cyclist or "")
        if cyclist ~= "" then
            by_login[cyclist] = by_login[cyclist] or row
        end
    end
    for _, player in ipairs(core.get_connected_players() or {}) do
        local pname = player:get_player_name()
        local mode = session_mode_of(pname)
        local is_watch = mode == "watch"
        local mine = by_login[pname]
        local show_board = is_watch and (payload.spectator_board_enabled ~= false)
        local show_rider = (not is_watch) and mine and (payload.rider_hud_enabled ~= false)
        if show_board and board_hud_ids[pname] then
            ensure_corner_hud(player, board_hud_ids, pname, format_board(payload))
        elseif show_rider and rider_hud_ids[pname] and mine then
            ensure_corner_hud(player, rider_hud_ids, pname, format_rider_hud(payload, mine))
        end
    end
end

local function tick_local_countdown()
    if not last_hud_payload or not hud_ends_at then
        return
    end
    if last_hud_payload.frozen or last_hud_payload.status ~= "running" then
        hud_ends_at = nil
        hud_last_remaining_s = nil
        return
    end
    if not last_hud_payload.uses_time_limit then
        return
    end
    local remaining = math.max(0, math.floor(hud_ends_at - os.time()))
    if remaining == hud_last_remaining_s then
        return
    end
    hud_last_remaining_s = remaining
    last_hud_payload.remaining_s = remaining
    last_hud_payload.header = header_with_remaining(last_hud_payload, remaining)
    refresh_visible_huds()
end

function M.handle_race_hud(cmd)
    cmd = cmd or {}
    if cmd.clear or cmd.enabled == false then
        last_hud_payload = nil
        hud_ends_at = nil
        hud_last_remaining_s = nil
        for _, player in ipairs(core.get_connected_players() or {}) do
            clear_hud_for(player:get_player_name())
        end
        return
    end
    last_hud_payload = cmd
    if cmd.frozen or cmd.status ~= "running" or not cmd.uses_time_limit then
        hud_ends_at = nil
        hud_last_remaining_s = nil
    else
        local ends = tonumber(cmd.ends_at)
        if ends and ends > 0 then
            hud_ends_at = ends
            -- Force immediate header sync to current second.
            hud_last_remaining_s = nil
            tick_local_countdown()
        else
            hud_ends_at = nil
            hud_last_remaining_s = nil
        end
    end
    local by_login = {}
    for _, row in ipairs(cmd.lines or {}) do
        local login = tostring(row.luanti_login or "")
        if login ~= "" then
            by_login[login] = row
        end
        local cyclist = tostring(row.cyclist or "")
        if cyclist ~= "" then
            by_login[cyclist] = by_login[cyclist] or row
        end
    end

    for _, player in ipairs(core.get_connected_players() or {}) do
        local pname = player:get_player_name()
        local mode = session_mode_of(pname)
        local is_watch = mode == "watch"
        local mine = by_login[pname]
        local show_board = is_watch and (cmd.spectator_board_enabled ~= false)
        local show_rider = (not is_watch) and mine and (cmd.rider_hud_enabled ~= false)

        if show_board then
            ensure_corner_hud(player, board_hud_ids, pname, format_board(last_hud_payload or cmd))
            if rider_hud_ids[pname] then
                pcall(function()
                    player:hud_remove(rider_hud_ids[pname])
                end)
                rider_hud_ids[pname] = nil
                rider_hud_ids[pname .. "_layout"] = nil
            end
        elseif show_rider then
            ensure_corner_hud(
                player,
                rider_hud_ids,
                pname,
                format_rider_hud(last_hud_payload or cmd, mine)
            )
            if board_hud_ids[pname] then
                pcall(function()
                    player:hud_remove(board_hud_ids[pname])
                end)
                board_hud_ids[pname] = nil
                board_hud_ids[pname .. "_layout"] = nil
            end
        else
            clear_hud_for(pname)
        end
    end
end

local function apply_handbrake_holds()
    local now = now_s()
    local seen = {}
    local function hold_one(key, ref)
        if not key or seen[key] then
            return
        end
        seen[key] = true
        local obj = find_entity(ref)
        if not obj then
            return
        end
        local last = last_drive_t[key]
        if last and (now - last) >= HAND_BRAKE_STALE_S then
            local spd = tonumber(applied_speed[key]) or 0
            if spd <= HAND_BRAKE_STALE_SNAP_MPS or handbrake[key] then
                engage_handbrake(key, obj)
            else
                -- Brief MQTT gap while moving: decay speed, do not hard-stop (jerky).
                applied_speed[key] = math.max(0, spd - SPEED_SLEW_DOWN * 0.05)
                if applied_speed[key] < SPEED_STOP_EPS then
                    engage_handbrake(key, obj)
                end
            end
        elseif handbrake[key] then
            hold_cart_still(obj, key)
        end
    end
    for device_id, ref in pairs(entities_by_device) do
        hold_one("d:" .. tostring(device_id), ref)
    end
    for lane_id, ref in pairs(entities_by_lane) do
        hold_one("l:" .. tostring(lane_id), ref)
    end
end

local lap_accum = 0
local countdown_accum = 0
local handbrake_accum = 0
local path_report_accum = 0
core.register_globalstep(function(dtime)
    lap_accum = lap_accum + dtime
    countdown_accum = countdown_accum + dtime
    handbrake_accum = handbrake_accum + dtime
    path_report_accum = path_report_accum + dtime
    -- Bike MQTT → look-yaw + forward (~8 Hz add_velocity; avoids anti-cheat + OpenAL spam).
    if next(motion_player_drive) then
        player_motion_accum = player_motion_accum + dtime
        local interval = 1.0 / PLAYER_MOTION_HZ
        if player_motion_accum >= interval then
            local dt = player_motion_accum
            player_motion_accum = 0
            apply_all_player_motion_steps(dt)
        end
    else
        player_motion_accum = 0
    end
    if lap_accum >= 0.2 then
        lap_accum = 0
        if next(race_lanes) then
            check_laps()
        end
    end
    -- Push cumulative cart path (m) to Django for Admin live table.
    if path_report_accum >= 2.0 then
        path_report_accum = 0
        report_path_snapshot()
    end
    -- Local timer header at ~1 Hz (smooth velos countdown).
    if countdown_accum >= 0.25 then
        countdown_accum = 0
        tick_local_countdown()
    end
    -- Hold parked arena carts every tick slice so slopes cannot roll them back.
    if handbrake_accum >= 0.05 then
        handbrake_accum = 0
        apply_handbrake_holds()
    end
end)

return M
