-- Copyright (c) 2026 SAI-Lab / MyCyclingCity / ADFC Berlin
-- SPDX-License-Identifier: AGPL-3.0-or-later
-- Read commands appended by run_luanti_ws_bridge (Python) from a JSONL file.

local M = {}

local offsets = {} -- path -> byte offset
-- Sandboxed io.open cannot read /data/var/mcc/...; init.lua injects insecure io.open.
local open_fn = io.open
local open_warned = false

local function queue_path()
    local path = core.settings:get("mcc_bridge.ws_cmd_queue_path")
    if path and path ~= "" then
        return path
    end
    return ""
end

function M.set_open(fn)
    if type(fn) == "function" then
        open_fn = fn
    end
end

function M.poll(apply_fn)
    local path = queue_path()
    if path == "" then
        return
    end
    -- pcall: a remaining sandbox error must not shut the server down.
    local ok, f = pcall(open_fn, path, "r")
    if not ok then
        if not open_warned then
            open_warned = true
            core.log("error", "[mcc_bridge] ws_queue open failed: " .. tostring(f))
        end
        return
    end
    if not f then
        return
    end
    local size = f:seek("end") or 0
    local off = offsets[path] or 0
    -- File truncated/rotated by Django writer.
    if off > size then
        off = 0
    end
    f:seek("set", off)
    local cmds = {}
    -- Keep only the latest MOTION_TICK per device in this poll batch.
    local last_motion = {}
    local motion_order = {}
    while true do
        local line = f:read("*l")
        if not line then
            break
        end
        off = off + #line + 1
        local cmd = core.parse_json(line)
        if type(cmd) == "table" then
            local t = tostring(cmd.type or "")
            if t == "MOTION_TICK" then
                local key = tostring(cmd.device_id or cmd.lane_id or "")
                if last_motion[key] == nil then
                    motion_order[#motion_order + 1] = key
                end
                last_motion[key] = cmd
            else
                cmds[#cmds + 1] = cmd
            end
        end
    end
    f:close()
    offsets[path] = off
    for _, key in ipairs(motion_order) do
        cmds[#cmds + 1] = last_motion[key]
    end
    if #cmds == 0 then
        return
    end
    apply_fn(cmds)
end

function M.start_globalstep(apply_bridge_commands)
    -- ~40 Hz default so steering HUD tracks ESP motion without 50 ms steps.
    local interval = tonumber(core.settings:get("mcc_bridge.ws_queue_interval")) or 0.025
    local acc = 0
    core.register_globalstep(function(dtime)
        acc = acc + (tonumber(dtime) or 0)
        if acc < interval then
            return
        end
        acc = 0
        M.poll(apply_bridge_commands)
    end)
    core.log(
        "action",
        "[mcc_bridge] ws_queue path="
            .. tostring(queue_path() or "")
            .. " interval="
            .. tostring(interval)
    )
end

return M
