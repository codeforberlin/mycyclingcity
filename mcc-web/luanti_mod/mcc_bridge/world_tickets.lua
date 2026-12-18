-- Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
-- SPDX-License-Identifier: AGPL-3.0-or-later
--
-- MCC session tickets: craftitem, meta helpers, take API, ticket gate node.

local S = core.get_translator(core.get_current_modname())

local TICKET_ITEM = "mcc_bridge:mcc_ticket"
local GATE_NODE = "mcc_bridge:ticket_gate"

local mcc_bridge = rawget(_G, "mcc_bridge") or {}
rawset(_G, "mcc_bridge", mcc_bridge)

local function ticket_description()
    return S("MCC-Ticket") .. "\n" .. S("Einlösbar für: Fahrzeuge, Eintritt & Aktionen")
end

function mcc_bridge.is_mcc_ticket_stack(stack)
    if not stack or stack:is_empty() then
        return false
    end
    if stack:get_name() ~= TICKET_ITEM then
        return false
    end
    local im = stack:get_meta()
    return im and im:get_string("mcc_ticket") == "1"
end

function mcc_bridge.apply_ticket_meta(stack, meta_table)
    if not stack then
        return stack
    end
    local im = stack:get_meta()
    if not im then
        return stack
    end
    local src = type(meta_table) == "table" and meta_table or {}
    im:set_string("mcc_ticket", "1")
    local desc = tostring(src.description or "")
    if desc == "" then
        desc = ticket_description()
    end
    im:set_string("description", desc)
    local short = tostring(src.short_description or "")
    if short == "" then
        short = S("MCC-Ticket")
    end
    im:set_string("short_description", short)
    return stack
end

function mcc_bridge.make_ticket_stack(count)
    local n = math.max(1, math.floor(tonumber(count) or 1))
    local stack = ItemStack(TICKET_ITEM .. " " .. tostring(n))
    return mcc_bridge.apply_ticket_meta(stack, nil)
end

--- Count valid MCC tickets in player main inventory.
function mcc_bridge.count_tickets(player)
    if not player then
        return 0
    end
    local inv = player:get_inventory()
    if not inv then
        return 0
    end
    local total = 0
    for i = 1, inv:get_size("main") do
        local stack = inv:get_stack("main", i)
        if mcc_bridge.is_mcc_ticket_stack(stack) then
            total = total + stack:get_count()
        end
    end
    return total
end

--- Remove up to n MCC tickets. Returns true if all n were removed.
function mcc_bridge.take_tickets(player, n)
    n = math.floor(tonumber(n) or 0)
    if n < 1 or not player then
        return false
    end
    if mcc_bridge.count_tickets(player) < n then
        return false
    end
    local inv = player:get_inventory()
    if not inv then
        return false
    end
    local remaining = n
    for i = 1, inv:get_size("main") do
        if remaining < 1 then
            break
        end
        local stack = inv:get_stack("main", i)
        if mcc_bridge.is_mcc_ticket_stack(stack) then
            local have = stack:get_count()
            local take = math.min(have, remaining)
            stack:take_item(take)
            inv:set_stack("main", i, stack)
            remaining = remaining - take
        end
    end
    return remaining < 1
end

core.register_craftitem(TICKET_ITEM, {
    description = ticket_description(),
    short_description = S("MCC-Ticket"),
    inventory_image = "mcc_bridge_ticket.png",
    wield_image = "mcc_bridge_ticket.png",
    stack_max = 99,
    groups = {
        mcc_ticket = 1,
        not_in_creative_inventory = 1,
    },
})

-- Show "MCC-Ticket" above the hotbar while the ticket is wielded.
local ticket_hud = {} -- [player_name] = { id=, dtime=, wield_sig= }
local TICKET_HUD_SHOW_SECONDS = 3
local TICKET_HUD_Y = 0.895

local function ticket_hud_label(stack)
    if not mcc_bridge.is_mcc_ticket_stack(stack) then
        return ""
    end
    local meta = stack:get_meta()
    if meta then
        local short = tostring(meta:get_string("short_description") or ""):match("^%s*(.-)%s*$") or ""
        if short ~= "" then
            return short
        end
        local desc = tostring(meta:get_string("description") or "")
        local first = desc:match("^([^\n]+)") or ""
        first = first:match("^%s*(.-)%s*$") or ""
        if first ~= "" then
            return first
        end
    end
    return S("MCC-Ticket")
end

local function remove_ticket_hud(name, player)
    player = player or core.get_player_by_name(name)
    local data = ticket_hud[name]
    if player and data and data.id then
        player:hud_remove(data.id)
    end
    ticket_hud[name] = nil
