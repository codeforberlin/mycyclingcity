-- Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
-- SPDX-License-Identifier: AGPL-3.0-or-later
--
-- Leihrad-Modell: Mount costs N MCC-Tickets (Admin catalog). Gate before
-- vehicles on_rightclick so blocked attach never nil-derefs self.driver.

local S = core.get_translator(core.get_current_modname())

local mcc_bridge = rawget(_G, "mcc_bridge") or {}
rawset(_G, "mcc_bridge", mcc_bridge)

local prepaid_unlock = {} -- player_name → true
local cost_by_entity = {} -- entity_name → number
local default_ticket_cost = 1

function mcc_bridge.apply_vehicle_ticket_costs(payload)
    cost_by_entity = {}
    if type(payload) ~= "table" then
        return
    end
    local dc = tonumber(payload.default_cost)
    if dc and dc >= 0 then
        default_ticket_cost = math.floor(dc)
    end
    for _, row in ipairs(payload.costs or {}) do
        if type(row) == "table" then
            local name = tostring(row.entity_name or ""):match("^%s*(.-)%s*$") or ""
            if name ~= "" then
                local enabled = row.enabled
                if enabled == false or enabled == 0 or enabled == "0" then
                    cost_by_entity[name] = 0
                else
                    local c = tonumber(row.ticket_cost)
                    if c == nil then
                        c = default_ticket_cost
                    end
                    cost_by_entity[name] = math.max(0, math.floor(c))
                end
            end
        end
    end
    local n = 0
    for _ in pairs(cost_by_entity) do
        n = n + 1
    end
    core.log(
        "action",
        "[mcc_bridge] vehicle ticket costs loaded n="
            .. tostring(n)
            .. " default="
            .. tostring(default_ticket_cost)
    )
end

function mcc_bridge.ticket_cost_for_entity(entity_name)
    local name = tostring(entity_name or "")
    if name == "" then
        return default_ticket_cost
    end
    local c = cost_by_entity[name]
    if c == nil then
        return default_ticket_cost
    end
    return c
end

--- True when mounting must consume MCC-Tickets (play only; operators exempt).
function mcc_bridge.player_needs_vehicle_ticket(player)
    if not player or not player:is_player() then
        return false
    end
    local name = player:get_player_name()
    -- Operator / server_op: protection_bypass → no ticket check.
    if core.check_player_privs(name, { protection_bypass = true }) then
        return false
    end
    local mode = "play"
    if mcc_bridge.get_stored_mode then
        mode = mcc_bridge.get_stored_mode(name) or "play"
    end
    -- Only play sessions pay; build/plan/watch/paused skip.
    return mode == "play"
end

local function entity_name_of(self, fallback)
    if type(self) == "table" then
        local n = tostring(self.name or "")
        if n ~= "" then
            return n
        end
    end
    return tostring(fallback or "")
end

local function consume_tickets(player, needed)
    needed = math.max(0, math.floor(tonumber(needed) or 0))
    if needed < 1 then
        return true
    end
    local have = 0
    if mcc_bridge.count_tickets then
        have = mcc_bridge.count_tickets(player) or 0
    end
    if have < needed then
        core.chat_send_player(
            player:get_player_name(),
            S("Nicht genug MCC-Tickets: @1 vorhanden, @2 benötigt", tostring(have), tostring(needed))
        )
        return false
    end
    if not mcc_bridge.take_tickets or not mcc_bridge.take_tickets(player, needed) then
        core.chat_send_player(
            player:get_player_name(),
            S("Nicht genug MCC-Tickets: @1 vorhanden, @2 benötigt", tostring(have), tostring(needed))
        )
        return false
    end
    core.chat_send_player(
        player:get_player_name(),
        S("Fahrzeug freigeschaltet (@1 Ticket(s))", tostring(needed))
    )
    if mcc_bridge.sync_player_inventory_now then
        mcc_bridge.sync_player_inventory_now(player)
    end
    return true
end

