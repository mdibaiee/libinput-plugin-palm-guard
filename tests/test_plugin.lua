-- Test harness: loads plugin/palm-guard.lua in a sandbox that mimics
-- libinput's (only the globals libinput exposes) and feeds it frames.
-- Run: lua5.4 tests/test_plugin.lua

local function usage(t, c) return (t << 16) | c end
local EV_SYN, EV_KEY, EV_ABS = 0, 1, 3
local evdev = {
    SYN_REPORT = usage(EV_SYN, 0),
    KEY_A = usage(EV_KEY, 30),
    KEY_LEFTCTRL = usage(EV_KEY, 29),
    BTN_TOUCH = usage(EV_KEY, 0x14a),
    BTN_LEFT = usage(EV_KEY, 0x110),
    ABS_X = usage(EV_ABS, 0x00),
    ABS_Y = usage(EV_ABS, 0x01),
    ABS_MT_SLOT = usage(EV_ABS, 0x2f),
    ABS_MT_POSITION_X = usage(EV_ABS, 0x35),
    ABS_MT_POSITION_Y = usage(EV_ABS, 0x36),
    ABS_MT_TOOL_TYPE = usage(EV_ABS, 0x37),
    ABS_MT_TRACKING_ID = usage(EV_ABS, 0x39),
}