end

local function refresh_ticket_hud(player, dtime)
    if not player or not player:is_player() then
        return
    end
    local name = player:get_player_name()
    local stack = player:get_wielded_item()
    local label = ticket_hud_label(stack)
    local sig = stack:to_string()
    local data = ticket_hud[name]

    if label == "" then
        remove_ticket_hud(name, player)
        return
    end

    if not data or not data.id then
        local id = player:hud_add({
            type = "text",
            position = { x = 0.5, y = TICKET_HUD_Y },
            offset = { x = 0, y = 0 },
            alignment = { x = 0, y = 0 },
            scale = { x = 100, y = 100 },
            text = label,
            number = 0xFFD700,
            z_index = 100,
        })
        ticket_hud[name] = { id = id, dtime = 0, wield_sig = sig }
        return
    end

    if sig ~= data.wield_sig then
        data.wield_sig = sig
        data.dtime = 0
        player:hud_change(data.id, "text", label)
        return
    end

    data.dtime = (data.dtime or 0) + (dtime or 0)
    if data.dtime > TICKET_HUD_SHOW_SECONDS then
        player:hud_change(data.id, "text", "")
    end
end

core.register_globalstep(function(dtime)
    for _, player in ipairs(core.get_connected_players()) do
        refresh_ticket_hud(player, dtime)
    end
end)

core.register_on_leaveplayer(function(player)
    if player then
        remove_ticket_hud(player:get_player_name(), player)
    end
end)

core.register_node(GATE_NODE, {
    description = S("MCC-Ticket-Schalter"),
    tiles = { "mcc_bridge_ticket_gate.png" },
    groups = {
        cracky = 2,
        oddly_breakable_by_hand = 2,
    },
    paramtype2 = "facedir",
    is_ground_content = false,
    on_rightclick = function(pos, node, clicker, itemstack, pointed_thing)
        if not clicker or not clicker:is_player() then
            return itemstack
        end
        local name = clicker:get_player_name()
        local nmeta = core.get_meta(pos)
        local label = nmeta and nmeta:get_string("mcc_gate_label") or ""
        if label == "" then
            label = S("Eintritt")
        end
        if not mcc_bridge.take_tickets(clicker, 1) then
            core.chat_send_player(
                name,
                S("Kein MCC-Ticket für: @1", label)
            )
            return itemstack
        end
        core.chat_send_player(
            name,
            S("Ticket eingelöst: @1", label)
        )
        if mcc_bridge.debug_logf then
            mcc_bridge.debug_logf(
                "ticket",
                "gate redeem player=%s label=%s pos=%s",
                name,
                label,
                core.pos_to_string(pos)
            )
        end
        return itemstack
    end,
    on_construct = function(pos)
        local meta = core.get_meta(pos)
        meta:set_string("mcc_gate_label", S("Eintritt"))
        meta:set_string("infotext", S("MCC-Ticket-Schalter (@1)", S("Eintritt")))
    end,
})

-- Allow builders to set gate label via /mcc_ticket_gate <label> while pointing.
core.register_chatcommand("mcc_ticket_gate", {
    params = "<label>",
    description = S("Setzt die Beschriftung des anvisierten Ticket-Schalters"),
    privs = { interact = true },
    func = function(name, param)
        local player = core.get_player_by_name(name)
        if not player then
            return false, S("Spieler nicht gefunden")
        end
        local label = (param or ""):match("^%s*(.-)%s*$") or ""
        if label == "" then
            return false, S("Usage: /mcc_ticket_gate <label>")
        end
        local pointed = player:get_look_dir()
        local eye = vector.add(player:get_pos(), { x = 0, y = 1.5, z = 0 })
        local target = vector.add(eye, vector.multiply(pointed, 4))
        local ray = core.raycast(eye, target, false, false)
        local hit = ray and ray:next()
        if not hit or hit.type ~= "node" then
            return false, S("Kein Block anvisiert")
        end
        local node = core.get_node(hit.under)
        if node.name ~= GATE_NODE then
            return false, S("Kein Ticket-Schalter")
        end
        local meta = core.get_meta(hit.under)
        meta:set_string("mcc_gate_label", label)
        meta:set_string("infotext", S("MCC-Ticket-Schalter (@1)", label))
        return true, S("Schalter-Beschriftung: @1", label)
    end,
})

mcc_bridge.TICKET_ITEM_NAME = TICKET_ITEM
mcc_bridge.TICKET_GATE_NODE = GATE_NODE