--- opts.prepay / opts.entity_name / opts.cost
function mcc_bridge.try_unlock_vehicle(player, opts)
    opts = opts or {}
    if not mcc_bridge.player_needs_vehicle_ticket(player) then
        return true
    end
    local name = player:get_player_name()
    if not opts.prepay and prepaid_unlock[name] then
        prepaid_unlock[name] = nil
        return true
    end
    local needed = opts.cost
    if needed == nil and opts.entity_name then
        needed = mcc_bridge.ticket_cost_for_entity(opts.entity_name)
    end
    if needed == nil then
        needed = default_ticket_cost
    end
    needed = math.max(0, math.floor(tonumber(needed) or 0))
    if not consume_tickets(player, needed) then
        return false
    end
    if opts.prepay then
        prepaid_unlock[name] = true
    end
    return true
end

local function clear_prepaid(player)
    if player and player:is_player() then
        prepaid_unlock[player:get_player_name()] = nil
    end
end

local function is_empty_vehicle_driver_mount(self, clicker)
    if not self or not clicker or not clicker:is_player() then
        return false
    end
    if self.driver then
        return false
    end
    local ctrl = clicker:get_player_control()
    if ctrl and ctrl.sneak then
        return false
    end
    return true
end

local function wrap_entity_on_rightclick(entity_name, is_mounting)
    local def = core.registered_entities[entity_name]
    if not def or type(def.on_rightclick) ~= "function" then
        return false
    end
    local orig = def.on_rightclick
    local fixed_name = entity_name
    def.on_rightclick = function(self, clicker, ...)
        if is_mounting(self, clicker) then
            local ename = entity_name_of(self, fixed_name)
            if not mcc_bridge.try_unlock_vehicle(clicker, {
                prepay = true,
                entity_name = ename,
            }) then
                return
            end
            local ok, err = pcall(orig, self, clicker, ...)
            clear_prepaid(clicker)
            if not ok then
                core.log("error", "[mcc_bridge] vehicle rightclick error: " .. tostring(err))
            end
            return
        end
        return orig(self, clicker, ...)
    end
    return true
end

local function install_hooks()
    if rawget(_G, "vehicles") and type(vehicles.object_attach) == "function" then
        local orig_attach = vehicles.object_attach
        vehicles.object_attach = function(entity, player, attach_at, visible, eye_offset)
            local ename = ""
            if type(entity) == "table" then
                ename = entity_name_of(entity, "")
            end
            if not mcc_bridge.try_unlock_vehicle(player, { entity_name = ename }) then
                clear_prepaid(player)
                return
            end
            return orig_attach(entity, player, attach_at, visible, eye_offset)
        end
        core.log("action", "[mcc_bridge] vehicle ticket hook: vehicles.object_attach")
    end

    local n_veh = 0
    for ename, _ in pairs(core.registered_entities) do
        if type(ename) == "string" and ename:sub(1, 9) == "vehicles:" then
            if wrap_entity_on_rightclick(ename, is_empty_vehicle_driver_mount) then
                n_veh = n_veh + 1
            end
        end
    end
    if n_veh > 0 then
        core.log("action", "[mcc_bridge] vehicle ticket hook: vehicles entities=" .. tostring(n_veh))
    end

    if wrap_entity_on_rightclick("bike:bike", function(self, clicker)
        if not clicker or not clicker:is_player() then
            return false
        end
        if clicker:get_attach() ~= nil then
            return false
        end
        return self and not self.driver
    end) then
        core.log("action", "[mcc_bridge] vehicle ticket hook: bike:bike")
    end

    if wrap_entity_on_rightclick("carts:cart", function(self, clicker)
        if not clicker or not clicker:is_player() then
            return false
        end
        local pname = clicker:get_player_name()
        if self.driver and self.driver == pname then
            return false
        end
        return not self.driver
    end) then
        core.log("action", "[mcc_bridge] vehicle ticket hook: carts:cart")
    end
end

-- Filled by init.lua after api_post is available.
mcc_bridge.refresh_vehicle_ticket_costs = nil

core.register_on_mods_loaded(install_hooks)
