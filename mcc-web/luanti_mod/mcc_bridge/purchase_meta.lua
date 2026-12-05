-- SPDX-License-Identifier: AGPL-3.0-or-later
-- Shop purchase meta on item stacks, placed nodes, and dig drops.

local PURCHASE_META_KEYS = {
    "mcc_purchased",
    "mcc_wallet_id",
    "mcc_top_group_id",
    "mcc_buy_price_velos",
}

local node_purchase_meta_cache = {}
local dig_purchase_meta_by_pos = {}
local pending_dig_purchase_meta_by_player = {}
local loose_purchase_meta_by_player = {}

-- Inventory names that can originate from the same shop node (dig drops).
local DIG_DROP_ALIASES = {
    ["mcl_core:stone"] = { "mcl_core:cobble", "mcl_core:stone" },
    ["default:stone"] = { "default:cobble", "default:stone" },
    ["mcl_core:dirt_with_grass"] = { "mcl_core:dirt", "mcl_core:dirt_with_grass" },
    ["default:dirt_with_grass"] = { "default:dirt", "default:dirt_with_grass" },
}

local function purchase_pos_key(pos)
    return string.format("%d,%d,%d", pos.x, pos.y, pos.z)
end

local function purchase_stack_short_label(item_name)
    item_name = tostring(item_name or "?")
    local tail = item_name:match(":([^:]*)$") or item_name
    return tail:gsub("_", " ")
end

local function purchase_item_display_label(stack, tbl)
    local display = ""
    if type(tbl) == "table" and tbl.mcc_shop_display_name then
        display = tostring(tbl.mcc_shop_display_name):match("^%s*(.-)%s*$") or ""
    end
    if display == "" and stack and not stack:is_empty() then
        local im = stack:get_meta()
        if im then
            display = tostring(im:get_string("mcc_shop_display_name") or ""):match("^%s*(.-)%s*$") or ""
        end
    end
    if display == "" and stack and not stack:is_empty() then
        local def = core.registered_items[stack:get_name()]
        if def and def.description and def.description ~= "" then
            display = tostring(def.description):match("^([^\n]+)") or tostring(def.description)
        end
    end
    if display == "" and stack and not stack:is_empty() then
        display = purchase_stack_short_label(stack:get_name())
    end
    return display
end

local function description_needs_purchase_label(existing)
    existing = existing or ""
    if existing == "" then
        return true
    end
    local first = existing:match("^([^\n]+)") or existing
    if first:find("MCC%-Shop%-Kauf", 1, true) then
        return true
    end
    if first:find("^Planung ·", 1, false) then
        return true
    end
    return false
end

local function purchase_meta_from_itemmeta(im)
    if not im or im:get_string("mcc_purchased") ~= "1" then
        return nil
    end
    local tbl = { mcc_purchased = "1" }
    for _, k in ipairs(PURCHASE_META_KEYS) do
        if k ~= "mcc_purchased" then
            local v = im:get_string(k)
            if v ~= "" then
                tbl[k] = v
            end
        end
    end
    local display = im:get_string("mcc_shop_display_name")
    if display ~= "" then
        tbl.mcc_shop_display_name = display
    end
    return tbl
end

local function purchase_meta_from_nodemeta(nmeta)
    if not nmeta or nmeta:get_string("mcc_purchased") ~= "1" then
        return nil
    end
    local tbl = { mcc_purchased = "1" }
    for _, k in ipairs(PURCHASE_META_KEYS) do
        if k ~= "mcc_purchased" then
            local v = nmeta:get_string(k)
            if v ~= "" then
                tbl[k] = v
            end
        end
    end
    return tbl
end

local function apply_purchase_meta_table_to_stack(tbl, stack)
    if not tbl or not stack or stack:is_empty() then
        return stack
    end
    local im = stack:get_meta()
    for k, v in pairs(tbl) do
        im:set_string(k, tostring(v))
    end
    local purchased = tostring(tbl.mcc_purchased or "")
    if purchased == "1" or purchased == "true" then
        local display = tbl.mcc_shop_display_name
        if display and tostring(display) ~= "" then
            im:set_string("mcc_shop_display_name", tostring(display))
        end
        local wallet = tostring(tbl.mcc_wallet_id or "?")
        local price = tostring(tbl.mcc_buy_price_velos or "?")
        local mark = string.format("MCC-Shop-Kauf · Wallet %s · %s Velos", wallet, price)
        local label = purchase_item_display_label(stack, tbl)
        local existing = im:get_string("description") or ""
        if existing:find("MCC%-Shop%-Kauf", 1, true) then
            if description_needs_purchase_label(existing) and label ~= "" then
                im:set_string("description", label .. "\n" .. mark)
            end
        elseif existing ~= "" and not description_needs_purchase_label(existing) then
            im:set_string("description", existing .. "\n" .. mark)
        elseif label ~= "" then
            im:set_string("description", label .. "\n" .. mark)
        else
            im:set_string("description", mark)
        end
    end
    return stack
