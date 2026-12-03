-- Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
-- SPDX-License-Identifier: AGPL-3.0-or-later
--
-- Helpers to serialize Luanti registered item/node metadata for Django registry sync.

local M = {}

local DIG_RELEVANT_GROUPS = {
    oddly_breakable_by_hand = true,
    snappy = true,
    cracky = true,
    choppy = true,
    crumbly = true,
    dig_immediate = true,
}

--- Numeric node dig groups for JSON (string keys -> integers).
function M.serialize_groups(groups)
    local out = {}
    if type(groups) ~= "table" then
        return out
    end
    for k, v in pairs(groups) do
        if type(k) == "string" then
            if type(v) == "number" then
                out[k] = math.floor(v)
            elseif v == true then
                out[k] = 1
            end
        end
    end
    return out
end

local function max_times_level(times)
    if type(times) ~= "table" then
        return 0
    end
    local best = 0
    for level in pairs(times) do
        if type(level) == "number" and level > best then
            best = level
        end
    end
    return best
end

--- Highest node group rating the hand can affect for this groupcap (MTG uses times[level] entries).
local function effective_hand_maxlevel(entry)
    if type(entry) ~= "table" then
        return 0
    end
    local from_times = max_times_level(entry.times)
    local ml = entry.maxlevel
    if type(ml) == "number" then
        return math.max(ml, from_times)
    end
    if from_times >= 1 then
        return from_times
    end
    if type(entry.times) == "table" then
        return 1
    end
    return 0
end

local function maxlevel_for_entry(entry)
    return effective_hand_maxlevel(entry)
end

local function absorb_groupcap(dst, group_name, maxlevel)
    if type(group_name) ~= "string" or group_name == "" then
        return
    end
    local prev = dst[group_name] or 0
    if maxlevel > prev then
        dst[group_name] = maxlevel
    end
end

local function parse_groupcaps_table(groupcaps, dst)
    if type(groupcaps) ~= "table" then
        return
    end
  -- Map form: { cracky = { maxlevel = 3, times = {...} }, ... }
    for group_name, cap in pairs(groupcaps) do
        if type(group_name) == "string" and type(cap) == "table" then
            absorb_groupcap(dst, group_name, maxlevel_for_entry(cap))
        end
    end
  -- List form: { { groups = { cracky = 3 }, maxlevel = 1 }, ... }
    for _, cap in ipairs(groupcaps) do
        if type(cap) == "table" then
            local ml = maxlevel_for_entry(cap)
            local g = cap.groups
            if type(g) == "table" and ml >= 1 then
                for group_name in pairs(g) do
                    absorb_groupcap(dst, group_name, ml)
                end
            end
        end
    end
end

local hand_groupcaps_cache = nil

local function resolve_hand_def()
    -- Engine / minetest_game: override_item("", ...) — not always registered as ":".
    for _, key in ipairs({ "", ":" }) do
        if core.registered_items and core.registered_items[key] then
            return core.registered_items[key]
        end
        if core.registered_tools and core.registered_tools[key] then
            return core.registered_tools[key]
        end
    end
    return nil
end

--- Max dig levels per group for the bare-hand item ("" or ":").
function M.hand_diggable_group_keys()
    if hand_groupcaps_cache then
        return hand_groupcaps_cache
    end
    local dst = {}
    local hand = resolve_hand_def()
    if type(hand) == "table" then
        local caps = hand.tool_capabilities
        if type(caps) == "table" then
            parse_groupcaps_table(caps.groupcaps, dst)
        end
    end
    hand_groupcaps_cache = dst
    return dst
end

--- Luanti def.type when set; otherwise infer from registry tables.
function M.registry_type_for(def, name, kind)
    if type(def) == "table" and type(def.type) == "string" and def.type ~= "" then
        return def.type
    end
    if kind == "node" then
        return "node"
    end
    if kind == "tool" then
        return "tool"
    end
    return "craft"
end

function M.not_in_creative_from_groups(groups)
    if type(groups) ~= "table" then
        return false
    end
    local nic = groups.not_in_creative_inventory
    if type(nic) == "number" and nic >= 1 then
        return true
    end
  return nic == true
end

function M.compute_is_placeable(name, registry_type, kind, not_in_creative)
    if not_in_creative then
        return false
    end
    local is_node = (kind == "node") or (registry_type == "node")
    if not is_node and core.registered_nodes and core.registered_nodes[name] then
        is_node = true
    end
    return is_node
end

local function node_group_level(groups, group_name)
    if type(groups) ~= "table" then
        return 0
    end
    local v = groups[group_name]
    if type(v) == "number" then
        return v
    end
    if v == true then
        return 1
    end
    return 0
end

function M.compute_is_diggable(def, registry_type, kind, serialized_groups, hand_groups)
    local is_node = (kind == "node") or (registry_type == "node")
    if not is_node then
        return false
    end
    if type(def) == "table" and def.diggable == false then
        return false
    end
    local groups = serialized_groups or {}
    if node_group_level(groups, "dig_immediate") >= 1 then
        local hand_ml = (hand_groups or {})["dig_immediate"] or 0
        if hand_ml >= 1 then
            return true
        end
    end
    for group_name in pairs(DIG_RELEVANT_GROUPS) do
        local node_level = node_group_level(groups, group_name)
        if node_level >= 1 then
            local hand_ml = (hand_groups or {})[group_name] or 0
            if hand_ml >= 1 and node_level <= hand_ml then
                return true
            end
        end
    end
    return false
end

--- Raw def.diggable for nodes (nil when not a node).
function M.compute_diggable_raw(def, registry_type, kind)
    local is_node = (kind == "node") or (registry_type == "node")
    if not is_node then
        return nil
    end
    if type(def) ~= "table" or def.diggable == nil then
        return true
    end
    return def.diggable ~= false
end

--- Build registry row fields for Django (extends legacy dump payload).
function M.registry_row_extra(name, def, kind)
    local hand_groups = M.hand_diggable_group_keys()
    local serialized_groups = M.serialize_groups(type(def) == "table" and def.groups or nil)
    local not_in_creative = M.not_in_creative_from_groups(
        type(def) == "table" and def.groups or nil
    )
    local registry_type = M.registry_type_for(def, name, kind)
    local diggable_raw = M.compute_diggable_raw(def, registry_type, kind)
    local is_placeable = M.compute_is_placeable(name, registry_type, kind, not_in_creative)
    local is_diggable = M.compute_is_diggable(
        def,
        registry_type,
        kind,
        serialized_groups,
        hand_groups
    )
    return {
        type = registry_type,
        groups = serialized_groups,
        diggable = diggable_raw,
        is_placeable = is_placeable,
        is_diggable = is_diggable,
        not_in_creative_inventory = not_in_creative,
    }
end

return M