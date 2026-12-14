-- Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
-- SPDX-License-Identifier: AGPL-3.0-or-later
-- Arena carts: spawn, clear, drive from CART_COMMAND / MOTION_TICK.
-- Drive sets speed along carts rail direction; carts on_step follows curves.

local M = {}

local entities_by_device = {} -- device_id -> ObjectRef
local entities_by_lane = {} -- lane_id -> ObjectRef
-- preferred lane hint only (not a straight-line integrator)
local preferred_dir = {} -- key -> {x,y,z}
-- Smoothed applied speed (m/s) so MQTT target drops do not hard-stop the cart.
local applied_speed = {} -- key -> number
local applied_speed_t = {} -- key -> last update monotonic seconds

-- Max change of applied speed (m/s^2): faster on accel, gentler coast down.
local SPEED_SLEW_UP = 10.0
local SPEED_SLEW_DOWN = 2.2
local SPEED_STOP_EPS = 0.04

local function vec_normalize(v)
    local len = vector.length(v)
    if len < 0.001 then
        return { x = 1, y = 0, z = 0 }
    end
    return vector.multiply(v, 1.0 / len)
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

local function sweep_carts_near(centers, radius, allowed, aabb_filter)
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
    for key in pairs(applied_speed) do
        applied_speed[key] = nil
        applied_speed_t[key] = nil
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
    sweep_carts_near({ raw_pos }, tonumber(cmd.clear_radius) or 4, allowed)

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
        applied_speed[key] = 0
        applied_speed_t[key] = core.get_us_time() / 1e6
    end
    local on_rail = is_rail_at(spawn_pos)
    core.log(
        "action",
        "[mcc_bridge] cart spawned device="
            .. device_id
            .. " lane="
            .. lane_id
            .. " pos="
            .. core.pos_to_string(spawn_pos)
            .. " rail="
            .. tostring(on_rail)
    )
end

function M.drive(cmd)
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
    local now = core.get_us_time() / 1e6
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
    local slew = (target >= prev) and SPEED_SLEW_UP or SPEED_SLEW_DOWN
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

    if speed < SPEED_STOP_EPS then
        pcall(function()
            obj:set_velocity({ x = 0, y = 0, z = 0 })
            obj:set_acceleration({ x = 0, y = 0, z = 0 })
            if lua then
                lua.punched = false
                lua.velocity = { x = 0, y = 0, z = 0 }
            end
        end)
        return
    end

    -- Prefer current cart heading so curves keep working; fall back to lane hint.
    local heading = hint
    if lua and lua.old_dir and not vector.equals(lua.old_dir, { x = 0, y = 0, z = 0 }) then
        heading = lua.old_dir
    else
        local vel_now = obj:get_velocity()
        if vel_now and (math.abs(vel_now.x) + math.abs(vel_now.z)) > 0.05 then
            heading = carts and carts.velocity_to_dir and carts:velocity_to_dir(vel_now) or hint
        end
    end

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
    core.log("action", "[mcc_bridge] cart op=" .. op)
end

function M.handle_motion_tick(cmd)
    M.drive(cmd)
end

return M