end

local function cache_node_purchase_meta(pos, tbl)
    if not pos or not tbl then
        return
    end
    node_purchase_meta_cache[purchase_pos_key(pos)] = tbl
end

local function peek_purchase_meta_for_pos(pos)
    if not pos then
        return nil
    end
    local key = purchase_pos_key(pos)
    return dig_purchase_meta_by_pos[key] or node_purchase_meta_cache[key]
end

local function names_for_dig_product(node_name)
    local names = {}
    local seen = {}
    local function add(n)
        if not n or n == "" or seen[n] then
            return
        end
        seen[n] = true
        names[#names + 1] = n
    end
    add(node_name)
    if node_name then
        local def = core.registered_nodes[node_name]
        if def and type(def.drop) == "string" and def.drop ~= "" then
            local drop_stack = ItemStack(def.drop)
            if not drop_stack:is_empty() then
                add(drop_stack:get_name())
            end
        end
        local extra = DIG_DROP_ALIASES[node_name]
        if type(extra) == "table" then
            for _, alias in ipairs(extra) do
                add(alias)
            end
        end
    end
    return names
end

local function purchase_meta_table_for_api(tbl)
    if type(tbl) ~= "table" then
        return nil
    end
    return {
        mcc_purchased = "1",
        mcc_wallet_id = tostring(tbl.mcc_wallet_id or ""),
        mcc_top_group_id = tostring(tbl.mcc_top_group_id or ""),
        mcc_buy_price_velos = tostring(tbl.mcc_buy_price_velos or ""),
    }
end

local function remember_loose_purchase_meta(player_name, item_names, tbl)
    if not player_name or type(tbl) ~= "table" then
        return
    end
    local purchased = tostring(tbl.mcc_purchased or "")
    if purchased ~= "1" and purchased ~= "true" then
        return
    end
    tbl = purchase_meta_table_for_api(tbl) or tbl
    if tbl.mcc_purchased ~= "1" then
        return
    end
    local list = loose_purchase_meta_by_player[player_name]
    if not list then
        list = {}
        loose_purchase_meta_by_player[player_name] = list
    end
    list[#list + 1] = {
        meta = tbl,
        names = item_names or {},
        until_ts = os.time() + 600,
    }
    while #list > 48 do
        table.remove(list, 1)
    end
end

local function note_node_purchase_meta(pos, tbl, player_name, node_name)
    if not pos or type(tbl) ~= "table" then
        return
    end
    local purchased = tostring(tbl.mcc_purchased or "")
    if purchased ~= "1" and purchased ~= "true" then
        return
    end
    local norm = purchase_meta_table_for_api(tbl) or tbl
    if norm.mcc_shop_display_name and tbl.mcc_shop_display_name then
        norm.mcc_shop_display_name = tbl.mcc_shop_display_name
    end
    cache_node_purchase_meta(pos, norm)
    if player_name and player_name ~= "" then
        remember_loose_purchase_meta(player_name, names_for_dig_product(node_name), norm)
    end
end

local function lookup_loose_purchase_meta(player_name, item_name)
    local list = loose_purchase_meta_by_player[player_name]
    if not list or not item_name or item_name == "" then
        return nil
    end
    local now = os.time()
    for idx = #list, 1, -1 do
        local entry = list[idx]
        if not entry or (entry.until_ts or 0) < now then
            table.remove(list, idx)
        elseif type(entry.names) == "table" and type(entry.meta) == "table" then
            for _, n in ipairs(entry.names) do
                if n == item_name then
                    return entry.meta
                end
            end
        end
    end
    return nil
end

local function stamp_player_inventory_from_loose(player_name)
    if not player_name then
        return
    end
    local player = core.get_player_by_name(player_name)
    if not player then
        return
    end
    local inv = player:get_inventory()
    if not inv then
        return
    end
    local main_sz = math.min(inv:get_size("main") or 0, 36)
    for i = 1, main_sz do
        local stack = inv:get_stack("main", i)
        if not stack:is_empty() and not purchase_meta_from_itemmeta(stack:get_meta()) then
            local loose = lookup_loose_purchase_meta(player_name, stack:get_name())
            if loose then
                stack = apply_purchase_meta_table_to_stack(loose, stack)
                inv:set_stack("main", i, stack)
            end
        end
    end
end

local function capture_dig_purchase_meta(pos, digger, dug_node_name)
    if not pos then
        return nil
    end
    local key = purchase_pos_key(pos)
    local tbl = node_purchase_meta_cache[key]
    if not tbl then
        tbl = purchase_meta_from_nodemeta(core.get_meta(pos))
    end
    if not tbl and digger and digger:is_player() then
        local entry = pending_dig_purchase_meta_by_player[digger:get_player_name()]
        if entry and type(entry.tbl) == "table" then
            tbl = entry.tbl
        end
    end
    if tbl then
        dig_purchase_meta_by_pos[key] = tbl
        node_purchase_meta_cache[key] = nil
        if digger and digger:is_player() then
            local pname = digger:get_player_name()
            pending_dig_purchase_meta_by_player[pname] = {
                tbl = tbl,
                pos = vector.new(pos),
            }
            remember_loose_purchase_meta(pname, names_for_dig_product(dug_node_name), tbl)
        end
    end
    return tbl
end

local function peek_pending_dig_purchase_meta(player_name, pos)
    local entry = pending_dig_purchase_meta_by_player[player_name]
    if not entry or type(entry.tbl) ~= "table" then
        return nil
    end
    if pos and entry.pos and vector.distance(vector.new(entry.pos), vector.new(pos)) > 1.5 then
        return nil
    end
    return entry.tbl
end

local function clear_dig_purchase_meta(pos, player_name)
    if pos then
        local key = purchase_pos_key(pos)
        dig_purchase_meta_by_pos[key] = nil
        node_purchase_meta_cache[key] = nil
    end
    if player_name then
        pending_dig_purchase_meta_by_player[player_name] = nil
    end
end

local function apply_purchase_meta_for_dig(pos, stack, player_name)
    if not stack or stack:is_empty() then
        return stack
    end
    local tbl = nil
    if player_name then
        tbl = peek_pending_dig_purchase_meta(player_name, pos)
    end
    if not tbl then
        tbl = peek_purchase_meta_for_pos(pos)
    end
    if not tbl then
        tbl = purchase_meta_from_nodemeta(pos and core.get_meta(pos))
    end
    if not tbl and player_name then
        tbl = lookup_loose_purchase_meta(player_name, stack:get_name())
    end
    if tbl then
        return apply_purchase_meta_table_to_stack(tbl, stack)
    end
    return stack
end

local function stack_purchase_meta_table(player_name, stack)
    if not stack or stack:is_empty() then
        return nil
    end
    local tbl = purchase_meta_from_itemmeta(stack:get_meta())
    if not tbl and player_name then
        tbl = lookup_loose_purchase_meta(player_name, stack:get_name())
    end
    if not tbl then
        local im = stack:get_meta()
        if im then
            local desc = im:get_string("description") or ""
            if desc:find("MCC%-Shop%-Kauf", 1, true) then
                tbl = {
                    mcc_purchased = "1",
                    mcc_wallet_id = im:get_string("mcc_wallet_id"),
                    mcc_top_group_id = im:get_string("mcc_top_group_id"),
                    mcc_buy_price_velos = im:get_string("mcc_buy_price_velos"),
                }
            end
        end
    end
    if tbl then
        return purchase_meta_table_for_api(tbl)
    end
    return nil
end

local function apply_node_purchase_meta_to_stack(pos, stack)
    return apply_purchase_meta_for_dig(pos, stack, nil)
end

local function apply_dig_drop_meta(pos, stack, player_name)
    return apply_purchase_meta_for_dig(pos, stack, player_name)
end

local function plan_mod_apply()
    local mp = rawget(_G, "mcc_plan")
    if type(mp) == "table" and type(mp.apply_meta_to_stack) == "function" then
        return mp.apply_meta_to_stack
    end
    return nil
end

local function apply_purchase_grant_meta(stack, grant)
    if not stack or stack:is_empty() or type(grant) ~= "table" then
        return stack
    end
    local meta_table = grant.meta
    if type(meta_table) ~= "table" then
        return stack
    end
    local purchased = tostring(meta_table.mcc_purchased or "")
    if purchased == "1" or purchased == "true" then
        meta_table.mcc_purchased = "1"
        return apply_purchase_meta_table_to_stack(meta_table, stack)
    end
    local apply_plan = plan_mod_apply()
    if apply_plan then
        return apply_plan(stack, meta_table)
    end
    return apply_purchase_meta_table_to_stack(meta_table, stack)
end

local function remember_placed_purchase_meta(pos, itemstack, placer)
    if not pos then
        return
    end
    local tbl = nil
    if itemstack and not itemstack:is_empty() then
        tbl = purchase_meta_from_itemmeta(itemstack:get_meta())
    end
    local nmeta = core.get_meta(pos)
    if tbl then
        for k, v in pairs(tbl) do
            nmeta:set_string(k, tostring(v))
        end
        cache_node_purchase_meta(pos, tbl)
        if placer and placer:is_player() then
            remember_loose_purchase_meta(
                placer:get_player_name(),
                names_for_dig_product(itemstack and itemstack:get_name() or nil),
                tbl
            )
        end
    else
        tbl = purchase_meta_from_nodemeta(nmeta)
        if tbl then
            cache_node_purchase_meta(pos, tbl)
        end
    end
    core.after(0, function()
        if not pos then
            return
        end
        local node = core.get_node(pos)
        if not node or node.name == "air" or node.name == "ignore" then
            return
        end
        local later = purchase_meta_from_nodemeta(core.get_meta(pos))
        if later then
            cache_node_purchase_meta(pos, later)
        end
    end)
end

local function install_purchase_meta_bridge(api_post_fn)
    if core.register_allow_player_dig_attempt then
        core.register_allow_player_dig_attempt(function(clicker, _pos)
            if not _pos or not clicker or not clicker:is_player() then
                return true
            end
            local tbl = purchase_meta_from_nodemeta(core.get_meta(_pos))
            if tbl then
                cache_node_purchase_meta(_pos, tbl)
            end
            return true
        end)
    end

    core.register_on_dignode(function(pos, oldnode, digger)
        local dug_name = oldnode and oldnode.name or nil
        capture_dig_purchase_meta(pos, digger, dug_name)
        if digger and digger:is_player() then
            core.after(0, function()
                stamp_player_inventory_from_loose(digger:get_player_name())
            end)
        end
    end)

    core.register_on_placenode(function(pos, _newnode, placer, _oldnode, itemstack, _)
        if not placer or not placer:is_player() then
            return
        end
        remember_placed_purchase_meta(pos, itemstack, placer)
    end)

    core.register_on_craft(function(itemstack, player, old_craft_grid, _craft_inv)
        if not player or not player:is_player() or type(old_craft_grid) ~= "table" then
            return itemstack
        end
        local total = 0
        for i = 1, #old_craft_grid do
            local stack = old_craft_grid[i]
            if stack and not stack:is_empty() then
                local im = stack:get_meta()
                if im and im:get_string("mcc_purchased") == "1" then
                    local unit = tonumber(im:get_string("mcc_buy_price_velos")) or 0
                    if unit > 0 then
                        total = total + unit * stack:get_count()
                    end
                end
            end
        end
        if total <= 0 then
            return itemstack
        end
        local name = player:get_player_name()
        if type(api_post_fn) == "function" then
            local tx = name .. "-craft-pool-" .. tostring(core.get_us_time and core.get_us_time() or os.time())
            api_post_fn("/api/luanti/shop/craft_pool_consume/", {
                player = name,
                client_tx_id = tx,
                total_velos = total,
            }, function() end)
        end
        if itemstack and not itemstack:is_empty() then
            local om = itemstack:get_meta()
            for _, k in ipairs(PURCHASE_META_KEYS) do
                om:set_string(k, "")
            end
        end
        return itemstack
    end)
end

mcc_bridge = mcc_bridge or {}
mcc_bridge.PURCHASE_META_KEYS = PURCHASE_META_KEYS
mcc_bridge.apply_purchase_grant_meta = apply_purchase_grant_meta
mcc_bridge.apply_node_purchase_meta_to_stack = apply_node_purchase_meta_to_stack
mcc_bridge.apply_dig_drop_meta = apply_dig_drop_meta
mcc_bridge.clear_dig_purchase_meta = clear_dig_purchase_meta
mcc_bridge.capture_dig_purchase_meta = capture_dig_purchase_meta
mcc_bridge.stack_purchase_meta_table = stack_purchase_meta_table
mcc_bridge.remember_loose_purchase_meta = remember_loose_purchase_meta
mcc_bridge.stamp_player_inventory_from_loose = stamp_player_inventory_from_loose
mcc_bridge.purchase_item_display_label = purchase_item_display_label
mcc_bridge.note_node_purchase_meta = note_node_purchase_meta
mcc_bridge.install_purchase_meta_bridge = install_purchase_meta_bridge