local logs = {}
local callbacks = {}
local libinput = {}
function libinput:register(v) return 1 end
function libinput:connect(name, fn) callbacks[name] = fn end
function libinput:log_debug(m) logs[#logs + 1] = m end
function libinput:log_info(m) logs[#logs + 1] = m end
function libinput:log_error(m) logs[#logs + 1] = m end

local function make_device(name, props, usages, absinfos)
    local d = { handlers = {} }
    function d:name() return name end
    function d:udev_properties() return props end
    function d:usages() return usages end
    function d:absinfos() return absinfos end
    function d:connect(sig, fn) self.handlers[sig] = fn end
    return d
end

local function load_plugin(path, config_override)
    local f = assert(io.open(path))
    local src = f:read("a")
    f:close()
    local env = {
        assert = assert, error = error, ipairs = ipairs, next = next,
        pairs = pairs, tonumber = tonumber, pcall = pcall, select = select,
        print = print, tostring = tostring, type = type, xpcall = xpcall,
        table = table, string = string, math = math, _VERSION = _VERSION,
        evdev = evdev, libinput = libinput,
    }
    local chunk = assert(load(src, "@" .. path, "t", env))
    chunk()
    if config_override then
        for k, v in pairs(config_override) do env.CONFIG[k] = v end
    end
    return env
end

-- touchpad: 100mm x 60mm, 10 units/mm
local tp_usages = {
    [evdev.ABS_MT_SLOT] = true, [evdev.ABS_MT_TOOL_TYPE] = true,
    [evdev.ABS_MT_POSITION_X] = true, [evdev.ABS_MT_POSITION_Y] = true,
    [evdev.ABS_MT_TRACKING_ID] = true, [evdev.BTN_TOUCH] = true,
}
local tp_abs = {
    [evdev.ABS_MT_POSITION_X] = { minimum = 0, maximum = 1000, resolution = 10 },
    [evdev.ABS_MT_POSITION_Y] = { minimum = 0, maximum = 600, resolution = 10 },
}

local failures = 0
local function check(cond, msg)
    if cond then
        print("ok   " .. msg)
    else
        print("FAIL " .. msg)
        failures = failures + 1
    end
end

-- returns list of {slot, tool} injected, given the output frame
local function injected_tools(out)
    local res, slot = {}, nil
    if not out then return res end
    for _, e in ipairs(out) do
        if e.usage == evdev.ABS_MT_SLOT then slot = e.value end
        if e.usage == evdev.ABS_MT_TOOL_TYPE then
            res[#res + 1] = { slot = slot, tool = e.value }
        end
    end
    return res
end

local function last_slot(out)
    local slot
    for _, e in ipairs(out or {}) do
        if e.usage == evdev.ABS_MT_SLOT then slot = e.value end
    end
    return slot
end

local function E(u, v) return { usage = u, value = v } end

local function setup(cfg)
    callbacks = {}
    local env = load_plugin("plugin/palm-guard.lua", cfg)
    local tp = make_device("Test Touchpad", { ID_INPUT = true, ID_INPUT_TOUCHPAD = true },
        tp_usages, tp_abs)
    local kb = make_device("Test Keyboard", { ID_INPUT = true, ID_INPUT_KEYBOARD = true },
        {}, {})
    callbacks["new-evdev-device"](tp)
    callbacks["new-evdev-device"](kb)
    local tpf = tp.handlers["evdev-frame"]
    local kbf = kb.handlers["evdev-frame"]
    return env, tp, tpf, kbf
end

local zones = {
    { x0 = 0.0, y0 = 0.5, x1 = 0.2, y1 = 1.0, release_on_exit = false },
    { x0 = 0.8, y0 = 0.5, x1 = 1.0, y1 = 1.0, release_on_exit = true },
}

local function touch_down(f, slot, id, x, y, t)
    return f(nil, { E(evdev.ABS_MT_SLOT, slot), E(evdev.ABS_MT_TRACKING_ID, id),
        E(evdev.ABS_MT_POSITION_X, x), E(evdev.ABS_MT_POSITION_Y, y),
        E(evdev.BTN_TOUCH, 1) }, t)
end
local function move(f, slot, x, y, t)
    return f(nil, { E(evdev.ABS_MT_SLOT, slot), E(evdev.ABS_MT_POSITION_X, x),
        E(evdev.ABS_MT_POSITION_Y, y) }, t)
end
local function touch_up(f, slot, t)
    return f(nil, { E(evdev.ABS_MT_SLOT, slot), E(evdev.ABS_MT_TRACKING_ID, -1),
        E(evdev.BTN_TOUCH, 0) }, t)
end

-- 1. finger in the middle: finger tool injected once, then no changes
do
    local _, _, tpf = setup({ zones = zones, typing_block_ms = 0 })
    local out = touch_down(tpf, 0, 1, 500, 300, 1000000)
    local inj = injected_tools(out)
    check(#inj == 1 and inj[1].tool == 0 and inj[1].slot == 0, "middle touch -> finger")
    check(last_slot(out) == 0, "slot restored after injection")
    out = move(tpf, 0, 510, 310, 1010000)
    check(out == nil, "plain motion frame passes unchanged")
    touch_up(tpf, 0, 1020000)
end

-- 2. touch in bottom-left zone -> palm; stays palm after leaving (no release)
do
    local _, _, tpf = setup({ zones = zones, typing_block_ms = 0 })
    local inj = injected_tools(touch_down(tpf, 0, 1, 50, 500, 1000000))
    check(#inj == 1 and inj[1].tool == 2, "bottom-left zone touch -> palm")
    inj = injected_tools(move(tpf, 0, 500, 300, 1100000))
    check(#inj == 0, "zone without release_on_exit stays palm")
    touch_up(tpf, 0, 1200000)
    -- next touch in same slot in the middle must be re-stated as finger
    inj = injected_tools(touch_down(tpf, 0, 2, 500, 300, 2000000))
    check(#inj == 1 and inj[1].tool == 0, "next touch in same slot reset to finger")
end

-- 3. bottom-right zone with release_on_exit
do
    local _, _, tpf = setup({ zones = zones, typing_block_ms = 0 })
    local inj = injected_tools(touch_down(tpf, 1, 5, 950, 500, 1000000))
    check(#inj == 1 and inj[1].tool == 2 and inj[1].slot == 1, "bottom-right zone -> palm in slot 1")
    inj = injected_tools(move(tpf, 1, 900, 450, 1050000))
    check(#inj == 0, "still in zone -> still palm")
    inj = injected_tools(move(tpf, 1, 700, 450, 1100000))
    check(#inj == 1 and inj[1].tool == 0, "left zone -> released to finger")
end

-- 4. typing: touch soon after key press is palm, later one is finger
do
    local _, _, tpf, kbf = setup({ zones = {}, typing_block_ms = 700, typing_release_mm = 8 })
    kbf(nil, { E(evdev.KEY_A, 1) }, 1000000)
    local inj = injected_tools(touch_down(tpf, 0, 1, 500, 300, 1300000))
    check(#inj == 1 and inj[1].tool == 2, "touch 300ms after key -> palm")
    inj = injected_tools(move(tpf, 0, 540, 300, 1350000))
    check(#inj == 0, "moved 4mm -> still palm")
    inj = injected_tools(move(tpf, 0, 600, 300, 1400000))
    check(#inj == 1 and inj[1].tool == 0, "moved 10mm -> released")
    touch_up(tpf, 0, 1500000)
    inj = injected_tools(touch_down(tpf, 0, 2, 500, 300, 1800000))
    check(#inj == 1 and inj[1].tool == 0, "touch 800ms after key -> finger")
end

-- 5. modifiers and key releases do not count as typing
do
    local _, _, tpf, kbf = setup({ zones = {}, typing_block_ms = 700 })
    kbf(nil, { E(evdev.KEY_LEFTCTRL, 1) }, 1000000)
    kbf(nil, { E(evdev.KEY_A, 0) }, 1000000)
    local inj = injected_tools(touch_down(tpf, 0, 1, 500, 300, 1100000))
    check(#inj == 1 and inj[1].tool == 0, "ctrl press / key release -> no typing block")
end

-- 6. hardware palm passes through, hardware tool events are swallowed
do
    local _, _, tpf = setup({ zones = {}, typing_block_ms = 0 })
    local out = tpf(nil, { E(evdev.ABS_MT_SLOT, 0), E(evdev.ABS_MT_TRACKING_ID, 1),
        E(evdev.ABS_MT_POSITION_X, 500), E(evdev.ABS_MT_POSITION_Y, 300),
        E(evdev.ABS_MT_TOOL_TYPE, 2) }, 1000000)
    local inj = injected_tools(out)
    check(#inj == 1 and inj[1].tool == 2, "hardware palm stays palm")
    out = tpf(nil, { E(evdev.ABS_MT_TOOL_TYPE, 0) }, 1100000)
    inj = injected_tools(out)
    check(#inj == 1 and inj[1].tool == 0, "hardware palm->finger forwarded")
end

-- 7. two fingers, one in zone, frame without explicit first slot
do
    local _, _, tpf = setup({ zones = zones, typing_block_ms = 0 })
    touch_down(tpf, 0, 1, 500, 300, 1000000)
    local out = tpf(nil, { E(evdev.ABS_MT_POSITION_X, 505),
        E(evdev.ABS_MT_SLOT, 1), E(evdev.ABS_MT_TRACKING_ID, 2),
        E(evdev.ABS_MT_POSITION_X, 50), E(evdev.ABS_MT_POSITION_Y, 550) }, 1010000)
    local inj = injected_tools(out)
    check(#inj == 1 and inj[1].slot == 1 and inj[1].tool == 2, "second finger in zone -> palm only for slot 1")
    check(last_slot(out) == 1, "slot left on kernel's current slot")
    check(#out <= 64, "frame within 64 events")
end

print(failures == 0 and "ALL PASSED" or (failures .. " FAILED"))
os.exit(failures == 0 and 0 or 1)
